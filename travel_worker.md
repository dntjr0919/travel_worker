# `travel_worker` 데스크톱 전용 기능 고도화 명세서 (SPEC.md)

- **대상 저장소**: `https://github.com/dntjr0919/travel_worker`
- **연동 백엔드**: `Travel Planner` (`FastAPI` + `PostgreSQL/SQLAlchemy`, `https://yws123.duckdns.org`)
- **핵심 컨셉**: 모바일 웹이나 무료 티어 클라우드 서버에서는 수행하기 어려운 **고부하 로컬 연산(TSP 동선 최적화), 영구 브라우저 세션 자동화(Playwright), 로컬 파일 입출력(PDF 파싱·오프라인 가이드북 빌드)**을 데스크톱 워커에 집중 배치한다.

---

## 1. 목표 아키텍처 및 모듈 분리

기존 단일 `scrapers.py` 비대화를 방지하고, 원격 자동 패치 안정성을 높이기 위해 역할을 도메인별 모듈로 분리한다. (단, 모든 무거운 모듈은 메뉴 선택 시점에만 `Lazy Import`하여 CLI 초기 부팅 속도를 200ms 이내로 유지한다.)

```text
travel_worker/
├── worker_cli.py          # 경량 CLI 진입점, 인증, 메뉴 라우팅, rich 테이블 렌더링
├── scrapers.py            # 국내/해외 장소 검색, 딥 스크래핑, 길찾기(네이버/구글) 및 URL 표준화
├── local_cache.py         # SQLite 기반 구간 이동시간·장소 영업시간 로컬 캐시 엔진
├── link_importer.py       # Google Maps/네이버 즐겨찾기 리스트, 유튜브/블로그 URL, 바우처 PDF 파서
├── route_optimizer.py     # 멀티데이 권역 클러스터링(K-Means/계층적) & 숙소 거점 TSP 동선 엔진
├── preflight_checker.py   # 확정 일정 영업시간·브레이크타임·정기휴무·예약 여부 일괄 검증기
├── guide_exporter.py      # 오프라인 비상용 단일 HTML/PDF 가이드북(현지어 택시 카드 포함) 빌더
└── tests/                 # URL 빌더, 파서, TSP 알고리즘 단위 테스트
```

---

## 2. 로컬 SQLite 캐시 스키마 (`local_cache.db`)

데스크톱에서 한 번 조회한 길찾기 소요 시간과 영업시간을 재활용하여, 코스를 여러 번 재계산할 때 Playwright 재실행 대기 시간을 0초에 가깝게 단축한다.

### 2.1 `route_legs_cache` (구간 이동시간 캐시)
| 컬럼명 | 타입 | 설명 |
| :--- | :--- | :--- |
| `cache_key` | `TEXT PRIMARY KEY` | `{engine}:{mode}:{round(o_lat,5)},{round(o_lng,5)}->{round(d_lat,5)},{round(d_lng,5)}` |
| `duration_min` | `INTEGER` | 소요 시간(분) |
| `distance_text` | `TEXT` | 거리 문자열 (예: `2.4km`) |
| `summary` | `TEXT` | 이동 요약 텍스트 |
| `route_url` | `TEXT` | 표준화된 길찾기 딥링크 URL |
| `updated_at` | `TEXT` | ISO-8601 갱신 시각 (TTL: 30일) |

### 2.2 `place_hours_cache` (장소 영업시간·휴무일 캐시)
| 컬럼명 | 타입 | 설명 |
| :--- | :--- | :--- |
| `place_uid` | `TEXT PRIMARY KEY` | `{provider}:{external_place_id}` |
| `hours_json` | `TEXT` | 요일별 영업시간, 브레이크타임, 라스트오더 구조화 JSON |
| `closed_days` | `TEXT` | 정기휴무 정보 |
| `reservation_url` | `TEXT` | 캐치테이블/네이버예약/타베로그 예약 링크 |
| `updated_at` | `TEXT` | ISO-8601 갱신 시각 (TTL: 7일) |

---

## 3. 단계별 기능 상세 명세

