from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import date, timedelta
from urllib.parse import quote, urlunparse, urlencode


import httpx
from playwright.async_api import async_playwright
from rich.console import Console

console = Console()
WEEKDAY_NAMES = ("월", "화", "수", "목", "금", "토", "일")


def clean_http_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    trimmed = url.strip()
    if trimmed.startswith("https://") or trimmed.startswith("http://"):
        return trimmed
    return None


def get_trip_weekdays(start_date_str: str | None, end_date_str: str | None) -> list[str]:
    if not start_date_str:
        return []
    try:
        start_d = date.fromisoformat(start_date_str[:10])
        end_d = date.fromisoformat((end_date_str or start_date_str)[:10])
        days: list[str] = []
        cur = start_d
        while cur <= end_d and len(days) < 14:
            wd = WEEKDAY_NAMES[cur.weekday()]
            if wd not in days:
                days.append(wd)
            cur += timedelta(days=1)
        return days
    except Exception:
        return []


async def launch_available_browser(playwright, headless: bool = False):
    for channel in ("chrome", "msedge"):
        try:
            console.print(f"[dim]브라우저 실행 시도: {channel}...[/dim]")
            return await playwright.chromium.launch(channel=channel, headless=headless)
        except Exception:
            continue
    raise RuntimeError("Chrome 또는 Microsoft Edge 브라우저를 찾을 수 없습니다.")


def normalize_name(name: str) -> str:
    cleaned = re.sub(r"\[.*?\]|\(.*?\)", "", name or "")
    return re.sub(r"\s+", "", cleaned).lower()


async def enrich_naver_place_detail(context, place_id: str) -> dict:
    """네이버 플레이스 모바일 상세 페이지에서 영업시간, 휴무일, 편의시설, 대표메뉴를 추출한다."""
    page = await context.new_page()
    info = {"hours": "", "closed_days": "", "amenities": "", "menus": ""}
    try:
        url = f"https://naver.com{place_id}/home"
        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        await page.wait_for_timeout(1500)

        data = await page.evaluate(
            """() => {
                const bodyText = document.body.innerText || '';
                const lines = bodyText.split('\\n').map(s => s.trim()).filter(Boolean);

                let hours = '';
                let closed = '';
                for (let i = 0; i < lines.length; i++) {
                    const line = lines[i];
                    if (!hours && (line.includes('영업 중') || line.includes('영업 종료') || line.includes('곧 영업') || line.includes('브레이크타임'))) {
                        hours = lines.slice(i, i + 3).join(' / ');
                    }
                    if (!closed && (line.includes('정기휴무') || line.includes('휴무일'))) {
                        closed = line;
                    }
                }

                const amenityKeywords = ['주차', '예약', '단체', '포장', '무선 인터넷', '반려동물', '콜키지'];
                const foundAmenities = amenityKeywords.filter(k => bodyText.includes(k));

                const menuItems = [];
                for (let i = 0; i < lines.length - 1; i++) {
                    if (/^[0-9,]{4,8}원$/.test(lines[i + 1]) && lines[i].length <= 25) {
                        menuItems.append(`${lines[i]}(${lines[i + 1]})`);
                        if (menuItems.length >= 3) break;
                    }
                }

                return {
                    hours: hours.slice(0, 120),
                    closed_days: closed.slice(0, 80),
                    amenities: foundAmenities.join(', '),
                    menus: menuItems.join(', ')
                };
            }"""
        )
        info.update(data)
    except Exception:
        pass
    finally:
        await page.close()
    return info
async def scrape_naver_mobile(context, query: str, max_items: int = 15) -> list[dict]:
    page = await context.new_page()
    results: list[dict] = []
    try:
        url = f"https://{'.'.join(['m', 'place', 'naver', 'com'])}/place/list?{urlencode({'query': query})}"
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await page.wait_for_timeout(2500)
        for _ in range(2):
            await page.mouse.wheel(0, 1500)
            await page.wait_for_timeout(800)

        raw_items = await page.evaluate(
            """(maxItems) => {
                const items = [], seen = new Set();
                const links = document.querySelectorAll('a[href*="/place/"], a[href*="/restaurant/"], a[href*="/cafe/"]');
                for (const a of links) {
                    const m = a.href.match(/\\/(?:place|restaurant|cafe)\\/(\\d+)/);
                    const id = m ? m : '';
                    if (!id || seen.has(id)) continue;
                    const li = a.closest('li') || a.parentElement?.parentElement;
                    if (!li) continue;
                    const titleEl = li.querySelector('.TYaxT, .YwYLL, .place_bluelink, span[class*="name"], strong');
                    const name = (titleEl ? titleEl.textContent : a.textContent || '').trim();
                    if (!name || name.length > 40 || name.includes('더보기') || name.includes('예약')) continue;
                    seen.add(id);
                    const txt = li.innerText || '';
                    const rMatch = txt.match(/별점\\s*([0-9.]+)/) || txt.match(/([0-9]\\.[0-9]{1,2})/);
                    const rvMatch = txt.match(/리뷰\\s*([0-9,+]+)/);
                    const catEl = li.querySelector('.KCMnt, .YzBgS, span[class*="category"]');
                    items.push({
                        external_id: id,
                        name: name,
                        category: catEl ? catEl.textContent.trim() : '',
                        rating: rMatch ? rMatch : '',
                        reviews: rvMatch ? rvMatch : '',
                        source_url: `https://naver.com{id}/home`
                    });
                    if (items.length >= maxItems) break;
                }
                return items;
            }""",
            max_items,
        )
        results.extend(raw_items)
        console.print(f"[green]✓ 네이버 플레이스 목록 수집:[/green] {len(results)}건")
    except Exception as exc:
        console.print(f"[yellow]! 네이버 수집 건너뜀 ({exc})[/yellow]")
    finally:
        await page.close()
    return results


