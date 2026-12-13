from __future__ import annotations

import io
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QProcess

from notistalker import process_adapter
from notistalker.process_adapter import ProcessAdapter


def test_adapter_drains_stdout_and_stderr_before_finished(qtbot):
    adapter = ProcessAdapter()
    stdout = bytearray()
    stderr = bytearray()
    errors = []
    signal_threads = []
    output_at_finish = []
    owner_thread = threading.get_ident()

    def read_stdout():
        signal_threads.append(threading.get_ident())
        stdout.extend(adapter.readAllStandardOutput())

    def read_stderr():
        signal_threads.append(threading.get_ident())
        stderr.extend(adapter.readAllStandardError())

    def on_finished():
        signal_threads.append(threading.get_ident())
        output_at_finish.append((bytes(stdout), bytes(stderr)))

    adapter.readyReadStandardOutput.connect(read_stdout)
    adapter.readyReadStandardError.connect(read_stderr)
    adapter.errorOccurred.connect(errors.append)
    adapter.finished.connect(on_finished)
    adapter.setProcessChannelMode(QProcess.SeparateChannels)
    with qtbot.waitSignal(adapter.finished, timeout=5000) as finished:
        adapter.start(
            sys.executable,
            [
                "-u",
                "-c",
                "import sys; data = sys.stdin.buffer.read(); "
                "sys.stdout.buffer.write(b'out:' + data); "
                "sys.stderr.buffer.write(b'err:' + data); "
                "sys.exit(7)",
            ],
        )
        assert adapter.waitForStarted(3000)
        payload = b"bootstrap\n"
        assert adapter.write(payload) == len(payload)
        adapter.closeWriteChannel()

    assert finished.args == [7, QProcess.NormalExit]
    assert output_at_finish == [(b"out:bootstrap\n", b"err:bootstrap\n")]
    assert signal_threads and all(thread == owner_thread for thread in signal_threads)
    assert errors == []
    assert adapter.state() == QProcess.NotRunning
    assert adapter.waitForFinished(1000)


def test_adapter_reports_failed_to_start(qtbot, tmp_path):
    adapter = ProcessAdapter()
    errors = []
    finished = []
    adapter.errorOccurred.connect(errors.append)
    adapter.finished.connect(lambda *args: finished.append(args))

    adapter.start(str(tmp_path / "missing-executable"), [])

    assert not adapter.waitForStarted(1000)
    qtbot.waitUntil(lambda: bool(errors), timeout=1000)
    assert errors == [QProcess.FailedToStart]
    assert finished == []
    assert adapter.state() == QProcess.NotRunning
    assert not adapter.waitForFinished(1000)


@pytest.mark.parametrize(("platform_name", "expected_flags"), [("nt", 0x08000000), ("posix", 0)])
def test_adapter_selects_windows_creation_flag(monkeypatch, qtbot, qapp, platform_name, expected_flags):
    calls = []

    class FakeStream(io.BytesIO):
        pass

    class FakeProcess:
        def __init__(self):
            self.stdin = FakeStream()
            self.stdout = FakeStream()
            self.stderr = FakeStream()
            self.returncode = 0

        def wait(self):
            return 0

        def poll(self):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    def fake_popen(command, **kwargs):
        calls.append((command, kwargs))
        return FakeProcess()

    monkeypatch.setattr(process_adapter, "os", SimpleNamespace(name=platform_name))
    monkeypatch.setattr(process_adapter.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(process_adapter.subprocess, "Popen", fake_popen)
    adapter = ProcessAdapter()

    adapter.start("program", ["arg"])

    assert calls[0][0] == ["program", "arg"]
    kwargs = calls[0][1]
    assert kwargs["stdin"] == subprocess.PIPE
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.PIPE
    assert kwargs["creationflags"] == expected_flags
    qtbot.waitUntil(lambda: adapter.state() == QProcess.NotRunning, timeout=1000)
    qapp.processEvents()


@pytest.mark.parametrize("stop_method", ["terminate", "kill"])
def test_intentional_stop_does_not_emit_process_error(qapp, stop_method):
    adapter = ProcessAdapter()
    errors = []
    finished = []
    adapter.errorOccurred.connect(errors.append)
    adapter.finished.connect(lambda *args: finished.append(args))
    adapter.start(sys.executable, ["-c", "import time; time.sleep(60)"])
    assert adapter.waitForStarted(3000)
    try:
        getattr(adapter, stop_method)()
        assert adapter.waitForFinished(3000)
        assert len(finished) == 1
        assert errors == []
        qapp.processEvents()
    finally:
        if adapter.state() != QProcess.NotRunning:
            adapter.kill()
            adapter.waitForFinished(3000)
