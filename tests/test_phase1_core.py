from __future__ import annotations

import json
import py_compile
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from maps_url import build_google_maps_dir_url


def test_google_maps_url_osaka_to_kyoto_transit():
    origin = {
        "name": "Peak Roast Coffee",
        "latitude": 34.688169,
        "longitude": 135.495679,
    }
    destination = {
        "name": "호텔 초라쿠칸",
        "latitude": 35.004056,
        "longitude": 135.777917,
    }

    url = build_google_maps_dir_url(origin, destination, mode="transit")
    assert url.startswith("https://www.google.com/maps/dir/?")
    assert "+" not in url

    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    assert qs["api"] == ["1"]
    assert qs["origin"] == ["34.688169,135.495679"]
    assert qs["destination"] == ["35.004056,135.777917"]
    assert qs["travelmode"] == ["transit"]


def test_google_maps_url_with_place_ids_and_modes():
    origin = {
        "name": "Peak Roast Coffee",
        "latitude": 34.688169,
        "longitude": 135.495679,
        "place_id": "ChIJorigin123",
    }
    destination = {
        "name": "호텔 초라쿠칸",
        "latitude": 35.004056,
        "longitude": 135.777917,
        "provider": "google",
        "external_place_id": "ChIJdest456",
    }

    url = build_google_maps_dir_url(origin, destination, mode="walk")
    qs = parse_qs(urlparse(url).query)
    assert qs["origin_place_id"] == ["ChIJorigin123"]
    assert qs["destination_place_id"] == ["ChIJdest456"]
    assert qs["travelmode"] == ["walking"]


def test_google_maps_url_fallback_to_name_without_plus():
    origin = {
        "name": "Peak Roast Coffee",
        "provider": "naver",
        "external_place_id": "naver:12345",
    }
    destination = {
        "name": "Kyoto Chourakukan",
    }

    url = build_google_maps_dir_url(origin, destination, mode="car")
    assert "+" not in url

    qs = parse_qs(urlparse(url).query)
    assert qs["origin"] == ["Peak Roast Coffee"]
    assert qs["destination"] == ["Kyoto Chourakukan"]
    assert qs["travelmode"] == ["driving"]
    assert "origin_place_id" not in qs


def test_worker_cli_lazy_imports_no_playwright_on_boot():
    for mod_name in list(sys.modules):
        if mod_name == "scrapers" or mod_name.startswith("playwright"):
            sys.modules.pop(mod_name, None)

    if "worker_cli" in sys.modules:
        sys.modules.pop("worker_cli")

    import worker_cli  # noqa: F401

    assert "scrapers" not in sys.modules
    assert not any(m == "playwright" or m.startswith("playwright.") for m in sys.modules)


def test_load_config_preserves_valid_scraper_raw_url(tmp_path, monkeypatch):
    import worker_cli

    cfg_path = tmp_path / "config.json"
    custom_url = f"https://{worker_cli.GITHUB_RAW_HOST}/dntjr0919/travel_worker/dev/scrapers.py"
    cfg_path.write_text(
        json.dumps({"scraper_raw_url": custom_url, "base_url": "https://example.com"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(worker_cli, "CONFIG_PATH", cfg_path)

    loaded = worker_cli.load_config()
    assert loaded["scraper_raw_url"] == custom_url
    assert loaded["base_url"] == "https://example.com"


def test_scrapers_syntax_and_phase1_fixes():
    scrapers_path = ROOT_DIR / "scrapers.py"
    py_compile.compile(str(scrapers_path), doraise=True)
    src = scrapers_path.read_text(encoding="utf-8")

    assert "from rich.panel import Panel" in src
    assert "menuItems.push(" in src
    assert "menuItems.append(" not in src
    assert "if (dm) distance = dm[0];" in src
    assert "const id = m ? m[1] : '';" in src
    assert "rating: rMatch ? rMatch[1] : ''," in src
    assert "reviews: rvMatch ? rvMatch[1] : ''," in src
    assert "const rawName = lines[0].replace(" in src
    assert "score: sm ? sm[1] : ''," in src
    assert "region_hint = tokens[0] if tokens else \"\"" in src
    assert "top = matches[0]" in src
    assert "f\"출처: {uniq[0]}\"" in src
