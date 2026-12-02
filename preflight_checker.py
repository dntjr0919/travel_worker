from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

import local_cache

WEEKDAY_NAMES = ("월", "화", "수", "목", "금", "토", "일")


def _to_minutes(hhmm: str) -> int | None:
    m = re.match(r"^(\d{1,2}):(\d{2})$", (hhmm or "").strip())
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    return h * 60 + mi


def _ranges_overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return max(a_start, b_start) < min(a_end, b_end)


def fetch_trip_itinerary(client: httpx.Client, base_url: str, trip_id: int) -> list[dict[str, Any]]:
    """Travel Planner 서버에서 여행의 전체 확정 일정을 조회한다."""
    res = client.get(f"{base_url}/api/trips/{trip_id}/itinerary", timeout=15.0)
    if res.status_code == 200:
        data = res.json()
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return data.get("items") or data.get("itinerary") or []

    res_trip = client.get(f"{base_url}/api/trips/{trip_id}", timeout=15.0)
    if res_trip.status_code == 200:
        data = res_trip.json()
        if isinstance(data, dict):
            return data.get("items") or data.get("itinerary_items") or data.get("itinerary") or []
    return []


def parse_business_hours_info(
    hours_text: str = "",
    closed_days_text: str = "",
    amenities_text: str = "",
) -> dict[str, Any]:
    """스크래핑된 영업시간·휴무일·편의시설 텍스트를 구조화한다."""
    combined = f"{hours_text}\n{closed_days_text}".strip()

    # 브레이크타임 추출 (예: 브레이크타임 15:00 - 17:00 / Break 15:00~17:00)
    break_range: tuple[int, int] | None = None
    m_break = re.search(
        r"(?:브레이크\s*타임|break\s*time|휴식\s*시간)\s*[:：]?\s*(\d{1,2}:\d{2})\s*[-~～]\s*(\d{1,2}:\d{2})",
        combined,
        re.IGNORECASE,
    )
    if m_break:
        b_s = _to_minutes(m_break.group(1))
        b_e = _to_minutes(m_break.group(2))
        if b_s is not None and b_e is not None and b_s < b_e:
            break_range = (b_s, b_e)

    # 기본 영업시간 추출 (브레이크타임 구문 제거 후 첫 번째 HH:MM ~ HH:MM 매칭)
    cleaned_for_open = (
        re.sub(
            r"(?:브레이크\s*타임|break\s*time|휴식\s*시간)\s*[:：]?\s*\d{1,2}:\d{2}\s*[-~～]\s*\d{1,2}:\d{2}",
            "",
            hours_text or "",
            flags=re.IGNORECASE,
        )
    )
    open_range: tuple[int, int] | None = None
    m_open = re.search(r"(\d{1,2}:\d{2})\s*[-~～]\s*(\d{1,2}:\d{2})", cleaned_for_open)
    if m_open:
        o_s = _to_minutes(m_open.group(1))
        o_e = _to_minutes(m_open.group(2))
        if o_s is not None and o_e is not None and o_s < o_e:
            open_range = (o_s, o_e)

    # 정기휴무 요일 추출
    closed_weekdays: list[str] = []
    if closed_days_text and "연중무휴" not in closed_days_text:
        for wd in WEEKDAY_NAMES:
            if re.search(
                rf"(?:{wd}요일|(?:매주\s*)?{wd}(?:\s*[,/·]\s*|\s*(?:정기)?휴무|\s*$))",
                closed_days_text,
            ):
                if wd not in closed_weekdays:
                    closed_weekdays.append(wd)

    needs_reservation = any(
        kw in f"{hours_text} {amenities_text}".lower()
        for kw in ("예약", "캐치테이블", "타베로그", "reservation", "booking")
    )

    return {
        "open_range": open_range,
        "break_range": break_range,
        "closed_weekdays": closed_weekdays,
        "needs_reservation": needs_reservation,
    }


