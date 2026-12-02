from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import route_optimizer


def test_cluster_places_by_region_splits_osaka_and_kyoto():
    places = [
        {"id": 1, "name": "오사카 성", "latitude": 34.687315, "longitude": 135.526201, "memo": ""},
        {"id": 2, "name": "Peak Roast Coffee", "latitude": 34.688169, "longitude": 135.495679, "memo": ""},
        {"id": 3, "name": "도톤보리", "latitude": 34.668723, "longitude": 135.501297, "memo": ""},
        {"id": 4, "name": "호텔 초라쿠칸", "latitude": 35.004056, "longitude": 135.777917, "memo": ""},
        {"id": 5, "name": "기요미즈데라", "latitude": 34.994856, "longitude": 135.785046, "memo": ""},
        {"id": 6, "name": "니시키 시장", "latitude": 35.005011, "longitude": 135.764927, "memo": ""},
    ]

    clustered = route_optimizer.cluster_places_by_region(places, num_days=2)
    days = clustered["days"]
    assert len(days) == 2

    day_sets = [{p["name"] for p in d} for d in days]
    osaka_names = {"오사카 성", "Peak Roast Coffee", "도톤보리"}
    kyoto_names = {"호텔 초라쿠칸", "기요미즈데라", "니시키 시장"}
    assert (day_sets[0] == osaka_names and day_sets[1] == kyoto_names) or (
        day_sets[1] == osaka_names and day_sets[0] == kyoto_names
    )


def test_cluster_places_by_region_max_per_day_prioritizes_hot():
    places = [
        {"id": 1, "name": "일반A", "latitude": 37.50, "longitude": 127.00, "memo": ""},
        {"id": 2, "name": "일반B", "latitude": 37.51, "longitude": 127.01, "memo": ""},
        {"id": 3, "name": "인기C", "latitude": 37.52, "longitude": 127.02, "memo": "🔥 복수 추천"},
        {"id": 4, "name": "일반D", "latitude": 37.53, "longitude": 127.03, "memo": ""},
        {"id": 5, "name": "인기E", "latitude": 37.54, "longitude": 127.04, "memo": "🔥 복수 추천"},
        {"id": 6, "name": "일반F", "latitude": 37.55, "longitude": 127.05, "memo": ""},
    ]
    clustered = route_optimizer.cluster_places_by_region(places, num_days=1, max_per_day=4)
    assert len(clustered["days"][0]) == 4
    assert len(clustered["reserve"]) == 2
    selected_names = {p["name"] for p in clustered["days"][0]}
    assert {"인기C", "인기E"}.issubset(selected_names)


def test_optimize_day_route_2opt_reduces_distance_with_anchor():
    anchor = {"id": 0, "name": "숙소", "latitude": 35.000, "longitude": 135.700}
    # 의도적으로 지그재그(꼬인) 순서 배치
    zigzag = [
        {"id": 1, "name": "북동", "latitude": 35.050, "longitude": 135.750},
        {"id": 2, "name": "남서", "latitude": 35.010, "longitude": 135.705},
        {"id": 3, "name": "북서", "latitude": 35.045, "longitude": 135.705},
        {"id": 4, "name": "남동", "latitude": 35.015, "longitude": 135.750},
    ]

    before_km = route_optimizer.calculate_route_distance_km(zigzag, anchor=anchor, return_to_anchor=True)
    optimized = route_optimizer.optimize_day_route_2opt(zigzag, anchor=anchor, return_to_anchor=True)
    after_km = route_optimizer.calculate_route_distance_km(optimized, anchor=anchor, return_to_anchor=True)

    assert len(optimized) == len(zigzag)
    assert after_km < before_km


def test_resolve_legs_with_cache_hits_and_misses(tmp_path):
    db_path = tmp_path / "worker_cache.db"
    places = [
        {"name": "Peak Roast Coffee", "latitude": 34.688169, "longitude": 135.495679},
        {"name": "오사카 성", "latitude": 34.687315, "longitude": 135.526201},
        {"name": "호텔 초라쿠칸", "latitude": 35.004056, "longitude": 135.777917},
    ]

    calls: list[tuple[str, str, str]] = []

    async def fake_fetcher(origin: dict, dest: dict, mode: str) -> dict:
        calls.append((origin["name"], dest["name"], mode))
        return {
            "mode": mode,
            "duration_min": 25,
            "distance_text": "3.2km",
            "summary": f"🚌 대중교통 약 25분 · 3.2km",
            "route_url": "https://www.google.com/maps/dir/?api=1&travelmode=transit",
        }

    # 1차 호출: 모두 캐시 미스 -> fake_fetcher 2회 호출
    first_legs = asyncio.run(
        route_optimizer.resolve_legs_with_cache(
            places,
            leg_modes="transit",
            is_domestic=False,
            db_path=db_path,
            leg_fetcher=fake_fetcher,
        )
    )
    assert len(calls) == 2
    assert all(leg["cache_hit"] is False for leg in first_legs)

    # 2차 호출: 모두 캐시 히트 -> fake_fetcher 추가 호출 없음
    second_legs = asyncio.run(
        route_optimizer.resolve_legs_with_cache(
            places,
            leg_modes="transit",
            is_domestic=False,
            db_path=db_path,
            leg_fetcher=fake_fetcher,
        )
    )
    assert len(calls) == 2
    assert all(leg["cache_hit"] is True for leg in second_legs)
    assert second_legs[0]["duration_min"] == 25
    assert second_legs[0]["distance_text"] == "3.2km"


def test_worker_cli_boot_keeps_route_optimizer_lazy():
    for mod_name in list(sys.modules):
        if mod_name in ("route_optimizer", "scrapers") or mod_name.startswith("playwright"):
            sys.modules.pop(mod_name, None)

    if "worker_cli" in sys.modules:
        sys.modules.pop("worker_cli")

    import worker_cli  # noqa: F401

    assert "route_optimizer" not in sys.modules
    assert "scrapers" not in sys.modules
    assert not any(m == "playwright" or m.startswith("playwright.") for m in sys.modules)
