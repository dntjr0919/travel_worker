from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import importlib
import json
import re
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
import zipfile

import httpx
import questionary
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

APP_VERSION = "v0.7.0"
GITHUB_REPO = "dntjr0919/travel_worker"
DEFAULT_SERVER_URL = "https://" + ".".join(["yws123", "duckdns", "org"])
GITHUB_RAW_HOST = ".".join(["raw", "githubusercontent", "com"])
GITHUB_API_HOST = ".".join(["api", "github", "com"])
DEFAULT_SCRAPER_RAW_URL = f"https://{GITHUB_RAW_HOST}/{GITHUB_REPO}/main/scrapers.py"

BASE_DIR = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
CONFIG_PATH = BASE_DIR / "config.json"

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def make_http_client(timeout: float = 15.0) -> httpx.Client:
    """Windows 프록시 간섭을 차단하고 IPv4 우선 통신하는 httpx 클라이언트를 생성한다."""
    transport = httpx.HTTPTransport(local_address="0.0.0.0", retries=1)
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
        transport=transport,
    )


def can_resolve_host(host: str, timeout: float = 1.5) -> bool:
    old_timeout = socket.getdefaulttimeout()
    try:
        socket.setdefaulttimeout(timeout)
        socket.gethostbyname(host)
        return True
    except Exception:
        return False
    finally:
        socket.setdefaulttimeout(old_timeout)


def copy_to_clipboard(text: str) -> bool:
    try:
        subprocess.run(["clip"], input=text.encode("utf-16le"), check=True)
        return True
    except Exception:
        return False


def read_from_clipboard() -> str:
    try:
        res = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-Clipboard -Raw",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        return res.stdout or ""
    except Exception:
        return ""
def parse_and_import_llm_text(client: httpx.Client, base_url: str, trip: dict, raw: str) -> None:
    if not raw or not raw.strip():
        console.print("[yellow]! 처리할 응답 텍스트가 비어 있습니다.[/yellow]")
        return

    cleaned = re.sub(r"\\([_\[\]{}~\-+*#!.])", r"\1", raw)
    cleaned = re.sub(r"```(?:json)?\s*|\s*```", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"([\}\]])\s*(?:\[\d+\])+", r"\1", cleaned)

    ver_idx = cleaned.rfind('{"version"')
    if ver_idx == -1:
        ver_idx = cleaned.find("{")
    start, end = ver_idx, cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        console.print("[red]! 응답 내용에서 JSON 객체({ ... })를 찾지 못했습니다.[/red]")
        return

    json_str = cleaned[start : end + 1]
    json_str = json_str.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    json_str = re.sub(r"[\x00-\x1f\x7f]", " ", json_str)
    try:
        parsed = json.loads(json_str)
    except json.JSONDecodeError as exc:
        console.print(f"[red]! JSON 파싱 실패 ({exc.msg}):[/red]\n{json_str[:300]}")
        return

    items = parsed.get("items") or []
    if not items:
        console.print("[yellow]! 등록할 일정(items)이 비어 있습니다.[/yellow]")
        return

    table = Table(title=f"AI 생성 일정 미리보기 ({len(items)}건)", expand=True)
    table.add_column("No", justify="right", width=3)
    table.add_column("날짜", width=10)
    table.add_column("시간", width=11)
    table.add_column("일정 제목", style="bold", ratio=2)
    table.add_column("장소", ratio=1)
    table.add_column("메모 요약", ratio=2)

    choices = []
    for idx, item in enumerate(items):
        d_str = str(item.get("date") or "-")
        s_time = str(item.get("start_time") or "")
        e_time = str(item.get("end_time") or "")
        time_range = f"{s_time}~{e_time}" if e_time else (s_time or "-")
        title = str(item.get("title") or "제목 없음")
        place = str(item.get("place_name") or "-")
        memo_short = str(item.get("memo") or "").replace("\n", " ")[:45]

        table.add_row(str(idx + 1), d_str, time_range, title, place, memo_short)
        choices.append(
            questionary.Choice(
                title=f"[{d_str} {time_range}] {title} ({place})",
                value=idx,
                checked=True,
            )
        )

    console.print(table)

    selected_indices = questionary.checkbox(
        "서버에 등록할 일정을 선택하세요 (스페이스바 선택/해제, 엔터 확정):",
        choices=choices,
    ).ask()

    if not selected_indices:
        console.print("[dim]일정 등록을 취소했습니다.[/dim]")
        return

    res = client.post(
        f"{base_url}/api/trips/{trip['id']}/external-llm-itinerary/import",
        json={
            "raw_json": json.dumps(parsed, ensure_ascii=False),
            "selected_indices": selected_indices,
        },
    )
    if res.status_code == 200:
        count = res.json().get("created_count", len(selected_indices))
        console.print(
            Panel(
                f"[bold green]✓ 선택한 {count}개 일정이 여행 계획에 등록되었습니다![/bold green]\n"
                f"웹 확인: {base_url}/trips/{trip['id']}",
                title="일정 등록 완료",
            )
        )
    else:
        console.print(f"[red]! 서버 등록 실패 ({res.status_code}):[/red] {res.text}")


def clean_and_import_clipboard_json(client: httpx.Client, base_url: str, trip: dict) -> None:
    raw = read_from_clipboard()
    if not raw.strip():
        console.print("[yellow]! 클립보드가 비어 있습니다. 외부 LLM의 응답을 먼저 복사(Ctrl+C)하세요.[/yellow]")
        return
    parse_and_import_llm_text(client, base_url, trip, raw)