async def scrape_diningcode(context, query: str, max_items: int = 15) -> list[dict]:
    page = await context.new_page()
    results: list[dict] = []
    try:
        url = f"https://{'.'.join(['www', 'diningcode', 'com'])}/list.dc?{urlencode({'query': query})}"
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await page.wait_for_timeout(2500)

        raw_items = await page.evaluate(
            """(maxItems) => {
                const items = [], seen = new Set();
                const cards = document.querySelectorAll('a[href*="profile.php?rid="], li[class*="PoiBlock"]');
                for (const el of cards) {
                    const a = el.tagName === 'A' ? el : el.querySelector('a[href*="profile.php?rid="]');
                    const href = a ? a.href : '';
                    const rm = href.match(/rid=([A-Za-z0-9]+)/);
                    const rid = rm ? rm : '';
                    if (rid && seen.has(rid)) continue;
                    const lines = (el.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
                    if (!lines.length) continue;
                    const rawName = lines.replace(/^\\d+\\.\\s*/, '').trim();
                    if (!rawName) continue;
                    if (rid) seen.add(rid);
                    const sm = (el.innerText || '').match(/([0-9]{2}점|[0-9]\\.[0-9])/);
                    items.push({
                        external_id: rid || rawName,
                        name: rawName,
                        score: sm ? sm : '',
                        tags: lines.slice(1, 4).join(', '),
                        source_url: href || 'https://diningcode.com'
                    });
                    if (items.length >= maxItems) break;
                }
                return items;
            }""",
            max_items,
        )
        results.extend(raw_items)
        console.print(f"[green]✓ 다이닝코드 목록 수집:[/green] {len(results)}건")
    except Exception as exc:
        console.print(f"[yellow]! 다이닝코드 수집 건너뜀 ({exc})[/yellow]")
    finally:
        await page.close()
    return results


def fetch_kakao_places_via_server(
    client: httpx.Client, base_url: str, trip_id: int, query: str
) -> list[dict]:
    if len(query.strip()) < 2:
        return []
    try:
        res = client.get(
            f"{base_url}/api/trips/{trip_id}/places/search",
            params={"scope": "domestic", "q": query.strip()},
            timeout=10.0,
        )
        if res.status_code == 200:
            return res.json().get("results", [])
    except Exception:
        pass
    return []
