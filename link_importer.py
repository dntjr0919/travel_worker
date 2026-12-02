from __future__ import annotations

import hashlib
import html
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

import httpx
from rich.console import Console

console = Console()

STOP_WORDS = {
    "구독", "좋아요", "알림설정", "비즈니스", "문의", "인스타그램", "유튜브",
    "영상", "브이로그", "vlog", "맛집", "카페", "여행", "일정", "코스", "추천",
    "후기", "리뷰", "내돈내산", "총정리", "인트로", "아웃트로", "오프닝", "엔딩",
    "숙소", "호텔", "체크인", "체크아웃", "이동", "점심", "저녁", "아침", "브런치",
}


def get_default_profile_dir() -> str:
    base_dir = (
        Path(sys.executable).parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent
    )
    return str(base_dir / ".llm_browser_profile")


def detect_map_list_provider(url: str) -> str:
    lower = (url or "").strip().lower()
    if any(h in lower for h in ("google.com/maps", "maps.app.goo.gl", "goo.gl/maps")):
        return "google_maps"
    if any(h in lower for h in ("map.naver.com", "naver.me", "m.place.naver.com")):
        return "naver_map"
    return "unknown"


def detect_media_url_type(url: str) -> str:
    lower = (url or "").strip().lower()
    if any(h in lower for h in ("youtube.com", "youtu.be")):
        return "youtube"
    if lower.startswith("http://") or lower.startswith("https://"):
        return "blog"
    return "unknown"


def extract_coords_from_url(url: str) -> tuple[float | None, float | None]:
    """Google Maps / Naver Map URL에서 위경도 좌표를 추출한다."""
    if not url:
        return None, None

    # Google Maps !3dLAT!4dLNG 패턴 (실제 핀 좌표 우선)
    m_3d4d = re.search(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)", url)
    if m_3d4d:
        return float(m_3d4d.group(1)), float(m_3d4d.group(2))

    # @lat,lng 패턴
    m_at = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", url)
    if m_at:
        return float(m_at.group(1)), float(m_at.group(2))

    # query parameter (lat/lng, y/x)
    qs = parse_qs(urlparse(url).query)
    for lat_k, lng_k in (("lat", "lng"), ("y", "x")):
        if lat_k in qs and lng_k in qs:
            try:
                return float(qs[lat_k][0]), float(qs[lng_k][0])
            except (ValueError, IndexError):
                pass
    return None, None


def normalize_imported_place(
    raw: dict[str, Any],
    *,
    provider: str,
    source_url: str,
) -> dict[str, Any]:
    """추출된 장소 딕셔너리를 Travel Planner place-candidates 규격으로 정규화한다."""
    name = str(raw.get("name") or "").strip()[:200]
    lat = raw.get("latitude")
    lng = raw.get("longitude")
    href = str(raw.get("href") or raw.get("map_url") or "").strip()

    if (lat is None or lng is None) and href:
        u_lat, u_lng = extract_coords_from_url(href)
        lat = lat if lat is not None else u_lat
        lng = lng if lng is not None else u_lng

    ext_id = str(raw.get("external_place_id") or raw.get("place_id") or "").strip()
    if not ext_id:
        digest = hashlib.sha256(f"{provider}:{name}:{lat}:{lng}".encode("utf-8")).hexdigest()[:16]
        ext_id = f"{provider}:{digest}"

    map_url = href if href.startswith(("http://", "https://")) else ""
    if not map_url:
        if provider == "naver":
            map_url = f"https://map.naver.com/p/search/{quote(name)}"
        elif lat is not None and lng is not None:
            map_url = f"https://www.google.com/maps/search/?api=1&query={float(lat):.6f}%2C{float(lng):.6f}"
        else:
            map_url = f"https://www.google.com/maps/search/?api=1&query={quote(name)}"

    memo_parts = [f"[즐겨찾기 리스트 가져오기] ({provider})"]
    if raw.get("memo"):
        memo_parts.append(str(raw["memo"]).strip())

    return {
        "provider": provider[:30],
        "external_place_id": ext_id[:255],
        "name": name,
        "address": (str(raw.get("address") or "").strip()[:500]) or None,
        "latitude": float(lat) if lat is not None else None,
        "longitude": float(lng) if lng is not None else None,
        "category": (str(raw.get("category") or "기타").strip()[:100]) or "기타",
        "map_url": map_url,
        "source_url": source_url if source_url.startswith(("http://", "https://")) else None,
        "memo": "\n".join(memo_parts)[:1900],
    }