### Phase 1: 기반 정비 및 기존 버그 수정 (최우선)
1. **Google Maps 길찾기 URL 표준화 (`scrapers.py`)**
   - 플러스 코드(`8Q89R4RQ+CWG`)나 미인코딩 공백으로 인해 리다이렉트 시 목적지가 유실(`//`)되는 문제 해결.
   - `urllib.parse.urlencode`를 사용해 `api=1`, `origin="{lat:.6f},{lng:.6f}"`, `destination="{lat:.6f},{lng:.6f}"`, `travelmode`를 명시적으로 생성.
   - `origin_place_id` / `destination_place_id`가 유효한 경우 파라미터에 추가해 지도 UI에 장소 라벨 표시.
2. **터미널 미리보기 테이블 URL 잘림 방지 (`worker_cli.py`)**
   - `rich.table.Table` 셀에는 요약과 `[link={url}][지도 열기][/link]`만 표시.
   - 테이블 하단에 `console.print(url, soft_wrap=True, overflow="ignore", no_wrap=True)`로 복사용 전체 URL을 줄바꿈 없이 한 줄씩 출력.
3. **기존 코드 결함 일괄 수정**
   - `scrapers.py`: `scrape_naver_mobile` 정규식 그룹 인덱싱(`m[1]`), `scrape_diningcode` 첫 줄 추출(`lines[0]`), `enrich_naver_place_detail` JS 배열 메서드(`.push()`), `collect_and_merge_domestic` 첫 매칭 참조(`matches[0]`), `fetch_single_leg_google` 거리 매칭(`dm[0]`), `rich.panel.Panel` 임포트 누락 수정.
   - `worker_cli.py`: `load_config()`의 `scraper_raw_url` 유효성 검사 조건 수정(`"raw.githubusercontent.com"` 포함 여부).

---

### Phase 2: 외부 링크·즐겨찾기·바우처 일괄 수집기 (`link_importer.py`)
1. **지도 즐겨찾기 리스트 동기화**
   - 영구 브라우저 프로필(`.llm_browser_profile`)을 통해 **Google Maps 공유 리스트 URL** 또는 **네이버지도 즐겨찾기 폴더 URL**을 열어 스크롤하며 전체 장소명·좌표·메모를 추출해 `place-candidates`로 일괄 업로드.
2. **유튜브 / 블로그 URL 다중 파서**
   - 사용자가 여러 개의 유튜브 영상 URL 또는 네이버/티스토리 블로그 URL을 입력하면 본문·더보기란·타임스탬프 텍스트를 수집.
   - 고유명사 후보를 추출한 뒤 서버 검색 API(`/api/trips/{trip_id}/places/search`)로 실존 여부와 좌표를 자동 검증.
3. **예약 바우처 / E-티켓 PDF 로컬 파싱**
   - 로컬 PDF 파일(항공권, 호텔 바우처, 투어 티켓)에서 텍스트를 추출해 체크인/체크아웃 시각, 비행편 시간, 숙소 좌표를 파싱.
   - 숙소는 `base_accommodation`(거점 숙소) 후보로 지정하고, 고정 시각 이벤트는 일정 뼈대로 즉시 등록.

---

### Phase 3: 멀티데이 권역 클러스터링 & TSP 동선 최적화 (`route_optimizer.py`)
1. **권역별 자동 일자 배정 (Spatial Clustering)**
   - 여행 일수($N$일)와 후보 장소들의 위경도 분포를 기반으로 지리적으로 인접한 장소들을 $N$개 권역(Day 1 ~ Day $N$)으로 자동 분할.
   - 1일당 적정 방문 개수(기본 4~5곳)를 초과하는 후보가 있을 경우 핵심 후보(복수 추천 `🔥` 우선)를 선별하고 나머지는 예비 후보로 유지.
2. **숙소 거점 기반 최적 순서 산출 (TSP + Time Window)**
   - 각 일자의 출발지(숙소 또는 공항/역)와 도착지(숙소)를 고정한 상태에서 직선거리 기반 2-opt TSP로 1차 순서를 도출.
   - 식사 시간대(점심 `11:30~13:30`, 저녁 `17:30~20:00`)에 음식점 카테고리가 배치되도록 가중치 보정 후, 상위 후보 경로에 대해서만 실제 길찾기 API/캐시로 소요 시간을 확정.

---

### Phase 4: 출발 전 정밀 검증기 & 오프라인 가이드북 (`preflight_checker.py`, `guide_exporter.py`)
1. **출발 전 일괄 검증 (Pre-flight Check)**
   - `Travel Planner`에 등록된 전체 일정을 조회하여 각 장소의 실제 배정 요일·시각과 최신 영업시간·브레이크타임·정기휴무를 대조.
   - 충돌 발생 시 `[❌ 정기휴무 충돌]`, `[⚠️ 브레이크타임 겹침]`, `[📞 사전예약 권장]` 리포트 출력 및 대체 후보 추천.