async def collect_and_merge_domestic(
    *,
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    query: str,
    trip_dates: tuple[str, str] | None = None,
    max_items: int = 12,
    deep_scrape_limit: int = 6,
    headless: bool = False,
) -> list[dict]:
    kakao_base = fetch_kakao_places_via_server(client, base_url, trip_id, query)
    console.print(f"[green]✓ 서버 카카오 검색:[/green] {len(kakao_base)}건")

    target_weekdays = get_trip_weekdays(*(trip_dates or (None, None)))

    async with async_playwright() as p:
        browser = await launch_available_browser(p, headless=headless)
        context = await browser.new_context(viewport={"width": 430, "height": 900}, locale="ko-KR")
        naver_items, dc_items = await asyncio.gather(
            scrape_naver_mobile(context, query, max_items=max_items),
            scrape_diningcode(context, query, max_items=max_items),
        )

        # 상위 네이버 후보들의 상세 페이지(영업시간·휴무일·주차·메뉴) 딥 스크래핑
        top_naver = naver_items[:deep_scrape_limit]
        if top_naver:
            console.print(f"[dim]상위 {len(top_naver)}곳 상세 정보(영업시간·휴무일·메뉴) 딥 스크래핑 중...[/dim]")
            details = await asyncio.gather(
                *(enrich_naver_place_detail(context, item["external_id"]) for item in top_naver)
            )
            for item, detail in zip(top_naver, details):
                item["detail"] = detail

        await browser.close()

    merged: dict[str, dict] = {}
    for k in kakao_base:
        key = normalize_name(k.get("name", ""))
        if not key:
            continue
        merged[key] = {
            "provider": "kakao",
            "external_place_id": str(k["external_place_id"]),
            "name": k["name"],
            "address": k.get("address"),
            "latitude": k.get("latitude"),
            "longitude": k.get("longitude"),
            "category": k.get("category") or "기타",
            "map_url": clean_http_url(k.get("map_url")),
            "source_url": clean_http_url(k.get("source_url")),
            "sources": ["카카오맵"],
            "notes": [],
            "closed_warning": "",
        }

    for n in naver_items:
        key = normalize_name(n.get("name", ""))
        if not key:
            continue
        parts = []
        if n.get("rating"):
            parts.append(f"⭐ 네이버 {n['rating']}")
        if n.get("reviews"):
            parts.append(f"리뷰 {n['reviews']}")
        note_str = " / ".join(parts)

        detail = n.get("detail") or {}
        detail_lines: list[str] = []
        if detail.get("hours"):
            detail_lines.append(f"🕒 {detail['hours']}")
        if detail.get("closed_days"):
            detail_lines.append(f"🚫 휴무: {detail['closed_days']}")
        if detail.get("amenities"):
            detail_lines.append(f"✨ 편의: {detail['amenities']}")
        if detail.get("menus"):
            detail_lines.append(f"🍴 메뉴: {detail['menus']}")

        # 여행 날짜 요일과 휴무일 충돌 검사
        closed_warn = ""
        closed_txt = detail.get("closed_days", "")
        if closed_txt and target_weekdays:
            matched_days = [wd for wd in target_weekdays if f"{wd}요일" in closed_txt or f"매주 {wd}" in closed_txt]
            if matched_days:
                closed_warn = f"⚠️ [{','.join(matched_days)}요일 휴무 주의]"

        if key in merged:
            merged[key]["sources"].append("네이버")
            if note_str:
                merged[key]["notes"].append(note_str)
            merged[key]["notes"].extend(detail_lines)
            if closed_warn:
                merged[key]["closed_warning"] = closed_warn
            if not merged[key].get("source_url"):
                merged[key]["source_url"] = clean_http_url(n.get("source_url"))
        else:
            merged[key] = {
                "provider": "naver",
                "external_place_id": f"naver:{n['external_id']}",
                "name": n["name"],
                "address": None,
                "latitude": None,
                "longitude": None,
                "category": n.get("category") or "식당/카페",
                "map_url": f"https://naver.com{quote(n['name'])}",
                "source_url": clean_http_url(n.get("source_url")),
                "sources": ["네이버"],
                "notes": ([note_str] if note_str else []) + detail_lines,
                "closed_warning": closed_warn,
            }

    for d in dc_items:
        key = normalize_name(d.get("name", ""))
        if not key:
            continue
        dc_note = f"🍽️ 다이닝코드 {d.get('score', '')}".strip()
        if d.get("tags"):
            dc_note += f" ({d['tags']})"

        if key in merged:
            merged[key]["sources"].append("다이닝코드")
            merged[key]["notes"].append(dc_note)
        else:
            ext_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
            merged[key] = {
                "provider": "kakao",
                "external_place_id": f"dc:{d.get('external_id') or ext_hash}",
                "name": d["name"],
                "address": None,
                "latitude": None,
                "longitude": None,
                "category": "음식점",
                "map_url": f"https://kakao.com{quote(d['name'])}",
                "source_url": clean_http_url(d.get("source_url")),
                "sources": ["다이닝코드"],
                "notes": [dc_note],
                "closed_warning": "",
            }

    tokens = query.strip().split()
    region_hint = tokens if tokens else ""

    final_candidates: list[dict] = []
    for item in merged.values():
        if item["latitude"] is None or item["longitude"] is None:
            matches = fetch_kakao_places_via_server(
                client, base_url, trip_id, f"{region_hint} {item['name']}".strip()
            )
            if matches:
                top = matches
                item["latitude"] = top.get("latitude")
                item["longitude"] = top.get("longitude")
                item["address"] = item["address"] or top.get("address")
                item["category"] = item["category"] or top.get("category")
                if clean_http_url(top.get("map_url")):
                    item["map_url"] = clean_http_url(top.get("map_url"))

        uniq = list(dict.fromkeys(item["sources"]))
        badge = f"🔥 복수 추천({'+'.join(uniq)})" if len(uniq) >= 2 else f"출처: {uniq}"
        header = f"{item['closed_warning']} [{badge}] (검색어: {query})".strip()
        memo_lines = [header] + item["notes"]

        final_candidates.append(
            {
                "provider": item["provider"][:30],
                "external_place_id": item["external_place_id"][:255],
                "name": item["name"][:200],
                "address": (item["address"] or "")[:500] or None,
                "latitude": item["latitude"],
                "longitude": item["longitude"],
                "category": (item["category"] or "")[:100] or None,
                "map_url": clean_http_url(item["map_url"]),
                "source_url": clean_http_url(item["source_url"]),
                "memo": "\n".join(memo_lines)[:1900],
            }
        )

    final_candidates.sort(
        key=lambda x: (
            "⚠️" in (x["memo"] or ""),
            "🔥" not in (x["memo"] or ""),
            x["latitude"] is None,
        )
    )
    return final_candidates

from collections import Counter


def extract_candidate_names_from_texts(texts: list[str], region_tokens: list[str]) -> list[tuple[str, int]]:
    """블로그 제목/요약 문장들에서 반복 언급된 상호명 후보를 빈도순으로 추출한다."""
    stop_words = {
        "내돈내산", "솔직후기", "후기", "리뷰", "추천", "맛집", "카페", "데이트",
        "코스", "주말", "일상", "기록", "방문", "다녀온", "정리", "리스트",
        "분위기", "좋은", "가볼만한곳", "총정리", "베스트", "핫플", "브런치",
        "디저트", "식당", "밥집", "술집", "주차", "웨이팅", "예약", "가격", "메뉴",
        *region_tokens,
    }
    counter: Counter[str] = Counter()

    for text in texts:
        # 1. 따옴표/대괄호/꺾쇠 안의 상호명 우선 추출 (예: '카페온화', [오스테리아])
        quoted = re.findall(r"['\"‘“\[<「『]([가-힣A-Za-z0-9\s]{2,16})['\"’”\]>」』]", text)
        # 2. 지역명 바로 뒤에 오는 한글/영문 고유명사 추출 (예: 불당동 라라브레드)
        after_region = []
        for rt in region_tokens:
            if rt:
                after_region.extend(re.findall(rf"{re.escape(rt)}\s+([가-힣A-Za-z0-9]{{2,12}})", text))

        seen_in_post: set[str] = set()
        for raw in quoted + after_region:
            cleaned = re.sub(r"\s+", " ", raw).strip()
            norm = normalize_name(cleaned)
            if len(norm) < 2 or len(norm) > 15:
                continue
            if cleaned in stop_words or norm in stop_words:
                continue
            if norm not in seen_in_post:
                seen_in_post.add(norm)
                counter[cleaned] += 1

    # 빈도순 상위 15개 반환 (2회 이상 우선, 1회도 카카오 실존 검증을 거치므로 포함)
    return [(name, cnt) for name, cnt in counter.most_common(15) if cnt >= 1]


