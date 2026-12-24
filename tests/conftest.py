import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import config, guard, main


@pytest.fixture
def new_client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")  # тесты никогда не ходят в сеть
    monkeypatch.setattr(config, "READY_PASSWORD", "")
    monkeypatch.setattr(config, "FREE_BYTES", 0)  # сколько места на этом компьютере, тестам неважно
    for limit in guard.ALL:
        limit.seen.clear()
    guard.UPLOADS.now.clear()
    opened = []

    def make():
        client = TestClient(main.app)
        client.__enter__()
        opened.append(client)
        return client

    yield make
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def picture():
    buffer = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(buffer, "JPEG")
    return {"photo": ("photo.jpg", buffer.getvalue(), "image/jpeg")}
