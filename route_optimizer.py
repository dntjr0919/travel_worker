from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Awaitable, Callable

import local_cache


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """두 위경도 좌표 간의 대원거리(km)를 계산한다."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _has_coords(place: dict[str, Any]) -> bool:
    return place.get("latitude") is not None and place.get("longitude") is not None


def _place_coords(place: dict[str, Any]) -> tuple[float, float]:
    return float(place["latitude"]), float(place["longitude"])


def _priority_key(place: dict[str, Any]) -> tuple[int, str]:
    memo = str(place.get("memo") or "")
    is_hot = 0 if "🔥" in memo else 1
    return (is_hot, str(place.get("name") or ""))


def cluster_places_by_region(
    places: list[dict[str, Any]],
    num_days: int,
    *,
    max_per_day: int | None = None,
    max_iter: int = 25,
) -> dict[str, Any]:
    """장소 후보들의 위경도를 기반으로 N개 일자 권역으로 결정론적 K-Means 클러스터링한다."""
    n_days = max(1, int(num_days))
    with_coords = [p for p in places if _has_coords(p)]
    without_coords = [p for p in places if not _has_coords(p)]

    if not with_coords:
        days: list[list[dict[str, Any]]] = [[] for _ in range(n_days)]
        for idx, p in enumerate(without_coords):
            days[idx % n_days].append(p)
        return {"days": days, "reserve": []}

    k = min(n_days, len(with_coords))

    # 결정론적 Farthest-Point 초기화 (가장 서쪽/남쪽 점에서 시작해 최대 거리 점 순차 선택)
    sorted_pts = sorted(with_coords, key=lambda p: (float(p["latitude"]), float(p["longitude"])))
    centroids: list[tuple[float, float]] = [_place_coords(sorted_pts[0])]
    while len(centroids) < k:
        best_pt = None
        best_dist = -1.0
        for p in sorted_pts:
            plat, plng = _place_coords(p)
            min_d = min(haversine_km(plat, plng, clat, clng) for clat, clng in centroids)
            if min_d > best_dist:
                best_dist = min_d
                best_pt = (plat, plng)
        if best_pt is None:
            break
        centroids.append(best_pt)

    assignments = [0] * len(with_coords)
    for _ in range(max_iter):
        changed = False
        for i, p in enumerate(with_coords):
            plat, plng = _place_coords(p)
            best_c = min(
                range(len(centroids)),
                key=lambda c_idx: haversine_km(plat, plng, centroids[c_idx][0], centroids[c_idx][1]),
            )
            if assignments[i] != best_c:
                assignments[i] = best_c
                changed = True

        new_centroids: list[tuple[float, float]] = []
        for c_idx in range(len(centroids)):
            members = [with_coords[i] for i, a in enumerate(assignments) if a == c_idx]
            if members:
                avg_lat = sum(float(m["latitude"]) for m in members) / len(members)
                avg_lng = sum(float(m["longitude"]) for m in members) / len(members)
                new_centroids.append((avg_lat, avg_lng))
            else:
                new_centroids.append(centroids[c_idx])
        centroids = new_centroids
        if not changed:
            break

    days = [[] for _ in range(n_days)]
    for i, p in enumerate(with_coords):
        days[assignments[i]].append(p)

    # 좌표 없는 후보들은 가장 적은 일자에 순차 배정
    for p in without_coords:
        target_day = min(range(n_days), key=lambda d_idx: len(days[d_idx]))
        days[target_day].append(p)

    reserve: list[dict[str, Any]] = []
    if max_per_day is not None and max_per_day > 0:
        for d_idx in range(n_days):
            if len(days[d_idx]) > max_per_day:
                ordered = sorted(days[d_idx], key=_priority_key)
                days[d_idx] = ordered[:max_per_day]
                reserve.extend(ordered[max_per_day:])

    return {"days": days, "reserve": reserve}


def calculate_route_distance_km(
    ordered_places: list[dict[str, Any]],
    *,
    anchor: dict[str, Any] | None = None,
    return_to_anchor: bool = True,
) -> float:
    """숙소 거점(anchor)을 포함한 전체 동선 직선거리 합(km)을 계산한다."""
    seq: list[dict[str, Any]] = []
    if anchor and _has_coords(anchor):
        seq.append(anchor)
    seq.extend(p for p in ordered_places if _has_coords(p))
    if anchor and return_to_anchor and _has_coords(anchor):
        seq.append(anchor)

    if len(seq) < 2:
        return 0.0

    total = 0.0
    for i in range(len(seq) - 1):
        lat1, lng1 = _place_coords(seq[i])
        lat2, lng2 = _place_coords(seq[i + 1])
        total += haversine_km(lat1, lng1, lat2, lng2)
    return total


def optimize_day_route_2opt(
    day_places: list[dict[str, Any]],
    *,
    anchor: dict[str, Any] | None = None,
    return_to_anchor: bool = True,
) -> list[dict[str, Any]]:
    """숙소 거점을 출발/복귀점으로 고정하고 Nearest Neighbor + 2-opt TSP로 동선을 최적화한다."""
    with_coords = [p for p in day_places if _has_coords(p)]
    without_coords = [p for p in day_places if not _has_coords(p)]

    if len(with_coords) <= 1:
        return with_coords + without_coords

    # 1. Nearest Neighbor 초기 경로 생성
    remaining = list(with_coords)
    tour: list[dict[str, Any]] = []
    if anchor and _has_coords(anchor):
        cur_lat, cur_lng = _place_coords(anchor)
    else:
        first = remaining.pop(0)
        tour.append(first)
        cur_lat, cur_lng = _place_coords(first)

    while remaining:
        next_idx = min(
            range(len(remaining)),
            key=lambda idx: haversine_km(cur_lat, cur_lng, *_place_coords(remaining[idx])),
        )
        nxt = remaining.pop(next_idx)
        tour.append(nxt)
        cur_lat, cur_lng = _place_coords(nxt)

    # 2. 2-opt 반복 개선
    n = len(tour)
    if n >= 3:
        best_dist = calculate_route_distance_km(
            tour, anchor=anchor, return_to_anchor=return_to_anchor
        )
        improved = True
        while improved:
            improved = False
            for i in range(n - 1):
                for j in range(i + 1, n):
                    candidate = tour[:i] + list(reversed(tour[i : j + 1])) + tour[j + 1 :]
                    cand_dist = calculate_route_distance_km(
                        candidate, anchor=anchor, return_to_anchor=return_to_anchor
                    )
                    if cand_dist + 1e-9 < best_dist:
                        tour = candidate
                        best_dist = cand_dist
                        improved = True

    return tour + without_coords


LegFetcher = Callable[[dict[str, Any], dict[str, Any], str], Awaitable[dict[str, Any]]]


async def resolve_legs_with_cache(
    places: list[dict[str, Any]],
    *,
    leg_modes: list[str] | str = "transit",
    is_domestic: bool = True,
    headless: bool = True,
    db_path: Path | str | None = None,
    leg_fetcher: LegFetcher | None = None,
) -> list[dict[str, Any]]:
    """구간별 이동시간을 local_cache에서 먼저 조회하고, 미캐싱 구간만 Playwright로 조회해 저장한다."""
    if len(places) < 2:
        return []

    engine = "naver" if is_domestic else "google"
    leg_count = len(places) - 1
    modes = (
        [leg_modes] * leg_count
        if isinstance(leg_modes, str)
        else [leg_modes[i] if i < len(leg_modes) else "transit" for i in range(leg_count)]
    )

    results: list[dict[str, Any] | None] = [None] * leg_count
    miss_indices: list[int] = []
    cache_keys: list[str | None] = [None] * leg_count

    for idx in range(leg_count):
        origin, dest = places[idx], places[idx + 1]
        mode = modes[idx]
        if _has_coords(origin) and _has_coords(dest):
            o_lat, o_lng = _place_coords(origin)
            d_lat, d_lng = _place_coords(dest)
            ckey = local_cache.make_route_cache_key(engine, mode, o_lat, o_lng, d_lat, d_lng)
            cache_keys[idx] = ckey
            cached = local_cache.get_cached_route(ckey, db_path=db_path)
            if cached is not None:
                results[idx] = {
                    "mode": mode,
                    "duration_min": int(cached["duration_min"]),
                    "distance_text": cached.get("distance_text") or "",
                    "summary": cached.get("summary") or f"약 {cached['duration_min']}분",
                    "route_url": cached.get("route_url") or "",
                    "cache_hit": True,
                }
                continue
        miss_indices.append(idx)

    if miss_indices:
        if leg_fetcher is not None:
            for idx in miss_indices:
                leg = await leg_fetcher(places[idx], places[idx + 1], modes[idx])
                leg_out = {**leg, "cache_hit": False}
                results[idx] = leg_out
                if cache_keys[idx] is not None:
                    local_cache.set_cached_route(
                        cache_keys[idx],
                        duration_min=int(leg_out.get("duration_min") or 20),
                        distance_text=str(leg_out.get("distance_text") or ""),
                        summary=str(leg_out.get("summary") or ""),
                        route_url=str(leg_out.get("route_url") or ""),
                        db_path=db_path,
                    )
        else:
            from playwright.async_api import async_playwright
            import scrapers

            async with async_playwright() as p:
                browser = await scrapers.launch_available_browser(p, headless=headless)
                context = await browser.new_context(
                    viewport={"width": 1280, "height": 900}, locale="ko-KR"
                )
                try:
                    for idx in miss_indices:
                        origin, dest, mode = places[idx], places[idx + 1], modes[idx]
                        if is_domestic:
                            leg = await scrapers.fetch_single_leg_naver(
                                context, origin, dest, mode=mode
                            )
                        else:
                            leg = await scrapers.fetch_single_leg_google(
                                context, origin, dest, mode=mode
                            )
                        leg_out = {**leg, "cache_hit": False}
                        results[idx] = leg_out
                        if cache_keys[idx] is not None:
                            local_cache.set_cached_route(
                                cache_keys[idx],
                                duration_min=int(leg_out.get("duration_min") or 20),
                                distance_text=str(leg_out.get("distance_text") or ""),
                                summary=str(leg_out.get("summary") or ""),
                                route_url=str(leg_out.get("route_url") or ""),
                                db_path=db_path,
                            )
                finally:
                    await browser.close()

    return [r for r in results if r is not None]


async def build_travel_time_matrix(
    places: list[dict[str, Any]],
    *,
    mode: str = "transit",
    is_domestic: bool = True,
    headless: bool = True,
    db_path: Path | str | None = None,
    leg_fetcher: LegFetcher | None = None,
) -> dict[tuple[int, int], dict[str, Any]]:
    """장소 쌍 (i, j)에 대한 이동시간 매트릭스를 캐시 우선 방식으로 구축한다."""
    n = len(places)
    matrix: dict[tuple[int, int], dict[str, Any]] = {}
    if n < 2:
        return matrix

    pairs: list[tuple[int, int]] = [(i, j) for i in range(n) for j in range(n) if i != j]
    flat_legs: list[dict[str, Any]] = []
    for i, j in pairs:
        res = await resolve_legs_with_cache(
            [places[i], places[j]],
            leg_modes=mode,
            is_domestic=is_domestic,
            headless=headless,
            db_path=db_path,
            leg_fetcher=leg_fetcher,
        )
        if res:
            flat_legs.append(res[0])
            matrix[(i, j)] = res[0]
    return matrix
