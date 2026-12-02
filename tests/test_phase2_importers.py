from __future__ import annotations

import sqlite3
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import link_importer
import local_cache
import voucher_parser


def test_local_cache_schema_and_roundtrip(tmp_path):
    db_path = local_cache.init_db(tmp_path / "worker_cache.db")
    assert db_path.exists()

    with sqlite3.connect(db_path) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert {"route_cache", "place_detail_cache"}.issubset(tables)

    key = local_cache.make_route_cache_key("google", "transit", 34.688169, 135.495679, 35.004056, 135.777917)
    local_cache.set_cached_route(
        key,
        duration_min=58,
        distance_text="45.2km",
        summary="🚌 대중교통 약 58분",
        route_url="https://www.google.com/maps/dir/?api=1&travelmode=transit",
        db_path=db_path,
    )
    cached_route = local_cache.get_cached_route(key, db_path=db_path)
    assert cached_route is not None
    assert cached_route["duration_min"] == 58
    assert cached_route["distance_text"] == "45.2km"

    # TTL 만료 테스트
    assert local_cache.get_cached_route(key, ttl_days=-1, db_path=db_path) is None

    uid = local_cache.make_place_uid("naver", "12345678")
    local_cache.set_cached_place_detail(
        uid,
        hours_json={"mon": "10:00-21:00", "tue": "휴무"},
        closed_days="매주 화요일 정기휴무",
        reservation_url="https://app.catchtable.co.kr/ct/shop/example",
        db_path=db_path,
    )
    cached_place = local_cache.get_cached_place_detail(uid, db_path=db_path)
    assert cached_place is not None
    assert cached_place["hours"]["mon"] == "10:00-21:00"
    assert cached_place["closed_days"] == "매주 화요일 정기휴무"


def test_link_importer_url_detection_and_coords():
    assert link_importer.detect_map_list_provider("https://maps.app.goo.gl/abc123") == "google_maps"
    assert link_importer.detect_map_list_provider("https://map.naver.com/p/favorites/123") == "naver_map"
    assert link_importer.detect_media_url_type("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "youtube"
    assert link_importer.detect_media_url_type("https://blog.naver.com/user/12345") == "blog"

    lat, lng = link_importer.extract_coords_from_url(
        "https://www.google.com/maps/place/Peak+Roast/@34.688169,135.495679,17z/data=!3d34.688169!4d135.495679"
    )
    assert lat == 34.688169
    assert lng == 135.495679

    normalized = link_importer.normalize_imported_place(
        {
            "name": "Peak Roast Coffee",
            "href": "https://www.google.com/maps/place/Peak+Roast/@34.688169,135.495679,17z",
            "category": "카페",
        },
        provider="google",
        source_url="https://maps.app.goo.gl/testlist",
    )
    assert normalized["provider"] == "google"
    assert normalized["latitude"] == 34.688169
    assert normalized["longitude"] == 135.495679
    assert normalized["external_place_id"].startswith("google:")


def test_link_importer_media_text_extraction_and_server_match():
    sample_desc = """
    오사카·교토 카페 & 숙소 투어 브이로그
    00:00 인트로
    01:23 Peak Roast Coffee
    04:50 - 호텔 초라쿠칸 (체크인)
    1. 아라시야마 응커피
    📍 [교토 가와라마치]
    """
    names = link_importer.extract_place_names_from_media_text(sample_desc, region_hint="오사카 교토")
    assert "Peak Roast Coffee" in names
    assert "호텔 초라쿠칸" in names
    assert "아라시야마 응커피" in names
    assert "인트로" not in names

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "results": [
            {
                "provider": "google",
                "external_place_id": "ChIJ_peak_roast",
                "name": "Peak Roast Coffee",
                "address": "Osaka, Japan",
                "latitude": 34.688169,
                "longitude": 135.495679,
                "category": "카페",
                "map_url": "https://www.google.com/maps/search/?api=1&query=Peak+Roast",
            }
        ]
    }
    mock_client = MagicMock()
    mock_client.get.return_value = mock_resp

    matched = link_importer.match_places_via_server(
        mock_client,
        "https://yws123.duckdns.org",
        1,
        ["Peak Roast Coffee"],
        scope="international",
        region_hint="오사카",
        source_url="https://youtu.be/test123",
    )
    assert len(matched) == 1
    assert matched[0]["external_place_id"] == "ChIJ_peak_roast"
    assert matched[0]["latitude"] == 34.688169


def test_voucher_parser_hotel_and_flight(tmp_path):
    hotel_text = """
    [호텔 예약 확인서]
    예약번호: HTL-998877
    숙소명: 호텔 초라쿠칸 (Chourakukan)
    주소: 교토시 히가시야마구 마루야마 공원 내
    체크인: 2026-12-10 오후 3:00
    체크아웃: 2026-12-12 11:00
    """
    hotel_file = tmp_path / "hotel_voucher.txt"
    hotel_file.write_text(hotel_text, encoding="utf-8")

    parsed_hotel = voucher_parser.parse_voucher_file(hotel_file)
    assert parsed_hotel["voucher_type"] == "hotel"
    assert parsed_hotel["checkin_date"] == "2026-12-10"
    assert parsed_hotel["checkin_time"] == "15:00"
    assert parsed_hotel["checkout_date"] == "2026-12-12"
    assert parsed_hotel["checkout_time"] == "11:00"
    assert parsed_hotel["place_candidate"]["is_base_accommodation"] is True
    assert parsed_hotel["place_candidate"]["category"] == "숙소"
    assert len(parsed_hotel["itinerary_items"]) == 2
    assert parsed_hotel["itinerary_items"][0]["title"].startswith("[숙소 체크인]")

    flight_text = """
    E-Ticket Itinerary
    편명: KE723
    여정: ICN -> KIX
    출발: 2026.12.10 09:15
    도착: 2026.12.10 11:05
    예약번호: PNR554433
    """
    parsed_flight = voucher_parser.parse_voucher_text(flight_text)
    assert parsed_flight["voucher_type"] == "flight"
    assert parsed_flight["flight_number"] == "KE723"
    assert parsed_flight["route_label"] == "ICN → KIX"
    assert parsed_flight["place_candidate"] is None
    assert len(parsed_flight["itinerary_items"]) == 1
    assert parsed_flight["itinerary_items"][0]["start_time"] == "09:15"
    assert parsed_flight["itinerary_items"][0]["end_time"] == "11:05"


def test_worker_cli_boot_keeps_phase2_modules_lazy():
    for mod_name in list(sys.modules):
        if mod_name in ("link_importer", "voucher_parser", "local_cache", "scrapers") or mod_name.startswith("playwright"):
            sys.modules.pop(mod_name, None)

    if "worker_cli" in sys.modules:
        sys.modules.pop("worker_cli")

    import worker_cli  # noqa: F401

    assert "link_importer" not in sys.modules
    assert "voucher_parser" not in sys.modules
    assert "local_cache" not in sys.modules
    assert "scrapers" not in sys.modules
    assert not any(m == "playwright" or m.startswith("playwright.") for m in sys.modules)