async def collect_blog_mentions_domestic(
    *,
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    region: str,
    theme: str = "데이트 맛집",
    max_posts: int = 30,
    headless: bool = False,
) -> list[dict]:
    """네이버 모바일 블로그 '내돈내산' 검색 결과에서 반복 언급된 매장을 찾아 카카오 좌표와 결합한다."""
    query = f"{region} {theme} 내돈내산".strip()
    post_texts: list[str] = []

    async with async_playwright() as p:
        browser = await launch_available_browser(p, headless=headless)
        context = await browser.new_context(viewport={"width": 430, "height": 900}, locale="ko-KR")
        page = await context.new_page()
        try:
            blog_host = ".".join(["m", "search", "naver", "com"])
            qs = urlencode({"where": "m_blog", "query": query})
            url = f"https://{blog_host}/search.naver?{qs}"
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(2000)

            for _ in range(4):
                await page.mouse.wheel(0, 1800)
                await page.wait_for_timeout(700)

            post_texts = await page.evaluate(
                """(limit) => {
                    const seen = new Set();
                    const results = [];
                    const links = Array.from(document.querySelectorAll('a[href*="://naver.com"]'));
                    for (const a of links) {
                        const card = a.closest('li, section, article, div[class*="item"], div[class*="pack"]') || a.parentElement?.parentElement;
                        const txt = ((card ? card.innerText : a.innerText) || '').trim();
                        if (txt.length < 15 || txt.length > 1500 || seen.has(txt)) continue;
                        seen.add(txt);
                        results.push(txt);
                        if (results.length >= limit) break;
                    }
                    // 링크 선택자로 못 잡힌 경우 페이지 전체 텍스트를 문단 단위로 폴백 추출
                    if (results.length === 0) {
                        const lines = (document.body.innerText || '')
                            .split('\\n')
                            .map(s => s.trim())
                            .filter(s => s.length >= 12 && s.length <= 200);
                        return lines.slice(0, limit * 3);
                    }
                    return results;
                }""",
                max_posts,
            )

            console.print(f"[green]✓ 블로그 포스팅 스캔 완료:[/green] {len(post_texts)}건 분석")
        except Exception as exc:
            console.print(f"[yellow]! 블로그 스캔 오류 ({exc})[/yellow]")
        finally:
            await page.close()
            await browser.close()

    region_tokens = [t.strip() for t in region.split() if len(t.strip()) >= 2]
    frequent_names = extract_candidate_names_from_texts(post_texts, region_tokens)

    if not frequent_names:
        console.print("[yellow]! 2회 이상 중복 언급된 매장명을 찾지 못했습니다.[/yellow]")
        return []

    console.print("[dim]추출된 고빈도 매장명을 카카오 로컬 API로 실존 검증 및 좌표 매칭 중...[/dim]")
    candidates: list[dict] = []
    seen_ids: set[str] = set()

    for raw_name, mention_count in frequent_names:
        matches = fetch_kakao_places_via_server(client, base_url, trip_id, f"{region} {raw_name}".strip())
        if not matches:
            continue

        top = matches[0]
        ext_id = str(top["external_place_id"])
        if ext_id in seen_ids:
            continue
        seen_ids.add(ext_id)

        badge = f"🔥 블로그 {mention_count}회 중복 언급 (내돈내산 검증)" if mention_count >= 2 else "📝 블로그 내돈내산 언급"
        memo = (
            f"[{badge}] (검색어: {query})\n"
            f"📍 {top.get('address') or '주소 미확인'}"
        )
        candidates.append(
            {
                "provider": "kakao",
                "external_place_id": ext_id[:255],
                "name": top["name"][:200],
                "address": (top.get("address") or "")[:500] or None,
                "latitude": top.get("latitude"),
                "longitude": top.get("longitude"),
                "category": (top.get("category") or "음식점/카페")[:100],
                "map_url": clean_http_url(top.get("map_url")),
                "source_url": clean_http_url(top.get("source_url")),
                "memo": memo[:1900],
            }
        )

    return candidates
MODE_LABELS = {
    "walk": "🚶 도보",
    "transit": "🚌 대중교통",
    "car": "🚗 자동차",
}


def parse_duration_minutes(duration_text: str) -> int:
    """'1시간 25분', '18분' 같은 문자열을 총 분(int)으로 변환한다."""
    if not duration_text:
        return 15
    hours = 0
    minutes = 0
    h_match = re.search(r"(\d+)\s*시간", duration_text)
    m_match = re.search(r"(\d+)\s*분", duration_text)
    if h_match:
        hours = int(h_match.group(1))
    if m_match:
        minutes = int(m_match.group(1))
    total = hours * 60 + minutes
    return total if total > 0 else 10


