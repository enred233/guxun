from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import BACKEND_DIR


def configure_logging() -> Path:
    from .security import SensitiveDataFilter

    log_path = BACKEND_DIR / "logs" / "backend.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    resolved = str(log_path.resolve())
    handler = next((
        item for item in root.handlers
        if isinstance(item, RotatingFileHandler) and item.baseFilename == resolved
    ), None)
    if handler is None:
        handler = RotatingFileHandler(
            log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
        root.setLevel(logging.INFO)
    redaction = SensitiveDataFilter()
    for target in [root, logging.getLogger("uvicorn.access"), logging.getLogger("httpx")]:
        target.addFilter(redaction)
        for target_handler in target.handlers:
            target_handler.addFilter(redaction)
    return log_path
