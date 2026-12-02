from __future__ import annotations

import html
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any


def _extract_memo_field(memo: str, prefix_pattern: str) -> str:
    for line in (memo or "").splitlines():
        m = re.match(prefix_pattern, line.strip())
        if m:
            return m.group(1).strip()
    return ""


def _extract_item_card_data(
    item: dict[str, Any],
    cand_by_name: dict[str, dict[str, Any]],
) -> dict[str, str]:
    place_name = str(item.get("place_name") or item.get("title") or "").strip()
    cand = cand_by_name.get(place_name.lower()) or {}
    memo = str(item.get("memo") or "")

    local_name = str(
        item.get("local_name")
        or cand.get("local_name")
        or _extract_memo_field(memo, r"^(?:현지어명|Local\s*Name)\s*[:：]\s*(.+)$")
        or place_name
    )
    local_address = str(
        item.get("local_address")
        or cand.get("local_address")
        or cand.get("address")
        or _extract_memo_field(memo, r"^(?:📍|현지어주소|주소|Address)\s*[:：]?\s*(.+)$")
        or ""
    )
    transfer_summary = _extract_memo_field(
        memo, r"^\[이전 장소에서 이동\]\s*(.+)$"
    )
    booking_ref = str(
        item.get("booking_ref")
        or _extract_memo_field(memo, r"^(?:🔖\s*)?(?:예약번호|Booking\s*ID|Confirmation)\s*[:：]\s*(.+)$")
        or ""
    )
    return {
        "local_name": local_name,
        "local_address": local_address,
        "transfer_summary": transfer_summary,
        "booking_ref": booking_ref,
    }