async def fetch_single_leg_naver(
    context,
    origin: dict,
    destination: dict,
    mode: str = "transit",
) -> dict:
    """두 장소(origin -> destination) 간 네이버지도 길찾기 첫 번째 추천 경로를 추출한다."""
    o_lat, o_lng = origin.get("latitude"), origin.get("longitude")
    d_lat, d_lng = destination.get("latitude"), destination.get("longitude")
    o_raw = origin.get("name") or "출발지"
    d_raw = destination.get("name") or "도착지"
    o_name = quote(o_raw)
    d_name = quote(d_raw)

    if o_lat is None or o_lng is None or d_lat is None or d_lng is None:
        return {
            "mode": mode,
            "duration_min": 15,
            "summary": f"{MODE_LABELS.get(mode, mode)} (좌표 부족으로 기본 15분 가정)",
            "route_url": "",
        }

    # 좌표 파라미터를 문자열로 안전하게 조립 (경도,위도 순서)
    start_param = f"{o_lng},{o_lat},{o_name}"
    goal_param = f"{d_lng},{d_lat},{d_name}"
    route_path = "/".join(["", "p", "directions", start_param, goal_param, "-", mode])
    naver_map_host = ".".join(["map", "naver", "com"])
    route_url = f"https://{naver_map_host}/p/directions/{o_lng},{o_lat},{o_name}/{d_lng},{d_lat},{d_name}/-/{mode}"


    page = await context.new_page()
    try:
        await page.goto(route_url, wait_until="domcontentloaded", timeout=20000)

        # 경로 시간('분') 텍스트가 렌더링될 때까지 최대 7초 대기
        try:
            await page.wait_for_function(
                "() => /(\\d+시간\\s*)?\\d+분/.test(document.body.innerText || '')",
                timeout=7000,
            )
        except Exception:
            # URL 파라미터로 바로 안 뜬 경우 입력창에 출발지/도착지 직접 입력 후 길찾기 클릭
            inputs = page.locator('input[placeholder*="출발"], input[placeholder*="도착"], input.input_search')
            if await inputs.count() >= 2:
                await inputs.nth(0).fill(o_raw)
                await inputs.nth(0).press("Enter")
                await page.wait_for_timeout(1200)
                await inputs.nth(1).fill(d_raw)
                await inputs.nth(1).press("Enter")
                await page.wait_for_timeout(3000)

        extracted = await page.evaluate(
            """() => {
                const bodyText = document.body.innerText || '';
                const lines = bodyText.split('\\n').map(s => s.trim()).filter(Boolean);

                let duration = '';
                let distance = '';
                const extraParts = [];

                for (let i = 0; i < lines.length; i++) {
                    const line = lines[i];
                    if (!duration && /^(?:약\\s*)?(\\d+시간\\s*)?\\d+분$/.test(line)) {
                        duration = line.replace(/^약\\s*/, '');

                        const nearby = lines.slice(Math.max(0, i - 1), i + 5).join(' ');
                        const distMatch = nearby.match(/([0-9.]+\\s*(?:km|m))/);
                        if (distMatch) distance = distMatch[0];

                        const transferMatch = nearby.match(/환승\\s*\\d+회/);
                        if (transferMatch) extraParts.push(transferMatch[0]);

                        const fareMatch = nearby.match(/(?:요금|택시비|통행료)\\s*[0-9,]+원/);
                        if (fareMatch) extraParts.push(fareMatch[0]);
                        break;
                    }
                }

                const busMatch = bodyText.match(/(?:간선|지선|일반|좌석|직행|마을|급행)\\s*([0-9-]+)/);
                if (busMatch) extraParts.unshift(`버스 ${busMatch[1]}`);

                return {
                    duration,
                    distance,
                    extra: extraParts.slice(0, 2).join(', '),
                    noResult: bodyText.includes('길찾기 결과가 없습니다') || bodyText.includes('경로를 찾을 수 없습니다')
                };
            }"""
        )

        if mode == "transit" and (extracted.get("noResult") or not extracted.get("duration")):
            await page.close()
            return await fetch_single_leg_naver(context, origin, destination, mode="walk")

        dur_text = extracted.get("duration")
        if not dur_text:
            # 네이버지도에서 경로를 못 찾은 경우 (예: 도보 10km 초과 초장거리) 직선거리 기반 현실적 추정치 계산
            import math
            r = 6371.0
            dlat = math.radians(float(d_lat) - float(o_lat))
            dlng = math.radians(float(d_lng) - float(o_lng))
            a = (
                math.sin(dlat / 2) ** 2
                + math.cos(math.radians(float(o_lat)))
                * math.cos(math.radians(float(d_lat)))
                * math.sin(dlng / 2) ** 2
            )
            straight_km = r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
            road_km = straight_km * 1.3  # 실제 도로 우회 계수 반영

            speed_kmh = 4.0 if mode == "walk" else (30.0 if mode == "car" else 20.0)
            est_min = max(10, int(round((road_km / speed_kmh) * 60)))
            h_part, m_part = divmod(est_min, 60)
            est_text = f"{h_part}시간 {m_part}분" if h_part > 0 else f"{m_part}분"
            label = MODE_LABELS.get(mode, mode)

            return {
                "mode": mode,
                "duration_min": est_min,
                "summary": f"{label} 약 {est_text} · 약 {road_km:.1f}km (초장거리/경로 미제공 추정)",
                "route_url": route_url,
            }

        dur_min = parse_duration_minutes(dur_text)
        details = [dur_text]
        if extracted.get("distance"):
            details.append(extracted["distance"])
        if extracted.get("extra"):
            details.append(extracted["extra"])

        label = MODE_LABELS.get(mode, mode)
        return {
            "mode": mode,
            "duration_min": dur_min,
            "summary": f"{label} 약 {' · '.join(details)}",
            "route_url": route_url,
        }
    except Exception:
        label = MODE_LABELS.get(mode, mode)
        return {
            "mode": mode,
            "duration_min": 30,
            "summary": f"{label} 약 30분 (조회 지연으로 기본값 적용)",
            "route_url": route_url,
        }

    finally:
        await page.close()


