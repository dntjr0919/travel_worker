from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import guide_exporter
import preflight_checker


def test_preflight_conflicts_closed_day_break_time_and_reservation():
    # 2026-12-01은 화요일
    item = {
        "id": 101,
        "date": "2026-12-01",
        "start_time": "15:30",
        "end_time": "16:30",
        "title": "오스테리아 테스트",
        "place_name": "오스테리아 테스트",
    }
    detail = {
        "hours": "11:30 - 21:30 / 브레이크타임 15:00 - 17:00",
        "closed_days": "매주 화요일 정기휴무",
        "amenities": "주차, 캐치테이블 예약",
        "reservation_url": "https://app.catchtable.co.kr/ct/shop/test",
    }

    conflicts = preflight_checker.check_item_conflicts(item, detail)
    codes = {c["code"] for c in conflicts}
    assert "CLOSED_DAY" in codes
    assert "BREAK_TIME" in codes
    assert "RESERVATION_RECOMMENDED" in codes


def test_preflight_outside_hours():
    item = {
        "id": 102,
        "date": "2026-12-02",  # 수요일
        "start_time": "08:30",
        "end_time": "09:30",
        "title": "모닝 카페",
        "place_name": "모닝 카페",
    }
    detail = {
        "hours": "10:00 - 20:00",
        "closed_days": "연중무휴",
        "amenities": "",
    }
    conflicts = preflight_checker.check_item_conflicts(item, detail)
    assert any(c["code"] == "OUTSIDE_HOURS" for c in conflicts)


def test_run_preflight_check_uses_cache(tmp_path):
    db_path = tmp_path / "worker_cache.db"
    items = [
        {
            "id": 1,
            "date": "2026-12-01",
            "start_time": "15:30",
            "end_time": "16:30",
            "title": "브레이크 식당",
            "place_name": "브레이크 식당",
        }
    ]
    candidates = [
        {
            "provider": "naver",
            "external_place_id": "naver:99999",
            "name": "브레이크 식당",
        }
    ]

    calls = 0

    async def fake_fetcher(_item):
        nonlocal calls
        calls += 1
        return {
            "hours": "11:00 - 22:00 / 브레이크타임 15:00 - 17:00",
            "closed_days": "매주 화요일 정기휴무",
            "amenities": "예약",
            "reservation_url": "",
        }

    first = asyncio.run(
        preflight_checker.run_preflight_check(
            items, candidates=candidates, db_path=db_path, detail_fetcher=fake_fetcher
        )
    )
    assert calls == 1
    assert first["warning_count"] == 1
    assert first["entries"][0]["cache_hit"] is False

    second = asyncio.run(
        preflight_checker.run_preflight_check(
            items, candidates=candidates, db_path=db_path, detail_fetcher=fake_fetcher
        )
    )
    assert calls == 1
    assert second["warning_count"] == 1
    assert second["entries"][0]["cache_hit"] is True


def test_apply_warning_updates_fallback_patch():
    mock_client = MagicMock()
    batch_res = MagicMock()
    batch_res.status_code = 404
    patch_res = MagicMock()
    patch_res.status_code = 200
    mock_client.put.return_value = batch_res
    mock_client.patch.return_value = patch_res

    res = preflight_checker.apply_warning_updates(
        mock_client,
        "https://yws123.duckdns.org",
        1,
        [{"id": 10, "memo": "[⚠️ 브레이크타임 겹침]"}],
    )
    assert res == {"updated": 1, "failed": 0}


def test_guide_exporter_offline_html_with_taxi_card_and_booking(tmp_path):
    trip = {
        "id": 77,
        "title": "오사카·교토 겨울 여행 <테스트>",
        "destination": "오사카/교토",
        "start_date": "2026-12-10",
        "end_date": "2026-12-12",
    }
    items = [
        {
            "date": "2026-12-10",
            "start_time": "15:00",
            "end_time": "15:30",
            "title": "[숙소 체크인] 호텔 초라쿠칸",
            "place_name": "호텔 초라쿠칸",
            "local_name": "長楽館 (Chourakukan)",
            "local_address": "京都府京都市東山区円山町604",
            "booking_ref": "HTL-998877",
            "memo": "[이전 장소에서 이동] 🚌 대중교통 약 58분 · 45.2km\n🔖 예약번호: HTL-998877",
        }
    ]

    out_path = guide_exporter.export_offline_guide(trip, items, output_dir=tmp_path)
    assert out_path.name == "trip_77_guide.html"
    assert out_path.exists()

    content = out_path.read_text(encoding="utf-8")
    assert "@media print" in content
    assert "長楽館 (Chourakukan)" in content
    assert "京都府京都市東山区円山町604" in content
    assert "HTL-998877" in content
    assert "대중교통 약 58분" in content
    assert "&lt;테스트&gt;" in content
    assert '<script src="http' not in content


def test_release_yml_and_lazy_imports():
    yml = (ROOT_DIR / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for mod in (
        "scrapers.py",
        "maps_url.py",
        "local_cache.py",
        "link_importer.py",
        "voucher_parser.py",
        "route_optimizer.py",
        "preflight_checker.py",
        "guide_exporter.py",
    ):
        assert mod in yml

    for mod_name in list(sys.modules):
        if mod_name in ("preflight_checker", "guide_exporter", "scrapers") or mod_name.startswith("playwright"):
            sys.modules.pop(mod_name, None)

    if "worker_cli" in sys.modules:
        sys.modules.pop("worker_cli")

    import worker_cli  # noqa: F401

    assert "preflight_checker" not in sys.modules
    assert "guide_exporter" not in sys.modules
    assert not any(m == "playwright" or m.startswith("playwright.") for m in sys.modules)