def build_offline_guide_html(
    trip: dict[str, Any],
    itinerary_items: list[dict[str, Any]],
    *,
    candidates: list[dict[str, Any]] | None = None,
) -> str:
    """외부 네트워크 없이 열 수 있는 단일 자체 완결형 오프라인 HTML 가이드북을 생성한다."""
    title = html.escape(str(trip.get("title") or "여행 가이드북"))
    dest = html.escape(str(trip.get("destination") or ""))
    start_d = html.escape(str(trip.get("start_date") or ""))
    end_d = html.escape(str(trip.get("end_date") or ""))

    cand_by_name = {
        str(c.get("name") or "").strip().lower(): c
        for c in (candidates or [])
        if c.get("name")
    }

    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in itinerary_items:
        d = str(it.get("date") or "날짜 미정")[:10]
        by_date[d].append(it)

    booking_cards_html: list[str] = []
    days_html: list[str] = []

    for d in sorted(by_date.keys()):
        day_items = sorted(by_date[d], key=lambda x: str(x.get("start_time") or ""))
        item_blocks: list[str] = []
        for it in day_items:
            card = _extract_item_card_data(it, cand_by_name)
            s_t = html.escape(str(it.get("start_time") or ""))
            e_t = html.escape(str(it.get("end_time") or ""))
            it_title = html.escape(str(it.get("title") or ""))
            memo_escaped = html.escape(str(it.get("memo") or "")).replace("\n", "<br>")

            if card["booking_ref"]:
                booking_cards_html.append(
                    f"""
                    <div class="booking-card">
                        <div class="booking-title">{it_title} ({html.escape(d)})</div>
                        <div class="booking-ref">예약번호: <strong>{html.escape(card['booking_ref'])}</strong></div>
                    </div>
                    """
                )

            transfer_html = (
                f'<div class="transfer-pill">🚌 {html.escape(card["transfer_summary"])}</div>'
                if card["transfer_summary"]
                else ""
            )
            booking_badge = (
                f'<span class="badge-ref">🔖 {html.escape(card["booking_ref"])}</span>'
                if card["booking_ref"]
                else ""
            )

            taxi_addr_html = (
                f'<div class="taxi-addr">{html.escape(card["local_address"])}</div>'
                if card["local_address"]
                else '<div class="taxi-addr muted">주소 정보 없음</div>'
            )

            item_blocks.append(
                f"""
                <article class="stop-card">
                    <div class="stop-header">
                        <span class="time-badge">{s_t} ~ {e_t}</span>
                        <h3 class="stop-title">{it_title}</h3>
                        {booking_badge}
                    </div>
                    {transfer_html}
                    <div class="taxi-card">
                        <div class="taxi-label">🚕 기사님께 보여주세요 (현지어 택시 카드)</div>
                        <div class="taxi-name">{html.escape(card['local_name'])}</div>
                        {taxi_addr_html}
                    </div>
                    <div class="memo-box">{memo_escaped}</div>
                </article>
                """
            )

        days_html.append(
            f"""
            <section class="day-section">
                <h2 class="day-title">📅 {html.escape(d)}</h2>
                {''.join(item_blocks)}
            </section>
            """
        )

    vouchers_section = ""
    if booking_cards_html:
        vouchers_section = f"""
        <section class="voucher-section">
            <h2>🎫 예약번호 · 바우처 요약 카드</h2>
            <div class="booking-grid">{''.join(booking_cards_html)}</div>
        </section>
        """

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title} - 오프라인 비상 가이드북</title>
<style>
  :root {{ --bg: #f7f9fc; --card: #ffffff; --text: #1a202c; --muted: #64748b; --accent: #0f766e; --border: #e2e8f0; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 20px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
  .container {{ max-width: 860px; margin: 0 auto; }}
  .hero {{ background: var(--accent); color: #fff; padding: 20px 24px; border-radius: 12px; margin-bottom: 20px; }}
  .hero h1 {{ margin: 0 0 6px; font-size: 1.6rem; }}
  .hero-meta {{ font-size: 0.95rem; opacity: 0.92; }}
  .voucher-section {{ margin-bottom: 24px; }}
  .booking-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }}
  .booking-card {{ background: #fffbeb; border: 1px solid #fcd34d; border-radius: 10px; padding: 12px 14px; }}
  .booking-title {{ font-weight: 700; font-size: 0.95rem; margin-bottom: 4px; }}
  .booking-ref {{ font-size: 1.05rem; color: #92400e; }}
  .day-section {{ margin-bottom: 28px; }}
  .day-title {{ border-bottom: 2px solid var(--accent); padding-bottom: 6px; color: var(--accent); font-size: 1.25rem; }}
  .stop-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 14px; page-break-inside: avoid; }}
  .stop-header {{ display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 10px; }}
  .time-badge {{ background: #e6fffa; color: #0f766e; font-weight: 700; padding: 3px 9px; border-radius: 6px; font-size: 0.9rem; }}
  .stop-title {{ margin: 0; font-size: 1.15rem; }}
  .badge-ref {{ background: #fef3c7; color: #92400e; padding: 2px 8px; border-radius: 6px; font-size: 0.85rem; font-weight: 600; }}
  .transfer-pill {{ background: #eff6ff; color: #1d4ed8; padding: 6px 10px; border-radius: 8px; font-size: 0.9rem; margin-bottom: 10px; }}
  .taxi-card {{ background: #f8fafc; border: 2px dashed #94a3b8; border-radius: 10px; padding: 12px 14px; margin-bottom: 10px; }}
  .taxi-label {{ font-size: 0.78rem; color: var(--muted); font-weight: 700; margin-bottom: 4px; }}
  .taxi-name {{ font-size: 1.65rem; font-weight: 800; color: #0f172a; letter-spacing: -0.02em; }}
  .taxi-addr {{ font-size: 1.15rem; font-weight: 600; color: #334155; margin-top: 4px; }}
  .taxi-addr.muted {{ color: var(--muted); font-weight: 400; font-size: 0.9rem; }}
  .memo-box {{ font-size: 0.9rem; color: #475569; }}
  @media print {{
    body {{ background: #fff; padding: 0; }}
    .hero {{ background: #0f766e !important; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
    .stop-card {{ break-inside: avoid; }}
  }}
</style>
</head>
<body>
<div class="container">
  <header class="hero">
    <h1>{title}</h1>
    <div class="hero-meta">{dest} · {start_d} ~ {end_d} · 오프라인 비상 가이드북</div>
  </header>
  {vouchers_section}
  {''.join(days_html) if days_html else '<p>등록된 일정이 없습니다.</p>'}
</div>
</body>
</html>
"""


def export_offline_guide(
    trip: dict[str, Any],
    itinerary_items: list[dict[str, Any]],
    *,
    candidates: list[dict[str, Any]] | None = None,
    output_dir: Path | str | None = None,
) -> Path:
    """단일 오프라인 HTML 가이드북 파일(trip_{id}_guide.html)을 생성한다."""
    base_dir = (
        Path(output_dir)
        if output_dir is not None
        else (
            Path(sys.executable).parent
            if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent
        )
    )
    base_dir.mkdir(parents=True, exist_ok=True)
    trip_id = trip.get("id", "unknown")
    out_path = base_dir / f"trip_{trip_id}_guide.html"
    html_doc = build_offline_guide_html(trip, itinerary_items, candidates=candidates)
    out_path.write_text(html_doc, encoding="utf-8")
    return out_path