async def calculate_multi_modal_routes(
    places: list[dict],
    mode: str = "transit",
    headless: bool = False,
) -> list[dict]:
    """선택된 장소 리스트의 각 구간(0->1, 1->2 ...) 이동 경로를 순차 계산한다."""
    if len(places) < 2:
        return []

    legs: list[dict] = []
    async with async_playwright() as p:
        browser = await launch_available_browser(p, headless=headless)
        # 네이버지도 PC 길찾기 레이아웃이 안정적으로 뜨도록 데스크톱 뷰포트 사용
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            locale="ko-KR",
        )
        for idx in range(len(places) - 1):
            origin = places[idx]
            dest = places[idx + 1]
            console.print(
                f"[dim]구간 {idx + 1} 길찾기 중: {origin['name']} → {dest['name']} ({MODE_LABELS.get(mode, mode)})...[/dim]"
            )
            leg = await fetch_single_leg_naver(context, origin, dest, mode=mode)
            legs.append(leg)
        await browser.close()

    return legs

def fetch_google_places_via_server(
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    query: str,
) -> list[dict]:
    if len(query.strip()) < 2:
        return []
    try:
        res = client.get(
            f"{base_url}/api/trips/{trip_id}/places/search",
            params={"scope": "international", "q": query.strip()},
            timeout=12.0,
        )
        if res.status_code == 200:
            return res.json().get("results", [])
    except Exception:
        pass
    return []


async def scrape_tabelog_search(context, query: str, max_items: int = 10) -> list[dict]:
    """일본 여행 시 타베로그(tabelog.com) 평점과 리뷰 요약을 보조 수집한다."""
    page = await context.new_page()
    results: list[dict] = []
    try:
        host = ".".join(["tabelog", "com"])
        url = f"https://{host}/kr/rstLst/?sw={quote(query)}"
        await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        await page.wait_for_timeout(2000)

        raw = await page.evaluate(
            """(limit) => {
                const items = [];
                const cards = document.querySelectorAll('.list-rst__wrap, .js-rst-cassette-wrap');
                for (const card of cards) {
                    const nameEl = card.querySelector('.list-rst__rst-name-target');
                    const scoreEl = card.querySelector('.c-rating__val, .list-rst__rating-val');
                    const genreEl = card.querySelector('.list-rst__area-genre');
                    const name = nameEl ? nameEl.textContent.trim() : '';
                    if (!name) continue;
                    items.push({
                        name,
                        score: scoreEl ? scoreEl.textContent.trim() : '',
                        genre: genreEl ? genreEl.textContent.trim() : '',
                        url: nameEl ? nameEl.href : ''
                    });
                    if (items.length >= limit) break;
                }
                return items;
            }""",
            max_items,
        )
        results.extend(raw)
        if results:
            console.print(f"[green]✓ 타베로그 보조 수집:[/green] {len(results)}건")
    except Exception:
        pass
    finally:
        await page.close()
    return results


async def collect_international_places(
    *,
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    query: str,
    is_japan: bool = False,
    headless: bool = False,
) -> list[dict]:
    """해외 여행용: 서버 Google Places API 결과를 기본으로 하고 일본일 경우 타베로그 평점을 매칭한다."""
    g_places = fetch_google_places_via_server(client, base_url, trip_id, query)
    console.print(f"[green]✓ 서버 Google Places 검색:[/green] {len(g_places)}건")

    tabelog_map: dict[str, dict] = {}
    if is_japan:
        async with async_playwright() as p:
            browser = await launch_available_browser(p, headless=headless)
            context = await browser.new_context(viewport={"width": 1280, "height": 900}, locale="ko-KR")
            tb_items = await scrape_tabelog_search(context, query)
            await browser.close()
            for tb in tb_items:
                k = normalize_name(tb.get("name", ""))
                if k:
                    tabelog_map[k] = tb

    candidates: list[dict] = []
    for gp in g_places:
        name = gp.get("name") or "이름 없음"
        norm = normalize_name(name)
        memo_lines = [f"[출처: Google Places] (검색어: {query})"]

        if norm in tabelog_map:
            tb = tabelog_map[norm]
            if tb.get("score"):
                memo_lines.append(f"🍜 타베로그 평점: {tb['score']} ({tb.get('genre') or ''})")

        candidates.append(
            {
                "provider": "google",
                "external_place_id": str(gp["external_place_id"])[:255],
                "name": name[:200],
                "address": (gp.get("address") or "")[:500] or None,
                "latitude": gp.get("latitude"),
                "longitude": gp.get("longitude"),
                "category": (gp.get("category") or "관광/음식")[:100],
                "map_url": clean_http_url(gp.get("map_url")),
                "source_url": clean_http_url(gp.get("source_url")),
                "memo": "\n".join(memo_lines)[:1900],
            }
        )

    return candidates