def check_item_conflicts(item: dict[str, Any], detail: dict[str, Any]) -> list[dict[str, str]]:
    """단일 일정 항목과 장소의 영업시간/휴무일/예약 정보를 대조해 충돌 목록을 반환한다."""
    conflicts: list[dict[str, str]] = []
    hours_text = str(detail.get("hours") or "")
    closed_text = str(detail.get("closed_days") or "")
    amenities_text = str(detail.get("amenities") or "")
    reservation_url = str(detail.get("reservation_url") or "")

    parsed = parse_business_hours_info(hours_text, closed_text, amenities_text)

    # 1. 정기휴무 요일 충돌
    date_str = str(item.get("date") or "")[:10]
    if date_str and parsed["closed_weekdays"]:
        try:
            wd = WEEKDAY_NAMES[date.fromisoformat(date_str).weekday()]
            if wd in parsed["closed_weekdays"]:
                conflicts.append(
                    {
                        "code": "CLOSED_DAY",
                        "tag": "[❌ 정기휴무 충돌]",
                        "severity": "error",
                        "message": f"{date_str}({wd}요일)은 정기휴무일({closed_text})과 겹칩니다.",
                    }
                )
        except ValueError:
            pass

    s_min = _to_minutes(str(item.get("start_time") or ""))
    e_min = _to_minutes(str(item.get("end_time") or ""))

    # 2. 브레이크타임 겹침
    if s_min is not None and e_min is not None and parsed["break_range"]:
        b_s, b_e = parsed["break_range"]
        if _ranges_overlap(s_min, e_min, b_s, b_e):
            conflicts.append(
                {
                    "code": "BREAK_TIME",
                    "tag": "[⚠️ 브레이크타임 겹침]",
                    "severity": "warning",
                    "message": (
                        f"방문 시각({item.get('start_time')}~{item.get('end_time')})이 "
                        f"브레이크타임({b_s // 60:02d}:{b_s % 60:02d}~{b_e // 60:02d}:{b_e % 60:02d})과 겹칩니다."
                    ),
                }
            )

    # 3. 영업시간 외 방문
    if s_min is not None and e_min is not None and parsed["open_range"]:
        o_s, o_e = parsed["open_range"]
        if s_min < o_s or e_min > o_e:
            conflicts.append(
                {
                    "code": "OUTSIDE_HOURS",
                    "tag": "[⚠️ 영업시간 외]",
                    "severity": "warning",
                    "message": (
                        f"방문 시각({item.get('start_time')}~{item.get('end_time')})이 "
                        f"영업시간({o_s // 60:02d}:{o_s % 60:02d}~{o_e // 60:02d}:{o_e % 60:02d})을 벗어납니다."
                    ),
                }
            )

    # 4. 사전예약 권장
    if reservation_url or parsed["needs_reservation"]:
        conflicts.append(
            {
                "code": "RESERVATION_RECOMMENDED",
                "tag": "[📞 사전예약 권장]",
                "severity": "info",
                "message": (
                    f"사전 예약이 권장되는 장소입니다."
                    + (f" ({reservation_url})" if reservation_url else "")
                ),
            }
        )

    return conflicts


DetailFetcher = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


