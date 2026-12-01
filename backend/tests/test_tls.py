from __future__ import annotations

import logging

from app.tls import ca_bundle_path, warn_if_ca_bundle_missing


def test_ca_bundle_path_points_to_existing_file() -> None:
    path = ca_bundle_path()
    assert path.is_file()
    assert path.stat().st_size > 0


def test_warn_if_ca_bundle_missing_logs_critical(monkeypatch, caplog) -> None:
    def boom() -> None:
        raise FileNotFoundError('TLS CA bundle missing: /missing/cacert.pem')

    monkeypatch.setattr('app.tls.ca_bundle_path', boom)
    with caplog.at_level(logging.CRITICAL, logger='app.tls'):
        assert warn_if_ca_bundle_missing() is False
    assert 'TLS CA bundle unavailable' in caplog.text


def test_warn_if_ca_bundle_present_logs_info(caplog) -> None:
    with caplog.at_level(logging.INFO, logger='app.tls'):
        assert warn_if_ca_bundle_missing() is True
    assert 'TLS CA bundle OK' in caplog.text