async def _launch_browser_context(playwright, *, headless: bool, profile_dir: str | None):
    if profile_dir:
        for channel in ("chrome", "msedge"):
            try:
                ctx = await playwright.chromium.launch_persistent_context(
                    user_data_dir=profile_dir,
                    channel=channel,
                    headless=headless,
                    viewport={"width": 1280, "height": 900},
                    locale="ko-KR",
                )
                return None, ctx
            except Exception:
                continue

    for channel in ("chrome", "msedge"):
        try:
            browser = await playwright.chromium.launch(channel=channel, headless=headless)
            ctx = await browser.new_context(viewport={"width": 1280, "height": 900}, locale="ko-KR")
            return browser, ctx
        except Exception:
            continue
    raise RuntimeError("Chrome 또는 Microsoft Edge 브라우저를 찾을 수 없습니다.")


async def scrape_map_list_places(
    list_url: str,
    *,
    headless: bool = False,
    profile_dir: str | None = None,
    max_scrolls: int = 8,
) -> list[dict[str, Any]]:
    """Google Maps 공유 리스트 또는 네이버지도 즐겨찾기 폴더 URL에서 장소 목록을 추출한다."""
    from playwright.async_api import async_playwright

    provider_kind = detect_map_list_provider(list_url)
    if provider_kind == "unknown":
        raise ValueError("지원하지 않는 지도 리스트 URL입니다. (Google Maps / 네이버지도 URL 입력)")

    resolved_profile = profile_dir or get_default_profile_dir()
    results: list[dict[str, Any]] = []

    async with async_playwright() as p:
        browser, context = await _launch_browser_context(
            p, headless=headless, profile_dir=resolved_profile
        )
        page = await context.new_page()
        try:
            await page.goto(list_url, wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(3000)

            for _ in range(max_scrolls):
                await page.evaluate(
                    """() => {
                        const containers = document.querySelectorAll('div[role="feed"], div.m6QErb, ul, div[class*="scroll"]');
                        for (const el of containers) {
                            if (el.scrollHeight > el.clientHeight) {
                                el.scrollTop = el.scrollHeight;
                            }
                        }
                        window.scrollBy(0, 1200);
                    }"""
                )
                await page.wait_for_timeout(700)

            if provider_kind == "google_maps":
                raw_items = await page.evaluate(
                    """() => {
                        const out = [], seen = new Set();
                        const cards = document.querySelectorAll('div[role="article"], button[jsaction*="pane"], a[href*="/maps/place/"]');
                        for (const el of cards) {
                            const link = el.tagName === 'A' ? el : el.querySelector('a[href*="/maps/place/"]');
                            const href = link ? link.href : '';
                            const titleEl = el.querySelector('.fontHeadlineSmall, .qBF1Pd, h3, strong');
                            const name = (titleEl ? titleEl.textContent : (el.getAttribute('aria-label') || '')).trim();
                            if (!name || name.length > 100 || seen.has(name)) continue;
                            seen.add(name);
                            const textLines = (el.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
                            out.push({
                                name,
                                href,
                                category: textLines[1] || '',
                                address: textLines[2] || '',
                                memo: textLines.slice(1, 4).join(' | ')
                            });
                        }
                        return out;
                    }"""
                )
                provider_tag = "google"
            else:
                raw_items = await page.evaluate(
                    """() => {
                        const out = [], seen = new Set();
                        const cards = document.querySelectorAll('li, a[href*="/place/"], div[class*="item"]');
                        for (const el of cards) {
                            const link = el.tagName === 'A' ? el : el.querySelector('a[href*="/place/"]');
                            const href = link ? link.href : '';
                            const titleEl = el.querySelector('strong, .place_bluelink, span[class*="name"], .title');
                            const name = (titleEl ? titleEl.textContent : '').trim();
                            if (!name || name.length > 80 || seen.has(name)) continue;
                            seen.add(name);
                            const lines = (el.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
                            out.push({
                                name,
                                href,
                                category: lines[1] || '',
                                address: lines.find(l => /[시도구군동로길]/.test(l)) || '',
                                memo: lines.slice(1, 3).join(' | ')
                            });
                        }
                        return out;
                    }"""
                )
                provider_tag = "naver"

            for raw in raw_items:
                if raw.get("name"):
                    results.append(
                        normalize_imported_place(raw, provider=provider_tag, source_url=list_url)
                    )
        finally:
            await page.close()
            await context.close()
            if browser is not None:
                await browser.close()

    return results


def extract_place_names_from_media_text(
    text: str,
    *,
    region_hint: str = "",
    max_candidates: int = 25,
) -> list[str]:
    """유튜브 설명란·타임스탬프·블로그 본문에서 상호명 후보를 추출한다."""
    if not text or not text.strip():
        return []

    region_tokens = {t.strip().lower() for t in region_hint.split() if len(t.strip()) >= 2}
    found: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str) -> None:
        cleaned = re.sub(r"^[\-\*\•\📍\🏠\🍽️\☕️\▶\d\.\)\s]+", "", candidate).strip()
        cleaned = re.sub(r"\s*[\(\[].*?[\)\]]\s*$", "", cleaned).strip()
        if len(cleaned) < 2 or len(cleaned) > 40:
            return
        if re.fullmatch(r"[\d:\s/.\-]+", cleaned):
            return
        low = cleaned.lower()
        if low in STOP_WORDS or low in region_tokens:
            return
        if low not in seen:
            seen.add(low)
            found.append(cleaned)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        # 1. 유튜브 타임스탬프 패턴: 01:23 카페 온화 / 1:02:15 - 이치란 라멘
        ts_match = re.match(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}\s*[-–—:|]?\s*(.+)$", line)
        if ts_match:
            _add(ts_match.group(1))
            continue

        # 2. 번호/이모지/불릿 목록 패턴: 1. Peak Roast Coffee / 📍 호텔 초라쿠칸
        bullet_match = re.match(r"^(?:\d{1,2}[.)]\s*|[-*•📍🏠🍽️☕️▶]\s+)(.+)$", line)
        if bullet_match:
            _add(bullet_match.group(1))

        # 3. 따옴표/대괄호/꺾쇠 안의 상호명
        for qm in re.findall(r"['\"‘“\[<「『]([^'\"’”\]>」』]{2,25})['\"’”\]>」』]", line):
            _add(qm)

    return found[:max_candidates]


