"""Сервис живёт не в корне сайта, а по пути вроде /audit: ссылки, вход и стили не должны ломаться."""
import os
import subprocess
import sys

CODE = """
from fastapi.testclient import TestClient
from app.main import app
ANNA = {"email": "anna@pekarni.test", "password": "test-password"}
with TestClient(app, base_url="https://example.com") as c:
    assert c.get("/audit/health").json() == {"status": "ok"}
    assert c.get("/audit").url.path == "/audit/"
    page = c.post("/audit/login", data=ANNA)
    assert page.url.path == "/audit/app" and page.status_code == 200, page.url
    assert 'href="/audit/app/points/' in page.text
    assert 'href="/app' not in page.text and 'action="/app' not in page.text
    assert c.get("/audit/static/style.css").status_code == 200
    assert "Path=/audit" in c.post("/audit/login", data=ANNA, follow_redirects=False).headers["set-cookie"]
    assert c.get("/app").status_code == 404
"""


def test_works_under_a_path(tmp_path):
    env = {**os.environ, "BASE_PATH": "/audit", "COOKIE_SECURE": "1", "READY_PASSWORD": "test-password", "DATA_DIR": str(tmp_path)}
    done = subprocess.run([sys.executable, "-W", "ignore", "-c", CODE], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