async def fetch_single_leg_google(
    context,
    origin: dict,
    destination: dict,
    mode: str = "transit",
) -> dict:
    """해외 여행용: Google Maps 웹 길찾기(walking/transit/driving) 소요 시간을 추출한다."""
    g_mode_map = {"walk": "walking", "transit": "transit", "car": "driving"}
    g_mode = g_mode_map.get(mode, "transit")

    o_lat, o_lng = origin.get("latitude"), origin.get("longitude")
    d_lat, d_lng = destination.get("latitude"), destination.get("longitude")
    o_param = f"{o_lat},{o_lng}" if (o_lat is not None and o_lng is not None) else quote(origin.get("name") or "")
    d_param = f"{d_lat},{d_lng}" if (d_lat is not None and d_lng is not None) else quote(destination.get("name") or "")

    g_host = ".".join(["www", "google", "com"])
    route_url = f"https://{g_host}/maps/dir/?api=1&origin={o_param}&destination={d_param}&travelmode={g_mode}&hl=ko"

    page = await context.new_page()
    try:
        await page.goto(route_url, wait_until="domcontentloaded", timeout=20000)
        try:
            await page.wait_for_function(
                "() => /(\\d+시간\\s*)?\\d+분/.test(document.body.innerText || '')",
                timeout=7000,
            )
        except Exception:
            await page.wait_for_timeout(2500)

        extracted = await page.evaluate(
            """() => {
                const lines = (document.body.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
                let duration = '';
                let distance = '';
                for (let i = 0; i < lines.length; i++) {
                    if (!duration && /^(\\d+시간\\s*)?\\d+분$/.test(lines[i])) {
                        duration = lines[i];
                        const nearby = lines.slice(Math.max(0, i - 1), i + 4).join(' ');
                        const dm = nearby.match(/([0-9.]+\\s*(?:km|m))/);
                        if (dm) distance = dm;
                        break;
                    }
                }
                return { duration, distance };
            }"""
        )

        dur_text = extracted.get("duration") or "20분"
        dur_min = parse_duration_minutes(dur_text)
        parts = [dur_text]
        if extracted.get("distance"):
            parts.append(extracted["distance"])

        label = MODE_LABELS.get(mode, mode)
        return {
            "mode": mode,
            "duration_min": dur_min,
            "summary": f"{label} 약 {' · '.join(parts)}",
            "route_url": route_url,
        }
    except Exception:
        label = MODE_LABELS.get(mode, mode)
        return {
            "mode": mode,
            "duration_min": 20,
            "summary": f"{label} 약 20분 (기본값 적용)",
            "route_url": route_url,
        }
    finally:
        await page.close()


async def calculate_mixed_routes(
    places: list[dict],
    leg_modes: list[str],
    is_domestic: bool = True,
    headless: bool = True,
) -> list[dict]:
    """구간별로 서로 다른 교통수단(leg_modes)을 적용해 국내(네이버)/해외(구글) 경로를 계산한다."""
    if len(places) < 2:
        return []

    legs: list[dict] = []
    async with async_playwright() as p:
        browser = await launch_available_browser(p, headless=headless)
        context = await browser.new_context(viewport={"width": 1280, "height": 900}, locale="ko-KR")

        for idx in range(len(places) - 1):
            origin = places[idx]
            dest = places[idx + 1]
            mode = leg_modes[idx] if idx < len(leg_modes) else "transit"
            console.print(
                f"[dim]구간 {idx + 1} 길찾기 중: {origin['name']} → {dest['name']} ({MODE_LABELS.get(mode, mode)})...[/dim]"
            )
            if is_domestic:
                leg = await fetch_single_leg_naver(context, origin, dest, mode=mode)
            else:
                leg = await fetch_single_leg_google(context, origin, dest, mode=mode)
            legs.append(leg)

        await browser.close()
    return legs

WEB_LLM_PRESETS = {
    "perplexity": ("Perplexity (임시)", "https://" + ".".join(["www", "perplexity", "ai"]) + "/?incognito=true"),
    "chatgpt": ("ChatGPT (임시)", "https://" + ".".join(["chatgpt", "com"]) + "/?temporary-chat=true"),
    "gemini": ("Google Gemini (임시)", "https://" + ".".join(["gemini", "google", "com"]) + "/app"),
    "claude": ("Claude (임시)", "https://" + ".".join(["claude", "ai"]) + "/new"),
    "grok": ("Grok (임시)", "https://" + ".".join(["grok", "com"])),
}


async def launch_persistent_llm_context(playwright, profile_dir: str):
    """로그인 세션이 유지되는 영구 브라우저 프로필로 Chrome 또는 Edge를 실행한다."""
    for channel in ("chrome", "msedge"):
        try:
            console.print(f"[dim]영구 프로필 브라우저 실행 시도: {channel}...[/dim]")
            return await playwright.chromium.launch_persistent_context(
                user_data_dir=profile_dir,
                channel=channel,
                headless=False,
                viewport={"width": 1280, "height": 900},
                locale="ko-KR",
                args=["--disable-blink-features=AutomationControlled"],
            )
        except Exception:
            continue
    raise RuntimeError("실행 가능한 Chrome 또는 Microsoft Edge 브라우저를 찾을 수 없습니다.")


