from __future__ import annotations

from urllib.parse import quote, urlencode

GOOGLE_MAPS_DIR_BASE = "https://www.google.com/maps/dir/"

TRAVEL_MODE_MAP: dict[str, str] = {
    "walk": "walking",
    "walking": "walking",
    "transit": "transit",
    "car": "driving",
    "driving": "driving",
}


def _extract_place_id(place: dict) -> str | None:
    """Google Place ID가 유효한 경우에만 추출한다."""
    raw = place.get("place_id")
    if not raw and place.get("provider") == "google":
        raw = place.get("external_place_id")
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or ":" in cleaned:
        return None
    return cleaned


def _format_location_param(place: dict) -> str:
    """좌표가 있으면 'lat,lng' (소수점 6자리), 없으면 장소명 쿼리로 폴백한다."""
    lat = place.get("latitude")
    lng = place.get("longitude")
    if lat is not None and lng is not None:
        try:
            return f"{float(lat):.6f},{float(lng):.6f}"
        except (TypeError, ValueError):
            pass
    return str(place.get("name") or "").strip()


def build_google_maps_dir_url(
    origin: dict,
    destination: dict,
    mode: str = "transit",
    *,
    hl: str | None = None,
) -> str:
    """Google Maps Directions API v1 표준 길찾기 딥링크 URL을 생성한다."""
    travelmode = TRAVEL_MODE_MAP.get(mode, "transit")
    params: dict[str, str] = {
        "api": "1",
        "origin": _format_location_param(origin),
    }

    origin_pid = _extract_place_id(origin)
    if origin_pid:
        params["origin_place_id"] = origin_pid

    params["destination"] = _format_location_param(destination)

    dest_pid = _extract_place_id(destination)
    if dest_pid:
        params["destination_place_id"] = dest_pid

    params["travelmode"] = travelmode
    if hl:
        params["hl"] = hl

    return f"{GOOGLE_MAPS_DIR_BASE}?{urlencode(params, quote_via=quote)}"
