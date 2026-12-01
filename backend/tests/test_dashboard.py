import base64
import hashlib
import re
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.main import create_app
from conftest import settings_for


@pytest.mark.parametrize("token", ["", "dashboard-auth-fixture"])
def test_dashboard_is_public_and_contains_no_private_configuration(db, tmp_path, monkeypatch, token):
    settings = replace(settings_for(tmp_path, token), finnhub_api_key="quote-key-fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "scorer-key-fixture")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://fixture.invalid/private")
    with TestClient(create_app(settings, db=db, enable_background=False)) as client:
        page = client.get("/")
        head = client.head("/")
        assert client.get("/v1/diagnostics").status_code == 401
        assert client.get("/v1/server-info").status_code == 401
    assert page.status_code == head.status_code == 200
    assert head.content == b""
    assert page.headers["content-type"] == "text/html; charset=utf-8"
    assert all(word in page.text for word in ("GuXun", "股讯", __version__, 'href="/docs"'))
    for private in ("dashboard-auth-fixture", "quote-key-fixture", "scorer-key-fixture", "fixture.invalid",
                    str(tmp_path), str(Path.cwd()), settings.public_url_file.name, settings.db_path.name):
        assert private not in page.text
    for header, expected in {
        "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }.items():
        assert page.headers[header] == head.headers[header] == expected
    assert page.headers["Content-Security-Policy"] == head.headers["Content-Security-Policy"]
    directives = dict(part.strip().split(" ", 1) for part in page.headers["Content-Security-Policy"].split(";"))
    for tag in ("style", "script"):
        inline, = re.findall(fr"<{tag}>(.*?)</{tag}>", page.text, re.S)
        digest = base64.b64encode(hashlib.sha256(inline.encode()).digest()).decode()
        assert directives.pop(f"{tag}-src") == f"'sha256-{digest}'"
    assert directives == {
        "default-src": "'none'", "connect-src": "'self'", "base-uri": "'none'",
        "frame-ancestors": "'none'", "form-action": "'none'",
    }


def test_diagnostics_token_is_transient_and_only_sent_in_a_header(client):
    page = client.get("/").text
    assert 'type="password"' in page
    assert 'input.value = ""' in page
    assert 'headers: {"X-Api-Token": token}' in page
    assert re.findall(r'fetch\("([^"]+)"', page) == ["/v1/health", "/v1/diagnostics"]
    for unsafe in ("localStorage", "sessionStorage", "document.cookie", "?token=", "innerHTML", "outerHTML",
                   "insertAdjacentHTML", "document.write"):
        assert unsafe not in page