def build_llm_prompt_text(client: httpx.Client, base_url: str, trip: dict) -> str | None:
    res = client.get(f"{base_url}/api/trips/{trip['id']}/place-candidates")
    if res.status_code != 200:
        console.print("[red]장소 후보 목록을 불러오지 못했습니다.[/red]")
        return None

    candidates = res.json()
    if not candidates:
        console.print("[yellow]저장된 장소 후보가 없습니다. 먼저 수집해서 후보를 올려주세요.[/yellow]")
        return None

    extra_req = questionary.text(
        "외부 LLM에 추가할 데이트/여행 조건 (없으면 엔터):",
        default="동선이 겹치지 않게 점심 -> 디저트 카페 -> 산책/놀거리 -> 저녁 순으로 짜주고, 휴무일 경고가 있는 곳은 피해줘.",
    ).ask()

    candidate_lines = []
    for idx, c in enumerate(candidates, 1):
        coord = f"({c['latitude']}, {c['longitude']})" if c.get("latitude") and c.get("longitude") else "좌표없음"
        memo_flat = (c.get("memo") or "").replace("\n", " | ")
        url = c.get("map_url") or ""
        candidate_lines.append(
            f"{idx}. {c['name']} | 카테고리: {c.get('category') or '기타'} | 주소: {c.get('address') or '-'} | 좌표: {coord} | 지도URL: {url} | 상세정보: {memo_flat}"
        )

    return "\n".join(
        [
            "아래 [저장된 장소 후보 목록]의 실제 위치 좌표와 영업시간·휴무일 정보를 우선 활용하여 최적의 데이트·여행 일정 JSON을 만들어 주세요.",
            f"여행 정보: 제목='{trip['title']}', 목적지='{trip.get('destination') or ''}', 기간='{trip['start_date']} ~ {trip['end_date']}'",
            f"추가 요청사항: {extra_req or '없음'}",
            "",
            "[저장된 장소 후보 목록]",
            *candidate_lines,
            "",
            "출력 규칙:",
            '- 설명이나 마크다운 코드 펜스 없이 {"version":1,"items":[...]} 형태의 순수 JSON 객체 하나만 출력하세요.',
            '- 각 항목은 date(YYYY-MM-DD), start_time(HH:MM), end_time(HH:MM), title(1~120자), memo(이동 팁/추천 메뉴 등), place_name(후보 상호명 그대로), place_url(후보의 지도URL 또는 빈 문자열) 키만 사용하세요.',
            "- 답변에 출처 각주 번호를 절대 넣지 마세요.",
        ]
    )


def generate_and_copy_llm_prompt(client: httpx.Client, base_url: str, trip: dict) -> None:
    prompt = build_llm_prompt_text(client, base_url, trip)
    if not prompt:
        return
    if copy_to_clipboard(prompt):
        console.print(
            Panel(
                "[bold green]✓ 코스 생성 프롬프트를 클립보드에 복사했습니다![/bold green]\n"
                "원하는 웹 LLM에 붙여넣기(Ctrl+V) 후 답변을 복사해 다음 메뉴로 등록하세요.",
                title="프롬프트 복사 완료",
            )
        )
    else:
        console.print(prompt)


def auto_run_web_llm_itinerary(client: httpx.Client, base_url: str, trip: dict, scrapers_mod) -> None:
    prompt = build_llm_prompt_text(client, base_url, trip)
    if not prompt:
        return

    presets = scrapers_mod.WEB_LLM_PRESETS
    llm_key = questionary.select(
        "자동 질의할 웹 LLM 플랫폼을 선택하세요 (최초 1회 로그인 시 세션 유지):",
        choices=[
            questionary.Choice("1. Perplexity (임시채팅 / 빠름)", value="perplexity"),
            questionary.Choice("2. ChatGPT (임시채팅)", value="chatgpt"),
            questionary.Choice("3. Google Gemini (임시채팅)", value="gemini"),
            questionary.Choice("4. Claude (임시채팅)", value="claude"),
            questionary.Choice("5. Grok (임시채팅)", value="grok"),
            questionary.Choice("6. Custom URL 직접 입력", value="custom"),
        ],
    ).ask()

    if not llm_key:
        return

    if llm_key == "custom":
        target_url = questionary.text("웹 LLM 주소를 입력하세요 (https:// 포함):").ask()
        if not target_url or not target_url.strip().startswith("http"):
            console.print("[red]! 올바른 URL을 입력해야 합니다.[/red]")
            return
        target_url = target_url.strip()
    else:
        _, target_url = presets[llm_key]

    profile_dir = str(BASE_DIR / ".llm_browser_profile")
    try:
        raw_response = asyncio.run(
            scrapers_mod.ask_web_llm_for_itinerary(
                prompt=prompt,
                target_url=target_url,
                profile_dir=profile_dir,
            )
        )
        parse_and_import_llm_text(client, base_url, trip, raw_response)
    except Exception as exc:
        console.print(f"[red]! 웹 LLM 자동 실행 중 오류 ({exc})[/red]")
        console.print("[dim]참고: 브라우저에서 답변이 생성되었다면 직접 복사(Ctrl+C) 후 7번 메뉴로 바로 등록할 수 있습니다.[/dim]")
def _preview_and_import_route_items(
    client: httpx.Client,
    base_url: str,
    trip: dict,
    built_items: list[dict],
    place_seq: list[dict],
    legs: list[dict],
    max_end_dt: datetime | None,
) -> None:
    table = Table(title=f"혼합 교통수단 길찾기 반영 일정 미리보기 ({len(built_items)}건)", expand=True)
    table.add_column("순서", justify="right", width=4)
    table.add_column("날짜/시간", width=18)
    table.add_column("장소명", style="bold", ratio=1)
    table.add_column("이동 경로 및 메모 요약", ratio=3)

    choices = []
    for idx, it in enumerate(built_items):
        item_dt_str = f"{it['date']} {it['start_time']}"
        is_overflow = False
        if max_end_dt:
            try:
                cur_item_dt = datetime.strptime(item_dt_str, "%Y-%m-%d %H:%M")
                if cur_item_dt > max_end_dt:
                    is_overflow = True
            except ValueError:
                pass

        warn_tag = "⚠️ [기간초과] " if is_overflow else ""
        leg = it.get("_leg")
        if leg:
            leg_summary = leg.get("summary") or ""
            route_url = leg.get("route_url") or ""
            if route_url:
                cell_summary = f"{warn_tag}{leg_summary} [link={route_url}][지도 열기][/link]"
            else:
                cell_summary = f"{warn_tag}{leg_summary}"
        else:
            orig_memo = (place_seq[idx].get("memo") or "").replace("\n", " | ")[:60]
            cell_summary = f"{warn_tag}{orig_memo or '첫 방문 장소'}"

        table.add_row(str(idx + 1), f"{it['date']} {it['start_time']}~{it['end_time']}", it["title"], cell_summary)

        choices.append(
            questionary.Choice(
                title=f"{warn_tag}[{it['date']} {it['start_time']}~{it['end_time']}] {it['title']}",
                value=idx,
                checked=(not is_overflow),
            )
        )

    console.print(table)

    if any(leg.get("route_url") for leg in legs):
        console.print("\n[bold cyan]구간별 길찾기 전체 URL (복사용):[/bold cyan]")
        for idx, leg in enumerate(legs):
            route_url = leg.get("route_url")
            if not route_url:
                continue
            o_name = leg.get("_origin_name") or (place_seq[idx]["name"] if idx < len(place_seq) else "출발")
            d_name = leg.get("_dest_name") or (place_seq[idx + 1]["name"] if idx + 1 < len(place_seq) else "도착")
            console.print(f"[dim]구간 {idx + 1} ({o_name} → {d_name}):[/dim]")
            console.print(route_url, soft_wrap=True, overflow="ignore", no_wrap=True)

    selected_indices = questionary.checkbox(
        "서버에 등록할 일정을 선택하세요 (기간 초과 항목은 자동 해제됨, 스페이스바 선택 / 엔터 확정):",
        choices=choices,
    ).ask()

    if not selected_indices:
        console.print("[dim]등록을 취소했습니다.[/dim]")
        return

    clean_items = [{k: v for k, v in it.items() if not k.startswith("_")} for it in built_items]
    payload_doc = {"version": 1, "items": clean_items}
    imp_res = client.post(
        f"{base_url}/api/trips/{trip['id']}/external-llm-itinerary/import",
        json={
            "raw_json": json.dumps(payload_doc, ensure_ascii=False),
            "selected_indices": selected_indices,
        },
    )
    if imp_res.status_code == 200:
        count = imp_res.json().get("created_count", len(selected_indices))
        console.print(
            Panel(
                f"[bold green]✓ 선택한 {count}개 일정이 여행 계획에 등록되었습니다![/bold green]\n"
                f"웹 확인: {base_url}/trips/{trip['id']}",
                title="동선 일정 등록 완료",
            )
        )
    else:
        console.print(f"[red]! 서버 등록 실패 ({imp_res.status_code}):[/red] {imp_res.text}")


