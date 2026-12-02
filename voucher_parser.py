from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote


def _normalize_date(raw: str) -> str | None:
    m = re.search(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})", raw or "")
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{mo:02d}-{d:02d}"


def _normalize_time(raw: str) -> str | None:
    if not raw:
        return None
    m_ampm = re.search(r"(오전|오후|AM|PM)\s*(\d{1,2}):(\d{2})", raw, re.IGNORECASE)
    if m_ampm:
        period = m_ampm.group(1).upper()
        h, mi = int(m_ampm.group(2)), int(m_ampm.group(3))
        if period in ("오후", "PM") and h < 12:
            h += 12
        elif period in ("오전", "AM") and h == 12:
            h = 0
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return f"{h:02d}:{mi:02d}"

    m_24 = re.search(r"\b(\d{1,2}):(\d{2})\b", raw)
    if m_24:
        h, mi = int(m_24.group(1)), int(m_24.group(2))
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return f"{h:02d}:{mi:02d}"
    return None


def _add_minutes_hhmm(hhmm: str, delta_min: int) -> str:
    h, m = map(int, hhmm.split(":"))
    total = min(23 * 60 + 59, max(0, h * 60 + m + delta_min))
    return f"{total // 60:02d}:{total % 60:02d}"


def extract_text_from_file(file_path: str | Path) -> str:
    """로컬 PDF 또는 텍스트 예약 바우처 파일에서 본문 텍스트를 추출한다."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"바우처 파일을 찾을 수 없습니다: {path}")

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
        except ImportError:
            try:
                import fitz  # type: ignore

                with fitz.open(str(path)) as doc:
                    return "\n".join(page.get_text("text") for page in doc).strip()
            except ImportError as exc:
                raise RuntimeError(
                    "PDF 파싱을 위해 pypdf 패키지가 필요합니다. `pip install pypdf` 후 다시 시도하세요."
                ) from exc

    return path.read_text(encoding="utf-8", errors="replace").strip()


def _detect_voucher_type(text: str) -> str:
    lower = text.lower()
    hotel_score = sum(
        1
        for kw in ("체크인", "체크아웃", "check-in", "check in", "check-out", "check out", "호텔", "hotel", "숙소", "료칸")
        if kw in lower
    )
    flight_score = sum(
        1
        for kw in ("항공", "편명", "출발", "도착", "flight", "departure", "arrival", "boarding", "pnr")
        if kw in lower
    )
    if flight_score > hotel_score:
        return "flight"
    return "hotel"


def _extract_labeled_value(text: str, labels: tuple[str, ...]) -> str:
    pattern = r"(?:" + "|".join(re.escape(lb) for lb in labels) + r")\s*[:：]\s*(.+)"
    m = re.search(pattern, text, re.IGNORECASE)
    return m.group(1).strip() if m else ""


def parse_voucher_text(text: str) -> dict[str, Any]:
    """예약 바우처 텍스트에서 호텔/항공권 핵심 정보와 고정 일정·숙소 거점 후보를 추출한다."""
    voucher_type = _detect_voucher_type(text)
    booking_ref = _extract_labeled_value(
        text, ("예약번호", "예약 번호", "Confirmation", "Booking ID", "Reservation No", "PNR")
    )
    if booking_ref:
        booking_ref = booking_ref.split()[0][:64]

    if voucher_type == "hotel":
        hotel_name = _extract_labeled_value(
            text, ("숙소명", "호텔명", "Hotel Name", "Hotel", "Property", "Accommodation")
        )
        if not hotel_name:
            for line in text.splitlines():
                s = line.strip()
                if 2 <= len(s) <= 80 and re.search(r"(호텔|료칸|리조트|Hotel|Inn|Resort|Suites?|초라쿠칸)", s, re.IGNORECASE):
                    hotel_name = s
                    break
        hotel_name = (hotel_name or "예약 숙소")[:200]

        address = _extract_labeled_value(text, ("주소", "숙소 주소", "Address", "Location", "위치"))

        ci_line = _extract_labeled_value(text, ("체크인", "Check-in", "Check in", "입실"))
        co_line = _extract_labeled_value(text, ("체크아웃", "Check-out", "Check out", "퇴실"))

        all_dates = [
            d
            for d in (_normalize_date(m.group(0)) for m in re.finditer(r"20\d{2}\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]\s*\d{1,2}", text))
            if d
        ]
        ci_date = _normalize_date(ci_line) or (all_dates[0] if all_dates else None)
        co_date = _normalize_date(co_line) or (all_dates[1] if len(all_dates) >= 2 else None)

        ci_time = _normalize_time(ci_line) or "15:00"
        co_time = _normalize_time(co_line) or "11:00"

        memo_lines = ["[숙소 거점] (바우처 자동 파싱)", f"🏨 {hotel_name}"]
        if address:
            memo_lines.append(f"📍 {address}")
        if ci_date:
            memo_lines.append(f"🕒 체크인: {ci_date} {ci_time}")
        if co_date:
            memo_lines.append(f"🕒 체크아웃: {co_date} {co_time}")
        if booking_ref:
            memo_lines.append(f"🔖 예약번호: {booking_ref}")

        ext_hash = hashlib.sha256(f"voucher:{hotel_name}:{ci_date}".encode("utf-8")).hexdigest()[:16]
        place_candidate = {
            "provider": "voucher",
            "external_place_id": f"voucher:{ext_hash}",
            "name": hotel_name,
            "address": address[:500] if address else None,
            "latitude": None,
            "longitude": None,
            "category": "숙소",
            "map_url": f"https://www.google.com/maps/search/?api=1&query={quote(hotel_name)}",
            "source_url": None,
            "memo": "\n".join(memo_lines)[:1900],
            "is_base_accommodation": True,
        }

        itinerary_items: list[dict[str, Any]] = []
        if ci_date:
            itinerary_items.append(
                {
                    "date": ci_date,
                    "start_time": ci_time,
                    "end_time": _add_minutes_hhmm(ci_time, 30),
                    "title": f"[숙소 체크인] {hotel_name}"[:120],
                    "memo": "\n".join(memo_lines)[:2000],
                    "place_name": hotel_name,
                    "place_url": place_candidate["map_url"],
                }
            )
        if co_date:
            itinerary_items.append(
                {
                    "date": co_date,
                    "start_time": co_time,
                    "end_time": _add_minutes_hhmm(co_time, 30),
                    "title": f"[숙소 체크아웃] {hotel_name}"[:120],
                    "memo": "\n".join(memo_lines)[:2000],
                    "place_name": hotel_name,
                    "place_url": place_candidate["map_url"],
                }
            )

        return {
            "voucher_type": "hotel",
            "hotel_name": hotel_name,
            "address": address,
            "checkin_date": ci_date,
            "checkin_time": ci_time,
            "checkout_date": co_date,
            "checkout_time": co_time,
            "booking_ref": booking_ref,
            "place_candidate": place_candidate,
            "itinerary_items": itinerary_items,
        }

    # 항공권 바우처 파싱
    flight_m = re.search(r"\b([A-Z0-9]{2}\d{2,4})\b", text)
    flight_no = _extract_labeled_value(text, ("편명", "항공편", "Flight", "Flight No")) or (
        flight_m.group(1) if flight_m else "항공편"
    )
    flight_no = flight_no.split()[0][:20]

    route_m = re.search(r"\b([A-Z]{3})\s*(?:->|→|-|to)\s*([A-Z]{3})\b", text, re.IGNORECASE)
    route_label = f"{route_m.group(1).upper()} → {route_m.group(2).upper()}" if route_m else ""

    dep_line = _extract_labeled_value(text, ("출발", "Departure", "Depart"))
    arr_line = _extract_labeled_value(text, ("도착", "Arrival", "Arrive"))

    all_dates = [
        d
        for d in (_normalize_date(m.group(0)) for m in re.finditer(r"20\d{2}\s*[.\-/년]\s*\d{1,2}\s*[.\-/월]\s*\d{1,2}", text))
        if d
    ]
    dep_date = _normalize_date(dep_line) or (all_dates[0] if all_dates else None)
    dep_time = _normalize_time(dep_line) or "09:00"
    arr_time = _normalize_time(arr_line) or _add_minutes_hhmm(dep_time, 120)

    memo_lines = [f"✈️ 항공편: {flight_no} {route_label}".strip()]
    if booking_ref:
        memo_lines.append(f"🔖 예약번호: {booking_ref}")

    title = f"[항공] {flight_no} {route_label}".strip()[:120]
    itinerary_items = []
    if dep_date:
        itinerary_items.append(
            {
                "date": dep_date,
                "start_time": dep_time,
                "end_time": arr_time,
                "title": title,
                "memo": "\n".join(memo_lines)[:2000],
                "place_name": route_label or flight_no,
                "place_url": "",
            }
        )

    return {
        "voucher_type": "flight",
        "flight_number": flight_no,
        "route_label": route_label,
        "departure_date": dep_date,
        "departure_time": dep_time,
        "arrival_time": arr_time,
        "booking_ref": booking_ref,
        "place_candidate": None,
        "itinerary_items": itinerary_items,
    }


def parse_voucher_file(file_path: str | Path) -> dict[str, Any]:
    """로컬 PDF/텍스트 바우처 파일을 읽어 구조화된 예약 정보로 변환한다."""
    text = extract_text_from_file(file_path)
    return parse_voucher_text(text)
