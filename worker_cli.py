from __future__ import annotations

import asyncio
import importlib
import json
import sys
from pathlib import Path

import httpx
import questionary
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()

BASE_DIR = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)
CONFIG_PATH = BASE_DIR / "config.json"
APP_VERSION = "v0.1.0"
GITHUB_REPO = "dntjr0919/travel_worker"
DEFAULT_SERVER_URL = "https://duckdns.org"
DEFAULT_SCRAPER_RAW_URL = f"https://githubusercontent.com{GITHUB_REPO}/main/scrapers.py"

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def load_config() -> dict:
    defaults = {
        "base_url": DEFAULT_SERVER_URL,
        "session_cookie": "",
        "scraper_raw_url": DEFAULT_SCRAPER_RAW_URL,
    }
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if not saved.get("scraper_raw_url"):
                saved["scraper_raw_url"] = DEFAULT_SCRAPER_RAW_URL
            return {**defaults, **saved}
        except Exception:
            pass
    return defaults


def save_config(cfg: dict) -> None:
    CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def check_app_release() -> None:
    url = f"https://github.com{GITHUB_REPO}/releases/latest"
    try:
        res = httpx.get(url, headers={"Accept": "application/vnd.github+json"}, timeout=4.0)
        if res.status_code != 200:
            return
        data = res.json()
        latest_tag = (data.get("tag_name") or "").strip()
        if latest_tag and latest_tag != APP_VERSION:
            html_url = data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases"
            console.print(
                Panel(
                    f"새 워커 버전 [bold yellow]{latest_tag}[/bold yellow] 출시! (현재: {APP_VERSION})\n"
                    f"다운로드: {html_url}",
                    title="업데이트 알림",
                    border_style="yellow",
                )
            )
    except Exception:
        pass


def update_scrapers_if_configured(cfg: dict) -> None:
    raw_url = (cfg.get("scraper_raw_url") or DEFAULT_SCRAPER_RAW_URL).strip()
    if not raw_url:
        return
    try:
        console.print("[dim]GitHub에서 최신 scrapers.py 확인 중...[/dim]")
        res = httpx.get(raw_url, timeout=5.0)
        if res.status_code == 200 and "def collect_and_merge_domestic" in res.text:
            local_file = BASE_DIR / "scrapers.py"
            if not local_file.exists() or local_file.read_text(encoding="utf-8") != res.text:
                local_file.write_text(res.text, encoding="utf-8")
                console.print("[green]✓ 최신 scrapers.py 자동 패치 완료![/green]")
    except Exception as exc:
        console.print(f"[yellow]! 스크립트 원격 확인 생략 ({exc})[/yellow]")


def create_authenticated_client(cfg: dict) -> tuple[httpx.Client, dict]:
    base_url = (cfg.get("base_url") or DEFAULT_SERVER_URL).rstrip("/")
    client = httpx.Client(timeout=15.0, follow_redirects=True)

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
    return questionary.select("후보를 수집할 데이트/여행 선택:", choices=choices).ask()


def preview_and_upload(
    client: httpx.Client,
    base_url: str,
    trip_id: int,
    candidates: list[dict],
) -> None:
    if not candidates:
        console.print("[yellow]수집된 장소 후보가 없습니다.[/yellow]")
        return

    table = Table(title=f"정제된 장소 후보 ({len(candidates)}건)")
    table.add_column("번호", justify="right", width=4)
    table.add_column("장소명", style="bold", width=22)
    table.add_column("카테고리", width=12)
    table.add_column("좌표", justify="center", width=6)
    table.add_column("요약 메모")

    for idx, c in enumerate(candidates, 1):
        coord_ok = "O" if (c.get("latitude") and c.get("longitude")) else "X"
        first_memo = (c.get("memo") or "").replace("\n", " | ")[:65]
        table.add_row(str(idx), c["name"], c.get("category") or "-", coord_ok, first_memo)

    console.print(table)

    selected = questionary.checkbox(
        "업로드할 항목 선택 (스페이스바 체크/해제, 엔터 확정):",
        choices=[
            questionary.Choice(
                title=f"{c['name']} ({c.get('address') or '주소 미확인'})",
                value=c,
                checked=True,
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
def main() -> None:
    console.print(Panel.fit(f"[bold teal]Travel Planner 수집 워커 ({APP_VERSION})[/bold teal]"))
    check_app_release()
    cfg = load_config()
    update_scrapers_if_configured(cfg)

    try:
        import scrapers
        importlib.reload(scrapers)
    except Exception as exc:
        console.print(f"[bold red]scrapers.py 로드 실패:[/bold red] {exc}")
        sys.exit(1)

    client, user = create_authenticated_client(cfg)
    base_url = cfg["base_url"]
    console.print(f"접속 계정: [bold]{user['display_name']}[/bold] ({user['email']})\n")

    while True:
        action = questionary.select(
            "원하는 작업을 선택하세요:",
            choices=[
                "1. 데이트 코스 멀티 키워드 한방 수집 (식당 + 카페 + 놀거리)",
                "2. 단일 키워드 직접 검색 수집",
                "3. 계정 변경 / 로그아웃",
                "4. 종료",
            ],
        ).ask()

        if not action or action.startswith("4"):
            console.print("[dim]워커를 종료합니다.[/dim]")
            break

        if action.startswith("3"):
            cfg["session_cookie"] = ""
            save_config(cfg)
            client, user = create_authenticated_client(cfg)
            base_url = cfg["base_url"]
            continue

        trip = select_trip(client, base_url)
        if not trip:
            continue

        default_region = trip.get("destination") or "불당동"
        headless = questionary.confirm(
            "브라우저 창을 숨기고(Headless) 실행할까요?",
            default=False,
        ).ask()

        if action.startswith("1"):
            region = questionary.text(
                "데이트 지역명 입력 (예: 불당동, 성성동, 성수동):",
                default=default_region,
            ).ask()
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
                console.print(f"\n[bold cyan]▶ '{q}' 수집 시작...[/bold cyan]")
                candidates = asyncio.run(
                    scrapers.collect_and_merge_domestic(
                        client=client,
                        base_url=base_url,
                        trip_id=trip["id"],
                        query=q,
                        headless=bool(headless),
                    )
                )
                preview_and_upload(client, base_url, trip["id"], candidates)

        elif action.startswith("2"):
            query = questionary.text("수집할 검색어 입력:", default=f"{default_region} 맛집").ask()
            if query:
                console.print(f"\n[bold cyan]▶ '{query}' 수집 시작...[/bold cyan]")
                candidates = asyncio.run(
                    scrapers.collect_and_merge_domestic(
                        client=client,
                        base_url=base_url,
                        trip_id=trip["id"],
                        query=query,
                        headless=bool(headless),
                    )
                )
                preview_and_upload(client, base_url, trip["id"], candidates)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console.print("\n[dim]종료되었습니다.[/dim]")
    except Exception as exc:
        console.print(f"\n[bold red]오류 발생:[/bold red] {exc}")
        if getattr(sys, "frozen", False):
            input("\n엔터 키를 누르면 창이 닫힙니다...")