async def ask_web_llm_for_itinerary(
    *,
    prompt: str,
    target_url: str,
    profile_dir: str,
    max_wait_sec: int = 90,
) -> str:
    """웹 LLM 페이지를 열어 프롬프트를 자동 전송하고, 생성된 JSON 응답 문자열을 추출한다."""
    async with async_playwright() as p:
        context = await launch_persistent_llm_context(p, profile_dir)
        page = context.pages[0] if context.pages else await context.new_page()

        try:
            await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2000)

            # Claude / Gemini / Grok 임시채팅 버튼이 화면에 있으면 자동 클릭 (실패 시 무시하고 진행)
            try:
                temp_btn = page.locator(
                    'button[aria-label*="임시"], button[aria-label*="Temporary"], '
                    'button[aria-label*="Private"], button[aria-label*="Incognito"], '
                    'button:has-text("임시 채팅"), button:has-text("Temporary chat")'
                ).first
                if await temp_btn.count() > 0 and await temp_btn.is_visible():
                    await temp_btn.click(timeout=1500)
                    await page.wait_for_timeout(800)
            except Exception:
                pass


            def find_visible_box_js():
                return """() => {
                    const selectors = [
                        'textarea[placeholder*="Ask"]',
                        'textarea[placeholder*="무엇이든"]',
                        'textarea[placeholder*="메시지"]',
                        'textarea[placeholder*="Message"]',
                        'div[contenteditable="true"][role="textbox"]',
                        'div[contenteditable="true"].ProseMirror',
                        'div[contenteditable="true"]',
                        'textarea'
                    ];
                    for (const sel of selectors) {
                        const el = document.querySelector(sel);
                        if (el && el.offsetParent !== null) return true;
                    }
                    return false;
                }"""

            # 1. 입력창 확인 (없으면 사용자가 브라우저에서 로그인 완료 후 엔터를 누를 때까지 무기한 대기)
            has_box = await page.evaluate(find_visible_box_js())
            if not has_box:
                console.print(
                    Panel(
                        "[bold yellow]브라우저 창에서 로그인(또는 보안 인증)을 먼저 완료해 주세요.[/bold yellow]\n"
                        "채팅 입력창이 화면에 보이면 아래에서 엔터 키를 눌러 계속 진행합니다.",
                        title="로그인 대기",
                        border_style="yellow",
                    )
                )
                await asyncio.to_thread(input, "로그인 완료 후 [Enter] 키를 누르세요... ")
                await page.wait_for_timeout(1500)

            target_box = None
            for sel in [
                'textarea[placeholder*="Ask"]',
                'textarea[placeholder*="무엇이든"]',
                'textarea[placeholder*="메시지"]',
                'textarea[placeholder*="Message"]',
                'div[contenteditable="true"][role="textbox"]',
                'div[contenteditable="true"].ProseMirror',
                'div[contenteditable="true"]',
                "textarea",
            ]:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    target_box = loc
                    break

            if not target_box:
                raise RuntimeError("웹 LLM 입력창을 찾지 못했습니다. 로그인 상태를 확인해 주세요.")

            # 2. 입력창 포커스 후 프롬프트 삽입 및 전송
            await target_box.click()
            await page.wait_for_timeout(400)
            try:
                await target_box.fill(prompt)
            except Exception:
                await page.keyboard.insert_text(prompt)

            await page.wait_for_timeout(600)
            await page.keyboard.press("Enter")
            console.print("[cyan]▶ 프롬프트 전송 완료! AI가 일정 JSON을 생성할 때까지 대기 중...[/cyan]")

            # 3. 응답 스트리밍 완료 감지 및 복사 버튼 활용 추출
            last_candidate = ""
            stable_ticks = 0
            extracted_json = ""

            for _ in range(max_wait_sec):
                await page.wait_for_timeout(1000)

                payload = await page.evaluate(
                    """() => {
                        const isGenerating = Boolean(
                            document.querySelector('button[aria-label*="Stop"], button[aria-label*="중지"], button[data-testid*="stop"]')
                        );
                        const codeBlocks = Array.from(document.querySelectorAll('pre code, pre'))
                            .map(el => (el.innerText || '').trim())
                            .filter(t => t.includes('"items"'));
                        const text = codeBlocks.length > 0
                            ? codeBlocks[codeBlocks.length - 1]
                            : (document.body.innerText || '');
                        return { isGenerating, text };
                    }"""
                )

                if payload.get("isGenerating"):
                    stable_ticks = 0
                    continue

                raw_text = payload.get("text") or ""
                # 따옴표 종류에 무관하게 마지막 "items" 키가 포함된 JSON 객체 시작/끝 위치를 직접 탐색
                norm_raw = raw_text.replace("“", '"').replace("”", '"')
                items_pos = norm_raw.rfind('"items"')
                current = ""
                if items_pos != -1:
                    start_idx = norm_raw.rfind("{", 0, items_pos)
                    end_idx = norm_raw.rfind("}")
                    if start_idx != -1 and end_idx > start_idx:
                        current = norm_raw[start_idx : end_idx + 1]

                # 중괄호('{', '}')와 대괄호('[', ']') 개수가 완전히 닫혔는지 검증
                if (
                    current
                    and len(current) > 100
                    and current.count("{") == current.count("}")
                    and current.count("[") == current.count("]")
                ):
                    if current == last_candidate:
                        stable_ticks += 1
                        if stable_ticks >= 3:
                            extracted_json = current
                            break
                    else:
                        last_candidate = current
                        stable_ticks = 0

            # 화면에 '복사' 버튼이 있으면 마지막 복사 버튼을 눌러 클립보드에서 줄바꿈 없는 원본을 우선 획득
            try:
                copy_btns = page.locator(
                    'button[aria-label*="Copy"], button[aria-label*="복사"], button[data-testid*="copy"]'
                )
                cnt = await copy_btns.count()
                if cnt > 0:
                    await copy_btns.nth(cnt - 1).click(timeout=2000)
                    await page.wait_for_timeout(400)
                    clip_text = await page.evaluate("() => navigator.clipboard.readText().catch(() => '')")
                    if clip_text and '"items"' in clip_text and "{" in clip_text:
                        extracted_json = clip_text
            except Exception:
                pass

            if not extracted_json and last_candidate:
                extracted_json = last_candidate

            return extracted_json
        finally:
            await context.close()


if __name__ == "__main__":
    console.print("[green]✓ scrapers.py 딥 스크래핑 버전 문법 정상![/green]")
