from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def ca_bundle_path() -> Path:
    """Return the CA bundle httpx/openai use, or raise if it is missing."""
    import certifi

    path = Path(certifi.where())
    if not path.is_file():
        raise FileNotFoundError(f'TLS CA bundle missing: {path}')
    return path


def warn_if_ca_bundle_missing() -> bool:
    try:
        path = ca_bundle_path()
    except Exception as exc:
        logger.critical(
            'TLS CA bundle unavailable; HTTPS news, scoring, and daily-close fetches will fail: %s',
            exc,
        )
        return False
    logger.info('TLS CA bundle OK: %s', path)
    return True