async def run_preflight_check(
    items: list[dict[str, Any]],
    *,
    candidates: list[dict[str, Any]] | None = None,
    db_path: Path | str | None = None,
    detail_fetcher: DetailFetcher | None = None,
    headless: bool = True,
) -> dict[str, Any]:
    """전체 일정 항목을 캐시/스크래핑으로 검증해 충돌 리포트를 생성한다."""
    cand_by_name = {
        str(c.get("name") or "").strip().lower(): c
        for c in (candidates or [])
        if c.get("name")
    }

    report_entries: list[dict[str, Any]] = []
    uncached_items: list[tuple[int, dict[str, Any], str, dict[str, Any] | None]] = []

    for idx, item in enumerate(items):
        place_name = str(item.get("place_name") or item.get("title") or "").strip()
        cand = cand_by_name.get(place_name.lower())
        provider = str((cand or {}).get("provider") or "place")
        ext_id = str((cand or {}).get("external_place_id") or place_name)
        place_uid = local_cache.make_place_uid(provider, ext_id)

        cached = local_cache.get_cached_place_detail(place_uid, db_path=db_path)
        if cached is not None:
            hours_val = cached.get("hours")
            hours_str = (
                hours_val.get("raw", "") if isinstance(hours_val, dict) else str(hours_val or "")
            )
            detail = {
                "hours": hours_str,
                "closed_days": cached.get("closed_days") or "",
                "amenities": hours_val.get("amenities", "") if isinstance(hours_val, dict) else "",
                "reservation_url": cached.get("reservation_url") or "",
            }
            conflicts = check_item_conflicts(item, detail)
            report_entries.append(
                {
                    "item": item,
                    "detail": detail,
                    "conflicts": conflicts,
                    "cache_hit": True,
                }
            )
        else:
            uncached_items.append((idx, item, place_uid, cand))
            report_entries.append({"item": item, "detail": {}, "conflicts": [], "cache_hit": False})

    if uncached_items:
        if detail_fetcher is not None:
            for idx, item, place_uid, cand in uncached_items:
                detail = await detail_fetcher({**item, "_candidate": cand})
                local_cache.set_cached_place_detail(
                    place_uid,
                    hours_json={"raw": detail.get("hours", ""), "amenities": detail.get("amenities", "")},
                    closed_days=str(detail.get("closed_days") or ""),
                    reservation_url=str(detail.get("reservation_url") or ""),
                    db_path=db_path,
                )
                conflicts = check_item_conflicts(item, detail)
                report_entries[idx] = {
                    "item": item,
                    "detail": detail,
                    "conflicts": conflicts,
                    "cache_hit": False,
                }
        else:
            # 네이버 플레이스 ID가 있는 후보만 Playwright로 딥 스크래핑
            naver_targets = [
                (idx, item, place_uid, cand)
                for idx, item, place_uid, cand in uncached_items
                if cand and str(cand.get("external_place_id") or "").startswith("naver:")
            ]
            if naver_targets:
                from playwright.async_api import async_playwright
                import scrapers

                async with async_playwright() as p:
                    browser = await scrapers.launch_available_browser(p, headless=headless)
                    context = await browser.new_context(
                        viewport={"width": 430, "height": 900}, locale="ko-KR"
                    )
                    try:
                        for idx, item, place_uid, cand in naver_targets:
                            pid = str(cand["external_place_id"]).split("naver:", 1)[1]
                            detail = await scrapers.enrich_naver_place_detail(context, pid)
                            local_cache.set_cached_place_detail(
                                place_uid,
                                hours_json={
                                    "raw": detail.get("hours", ""),
                                    "amenities": detail.get("amenities", ""),
                                },
                                closed_days=str(detail.get("closed_days") or ""),
                                reservation_url=str(detail.get("reservation_url") or ""),
                                db_path=db_path,
                            )
                            conflicts = check_item_conflicts(item, detail)
                            report_entries[idx] = {
                                "item": item,
                                "detail": detail,
                                "conflicts": conflicts,
                                "cache_hit": False,
                            }
                    finally:
                        await browser.close()

    warning_entries = [e for e in report_entries if e["conflicts"]]
    return {
        "total_checked": len(report_entries),
        "warning_count": len(warning_entries),
        "ok_count": len(report_entries) - len(warning_entries),
        "entries": report_entries,
    }


def apply_warning_updates(
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    updates: list[dict[str, Any]],
) -> dict[str, int]:
    """경고 항목의 메모 업데이트 또는 시간 조정을 Travel Planner 서버에 반영한다."""
    if not updates:
        return {"updated": 0, "failed": 0}

    # 1순위 제안 API: batch-sync
    try:
        res = client.put(
            f"{base_url}/api/trips/{trip_id}/itinerary/batch-sync",
            json={"items": updates},
            timeout=15.0,
        )
        if res.status_code in (200, 204):
            return {"updated": len(updates), "failed": 0}
    except Exception:
        pass

    # 폴백: 항목별 PATCH 시도
    updated = 0
    failed = 0
    for upd in updates:
        item_id = upd.get("id") or upd.get("item_id")
        if not item_id:
            failed += 1
            continue
        try:
            r = client.patch(
                f"{base_url}/api/trips/{trip_id}/itinerary/{item_id}",
                json={k: v for k, v in upd.items() if k not in ("id", "item_id")},
                timeout=10.0,
            )
            if r.status_code in (200, 204):
                updated += 1
            else:
                failed += 1
        except Exception:
            failed += 1

    return {"updated": updated, "failed": failed}