def _extract_youtube_description_from_html(raw_html: str) -> str:
    """YouTube HTML 내 ytInitialPlayerResponse 또는 meta description에서 설명 텍스트를 추출한다."""
    chunks: list[str] = []
    m_desc = re.search(r'"shortDescription"\s*:\s*"((?:\\.|[^"\\])*)"', raw_html)
    if m_desc:
        try:
            chunks.append(json.loads(f'"{m_desc.group(1)}"'))
        except Exception:
            pass
    m_meta = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', raw_html, re.IGNORECASE)
    if m_meta:
        chunks.append(html.unescape(m_meta.group(1)))
    return "\n".join(chunks).strip()


def _strip_html_to_text(raw_html: str) -> str:
    no_script = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.DOTALL | re.IGNORECASE)
    with_newlines = re.sub(r"</?(?:p|div|br|li|h[1-6]|tr)[^>]*>", "\n", no_script, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", with_newlines)
    return html.unescape(re.sub(r"[ \t]+", " ", text))


async def fetch_media_page_text(url: str, *, headless: bool = True) -> str:
    """유튜브/블로그 URL의 설명란·타임스탬프·본문 텍스트를 수집한다."""
    url_type = detect_media_url_type(url)
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True, trust_env=False) as client:
            res = await client.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            )
            if res.status_code == 200:
                if url_type == "youtube":
                    yt_text = _extract_youtube_description_from_html(res.text)
                    if len(yt_text) >= 20:
                        return yt_text
                else:
                    plain = _strip_html_to_text(res.text)
                    if len(plain.strip()) >= 80:
                        return plain
    except Exception:
        pass

    # 정적 HTTP로 충분한 텍스트를 얻지 못하면 Playwright로 렌더링 후 수집
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser, context = await _launch_browser_context(p, headless=headless, profile_dir=None)
        page = await context.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(2000)
            if url_type == "youtube":
                try:
                    more_btn = page.locator("#expand, tp-yt-paper-button#expand").first
                    if await more_btn.count() > 0:
                        await more_btn.click(timeout=2000)
                        await page.wait_for_timeout(500)
                except Exception:
                    pass
                text = await page.evaluate(
                    "() => (document.querySelector('#description-inline-expander, #description')?.innerText || document.body.innerText || '')"
                )
                return str(text)
            return str(await page.evaluate("() => document.body.innerText || ''"))
        finally:
            await page.close()
            await context.close()
            if browser is not None:
                await browser.close()