2. **오프라인 비상용 가이드북 빌드 (`trip_{id}_guide.html`)**
   - 해외 통신 장애 및 배터리 절약을 위한 단일 자체 완결형(Self-contained) HTML 파일 생성(브라우저 인쇄로 즉시 PDF 저장 가능).
   - **현지어 택시 카드**: 각 장소마다 현지어(일본어/영어 등) 상호명과 주소를 큰 폰트로 배치해 기사에게 화면만 보여주면 바로 이동 가능하도록 구성.
   - 일자별 타임라인, 구간별 환승 요약, 예약 번호 및 비상 연락처 포함.

---

## 4. `Travel Planner` 서버 측 신규 API 확장 제안

현재 구현된 기존 API(`GET/POST /api/trips/{trip_id}/place-candidates`, `POST /api/trips/{trip_id}/external-llm-itinerary/import`)만으로도 위 Phase 1~4는 **100% 동작**합니다.  
다만, 데스크톱 워커와 웹 앱 간의 데이터 유실을 없애고 협업 경험을 극대화하려면 아래 **4가지 신규 API**를 `Travel Planner` 백엔드에 추가하는 것이 매우 유용합니다.

| 우선순위 | 엔드포인트 (제안) | 용도 및 데스크톱 워커와의 시너지 |
| :--- | :--- | :--- |
| **1순위** | `PUT /api/trips/{trip_id}/itinerary/batch-sync` | **기존 일정 덮어쓰기/부분 업데이트**: 현재 `external-llm-itinerary/import`는 신규 항목을 `INSERT`만 하므로, 동선을 재계산하거나 영업시간 검증 메모를 업데이트할 때 중복 일정이 생깁니다. 기존 `item_id`를 포함해 시간·순서·메모를 일괄 업데이트(`UPSERT`)하는 API가 있으면 재계산이 훨씬 깔끔해집니다. |
| **2순위** | `PATCH /api/trips/{trip_id}/place-candidates/{id}` | **후보 상태·메모·거점 태그 갱신**: 워커가 딥 스크래핑으로 최신 영업시간이나 `숙소 거점(is_anchor=true)`, `확정/제외` 상태를 갱신할 때 삭제 후 재등록 없이 부분 수정할 수 있습니다. |
| **3순위** | `POST /api/trips/{trip_id}/vouchers` (또는 메타데이터 필드) | **예약 번호·바우처 정보 구조화 저장**: 현재는 예약 번호나 체크인 규정을 `memo` 텍스트에 섞어 넣어야 합니다. 일정 항목(`ItineraryItem`)에 `booking_ref`(예약번호), `local_name`(현지어명), `local_address`(현지어주소) 컬럼이나 JSON 필드를 추가하면 웹 UI와 오프라인 가이드북 모두에서 깔끔하게 분리 표시됩니다. |
| **4순위** | `POST /api/trips/{trip_id}/worker-jobs` (선택) | **웹에서 작업 예약 -> 데스크톱 자동 실행**: 외출 중 모바일 웹에서 "유튜브 링크 3개 분석해 줘" 또는 "전체 일정 휴무일 검사해 줘"라고 큐에 넣어두면, 집에 돌아와 `travel_worker`를 켰을 때 대기 중인 작업을 자동으로 감지해 처리합니다. |

---

## 5. 구현 및 검증 체크리스트

- [ ] **Phase 1 완료**: `scrapers.py` / `worker_cli.py` 버그 수정, Google Maps `urlencode` 적용, `pytest` 단위 테스트 통과
- [ ] **Phase 2 완료**: 즐겨찾기 리스트 / 유튜브·블로그 URL / PDF 바우처 수집기 구현 및 후보 업로드 검증
- [ ] **Phase 3 완료**: `local_cache.py` SQLite 캐시 및 `route_optimizer.py` 멀티데이 클러스터링·TSP 동선 생성 검증
- [ ] **Phase 4 완료**: `preflight_checker.py` 일정 충돌 리포트 및 `guide_exporter.py` 오프라인 HTML 가이드북 출력 검증