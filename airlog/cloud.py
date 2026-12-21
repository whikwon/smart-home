"""AirGradient private API. Never log request URLs, which contain the token."""

import json
import time
from datetime import datetime, timezone
from http.client import HTTPSConnection
from urllib.parse import urlencode


class SyncError(Exception):
    pass


def request(token, path, **params):
    client = HTTPSConnection("api.airgradient.com", timeout=25)
    try:
        client.request("GET", "/public/api/v1/locations/" + path + "?" + urlencode(dict(token=token, **params)))
        resp = client.getresponse()
        if resp.status == 404 and path.endswith("/raw"):
            return []
        if resp.status in (401, 403):
            raise SyncError("API 토큰과 접근 권한을 확인하세요.")
        if resp.status != 200:
            raise SyncError(f"AirGradient 응답 오류 ({resp.status})")
        rows = json.loads(resp.read())
        if not isinstance(rows, list):
            raise SyncError("AirGradient 응답 형식 오류")
        return rows
    finally:
        client.close()


def locations(token):
    return {
        r["serialno"].lower(): int(r["locationId"])
        for r in request(token, "measures/current")
        if r.get("serialno") and r.get("locationId") is not None
    }


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def seconds(raw):
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError("Missing timezone")
    return int(dt.timestamp())


def pages(token, location, start, end):
    # Fetch newest measurements first. Overlap page boundaries for inclusive/exclusive 'to'.
    while end > start:
        lo = max(start, end - 172799)
        rows = request(token, f"{location}/measures/raw", **{"from": stamp(lo), "to": stamp(end)})
        batch = [(seconds(r["timestamp"]), r) for r in rows]
        if any(t < lo - 1 or t > end for t, _ in batch):
            raise SyncError("요청 범위 밖의 측정 시각")
        yield batch
        if len(batch) >= 200:
            before = min(t for t, _ in batch) + 1
            if before >= end:
                raise SyncError("원본 데이터 페이지 중복")
            end = before
        elif lo == start:
            return
        else:
            end = lo + 1
        time.sleep(0.6)
