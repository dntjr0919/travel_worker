from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_ROUTE_TTL_DAYS = 30
DEFAULT_PLACE_TTL_DAYS = 7


def get_default_db_path() -> Path:
    base_dir = (
        Path(sys.executable).parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent
    )
    return base_dir / "worker_cache.db"


def _resolve_db_path(db_path: Path | str | None = None) -> Path:
    return Path(db_path) if db_path is not None else get_default_db_path()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_expired(updated_at_iso: str | None, ttl_days: int) -> bool:
    if not updated_at_iso:
        return True
    try:
        updated_dt = datetime.fromisoformat(updated_at_iso)
        if updated_dt.tzinfo is None:
            updated_dt = updated_dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - updated_dt > timedelta(days=ttl_days)
    except Exception:
        return True


def init_db(db_path: Path | str | None = None) -> Path:
    """SQLite 로컬 캐시 데이터베이스와 테이블(route_cache, place_detail_cache)을 초기화한다."""
    path = _resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS route_cache (
                cache_key TEXT PRIMARY KEY,
                duration_min INTEGER,
                distance_text TEXT,
                summary TEXT,
                route_url TEXT,
                updated_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS place_detail_cache (
                place_uid TEXT PRIMARY KEY,
                hours_json TEXT,
                closed_days TEXT,
                reservation_url TEXT,
                updated_at TEXT
            )
            """
        )
        conn.commit()
    return path


def make_route_cache_key(
    engine: str,
    mode: str,
    o_lat: float,
    o_lng: float,
    d_lat: float,
    d_lng: float,
) -> str:
    return (
        f"{engine}:{mode}:"
        f"{round(float(o_lat), 5)},{round(float(o_lng), 5)}"
        f"->{round(float(d_lat), 5)},{round(float(d_lng), 5)}"
    )


def make_place_uid(provider: str, external_place_id: str) -> str:
    return f"{provider.strip()}:{str(external_place_id).strip()}"


def get_cached_route(
    cache_key: str,
    *,
    ttl_days: int = DEFAULT_ROUTE_TTL_DAYS,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    path = init_db(db_path)
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT cache_key, duration_min, distance_text, summary, route_url, updated_at "
            "FROM route_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
    if not row or _is_expired(row["updated_at"], ttl_days):
        return None
    return dict(row)


def set_cached_route(
    cache_key: str,
    *,
    duration_min: int,
    distance_text: str = "",
    summary: str = "",
    route_url: str = "",
    db_path: Path | str | None = None,
) -> None:
    path = init_db(db_path)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            INSERT INTO route_cache (cache_key, duration_min, distance_text, summary, route_url, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                duration_min = excluded.duration_min,
                distance_text = excluded.distance_text,
                summary = excluded.summary,
                route_url = excluded.route_url,
                updated_at = excluded.updated_at
            """,
            (cache_key, int(duration_min), distance_text, summary, route_url, _utc_now_iso()),
        )
        conn.commit()


def get_cached_place_detail(
    place_uid: str,
    *,
    ttl_days: int = DEFAULT_PLACE_TTL_DAYS,
    db_path: Path | str | None = None,
) -> dict[str, Any] | None:
    path = init_db(db_path)
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT place_uid, hours_json, closed_days, reservation_url, updated_at "
            "FROM place_detail_cache WHERE place_uid = ?",
            (place_uid,),
        ).fetchone()
    if not row or _is_expired(row["updated_at"], ttl_days):
        return None
    data = dict(row)
    raw_hours = data.get("hours_json")
    if raw_hours:
        try:
            data["hours"] = json.loads(raw_hours)
        except Exception:
            data["hours"] = raw_hours
    else:
        data["hours"] = None
    return data


def set_cached_place_detail(
    place_uid: str,
    *,
    hours_json: dict | list | str | None = None,
    closed_days: str = "",
    reservation_url: str = "",
    db_path: Path | str | None = None,
) -> None:
    path = init_db(db_path)
    serialized = (
        json.dumps(hours_json, ensure_ascii=False)
        if isinstance(hours_json, (dict, list))
        else (hours_json or "")
    )
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            INSERT INTO place_detail_cache (place_uid, hours_json, closed_days, reservation_url, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(place_uid) DO UPDATE SET
                hours_json = excluded.hours_json,
                closed_days = excluded.closed_days,
                reservation_url = excluded.reservation_url,
                updated_at = excluded.updated_at
            """,
            (place_uid, serialized, closed_days, reservation_url, _utc_now_iso()),
        )
        conn.commit()
