from base64 import b64encode
from functools import lru_cache
from hashlib import sha256
from html import escape
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from . import __version__

_ASSETS = Path(__file__).with_name("dashboard")


def _csp_hash(content: str) -> str:
    digest = sha256(content.encode("utf-8")).digest()
    return "'sha256-" + b64encode(digest).decode("ascii") + "'"


@lru_cache
def _page(docs_url: str | None, root: str) -> tuple[str, dict[str, str]]:
    css = (_ASSETS / "style.css").read_text(encoding="utf-8")
    script = (_ASSETS / "status.js").read_text(encoding="utf-8")
    template = (_ASSETS / "index.html").read_text(encoding="utf-8")
    docs = (f'<a href="{escape(root + docs_url)}">API 文档</a> · 设置 API_TOKEN 后需验证令牌。'
            if docs_url else "")
    page = (template.replace("{{version}}", escape(__version__)).replace("{{docs}}", docs)
            .replace("{{base}}", escape(root)).replace("{{style}}", css).replace("{{script}}", script))
    return page, {
        "Content-Security-Policy": (
            f"default-src 'none'; script-src {_csp_hash(script)}; style-src {_csp_hash(css)}; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }


def register_dashboard(app: FastAPI) -> None:
    docs_url = app.docs_url if app.openapi_url else None

    @app.get("/", response_class=HTMLResponse, tags=["meta"], summary="Server status and Android setup")
    @app.head("/", response_class=HTMLResponse, include_in_schema=False)
    async def dashboard(request: Request) -> HTMLResponse:
        root = request.scope.get("root_path", "").rstrip("/")
        page, headers = _page(docs_url, root)
        return HTMLResponse(page, headers=headers)
