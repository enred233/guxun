from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import settings_for


@pytest.fixture
def authenticated(db, tmp_path):
    settings = settings_for(tmp_path, token=uuid4().hex)
    with TestClient(create_app(settings, db=db, enable_background=False)) as client:
        client.headers["X-Api-Token"] = settings.api_token
        yield client


def batch(client, *ids):
    return client.post("/v1/watchlist/import", json={"items": [{"instrument_id": i} for i in ids]})


def test_merge_and_repeat(authenticated):
    ids = ["000001.sz", "NVDA.US", "000001.SZ"]
    response = batch(authenticated, *ids)
    assert response.status_code == 200
    first = response.json()
    assert (first["added"], first["skipped"], first["invalid"]) == (1, 2, [])
    assert [item["instrument_id"] for item in first["items"]] == ["000001.SZ", "NVDA.US"]
    assert first["items"][0]["instrument"]["name_zh"] == "平安银行"
    assert batch(authenticated, *ids).json() == {**first, "added": 0, "skipped": 3}


def test_mixed_import_checks_catalog_and_eligibility(authenticated, db):
    with db.connect() as conn:
        conn.execute("UPDATE instruments SET tradable_for_mainland=0 WHERE id='NVDA.US'")
        conn.execute("UPDATE instruments SET hk_stock_connect=0 WHERE id='00700.HK'")
    result = batch(authenticated, "MISSING.US", "000001.SZ", "00700.HK", "NVDA.US").json()
    assert (result["added"], result["skipped"]) == (1, 0)
    assert [item["instrument_id"] for item in result["items"]] == ["000001.SZ"]
    assert result["invalid"] == [
        {"position": 0, "instrument_id": "MISSING.US", "error": "not_found"},
        {"position": 2, "instrument_id": "00700.HK", "error": "not_stock_connect"},
        {"position": 3, "instrument_id": "NVDA.US", "error": "not_tradable"},
    ]


def test_malformed_entries_preserve_valid_sibling(authenticated):
    entries = [{}, {"instrument_id": None}, None, 7, ["id"], {"instrument_id": 123}, {"instrument_id": " "}]
    response = authenticated.post("/v1/watchlist/import", json={"items": [*entries, {"instrument_id": "000001.SZ"}]})
    assert response.status_code == 200
    result = response.json()
    assert result["added"] == 1 and result["items"][0]["instrument_id"] == "000001.SZ"
    assert result["invalid"] == [
        {"position": index, "instrument_id": None, "error": "invalid_id"} for index in range(len(entries))]


@pytest.mark.parametrize("envelope", [{}, [], {"items": None}, {"items": {"instrument_id": "000001.SZ"}}])
def test_malformed_envelope_is_rejected(authenticated, envelope):
    assert authenticated.post("/v1/watchlist/import", json=envelope).status_code == 422


def test_limit_checked_before_writing(authenticated):
    response = batch(authenticated, *(["000001.SZ"] * 201))
    assert response.status_code == 422 and response.json()["error"] == "watchlist_import_too_large"
    result = batch(authenticated, *(["000001.SZ"] * 200)).json()
    assert (result["added"], result["skipped"]) == (1, 199)


def test_empty_import(authenticated):
    assert batch(authenticated).json() == {"added": 0, "skipped": 0, "items": [], "invalid": []}


def test_concurrent_imports_count_one_insert(db):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(db.import_watchlist, [["000001.SZ"], ["000001.SZ"]]))
    assert sorted((result["added"], result["skipped"]) for result in results) == [(0, 1), (1, 0)]
    assert results[0]["items"] == results[1]["items"]


@pytest.mark.parametrize("wrong", [False, True])
def test_import_requires_configured_token(authenticated, wrong, db):
    del authenticated.headers["X-Api-Token"]
    if wrong:
        authenticated.headers["X-Api-Token"] = uuid4().hex
    response = batch(authenticated, "000001.SZ")
    assert response.status_code == 401 and response.json()["error"] == "unauthorized"
    assert all(item["instrument_id"] != "000001.SZ" for item in db.list_watchlist())
