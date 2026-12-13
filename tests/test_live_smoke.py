from __future__ import annotations

import os

import pytest

from notistalker.app import Controller
from notistalker.paths import AppPaths


@pytest.mark.skipif(os.environ.get("NOTISTALKER_LIVE_TEST") != "1", reason="Live Zalo QR smoke test is opt-in")
def test_live_qr_arrives_through_pyside(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("NOTISTALKER_DATA_DIR", str(tmp_path))
    controller = Controller(AppPaths(tmp_path))
    qtbot.addWidget(controller.window)
    result = {"qr": False, "fatal": ""}
    supervisor = controller._ensure_supervisor()

    def on_qr(state, image):
        if state == "generated" and isinstance(image, str):
            result["qr"] = image.startswith("data:image/png;base64,")

    def on_fatal(code, message):
        result["fatal"] = code

    supervisor.qr.connect(on_qr)
    supervisor.fatal.connect(on_fatal)
    controller.window.show()
    controller.connect_zalo()
    try:
        qtbot.waitUntil(lambda: bool(result["qr"] or result["fatal"]), timeout=25000)
        assert result["qr"], result["fatal"]
    finally:
        controller.disconnect_zalo()
        controller.close()