def _build_day_items_and_legs(
    places: list[dict],
    target_date: str,
    start_time_str: str,
    legs: list[dict],
) -> tuple[list[dict], list[dict]]:
    cur_dt = datetime.strptime(f"{target_date.strip()} {start_time_str.strip()}", "%Y-%m-%d %H:%M")
    built_items: list[dict] = []
    annotated_legs: list[dict] = []

    for idx, place in enumerate(places):
        cat = (place.get("category") or "").lower()
        stay_min = 60 if any(k in cat for k in ("카페", "cafe", "디저트", "bakery")) else 90
        end_dt = cur_dt + timedelta(minutes=stay_min)

        memo_parts = []
        leg_for_item = None
        if idx > 0 and idx - 1 < len(legs):
            leg = legs[idx - 1]
            leg_for_item = leg
            memo_parts.append(f"[이전 장소에서 이동] {leg['summary']}")
            if leg.get("route_url"):
                memo_parts.append(f"길찾기: {leg['route_url']}")

        orig_memo = (place.get("memo") or "").strip()
        if orig_memo:
            memo_parts.append(orig_memo)

        built_items.append(
            {
                "date": target_date.strip(),
                "start_time": cur_dt.strftime("%H:%M"),
                "end_time": end_dt.strftime("%H:%M"),
                "title": place["name"][:120],
                "memo": "\n".join(memo_parts)[:2000],
                "place_name": place["name"][:200],
                "place_url": place.get("map_url") or "",
                "_leg": leg_for_item,
            }
        )

        if idx < len(legs):
            leg_copy = {
                **legs[idx],
                "_origin_name": places[idx]["name"],
                "_dest_name": places[idx + 1]["name"],
            }
            annotated_legs.append(leg_copy)
            move_min = legs[idx]["duration_min"]
            rounded_move = ((move_min + 4) // 5) * 5
            cur_dt = end_dt + timedelta(minutes=max(5, rounded_move))

    return built_items, annotated_legs


def build_route_itinerary_from_candidates(
    client: httpx.Client,
    base_url: str,
    trip: dict,
    scrapers_mod,
) -> None:
    res = client.get(f"{base_url}/api/trips/{trip['id']}/place-candidates")
    if res.status_code != 200:
        console.print("[red]장소 후보 목록을 불러오지 못했습니다.[/red]")
        return

    candidates = res.json()
    if len(candidates) < 2:
        console.print("[yellow]동선을 짜려면 저장된 장소 후보가 최소 2개 이상 필요합니다.[/yellow]")
        return

    is_domestic = (trip.get("timezone") or "Asia/Seoul") == "Asia/Seoul"
    engine_label = "네이버지도 (국내)" if is_domestic else "Google Maps (해외)"
    console.print(f"[dim]감지된 길찾기 엔진: {engine_label}[/dim]")

    plan_mode = questionary.select(
        "동선 생성 방식을 선택하세요:",
        choices=[
            questionary.Choice("✨ 권역별 자동 일자 배정 + 숙소 거점 최적 동선 추천 (TSP)", value="auto"),
            questionary.Choice("🗺️ 수동으로 방문 순서 직접 선택", value="manual"),
        ],
    ).ask()
    if not plan_mode:
        return

    optimizer = load_route_optimizer_module()

    if plan_mode == "auto":
        anchor_choices = [questionary.Choice("거점 숙소 없음 (첫 장소 기준)", value=None)] + [
            questionary.Choice(
                title=f"{c['name']} ({c.get('category') or '기타'})",
                value=c,
            )
            for c in candidates
        ]
        anchor = questionary.select("출발/복귀 거점(숙소)을 선택하세요:", choices=anchor_choices).ask()
        non_anchor = [c for c in candidates if not anchor or c["id"] != anchor["id"]]
        if not non_anchor:
            console.print("[yellow]거점 외 방문할 장소 후보가 없습니다.[/yellow]")
            return

        default_days = 1
        try:
            s_d = datetime.strptime(str(trip.get("start_date") or "")[:10], "%Y-%m-%d")
            e_d = datetime.strptime(str(trip.get("end_date") or "")[:10], "%Y-%m-%d")
            default_days = max(1, (e_d - s_d).days + 1)
        except ValueError:
            pass

        days_str = questionary.text("분할할 여행 일수(N일):", default=str(default_days)).ask()
        num_days = max(1, int(days_str or default_days)) if str(days_str or "").isdigit() else default_days
        base_date_str = questionary.text("1일차 시작 날짜 (YYYY-MM-DD):", default=str(trip.get("start_date") or "")).ask()
        start_time_str = questionary.text("매일 첫 장소 출발 시각 (HH:MM):", default="10:00").ask()
        mode_choice = questionary.select(
            "기본 이동 수단:",
            choices=[
                questionary.Choice("🚌 대중교통", value="transit"),
                questionary.Choice("🚶 도보", value="walk"),
                questionary.Choice("🚗 자동차", value="car"),
            ],
        ).ask()
        if not base_date_str or not start_time_str or not mode_choice:
            return
        headless = questionary.confirm("길찾기 브라우저 창을 숨기고(Headless) 실행할까요?", default=True).ask()

        clustered = optimizer.cluster_places_by_region(non_anchor, num_days=num_days)
        try:
            base_dt = datetime.strptime(base_date_str.strip()[:10], "%Y-%m-%d")
        except ValueError:
            console.print("[red]! 날짜 형식이 올바르지 않습니다.[/red]")
            return

        all_items: list[dict] = []
        all_places: list[dict] = []
        all_legs: list[dict] = []
        for day_idx, day_places in enumerate(clustered["days"]):
            if not day_places:
                continue
            ordered = optimizer.optimize_day_route_2opt(day_places, anchor=anchor)
            seq = ([anchor] + ordered) if anchor else ordered
            day_date_str = (base_dt + timedelta(days=day_idx)).strftime("%Y-%m-%d")
            legs = asyncio.run(
                optimizer.resolve_legs_with_cache(
                    seq,
                    leg_modes=mode_choice,
                    is_domestic=is_domestic,
                    headless=bool(headless),
                )
            )
            day_items, day_legs = _build_day_items_and_legs(seq, day_date_str, start_time_str, legs)
            all_items.extend(day_items)
            all_places.extend(seq)
            all_legs.extend(day_legs)

        if not all_items:
            console.print("[yellow]생성된 일정이 없습니다.[/yellow]")
            return

        max_end_str = f"{str(trip.get('end_date') or base_date_str)[:10]} 23:59"
        try:
            max_end_dt = datetime.strptime(max_end_str, "%Y-%m-%d %H:%M")
        except ValueError:
            max_end_dt = None

        _preview_and_import_route_items(client, base_url, trip, all_items, all_places, all_legs, max_end_dt)
        return

    selected_places: list[dict] = []
    remaining = list(candidates)

    while remaining:
        step = len(selected_places) + 1
        choices = [
            questionary.Choice(
                title=f"{c['name']} ({c.get('category') or '기타'} | {c.get('address') or '주소 미확인'})",
                value=c,
            )
            for c in remaining
        ]
        if len(selected_places) >= 2:
            choices.insert(0, questionary.Choice(title="✅ [순서 선택 완료 - 길찾기 계산 시작]", value="__DONE__"))

        picked = questionary.select(
            f"{step}번째로 방문할 장소를 선택하세요 (현재 {len(selected_places)}곳 선택됨):",
            choices=choices,
        ).ask()

        if not picked or picked == "__DONE__" or not isinstance(picked, dict):
            break
        selected_places.append(picked)
        remaining = [c for c in remaining if c["id"] != picked["id"]]

    if len(selected_places) < 2:
        console.print("[dim]최소 2곳 이상 선택해야 합니다.[/dim]")
        return

    target_date = questionary.text("일정 날짜 (YYYY-MM-DD):", default=str(trip.get("start_date") or "")).ask()
    start_time_str = questionary.text("첫 장소 도착(시작) 시각 (HH:MM):", default="12:00").ask()

    mode_choice = questionary.select(
        "교통수단 적용 방식을 선택하세요:",
        choices=[
            questionary.Choice("🔀 구간별로 각각 다르게 혼합 선택 (예: 대중교통 + 도보)", value="mixed"),
            questionary.Choice("🚌 전 구간 대중교통 통일", value="transit"),
            questionary.Choice("🚗 전 구간 자동차 통일", value="car"),
            questionary.Choice("🚶 전 구간 도보 통일", value="walk"),
        ],
    ).ask()

    if not target_date or not start_time_str or not mode_choice:
        return

    leg_count = len(selected_places) - 1
    leg_modes: list[str] = []
    if mode_choice == "mixed":
        for i in range(leg_count):
            o_name = selected_places[i]["name"]
            d_name = selected_places[i + 1]["name"]
            m = questionary.select(
                f"구간 {i + 1} ({o_name} → {d_name}) 이동 수단:",
                choices=[
                    questionary.Choice("🚌 대중교통", value="transit"),
                    questionary.Choice("🚶 도보", value="walk"),
                    questionary.Choice("🚗 자동차", value="car"),
                ],
            ).ask()
            leg_modes.append(m or "transit")
    else:
        leg_modes = [mode_choice] * leg_count

    headless = questionary.confirm("길찾기 브라우저 창을 숨기고(Headless) 실행할까요?", default=True).ask()

    legs = asyncio.run(
        optimizer.resolve_legs_with_cache(
            selected_places,
            leg_modes=leg_modes,
            is_domestic=is_domestic,
            headless=bool(headless),
        )
    )

    try:
        built_items, annotated_legs = _build_day_items_and_legs(
            selected_places, target_date, start_time_str, legs
        )
    except ValueError:
        console.print("[red]! 날짜 또는 시각 형식이 올바르지 않습니다.[/red]")
        return

    max_end_str = f"{str(trip.get('end_date') or target_date)[:10]} 23:59"
    try:
        max_end_dt = datetime.strptime(max_end_str, "%Y-%m-%d %H:%M")
    except ValueError:
        max_end_dt = None

    _preview_and_import_route_items(
        client, base_url, trip, built_items, selected_places, annotated_legs, max_end_dt
    )
def load_config() -> dict:
    defaults = {
        "base_url": DEFAULT_SERVER_URL,
        "session_cookie": "",
        "scraper_raw_url": DEFAULT_SCRAPER_RAW_URL,
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if not saved.get("scraper_raw_url") or GITHUB_RAW_HOST not in saved["scraper_raw_url"]:
                saved["scraper_raw_url"] = DEFAULT_SCRAPER_RAW_URL
            if not saved.get("base_url") or saved["base_url"].rstrip("/") == "https://duckdns.org":
                saved["base_url"] = DEFAULT_SERVER_URL
            return {**defaults, **saved}
        except Exception:
            pass
    return defaults


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def check_and_auto_update_release() -> None:
    if not getattr(sys, "frozen", False):
        return
    if not can_resolve_host(GITHUB_API_HOST):
        return

    url = f"https://{GITHUB_API_HOST}/repos/{GITHUB_REPO}/releases/latest"
    try:
        with make_http_client(timeout=4.0) as client:
            res = client.get(url, headers={"Accept": "application/vnd.github+json"})
            if res.status_code != 200:
                return
            data = res.json()
            latest_tag = (data.get("tag_name") or "").strip()
            if not latest_tag or latest_tag == APP_VERSION:
                return

            zip_url = ""
            for asset in data.get("assets") or []:
                name = asset.get("name") or ""
                if name.endswith("-win64.zip"):
                    zip_url = asset.get("browser_download_url") or ""
                    break

            if not zip_url:
                return

            console.print(
                Panel(
                    f"새 버전 [bold yellow]{latest_tag}[/bold yellow] 이(가) 출시되었습니다! (현재: {APP_VERSION})",
                    title="업데이트 발견",
                    border_style="yellow",
                )
            )
            if not questionary.confirm("지금 자동으로 다운로드하여 업데이트 후 재시작할까요?", default=True).ask():
                return

            console.print("[cyan]최신 버전 다운로드 및 압축 해제 중...[/cyan]")
            tmp_dir = Path(tempfile.mkdtemp(prefix="tw_update_"))
            zip_path = tmp_dir / "update.zip"

            with client.stream("GET", zip_url, timeout=60.0) as r:
                r.raise_for_status()
                with zip_path.open("wb") as f:
                    for chunk in r.iter_bytes(chunk_size=8192):
                        f.write(chunk)

            extract_dir = tmp_dir / "extracted"
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            bat_path = tmp_dir / "apply_update.bat"
            exe_path = BASE_DIR / "travel_worker.exe"
            bat_content = f"""@echo off
chcp 65001 >nul
echo 업데이트를 적용하는 중입니다. 잠시만 기다려주세요...
timeout /t 2 /nobreak >nul
xcopy /E /Y /I "{extract_dir}\\*" "{BASE_DIR}\\" >nul
start "" "{exe_path}"
del "%~f0"
"""
            bat_path.write_text(bat_content, encoding="utf-8")
            console.print("[green]✓ 업데이트 준비 완료! 앱을 재시작합니다...[/green]")
            subprocess.Popen(["cmd", "/c", str(bat_path)], creationflags=subprocess.CREATE_NEW_CONSOLE)
            sys.exit(0)
    except Exception as exc:
        console.print(f"[dim]! 업데이트 확인 건너뜀 ({exc})[/dim]")


def update_scrapers_if_configured(cfg: dict) -> None:
    if not can_resolve_host(GITHUB_RAW_HOST):
        return
    raw_url = (cfg.get("scraper_raw_url") or DEFAULT_SCRAPER_RAW_URL).strip()
    if not raw_url:
        return
    base_raw_url = raw_url.rsplit("/", 1)[0]
    patch_targets = [
        ("scrapers.py", raw_url, "def collect_and_merge_domestic"),
        ("maps_url.py", f"{base_raw_url}/maps_url.py", "def build_google_maps_dir_url"),
        ("local_cache.py", f"{base_raw_url}/local_cache.py", "def init_db"),
        ("link_importer.py", f"{base_raw_url}/link_importer.py", "def extract_place_names_from_media_text"),
        ("voucher_parser.py", f"{base_raw_url}/voucher_parser.py", "def parse_voucher_text"),
        ("route_optimizer.py", f"{base_raw_url}/route_optimizer.py", "def optimize_day_route_2opt"),
        ("preflight_checker.py", f"{base_raw_url}/preflight_checker.py", "def run_preflight_check"),
        ("guide_exporter.py", f"{base_raw_url}/guide_exporter.py", "def build_offline_guide_html"),
    ]
    try:
        with make_http_client(timeout=4.0) as client:
            for filename, target_url, marker in patch_targets:
                res = client.get(target_url)
                if res.status_code == 200 and marker in res.text:
                    local_file = BASE_DIR / filename
                    if not local_file.exists() or local_file.read_text(encoding="utf-8") != res.text:
                        local_file.write_text(res.text, encoding="utf-8")
                        console.print(f"[green]✓ 최신 {filename} 자동 패치 완료![/green]")
    except Exception:
        pass


def create_authenticated_client(cfg: dict) -> tuple[httpx.Client, dict]:
    base_url = (cfg.get("base_url") or DEFAULT_SERVER_URL).rstrip("/")
    client = make_http_client(timeout=15.0)

    if cfg.get("session_cookie"):
        client.cookies.set("session", cfg["session_cookie"])
        try:
            me_res = client.get(f"{base_url}/api/auth/me")
            if me_res.status_code == 200:
                return client, me_res.json()
        except Exception as exc:
            console.print(f"[yellow]! 기존 세션 확인 실패 ({exc})[/yellow]")

    console.print("\n[bold cyan]🔐 Travel Planner 로그인이 필요합니다.[/bold cyan]")
    entered_url = questionary.text("서버 주소:", default=base_url).ask()
    if not entered_url:
        sys.exit(0)
    base_url = entered_url.rstrip("/")

    email = questionary.text("이메일:").ask()
    password = questionary.password("비밀번호:").ask()
    if not email or not password:
        sys.exit(0)

    login_res = client.post(
        f"{base_url}/api/auth/login",
        json={"email": email.strip(), "password": password},
    )
    if login_res.status_code != 200:
        console.print(f"[bold red]로그인 실패 ({login_res.status_code}):[/bold red] {login_res.text}")
        sys.exit(1)

    cfg["base_url"] = base_url
    cfg["session_cookie"] = client.cookies.get("session") or ""
    save_config(cfg)
    return client, login_res.json()
def select_trip(client: httpx.Client, base_url: str) -> dict | None:
    res = client.get(f"{base_url}/api/trips")
    if res.status_code != 200:
        console.print("[red]여행 목록을 불러오지 못했습니다.[/red]")
        return None

    trips = [t for t in res.json() if t.get("my_role") in ("owner", "editor")]
    if not trips:
        console.print("[yellow]편집 권한이 있는 여행이 없습니다. 웹에서 먼저 여행을 만드세요.[/yellow]")
        return None

    choices = [
        questionary.Choice(
            title=f"{t['title']} ({t.get('destination') or '미정'} | {t['start_date']}~{t['end_date']})",
            value=t,
        )
        for t in trips
    ]
    return questionary.select("대상 데이트/여행 계획을 선택하세요:", choices=choices).ask()


def preview_and_upload(
    client: httpx.Client,
    base_url: str,
    trip: dict,
    candidates: list[dict],
) -> None:
    if not candidates:
        console.print("[yellow]수집된 장소 후보가 없습니다.[/yellow]")
        return

    trip_id = trip["id"]
    table = Table(title=f"딥 스크래핑 정제 결과 ({len(candidates)}건)", expand=True)
    table.add_column("번호", justify="right", width=4)
    table.add_column("장소명", style="bold", ratio=2)
    table.add_column("카테고리", width=10)
    table.add_column("영업시간·휴무일·평점 요약", ratio=3)
    table.add_column("바로보기", justify="center", width=11)

    for idx, c in enumerate(candidates, 1):
        first_memo = (c.get("memo") or "").replace("\n", " | ")[:75]
        link_parts = []
        if c.get("map_url"):
            link_parts.append(f"[bold cyan][link={c['map_url']}]지도[/link][/bold cyan]")
        if c.get("source_url"):
            link_parts.append(f"[bold green][link={c['source_url']}]상세[/link][/bold green]")
        link_cell = " · ".join(link_parts) if link_parts else "-"

        table.add_row(str(idx), c["name"], c.get("category") or "-", first_memo, link_cell)

    console.print(table)

    selected = questionary.checkbox(
        "서버 [장소 후보 보관함]에 업로드할 항목을 선택하세요 (휴무일 주의 항목은 기본 해제됨):",
        choices=[
            questionary.Choice(
                title=f"{c['name']} ({c.get('address') or '주소 미확인'}) {'[⚠️휴무주의]' if '⚠️' in (c.get('memo') or '') else ''}",
                value=c,
                checked=("⚠️" not in (c.get("memo") or "")),
            )
            for c in candidates
        ],
    ).ask()

    if not selected:
        console.print("[dim]업로드를 취소했습니다.[/dim]")
        return

    added, skipped, failed = 0, 0, 0
    for item in selected:
        res = client.post(f"{base_url}/api/trips/{trip_id}/place-candidates", json=item)
        if res.status_code == 201:
            added += 1
        elif res.status_code == 409:
            skipped += 1
        else:
            failed += 1
            console.print(f"[red]! 업로드 오류 ({item['name']}): {res.text}[/red]")

    console.print(
        Panel(
            f"[bold green]신규 저장: {added}건[/bold green] | "
            f"[yellow]중복 건너뜀: {skipped}건[/yellow] | "
            f"[red]실패: {failed}건[/red]\n"
            f"웹 확인: {base_url}/trips/{trip_id}",
            title="업로드 완료",
        )
    )

    if questionary.confirm("방금 올린 후보들을 포함해 외부 LLM용 코스 프롬프트를 바로 복사할까요?", default=True).ask():
        generate_and_copy_llm_prompt(client, base_url, trip)


def load_scrapers_module():
    import scrapers
    importlib.reload(scrapers)
    return scrapers


def load_link_importer_module():
    import link_importer
    importlib.reload(link_importer)
    return link_importer


def load_voucher_parser_module():
    import voucher_parser
    importlib.reload(voucher_parser)
    return voucher_parser


def load_route_optimizer_module():
    import route_optimizer
    importlib.reload(route_optimizer)
    return route_optimizer


def load_preflight_checker_module():
    import preflight_checker
    importlib.reload(preflight_checker)
    return preflight_checker


def load_guide_exporter_module():
    import guide_exporter
    importlib.reload(guide_exporter)
    return guide_exporter


def import_from_map_list_or_media(client: httpx.Client, base_url: str, trip: dict) -> None:
    importer = load_link_importer_module()
    mode = questionary.select(
        "가져올 외부 링크 유형을 선택하세요:",
        choices=[
            questionary.Choice("🗺️ Google Maps 공유 리스트 / 네이버지도 즐겨찾기 URL", value="map_list"),
            questionary.Choice("🎬 유튜브 여행 영상 / 블로그 URL (여러 개 입력 가능)", value="media"),
        ],
    ).ask()
    if not mode:
        return

    if mode == "map_list":
        list_url = questionary.text("공유 리스트 또는 즐겨찾기 폴더 URL을 입력하세요:").ask()
        if not list_url or not list_url.strip():
            return
        headless = questionary.confirm("브라우저 창을 숨기고(Headless) 실행할까요?", default=False).ask()
        console.print("[cyan]▶ 지도 즐겨찾기 리스트 수집 중...[/cyan]")
        candidates = asyncio.run(
            importer.scrape_map_list_places(list_url.strip(), headless=bool(headless))
        )
        preview_and_upload(client, base_url, trip, candidates)
        return

    raw_urls = questionary.text(
        "유튜브 또는 블로그 URL을 쉼표(,)나 줄바꿈으로 구분해 입력하세요:"
    ).ask()
    if not raw_urls or not raw_urls.strip():
        return
    urls = [u.strip() for u in re.split(r"[\s,]+", raw_urls.strip()) if u.strip()]
    is_domestic = (trip.get("timezone") or "Asia/Seoul") == "Asia/Seoul"
    scope = "domestic" if is_domestic else "international"
    region_hint = questionary.text(
        "좌표 매칭 정확도를 높일 지역명 힌트 (예: 오사카, 성수동, 없으면 엔터):",
        default=str(trip.get("destination") or ""),
    ).ask() or ""
    headless = questionary.confirm("브라우저 폴백 시 창을 숨기고(Headless) 실행할까요?", default=True).ask()
    console.print(f"[cyan]▶ {len(urls)}개 링크에서 장소 후보 추출 및 좌표 매칭 중...[/cyan]")
    candidates = asyncio.run(
        importer.import_places_from_media_urls(
            urls,
            client=client,
            base_url=base_url,
            trip_id=trip["id"],
            scope=scope,
            region_hint=region_hint.strip(),
            headless=bool(headless),
        )
    )
    preview_and_upload(client, base_url, trip, candidates)


def import_from_voucher_file(client: httpx.Client, base_url: str, trip: dict) -> None:
    parser = load_voucher_parser_module()
    raw_path = questionary.text("로컬 예약 바우처 파일 경로 (.pdf / .txt)를 입력하세요:").ask()
    if not raw_path or not raw_path.strip():
        return
    cleaned_path = raw_path.strip().strip('"').strip("'")
    try:
        parsed = parser.parse_voucher_file(cleaned_path)
    except Exception as exc:
        console.print(f"[red]! 바우처 파싱 실패:[/red] {exc}")
        return

    console.print(
        Panel(
            f"유형: [bold]{parsed['voucher_type']}[/bold]\n"
            f"고정 일정 추출: [bold]{len(parsed['itinerary_items'])}건[/bold]\n"
            f"숙소 거점 후보: [bold]{parsed['place_candidate']['name'] if parsed.get('place_candidate') else '없음'}[/bold]",
            title="바우처 파싱 결과",
        )
    )

    candidate = parsed.get("place_candidate")
    if candidate and questionary.confirm("숙소 거점 후보를 [장소 후보 보관함]에 등록할까요?", default=True).ask():
        payload = {k: v for k, v in candidate.items() if k != "is_base_accommodation"}
        res = client.post(f"{base_url}/api/trips/{trip['id']}/place-candidates", json=payload)
        if res.status_code == 201:
            console.print(f"[green]✓ 숙소 거점 후보 '{candidate['name']}' 등록 완료![/green]")
        elif res.status_code == 409:
            console.print(f"[yellow]! 이미 등록된 숙소 후보입니다: {candidate['name']}[/yellow]")
        else:
            console.print(f"[red]! 숙소 후보 등록 실패 ({res.status_code}):[/red] {res.text}")

    items = parsed.get("itinerary_items") or []
    if items and questionary.confirm(f"추출된 고정 일정 {len(items)}건을 여행 일정에 바로 등록할까요?", default=True).ask():
        res = client.post(
            f"{base_url}/api/trips/{trip['id']}/external-llm-itinerary/import",
            json={
                "raw_json": json.dumps({"version": 1, "items": items}, ensure_ascii=False),
                "selected_indices": list(range(len(items))),
            },
        )
        if res.status_code == 200:
            console.print(f"[green]✓ 고정 일정 {res.json().get('created_count', len(items))}건 등록 완료![/green]")
        else:
            console.print(f"[red]! 고정 일정 등록 실패 ({res.status_code}):[/red] {res.text}")


def run_preflight_check_cli(client: httpx.Client, base_url: str, trip: dict) -> None:
    checker = load_preflight_checker_module()
    items = checker.fetch_trip_itinerary(client, base_url, trip["id"])
    if not items:
        console.print("[yellow]검증할 등록 일정이 없습니다.[/yellow]")
        return

    cand_res = client.get(f"{base_url}/api/trips/{trip['id']}/place-candidates")
    candidates = cand_res.json() if cand_res.status_code == 200 else []
    headless = questionary.confirm("영업시간 스크래핑 시 브라우저 창을 숨기고(Headless) 실행할까요?", default=True).ask()

    console.print(f"[cyan]▶ 전체 {len(items)}개 일정에 대한 출발 전 정밀 검증 시작...[/cyan]")
    report = asyncio.run(
        checker.run_preflight_check(
            items,
            candidates=candidates,
            headless=bool(headless),
        )
    )

    table = Table(
        title=f"출발 전 일정 검증 리포트 (전체 {report['total_checked']}건 | 경고 {report['warning_count']}건)",
        expand=True,
    )
    table.add_column("날짜/시간", width=18)
    table.add_column("일정명", style="bold", ratio=1)
    table.add_column("검증 결과", ratio=2)

    updates: list[dict] = []
    for entry in report["entries"]:
        it = entry["item"]
        conflicts = entry["conflicts"]
        dt_label = f"{it.get('date', '')} {it.get('start_time', '')}~{it.get('end_time', '')}"
        if not conflicts:
            table.add_row(dt_label, str(it.get("title") or ""), "[green]✓ 이상 없음[/green]")
        else:
            msg = "\n".join(f"{c['tag']} {c['message']}" for c in conflicts)
            table.add_row(dt_label, str(it.get("title") or ""), f"[yellow]{msg}[/yellow]")
            if it.get("id"):
                warn_memo = "\n".join(f"{c['tag']} {c['message']}" for c in conflicts)
                merged_memo = f"{(it.get('memo') or '').strip()}\n{warn_memo}".strip()[:2000]
                updates.append({"id": it["id"], "memo": merged_memo})

    console.print(table)

    if updates and questionary.confirm("경고 항목의 메모를 서버 일정에 반영(업데이트)할까요?", default=False).ask():
        res = checker.apply_warning_updates(client, base_url, trip["id"], updates)
        console.print(
            f"[green]✓ 반영 완료: {res['updated']}건[/green] | [yellow]미지원/실패: {res['failed']}건[/yellow]"
        )


def export_offline_guide_cli(client: httpx.Client, base_url: str, trip: dict) -> None:
    checker = load_preflight_checker_module()
    exporter = load_guide_exporter_module()

    items = checker.fetch_trip_itinerary(client, base_url, trip["id"])
    cand_res = client.get(f"{base_url}/api/trips/{trip['id']}/place-candidates")
    candidates = cand_res.json() if cand_res.status_code == 200 else []

    out_path = exporter.export_offline_guide(trip, items, candidates=candidates, output_dir=BASE_DIR)
    console.print(
        Panel(
            f"[bold green]✓ 오프라인 비상 가이드북 생성 완료![/bold green]\n"
            f"파일 위치: {out_path}\n"
            "브라우저로 열어 바로 인쇄(Ctrl+P)하면 PDF로도 저장할 수 있습니다.",
            title="가이드북 내보내기 완료",
        )
    )


def main() -> None:
    console.print(Panel.fit(f"[bold teal]Travel Planner 수집 워커 ({APP_VERSION})[/bold teal]"))
    cfg = load_config()

    threading.Thread(target=update_scrapers_if_configured, args=(cfg,), daemon=True).start()
    check_and_auto_update_release()

    client, user = create_authenticated_client(cfg)
    base_url = cfg["base_url"]
    console.print(f"접속 계정: [bold]{user['display_name']}[/bold] ({user['email']})\n")

    while True:
        action = questionary.select(
            "원하는 작업을 선택하세요:",
            choices=[
                "1. 데이트 코스 멀티 키워드 한방 수집 + 딥 스크래핑",
                "2. 단일 키워드 직접 검색 수집 + 딥 스크래핑",
                "3. 네이버 블로그 '내돈내산' 고빈도 핫플 역추적 수집",
                "4. 저장된 후보로 다중 수단(도보·대중교통·차량) 길찾기 일정 자동 생성",
                "5. 🤖 원클릭 AI 일정 자동 생성 (Claude·Gemini·ChatGPT·Perplexity·Grok·Custom)",
                "6. 저장된 후보들로 외부 LLM 프롬프트만 클립보드 복사",
                "7. 클립보드 외부 LLM JSON 정화 및 서버 일정 바로 등록",
                "8. 🗺️ 지도 즐겨찾기 리스트 / 유튜브·블로그 URL 일괄 수집",
                "9. 🎫 예약 바우처(PDF/텍스트) 파싱 및 숙소 거점·고정 일정 등록",
                "10. 🔍 출발 전 일정 정밀 검증 (영업시간·휴무일·브레이크타임)",
                "11. 📖 오프라인 비상 가이드북 HTML 내보내기 (택시 카드·예약번호 포함)",
                "12. 계정 변경 / 로그아웃",
                "13. 종료",
            ],
        ).ask()

        if not action or action.startswith("13."):
            console.print("[dim]워커를 종료합니다.[/dim]")
            break

        if action.startswith("12."):
            cfg["session_cookie"] = ""
            save_config(cfg)
            client, user = create_authenticated_client(cfg)
            base_url = cfg["base_url"]
            continue

        trip = select_trip(client, base_url)
        if not trip:
            continue

        if action.startswith("6."):
            generate_and_copy_llm_prompt(client, base_url, trip)
            continue

        if action.startswith("7."):
            clean_and_import_clipboard_json(client, base_url, trip)
            continue

        if action.startswith("8."):
            import_from_map_list_or_media(client, base_url, trip)
            continue

        if action.startswith("9."):
            import_from_voucher_file(client, base_url, trip)
            continue

        if action.startswith("10."):
            run_preflight_check_cli(client, base_url, trip)
            continue

        if action.startswith("11."):
            export_offline_guide_cli(client, base_url, trip)
            continue

        scrapers_mod = load_scrapers_module()

        if action.startswith("4."):
            build_route_itinerary_from_candidates(client, base_url, trip, scrapers_mod)
            continue

        if action.startswith("5."):
            auto_run_web_llm_itinerary(client, base_url, trip, scrapers_mod)
            continue

        is_domestic = (trip.get("timezone") or "Asia/Seoul") == "Asia/Seoul"
        default_region = trip.get("destination") or ("불당동" if is_domestic else "오사카")
        trip_dates = (trip.get("start_date"), trip.get("end_date"))
        headless = questionary.confirm("브라우저 창을 숨기고(Headless) 실행할까요?", default=False).ask()

        if action.startswith("3."):
            region = questionary.text("분석할 지역명 (예: 불당동, 성성동, 성수동):", default=default_region).ask()
            theme = questionary.text("검색 테마 (예: 데이트 맛집, 디저트 카페, 분위기 술집):", default="데이트 맛집").ask()
            if region:
                console.print(f"\n[bold cyan]▶ '{region} {theme} 내돈내산' 블로그 빈도 분석 시작...[/bold cyan]")
                candidates = asyncio.run(
                    scrapers_mod.collect_blog_mentions_domestic(
                        client=client,
                        base_url=base_url,
                        trip_id=trip["id"],
                        region=region,
                        theme=theme or "데이트 맛집",
                        headless=bool(headless),
                    )
                )
                preview_and_upload(client, base_url, trip, candidates)
            continue

        if not is_domestic:
            is_japan = (trip.get("timezone") == "Asia/Tokyo") or any(
                kw in (default_region + trip.get("title", "")) for kw in ("일본", "오사카", "도쿄", "교토", "후쿠오카", "삿포로")
            )
            query = questionary.text(
                f"해외 장소 검색어 입력 ({'일본 타베로그 연동 활성' if is_japan else 'Google Places'}):",
                default=f"{default_region} 맛집",
            ).ask()
            if query:
                console.print(f"\n[bold cyan]▶ 해외 여행 '{query}' 수집 시작...[/bold cyan]")
                candidates = asyncio.run(
                    scrapers_mod.collect_international_places(
                        client=client,
                        base_url=base_url,
                        trip_id=trip["id"],
                        query=query,
                        is_japan=is_japan,
                        headless=bool(headless),
                    )
                )
                preview_and_upload(client, base_url, trip, candidates)
            continue

        if action.startswith("1"):
            region = questionary.text("데이트 지역명 입력 (예: 불당동, 성성동, 성수동):", default=default_region).ask()
            if not region:
                continue

            presets = questionary.checkbox(
                "함께 수집할 데이트 테마를 선택하세요:",
                choices=[
                    questionary.Choice(f"{region} 분위기 맛집", checked=True),
                    questionary.Choice(f"{region} 디저트 카페", checked=True),
                    questionary.Choice(f"{region} 데이트 놀거리", checked=False),
                    questionary.Choice(f"{region} 산책 호수공원", checked=False),
                ],
            ).ask()

            for q in presets or []:
                console.print(f"\n[bold cyan]▶ '{q}' 딥 스크래핑 수집 시작...[/bold cyan]")
                candidates = asyncio.run(
                    scrapers_mod.collect_and_merge_domestic(
                        client=client,
                        base_url=base_url,
                        trip_id=trip["id"],
                        query=q,
                        trip_dates=trip_dates,
                        headless=bool(headless),
                    )
                )
                preview_and_upload(client, base_url, trip, candidates)

        elif action.startswith("2"):
            query = questionary.text("수집할 검색어 입력:", default=f"{default_region} 맛집").ask()
            if query:
                console.print(f"\n[bold cyan]▶ '{query}' 딥 스크래핑 수집 시작...[/bold cyan]")
                candidates = asyncio.run(
                    scrapers_mod.collect_and_merge_domestic(
                        client=client,
                        base_url=base_url,
                        trip_id=trip["id"],
                        query=query,
                        trip_dates=trip_dates,
                        headless=bool(headless),
                    )
                )
                preview_and_upload(client, base_url, trip, candidates)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console.print("\n[dim]종료되었습니다.[/dim]")
    except Exception as exc:
        console.print(f"\n[bold red]오류 발생:[/bold red] {exc}")
        if getattr(sys, "frozen", False):
            input("\n엔터 키를 누르면 창이 닫힙니다...")



