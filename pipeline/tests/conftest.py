"""Offline test boundary. Set before collection, even on machines with a live provider."""
import os
import shutil
import socket
import sys
from pathlib import Path

import pytest

# Prefer the same Node runtime that the plugin tests use. Respect an explicit override.
if sys.platform == "win32" and (node := shutil.which("node")):
    os.environ.setdefault("PLAYWRIGHT_NODEJS_PATH", node)

# Override inherited values without inspecting them. A test may inject a synthetic key
# together with a mocked requester, but must never consult the user's provider file.
os.environ.update(TIKHUB_ENABLED="0", TIKHUB_API_KEY="", ZHIHU_ACCESS_SECRET="",
                  TIKHUB_API_KEY_FILE=str(Path(__file__).with_name(".disabled-provider-key")),
                  TIKHUB_DAILY_CNY_CAP="", TIKHUB_DAILY_USD_CAP="")


@pytest.fixture(autouse=True)
def offline_transport(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("offline suite: real network access is forbidden")

    connect = socket.socket.connect

    def isolated(sock, address):
        # Windows asyncio uses a short-lived local listener inside socketpair().
        frame = sys._getframe(1)
        if frame.f_code is getattr(socket.socketpair, "__code__", None) and address[0] in ("127.0.0.1", "::1"):
            return connect(sock, address)
        blocked()

    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket.socket, "connect", isolated)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
