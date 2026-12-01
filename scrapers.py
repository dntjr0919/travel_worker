from __future__ import annotations

import asyncio
import hashlib
import re
from urllib.parse import quote

import httpx
from playwright.async_api import async_playwright
from rich.console import Console

console = Console()


def clean_http_url(url: str | None) -> str | None:
    if not url or not isinstance(url, str):
        return None
    trimmed = url.strip()
    if trimmed.startswith("https://") or trimmed.startswith("http://"):
        return trimmed
    return None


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


async def scrape_naver_mobile(context, query: str, max_items: int = 15) -> list[dict]:
    page = await context.new_page()
    results: list[dict] = []
    try:
        url = f"https://naver.com{quote(query)}"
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
                    const id = m ? m[1] : '';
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
                        rating: rMatch ? rMatch[1] : '',
                        reviews: rvMatch ? rvMatch[1] : '',
                        source_url: `https://naver.com{id}/home`
                    });
                    if (items.length >= maxItems) break;
                }
                return items;
            }""",
            max_items,
        )
        results.extend(raw_items)
        console.print(f"[green]✓ 네이버 플레이스 수집:[/green] {len(results)}건")
    except Exception as exc:
        console.print(f"[yellow]! 네이버 수집 건너뜀 ({exc})[/yellow]")
    finally:
        await page.close()
    return results
async def scrape_diningcode(context, query: str, max_items: int = 15) -> list[dict]:
    page = await context.new_page()
    results: list[dict] = []
    try:
        url = f"https://diningcode.com{quote(query)}"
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
                    const rid = rm ? rm[1] : '';
                    if (rid && seen.has(rid)) continue;
                    const lines = (el.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
                    if (!lines.length) continue;
                    const rawName = lines[0].replace(/^\\d+\\.\\s*/, '').trim();
                    if (!rawName) continue;
                    if (rid) seen.add(rid);
                    const sm = (el.innerText || '').match(/([0-9]{2}점|[0-9]\\.[0-9])/);
                    items.push({
                        external_id: rid || rawName,
                        name: rawName,
                        score: sm ? sm[1] : '',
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
        console.print(f"[green]✓ 다이닝코드 수집:[/green] {len(results)}건")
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
    max_items: int = 15,
    headless: bool = False,
) -> list[dict]:
    kakao_base = fetch_kakao_places_via_server(client, base_url, trip_id, query)
    console.print(f"[green]✓ 서버 카카오 검색:[/green] {len(kakao_base)}건")

    async with async_playwright() as p:
        browser = await launch_available_browser(p, headless=headless)
        context = await browser.new_context(viewport={"width": 430, "height": 900}, locale="ko-KR")
        naver_items, dc_items = await asyncio.gather(
            scrape_naver_mobile(context, query, max_items=max_items),
            scrape_diningcode(context, query, max_items=max_items),
        )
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

        if key in merged:
            merged[key]["sources"].append("네이버")
            if note_str:
                merged[key]["notes"].append(note_str)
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
                "notes": [note_str] if note_str else [],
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
            }

    console.print("[dim]누락 좌표를 카카오 검색으로 보정 중...[/dim]")
    tokens = query.strip().split()
    region_hint = tokens[0] if tokens else ""

    final_candidates: list[dict] = []
    for item in merged.values():
        if item["latitude"] is None or item["longitude"] is None:
            matches = fetch_kakao_places_via_server(
                client, base_url, trip_id, f"{region_hint} {item['name']}".strip()
            )
            if matches:
                top = matches[0]
                item["latitude"] = top.get("latitude")
                item["longitude"] = top.get("longitude")
                item["address"] = item["address"] or top.get("address")
                item["category"] = item["category"] or top.get("category")
                if clean_http_url(top.get("map_url")):
                    item["map_url"] = clean_http_url(top.get("map_url"))

        uniq = list(dict.fromkeys(item["sources"]))
        badge = f"🔥 복수 추천({'+'.join(uniq)})" if len(uniq) >= 2 else f"출처: {uniq[0]}"
        memo_lines = [f"[{badge}] (검색어: {query})"] + item["notes"]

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

    final_candidates.sort(key=lambda x: ("🔥" not in (x["memo"] or ""), x["latitude"] is None))
    return final_candidates


if __name__ == "__main__":
    console.print("[green]✓ scrapers.py 문법 정상![/green]")
# === END OF scrapers.py ===


