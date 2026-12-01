from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timezone
from time import time
from urllib.parse import urlencode

import httpx

FLASH_URLS = {
    "财联社电报": "https://www.cls.cn/v1/roll/get_roll_list",
    "东方财富全球快讯": "https://np-weblist.eastmoney.com/comm/web/getFastNewsList",
    "新浪全球快讯": "https://zhibo.sina.com.cn/api/zhibo/feed",
}
HTTP_TIMEOUT = httpx.Timeout(10, connect=5)
HTTP_TOTAL_SECONDS = 20
logger = logging.getLogger(__name__)


def _params(name: str) -> dict:
    if name == "财联社电报":
        params = {"app": "CailianpressWeb", "category": "", "last_time": int(time()), "os": "web",
                  "refresh_type": "1", "rn": "20", "sv": "8.4.6"}
        digest = hashlib.sha1(urlencode(params).encode()).hexdigest()
        params["sign"] = hashlib.md5(digest.encode()).hexdigest()
        return params
    if name == "东方财富全球快讯":
        return {"client": "web", "biz": "web_724", "fastColumn": "102", "sortEnd": "", "pageSize": "200",
                "req_trace": str(int(time() * 1000))}
    return {"page": "1", "page_size": "20", "zhibo_id": "152", "tag_id": "0", "dire": "f",
            "dpc": "1", "pagesize": "20", "type": "1"}


async def _download(name: str) -> dict:
    # The outer deadline also covers a response that keeps trickling bytes.
    async with asyncio.timeout(HTTP_TOTAL_SECONDS):
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"}) as client:
            response = await client.get(FLASH_URLS[name], params=_params(name))
            response.raise_for_status()
            return response.json()


def flash_rows(name: str):
    payload = asyncio.run(_download(name))
    if name == "财联社电报":
        rows = payload["data"]["roll_data"]
        if not isinstance(rows, list):
            raise ValueError("Invalid CLS roll_data")
        valid = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = row.get("title")
            content = row.get("content")
            content = content.strip() if isinstance(content, str) else ""
            title = (title.strip() if isinstance(title, str) else "") or content
            if not title:
                continue
            try:
                stamp = datetime.fromtimestamp(int(row["ctime"]), timezone.utc)
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                continue
            valid.append((title, content, stamp, None))
        skipped = len(rows) - len(valid)
        if skipped:
            logger.warning("Flash source %s skipped %d malformed rows", name, skipped)
        yield from sorted(valid, key=lambda entry: entry[2])
    elif name == "东方财富全球快讯":
        for row in payload["data"]["fastNewsList"]:
            # Keep the headline-only input used to score this feed before R12.
            url = f"https://finance.eastmoney.com/a/{row['code']}.html"
            yield row["title"], None, row["showTime"], url
    else:
        for row in payload["result"]["data"]["feed"]["list"]:
            yield row["rich_text"], None, row["create_time"], None