def match_places_via_server(
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    names: list[str],
    *,
    scope: str = "domestic",
    region_hint: str = "",
    source_url: str = "",
) -> list[dict[str, Any]]:
    """추출된 상호명 목록을 서버 카카오/구글 검색 API로 검증 및 좌표 매칭한다."""
    matched: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    provider_default = "kakao" if scope == "domestic" else "google"

    for raw_name in names:
        q = f"{region_hint} {raw_name}".strip()
        if len(q) < 2:
            continue
        try:
            res = client.get(
                f"{base_url}/api/trips/{trip_id}/places/search",
                params={"scope": scope, "q": q},
                timeout=10.0,
            )
            if res.status_code != 200:
                continue
            results = res.json().get("results") or []
        except Exception:
            continue

        if not results:
            continue

        top = results[0]
        ext_id = str(top.get("external_place_id") or "").strip()
        if not ext_id or ext_id in seen_ids:
            continue
        seen_ids.add(ext_id)

        matched.append(
            {
                "provider": str(top.get("provider") or provider_default)[:30],
                "external_place_id": ext_id[:255],
                "name": str(top.get("name") or raw_name)[:200],
                "address": (str(top.get("address") or "").strip()[:500]) or None,
                "latitude": top.get("latitude"),
                "longitude": top.get("longitude"),
                "category": (str(top.get("category") or "기타").strip()[:100]) or "기타",
                "map_url": top.get("map_url"),
                "source_url": source_url or top.get("source_url"),
                "memo": f"[미디어 링크 추출] 원본 키워드: {raw_name}",
            }
        )
    return matched


async def import_places_from_media_urls(
    urls: list[str],
    *,
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    scope: str = "domestic",
    region_hint: str = "",
    headless: bool = True,
) -> list[dict[str, Any]]:
    """여러 유튜브/블로그 URL에서 상호명을 추출하고 서버 API로 좌표를 매칭한다."""
    all_candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for url in urls:
        clean_url = url.strip()
        if not clean_url:
            continue
        text = await fetch_media_page_text(clean_url, headless=headless)
        names = extract_place_names_from_media_text(text, region_hint=region_hint)
        if not names:
            continue
        matched = match_places_via_server(
            client,
            base_url,
            trip_id,
            names,
            scope=scope,
            region_hint=region_hint,
            source_url=clean_url,
        )
        for item in matched:
            ext_id = item["external_place_id"]
            if ext_id not in seen_ids:
                seen_ids.add(ext_id)
                all_candidates.append(item)

    return all_candidates
