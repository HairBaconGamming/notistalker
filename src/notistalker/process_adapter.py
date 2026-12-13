from __future__ import annotations

import os
import subprocess
import threading
import time
from typing import Any

from PySide6.QtCore import Q_ARG, QMetaObject, QObject, QProcess, QThread, Qt, Signal, Slot


class ProcessAdapter(QObject):
    """The QProcess subset used by Notistalker, backed by subprocess.Popen."""

    readyReadStandardOutput = Signal()
    readyReadStandardError = Signal()
    errorOccurred = Signal(QProcess.ProcessError)
    finished = Signal(int, QProcess.ExitStatus)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._process: subprocess.Popen[bytes] | None = None
        self._working_directory: str | None = None
        self._state = QProcess.NotRunning
        self._started = False
        self._startup_failed = False
        self._generation = 0
        self._intentional_stop = False
        self._finish_dispatched = False
        self._completion_posted = False
        self._pending_errors: list[QProcess.ProcessError] = []
        self._exit_code = 0
        self._exit_status = QProcess.NormalExit
        self._stdout_buffer = bytearray()
        self._stderr_buffer = bytearray()
        self._stdout_pending = False
        self._stderr_pending = False
        self._readers: list[threading.Thread] = []
        self._lock = threading.RLock()
        self._finished_condition = threading.Condition(self._lock)
        self._write_lock = threading.Lock()

    def setProcessChannelMode(self, mode: QProcess.ProcessChannelMode) -> None:
        if mode != QProcess.SeparateChannels:
            raise ValueError("ProcessAdapter only supports separate process channels")

    def setWorkingDirectory(self, directory: str) -> None:
        self._working_directory = directory

    def start(self, program: str, args: list[str]) -> None:
        with self._lock:
            if self._state != QProcess.NotRunning:
                return
            self._state = QProcess.Starting
            self._started = False
            self._startup_failed = False
            self._intentional_stop = False
            self._finish_dispatched = False
            self._completion_posted = False
            self._pending_errors.clear()
            self._stdout_buffer.clear()
            self._stderr_buffer.clear()
            self._stdout_pending = False
            self._stderr_pending = False
            self._generation += 1
            generation = self._generation
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

        try:
            process = subprocess.Popen(
                [program, *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self._working_directory,
                creationflags=creationflags,
                bufsize=0,
            )
        except (OSError, ValueError):
            with self._finished_condition:
                self._state = QProcess.NotRunning
                self._startup_failed = True
                self._finished_condition.notify_all()
            self._emit_startup_error(generation)
            return

        readers = [
            threading.Thread(
                target=self._read_pipe,
                args=(process, process.stdout, 1, generation),
                name="notistalker-process-stdout",
                daemon=True,
            ),
            threading.Thread(
                target=self._read_pipe,
                args=(process, process.stderr, 2, generation),
                name="notistalker-process-stderr",
                daemon=True,
            ),
        ]
        watcher = threading.Thread(
            target=self._watch_process,
            args=(process, readers, generation),
            name="notistalker-process-waiter",
            daemon=True,
        )
        with self._finished_condition:
            self._process = process
            self._readers = readers
            self._started = True
            self._state = QProcess.Running
            self._finished_condition.notify_all()

        try:
            for reader in readers:
                reader.start()
            watcher.start()
        except RuntimeError:
            self._intentional_stop = True
            try:
                process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                pass
            for stream in (process.stdin, process.stdout, process.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
            with self._finished_condition:
                self._state = QProcess.NotRunning
                self._started = False
                self._startup_failed = True
                self._finished_condition.notify_all()
            self._emit_startup_error(generation)

    def waitForStarted(self, timeout: int = 30000) -> bool:
        deadline = time.monotonic() + max(timeout, 0) / 1000
        with self._finished_condition:
            while self._state == QProcess.Starting:
                if self._startup_failed:
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._finished_condition.wait(remaining)
            return self._started

    def write(self, data: bytes) -> int:
        view = memoryview(data)
        written = 0
        with self._write_lock:
            with self._lock:
                process = self._process
                stream = process.stdin if process and self._started else None
                intentional = self._intentional_stop
                generation = self._generation
            if stream is None or stream.closed or intentional:
                return 0
            try:
                while written < len(view):
                    count = stream.write(view[written:])
                    if not count:
                        break
                    written += count
            except (BrokenPipeError, OSError, ValueError):
                if not intentional and process.poll() is None:
                    self._post_error(generation, QProcess.WriteError)
            return written

    def closeWriteChannel(self) -> None:
        with self._write_lock:
            with self._lock:
                process = self._process
                stream = process.stdin if process and self._started else None
            if stream is None or stream.closed:
                return
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def readAllStandardOutput(self) -> bytes:
        with self._lock:
            data = bytes(self._stdout_buffer)
            self._stdout_buffer.clear()
            self._stdout_pending = False
            return data

    def readAllStandardError(self) -> bytes:
        with self._lock:
            data = bytes(self._stderr_buffer)
            self._stderr_buffer.clear()
            self._stderr_pending = False
            return data

    def state(self) -> QProcess.ProcessState:
        with self._lock:
            return self._state

    def terminate(self) -> None:
        self._stop_process("terminate")

    def kill(self) -> None:
        self._stop_process("kill")

    def waitForFinished(self, timeout: int = 30000) -> bool:
        deadline = time.monotonic() + max(timeout, 0) / 1000
        with self._finished_condition:
            while True:
                if self._startup_failed:
                    return False
                if self._state == QProcess.NotRunning:
                    if not self._started:
                        return False
                    if self._completion_posted:
                        break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._finished_condition.wait(remaining)
            generation = self._generation

        if QThread.currentThread() == self.thread():
            self._dispatch_ready_read(generation, 1)
            self._dispatch_ready_read(generation, 2)
            self._dispatch_error(generation)
            self._dispatch_finished(generation)
        return True

    def _stop_process(self, method: str) -> None:
        with self._lock:
            process = self._process
            if process is None or self._state == QProcess.NotRunning:
                return
            self._intentional_stop = True
        try:
            getattr(process, method)()
        except OSError:
            pass

    def _read_pipe(self, process: subprocess.Popen[bytes], stream: Any, channel: int, generation: int) -> None:
        try:
            while True:
                chunk = stream.read(64 * 1024)
                if not chunk:
                    break
                with self._lock:
                    if generation != self._generation:
                        return
                    if channel == 1:
                        self._stdout_buffer.extend(chunk)
                        self._stdout_pending = True
                    else:
                        self._stderr_buffer.extend(chunk)
                        self._stderr_pending = True
                self._post_ready_read(generation, channel)
        except (OSError, ValueError):
            with self._lock:
                report_error = (
                    generation == self._generation
                    and not self._intentional_stop
                    and process.poll() is None
                )
            if report_error:
                self._post_error(generation, QProcess.ReadError)
        finally:
            try:
                stream.close()
            except (OSError, ValueError):
                pass
            self._post_ready_read(generation, channel)

    def _watch_process(
        self,
        process: subprocess.Popen[bytes],
        readers: list[threading.Thread],
        generation: int,
    ) -> None:
        returncode = process.wait()
        for reader in readers:
            reader.join()

        with self._finished_condition:
            if generation != self._generation or self._process is not process:
                return
            self._exit_code = int(returncode)
            crashed = returncode < 0
            self._exit_status = QProcess.CrashExitStatus if crashed else QProcess.NormalExit
            report_crash = crashed and not self._intentional_stop
            self._state = QProcess.NotRunning

        if report_crash:
            self._post_error(generation, QProcess.Crashed)
        self._post_finished(generation)
        with self._finished_condition:
            if generation == self._generation and self._process is process:
                self._completion_posted = True
                self._finished_condition.notify_all()

    def _emit_startup_error(self, generation: int) -> None:
        if QThread.currentThread() == self.thread():
            self.errorOccurred.emit(QProcess.FailedToStart)
        else:
            self._post_error(generation, QProcess.FailedToStart)

    def _post_ready_read(self, generation: int, channel: int) -> None:
        try:
            QMetaObject.invokeMethod(
                self,
                "_dispatch_ready_read",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(int, generation),
                Q_ARG(int, channel),
            )
        except RuntimeError:
            pass

    def _post_error(self, generation: int, error: QProcess.ProcessError) -> None:
        with self._lock:
            if generation != self._generation or self._intentional_stop:
                return
            self._pending_errors.append(error)
        try:
            QMetaObject.invokeMethod(
                self,
                "_dispatch_error",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(int, generation),
            )
        except RuntimeError:
            pass

    def _post_finished(self, generation: int) -> None:
        try:
            QMetaObject.invokeMethod(
                self,
                "_dispatch_finished",
                Qt.ConnectionType.QueuedConnection,
                Q_ARG(int, generation),
            )
        except RuntimeError:
            pass

    @Slot(int, int)
    def _dispatch_ready_read(self, generation: int, channel: int) -> None:
        with self._lock:
            if generation != self._generation:
                return
            if channel == 1:
                if not self._stdout_pending:
                    return
                self._stdout_pending = False
                has_data = bool(self._stdout_buffer)
            else:
                if not self._stderr_pending:
                    return
                self._stderr_pending = False
                has_data = bool(self._stderr_buffer)
        if has_data:
            if channel == 1:
                self.readyReadStandardOutput.emit()
            else:
                self.readyReadStandardError.emit()

    @Slot(int)
    def _dispatch_error(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation:
                return
            if self._intentional_stop:
                self._pending_errors.clear()
                return
            errors = self._pending_errors
            self._pending_errors = []
        for error in errors:
            with self._lock:
                if generation != self._generation:
                    return
                if self._intentional_stop:
                    self._pending_errors.clear()
                    return
            self.errorOccurred.emit(error)

    @Slot(int)
    def _dispatch_finished(self, generation: int) -> None:
        with self._lock:
            if generation != self._generation or self._finish_dispatched:
                return
            self._finish_dispatched = True
            code = self._exit_code
            status = self._exit_status
        self.finished.emit(code, status)
