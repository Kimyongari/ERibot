# DiscordBot GraphRAG 전환 분석

작성일: 2026-11-23
범위: 분석과 설계만 했습니다. 서버에서는 조회만 했고, 서비스 재시작, 설치, 설정 변경, 파일 쓰기는 하지 않았습니다.
추가: 실험체별 버전 변화, 관계, 승률 지표를 함께 보는 분석 봇 확장 설계를 6절에 넣었습니다.

## 0. 먼저 알아야 할 것: 전제가 바뀌었습니다

작업 전제는 "Harness Factory가 돌고 있는 운영 서버에 이미 DB가 있으면 거기에 편승"이었는데, 실제 서버 상태는 다릅니다.

| 전제 | 실제 (2026-11-23 조회) |
|---|---|
| Harness Factory가 운영 중 | `harness-factory`, `harness-factory-proxy` 컨테이너가 2026-10-27 07:03(UTC)에 종료 코드 0으로 멈춘 상태입니다. 재시작 정책도 `no`입니다. |
| harness-factory.kr이 Harness Factory를 보여 줌 | 도메인은 여전히 이 서버(158.179.161.225)를 가리키지만, 80/443은 `app-in-toss` 프로젝트의 Caddy가 잡고 있고 `https://harness-factory.kr/` 응답은 `app-in-toss api`입니다. |
| 서버에 DB가 있음 | DB 서버는 없습니다. 호스트에 PostgreSQL, MySQL, Redis, MongoDB 패키지가 없고 DB 컨테이너도 없습니다. Harness Factory는 DB를 쓰지 않는 무상태 서비스이고, app-in-toss의 4개 API는 각자 볼륨 안의 SQLite 파일을 씁니다. |
| certbot 갱신 타이머가 돌고 있음 | `harness-factory-certbot.timer`는 disabled, inactive입니다. 지금 인증서는 Caddy가 자체로 받아 관리합니다. |

그래서 이 문서에서 지켜야 할 대상은 Harness Factory가 아니라 **app-in-toss 운영 서비스**(토스 미니앱 백엔드 4개와 Caddy, 결제 확인용 mTLS 인증서 포함)입니다. "기존 DB에 테이블 추가"는 할 수 없으므로, 봇 전용 DB를 새로 띄우는 방향으로 설계했습니다.

## 1. 서버 리소스 현황과 여유

### 1.1 하드웨어와 OS

| 항목 | 값 |
|---|---|
| OS | Oracle Linux 9.8 |
| 아키텍처 | **aarch64 (ARM, Ampere Neoverse-N1)** |
| CPU | 2코어 |
| 메모리 | 총 10.6GiB, 사용 2.1GiB, 가용 8.5GiB (buff/cache 5.9GiB) |
| 스왑 | 4GiB 파일 스왑, 사용 268KiB |
| 디스크 | `/` 183G 중 18G 사용(10%), 166G 여유. `/var/lib/docker` 1.3G |
| Docker | 29.7.1, cgroup v2, 로그 드라이버 json-file |
| 가동 시간 | 112일 |

### 1.2 평소 부하

- load average 0.00 / 0.00 / 0.00, CPU idle 97~100%, I/O 대기 0
- vmstat 3초 관찰에서 스왑 in/out 0
- 컨테이너 메모리 합계 약 470MiB

| 컨테이너 | 메모리 | CPU | 재시작 정책 | 메모리 한도 |
|---|---|---|---|---|
| deploy-policy-1 | 242MiB | 0.07% | unless-stopped | 없음 |
| deploy-comic-1 | 114MiB | 0.07% | unless-stopped | 없음 |
| deploy-fortune-1 | 50MiB | 0.07% | unless-stopped | 없음 |
| deploy-astrology-1 | 47MiB | 0.06% | unless-stopped | 없음 |
| deploy-caddy-1 | 22MiB | 0.00% | unless-stopped | 없음 |

볼륨 크기: policy 183M, comic 14M, fortune 232K, astrology 64K, caddy 36K.

### 1.3 서비스, 포트, 스케줄

- 열린 포트(외부): 22(sshd), 80/443(docker-proxy, Caddy). 111(rpcbind)도 0.0.0.0에서 듣고 있지만 firewalld가 막습니다.
- 로컬 전용: 4330(pmlogger), 44321(pmcd)
- Compose 프로젝트: `deploy` 하나(`/home/opc/app-in-toss/deploy/docker-compose.yml`)
- systemd에서 도는 것: docker, containerd, firewalld, OCI 에이전트, PCP(pmcd, pmlogger, pmie), crond 등 기본 구성. 실패한 유닛 없음
- 타이머: PCP 점검, dnf-makecache, logrotate, mlocate, tmpfiles-clean 같은 기본 타이머뿐. `harness-factory-certbot.timer`는 꺼져 있음
- cron: opc, root 모두 crontab 없음. `/etc/cron.d`에는 기본 파일(0hourly)만 있음

### 1.4 방화벽

- firewalld: running, public 영역에 ssh, dhcpv6-client 서비스와 80/tcp, 443/tcp만 허용
- OCI 보안 목록(로컬 OCI CLI로 조회): 22, 80, 443, 8000/tcp와 ICMP를 0.0.0.0/0에 열어 둔 목록이 있습니다. 8000은 firewalld가 막고 있고 호스트에서 8000을 듣는 프로세스도 없지만, 쓰지 않으면 보안 목록에서도 닫는 편이 낫습니다(제안).
- 디스코드 봇은 아웃바운드 연결(Discord Gateway, LLM API)만 쓰므로 **인바운드 포트를 새로 열 필요가 없습니다.** DB 포트도 컨테이너 내부 네트워크에만 둡니다.

### 1.5 비밀 값

- `/home/opc/app-in-toss/deploy/.env`가 있습니다(권한 600). 키 이름만 확인했고 값은 보지 않았습니다. OpenRouter 키, 온통청년 키, 결제 SKU 등이 들어 있습니다.
- `/home/opc/app-in-toss/secrets/`에 토스 mTLS 인증서 폴더가 있습니다(권한 700).
- 봇은 이 파일들을 마운트하거나 재사용하지 않도록 따로 `.env`를 둡니다.

### 1.6 더 올릴 여유

| 추가할 것 | 예상 메모리 | 판단 |
|---|---|---|
| 디스코드 봇(Python, discord.py, LangChain) | 120~250MiB | 여유 충분 |
| PostgreSQL 17 + pgvector + AGE | 300~600MiB (shared_buffers 256MB 기준) | 여유 충분 |
| Neo4j Community | 1.2~2GiB (JVM 힙 512MB~1GB + 페이지 캐시) | 들어가지만 가장 큼 |
| 수집 작업(1회성, 외부 LLM/임베딩 API 호출) | 150~300MiB, 수 분 | 여유 충분 |
| 경기 기록 수집기(6절, 초당 1요청) | 100~200MiB, CPU 거의 없음 | 여유 충분. DB 디스크는 패치당 수백 MB 증가 |

메모리와 디스크는 넉넉하고, 실제 제약은 **CPU 2코어**입니다. 임베딩과 LLM은 외부 API로 부르므로 평소에는 CPU를 거의 쓰지 않지만, 아래 두 경우에는 2코어를 오래 점유할 수 있습니다.

1. 서버에서 직접 이미지 빌드(특히 AGE나 pgvector를 소스로 빌드하는 경우)
2. HNSW 인덱스 생성, 그래프 전체 재구성 같은 일괄 작업

### 1.7 app-in-toss에 줄 수 있는 위험과 대응

| 위험 | 원인 | 대응 |
|---|---|---|
| 메모리 고갈(OOM) 시 결제 API가 죽음 | 기존 컨테이너 모두 메모리 한도가 없음. 새 컨테이너가 폭주하면 커널이 아무 프로세스나 죽일 수 있음 | 새 컨테이너에는 반드시 `mem_limit`를 걸고, DB의 `shared_buffers`, `work_mem`, `max_connections`를 작게 잡음 |
| CPU 점유로 응답 지연 | 2코어, 빌드나 인덱스 작업 | `cpus` 한도(봇 0.5, DB 0.75), 이미지는 Mac에서 `buildx --platform linux/arm64`로 빌드해 옮기거나 서버 빌드는 `nice`로 |
| Compose 설정 충돌 | 같은 compose 파일이나 프로젝트 이름을 쓰면 `docker compose up`이 기존 서비스를 다시 만들 수 있음 | **별도 폴더, 별도 프로젝트 이름, 별도 네트워크.** `/home/opc/app-in-toss/` 아래는 건드리지 않음 |
| 포트 충돌 | 80/443은 Caddy가 사용 중 | 봇 스택은 포트를 하나도 publish하지 않음 |
| 디스크 로그 누적 | `daemon.json`이 없어 json-file 로그에 크기 한도가 없음(지금은 수 MB 수준) | 새 서비스에 `logging.options.max-size: 10m`, `max-file: 3`. 서버 전체 설정 변경은 기존 컨테이너 재생성이 필요하므로 제안으로만 남김 |
| 비밀 값 유출 | app-in-toss `.env`나 OpenRouter 키 재사용 | 봇 전용 키와 전용 `.env`, 권한 600 |
| `docker system prune` 같은 정리 명령 | 멈춘 harness-factory 컨테이너와 이미지가 함께 지워질 수 있음 | 정리 명령은 쓰지 않거나 대상을 지정해서만 실행 |

정리 제안(실행하지 않음): 빌드 캐시 2.42GB 중 1.16GB는 회수 가능합니다. 급하지 않습니다.

## 2. 기존 DB 편승 방안

### 2.1 편승할 DB가 없습니다

- Harness Factory: 저장소(`src/`, `pyproject.toml`)에 SQLite, PostgreSQL, Redis 사용 흔적이 없고 컨테이너에 볼륨 마운트도 없습니다. 무상태입니다.
- app-in-toss: fortune, astrology, policy, comic이 각자 볼륨에 SQLite 파일을 둡니다. 결제, 이용권, 익명 식별키 데이터가 들어 있으므로 여기에 테이블을 추가하는 것은 권하지 않습니다.

### 2.2 대신: 봇 전용 PostgreSQL 컨테이너를 "공용 DB가 될 수 있게" 띄우기

나중에 다른 개인 프로젝트도 같은 PostgreSQL을 쓸 수 있도록, 처음부터 격리 규칙을 지키며 띄웁니다.

1. **database 단위로 격리**: `er_graphrag` database를 따로 만들고, 앞으로 다른 앱도 각자 database를 씁니다. schema만 나누는 방식보다 확장(AGE, pgvector) 설치 범위, 백업, 삭제가 깔끔합니다.
2. **전용 계정**
   - `erbot_owner`: DDL용. 마이그레이션 때만 사용
   - `erbot_app`: 봇과 수집기가 쓰는 계정. 테이블 읽기·쓰기만, superuser 아님
   - `erbot_ro`: 분석용 읽기 전용(선택)
   - `REVOKE CONNECT ON DATABASE er_graphrag FROM PUBLIC;`, `REVOKE ALL ON SCHEMA public FROM PUBLIC;`
   - 계정별 `CONNECTION LIMIT`, `statement_timeout`(예: 15s), `idle_in_transaction_session_timeout`
3. **네트워크 격리**: 포트를 publish하지 않고, 봇 스택 전용 Docker 네트워크에만 붙입니다. app-in-toss 네트워크(`deploy_default`)와 연결하지 않습니다.
4. **superuser 비밀번호**는 컨테이너 초기화용으로만 쓰고 앱에서는 쓰지 않습니다.

### 2.3 app-in-toss와 분리해야 하는 이유

- 결제·이용권 데이터가 있는 운영 서비스이고, 봇은 실험용 포트폴리오입니다. 장애 반경을 섞으면 안 됩니다.
- 배포 주기가 다릅니다. 봇은 자주 고치고 재시작합니다.
- 리소스 한도와 재시작 정책을 따로 조절해야 합니다.
- 비밀 값 관리 주체가 다릅니다.

### 2.4 백업

- **원본이 기준**: 수집한 패치노트 원본 HTML과 정제 텍스트를 `raw_document` 테이블과 파일(볼륨)에 함께 보관합니다. 그래프, 임베딩, 시간 사실 테이블은 모두 원본에서 다시 만들 수 있는 파생 데이터로 취급합니다.
- **논리 백업**: systemd 타이머로 매일 `docker compose exec db pg_dump -Fc er_graphrag`를 `/home/opc/backups/er-graphrag/`에 저장, 7일 보관.
- **AGE 주의**: AGE 그래프는 내부적으로 테이블이라 pg_dump에 포함되지만, 복원 시 AGE 확장을 먼저 로드해야 하고 버전 차이에 민감합니다. 그래서 그래프는 관계형 테이블에서 재생성하는 "투영(projection)"으로 설계하고(3.5절), 복원 절차는 "관계형 테이블 복원 → 그래프 재생성 스크립트"로 둡니다.
- **원격 사본(선택)**: OCI Object Storage 무료 한도 안에 주 1회 업로드. 결정할 것 목록에 넣었습니다.
- **복원 리허설**: 첫 배포 후 한 번은 빈 컨테이너에 복원해 봅니다.

## 3. DiscordBot 저장소 분석

저장소: https://github.com/Kimyongari/DiscordBot (커밋 6개, 2025-12-16 ~ 2025-12-19)

### 3.1 구조

```
bot.py                          디스코드 봇 진입점, LLM 호출
eternal_return/patchnotefinder.py  최신 패치노트 1건 스크래핑과 JSON 캐시
patchnote_cache.json            캐시(9.5 패치, 2025-12-11, 커밋되어 있음)
Dockerfile                      python:3.10-slim, pip install, python bot.py
requirements.txt                discord.py, python-dotenv, langchain-openai, langchain-core, requests, beautifulsoup4 (버전 고정 없음)
.gitignore                      .env만
```

### 3.2 동작 방식

- **게임**: 이터널 리턴(님블뉴런)
- **수집**: `https://playeternalreturn.com/posts/news?categoryPath=patchnote&hl=ko-KR` 목록에서 첫 글(`.er-articles__item`)의 링크를 얻고, 상세 페이지 HTML 전체를 `get_text()`로 평문화합니다.
- **저장**: `patchnote_cache.json`에 최신 1건(title, url, content)만 덮어씁니다. 목록 첫 글 URL이 캐시와 같으면 캐시를 씁니다.
- **검색**: 없습니다. 검색 없이 **최신 패치노트 전문을 통째로 프롬프트에 넣는** 방식(long-context stuffing)입니다. RAG가 아닙니다.
- **LLM**: `langchain_openai.ChatOpenAI(model='gpt-4.1-mini', temperature=0)`, `ainvoke`로 비동기 호출. 명령마다 클라이언트를 새로 만듭니다.
- **임베딩**: 쓰지 않습니다.
- **디스코드**: 접두사 `!` 명령. `!hi`, `!patchnote <질문>`. 답변은 1900자씩 나눠 보냅니다. `message_content` 인텐트를 씁니다.

### 3.3 환경변수와 실행

| 변수 | 용도 |
|---|---|
| `DISCORD_TOKEN` | 봇 토큰 |
| `OPENAI_API_KEY` | OpenAI 키 |

실행: `.env`에 두 값을 넣고 `pip install -r requirements.txt && python bot.py`, 또는 `docker build -t erbot . && docker run --env-file .env erbot`. 디스코드 개발자 포털에서 Message Content Intent를 켜야 합니다. `.env.example`과 README는 없습니다.

### 3.4 현재 동작 여부 (2026-11-23 확인)

- 문법: `py_compile` 통과
- 스크래핑: 목록 페이지 선택자가 아직 맞습니다. 첫 글은 `2026.11.19 - 13.1 패치노트`(`/posts/news/3969`)로 잡힙니다. 상세 페이지도 서버 렌더링 HTML이라 `requests`로 받을 수 있습니다.
- 디스코드 로그인과 LLM 호출: 토큰이 없어 **실행 검증은 못 했습니다.**

### 3.5 깨졌거나 약한 곳

| 구분 | 내용 |
|---|---|
| 버그 | `get_pathnote()`에서 목록 요청이 실패하면 `except` 안에서 아직 정의되지 않은 `recent_patchnote_url`을 참조해 `UnboundLocalError`가 납니다. 결국 사용자에게 원시 예외 문자열이 그대로 보입니다. |
| 버그 위험 | 동기 `requests`를 async 명령 안에서 호출해 최대 20초간 이벤트 루프를 막습니다. 디스코드 heartbeat 지연 경고가 날 수 있습니다. `asyncio.to_thread` 또는 `httpx.AsyncClient`가 필요합니다. |
| 품질 | 페이지 전체 `get_text()`라 메뉴, 푸터, 최근 글 목록 같은 잡음이 섞입니다(9.5 캐시 14,952자 중 앞뒤 상당 부분이 메뉴). 본문 컨테이너는 `.er-article-detail__content`이고, 소제목은 `h5.er-point-title`, `h2/h3`로 나뉘어 구조 파싱이 가능합니다. |
| 기능 한계 | 최신 1건만 봅니다. "지난 패치에서 바뀐 것", "이 스킬 수치가 어떻게 변해 왔나" 같은 질문에 답할 수 없습니다. |
| 수집 한계 | 목록 HTML에는 최신 글 1건만 렌더링되고 `page` 파라미터도 효과가 없습니다. 과거 패치노트를 모으려면 글 ID(`/posts/news/{id}`)를 순회하며 카테고리를 확인하거나, 프런트엔드가 부르는 JSON API를 찾아야 합니다. |
| 언어 | 상세 페이지 언어가 `Accept-Language` 헤더에 따라 바뀝니다(헤더 없이 받으면 영어). 상세 URL에도 `hl=ko-KR`을 붙여 고정하는 편이 안전합니다. |
| 운영 | 캐시 경로가 상대 경로라 작업 디렉터리에 의존하고, Docker에서는 볼륨이 없어 재시작마다 다시 받습니다. 커밋된 캐시는 9.5 기준이라 낡았습니다. |
| 의존성 | `python:3.10-slim`은 Python 3.10 지원 종료(2026-10) 이후입니다. 패키지 버전이 고정돼 있지 않습니다. 모델 `gpt-4.1-mini`가 현재도 제공되는지 확인이 필요합니다(주석은 gpt-4o-mini라고 적혀 있어 코드와 다름). |
| 비용 | "요약하지 말고 전문"을 지시해 출력이 깁니다. 13.1처럼 시즌 시작 패치는 본문이 길어 입력 토큰도 큽니다. |

## 4. GraphRAG 설계안

### 4.1 목표 질문 유형

이 유형들이 "지식그래프 + 시간 + 멀티홉"이 필요한 이유를 보여 주는 데모 시나리오입니다.

| 유형 | 예시 | 필요한 것 |
|---|---|---|
| 현재 값 | 미르카 Q 쿨다운 지금 몇 초야? | 시간 사실의 "현재 유효" 조회 |
| 시점 값 | 9.5 때 미르카 Q 피해량은? | 유효 구간 조회 |
| 변경 이력 | 미르카 Q가 출시 후 어떻게 바뀌었어? | 엔티티 기준 타임라인 |
| 패치 요약 | 13.1에서 너프된 실험체는? | 패치 → 변경 → 대상 순회 |
| 멀티홉 | 13.1에서 너프된 실험체 중 망치를 쓰는 실험체의 스킬 변경만 보여 줘 | 패치 → 변경 → 스킬 → 실험체 → 무기군 |
| 멀티홉 | 이번에 상향된 아이템을 주로 쓰는 무기군의 실험체는? | 패치 → 변경 → 아이템 → 무기군 → 실험체 |
| 되돌림 탐지 | 지난번 너프가 이번에 롤백됐어? | 같은 (대상, 속성)의 연속 변경 비교 |

### 4.2 노드

| 노드 | 주요 속성 | 비고 |
|---|---|---|
| `Patch` | version(예: 13.1), seq(정렬용 정수), released_at, season, title, url, is_hotfix | `[수정]` 제목은 같은 글의 개정. 글 ID로 식별 |
| `Section` | category(실험체/아이템/특성/시스템/코발트 프로토콜/버그 수정 등), heading | HTML 소제목 구조 그대로 |
| `Character`(실험체) | canonical_name, aliases, role(탱커/전사 등) | 별칭 표로 한·영 이름 연결 |
| `Skill` | key(P/Q/W/E/R/무기 스킬), name | 실험체에 속함 |
| `WeaponType`(무기군) | name(망치, 글러브 등) | 실험체와 아이템을 잇는 다리 |
| `Item` | name, slot(무기/머리/옷/팔/다리), grade | |
| `Trait`(특성), `Area`(지역), `Mode`(랭크, 코발트 프로토콜) | name | 필요할 때 추가 |
| `Attribute` | name(피해량, 쿨다운, 계수, 이동 속도 등), unit | 수치 변경의 속성 축 |
| `Change` | direction(buff/nerf/adjust/new/remove/bugfix), old_text, new_text, old_value, new_value, raw_line | 패치노트 한 줄 단위의 변경 사건 |
| `Chunk` | text, embedding, patch_id, section_id | 벡터 검색 단위. 엔티티 한 덩어리(예: "미르카" 블록) 크기로 자름 |

### 4.3 관계

```
(Patch)-[:NEXT]->(Patch)
(Patch)-[:HAS_SECTION]->(Section)-[:HAS_CHUNK]->(Chunk)
(Patch)-[:CONTAINS]->(Change)
(Change)-[:TARGETS]->(Character | Skill | Item | Trait | Area)
(Change)-[:ON_ATTRIBUTE]->(Attribute)
(Change)-[:EVIDENCED_BY]->(Chunk)
(Change)-[:REVERTS]->(Change)            같은 대상·속성에서 이전 값으로 돌아간 경우
(Skill)-[:SKILL_OF]->(Character)
(Character)-[:USES]->(WeaponType)
(Item)-[:FOR_WEAPON]->(WeaponType)
(Character)-[:INTRODUCED_IN]->(Patch)
(Chunk)-[:MENTIONS]->(Character | Skill | Item ...)
```

### 4.4 시간에 따라 바뀌는 지식

"그래프에 최신 값만 두기"가 아니라, **수치 사실을 유효 구간이 있는 행으로 쌓습니다.**

```sql
CREATE TABLE attribute_fact (
  id            bigserial PRIMARY KEY,
  entity_id     bigint NOT NULL REFERENCES entity(id),
  attribute_id  bigint NOT NULL REFERENCES attribute(id),
  value_text    text   NOT NULL,          -- "60/95/130/165/200(+스킬 증폭의 50%)" 원문
  value_num     numeric[],                -- 파싱 가능하면 레벨별 수치
  valid_from    int    NOT NULL,          -- patch.seq
  valid_to      int,                      -- NULL = 현재 유효
  source_change bigint REFERENCES change(id),
  recorded_at   timestamptz NOT NULL DEFAULT now(),   -- 수집 시각(트랜잭션 시간)
  superseded_at timestamptz,                           -- 수정 공지로 정정되면 기록
  EXCLUDE USING gist (entity_id WITH =, attribute_id WITH =,
                      int4range(valid_from, valid_to) WITH &&)
    WHERE (superseded_at IS NULL)
);
```

- **유효 시간(valid time)**: `valid_from`, `valid_to`를 패치 순번으로 둡니다. 날짜보다 패치 순번이 게임 도메인에 맞고, 핫픽스도 순번 사이에 끼울 수 있습니다(예: 13.1 = 1310, 13.1a = 1311).
- **기록 시간(transaction time)**: `recorded_at`, `superseded_at`. 공지가 `[수정]`으로 바뀌면 기존 사실을 지우지 않고 `superseded_at`을 찍은 뒤 새 행을 넣습니다. "그때 우리가 알던 값"과 "정정된 값"을 구분할 수 있습니다.
- **겹침 방지**: `btree_gist` 배제 제약으로 같은 대상·속성의 유효 구간이 겹치지 않게 DB가 막아 줍니다.
- **갱신 규칙**: 새 패치에서 (대상, 속성) 변경이 나오면, 현재 행의 `valid_to`를 새 패치 순번으로 닫고 새 행을 엽니다. 한 트랜잭션으로 처리합니다.
- **조회**
  - 현재 값: `WHERE valid_to IS NULL AND superseded_at IS NULL`
  - 시점 값: `WHERE int4range(valid_from, valid_to) @> :patch_seq`
  - 이력: `ORDER BY valid_from`
- **초기값 문제**: 패치노트에는 바뀐 값만 나옵니다. 출시 패치 이전 값은 알 수 없으므로 첫 사실의 `valid_from`을 "처음 관측된 패치"로 두고, 답변에 "수집 범위 이전 값은 모름"을 명시합니다. 이터널 리턴 공식 Open API의 게임 데이터(실험체, 아이템 메타)로 엔티티 사전과 현재 값을 보강할 수 있는지는 확인이 필요합니다.
- **벡터 쪽 시간 처리**: `Chunk`에 `patch_seq`를 두어 벡터 검색에 시간 범위 필터를 겁니다. 오래된 패치 청크가 최신 질문에 끼어드는 것을 막습니다.

### 4.5 수집과 추출 파이프라인

1. **수집**: 글 ID를 순회하거나 목록 API로 패치노트 글을 찾고, 원본 HTML과 본문(`.er-article-detail__content`)을 `raw_document`에 저장합니다(내용 해시로 변경 감지).
2. **구조 파싱(규칙 기반)**: 소제목 계층(h2/h3/h5)으로 Section과 대상 블록을 자릅니다. `A → B` 형태의 수치 변경 줄은 정규식으로 먼저 뽑습니다.
3. **LLM 추출(구조화 출력)**: 규칙으로 못 뽑은 줄만 JSON 스키마로 추출합니다(대상, 스킬 키, 속성, 이전 값, 새 값, 방향). 결과는 엔티티 사전과 대조해 모르는 이름은 `pending_entity`로 보내고 자동 생성하지 않습니다.
4. **엔티티 정규화**: 별칭 표 + `pg_trgm` 유사도. 한·영 이름을 같은 노드로 묶습니다.
5. **시간 사실 갱신**: 4.4절 규칙으로 `attribute_fact`를 닫고 엽니다.
6. **청크와 임베딩**: 대상 블록 단위 청크, 메타데이터(patch_seq, category, entity_ids)와 함께 임베딩 저장.
7. **그래프 투영 재생성**: 관계형 테이블에서 그래프(AGE)를 다시 만듭니다. 데이터가 작아(패치 수백 건, 변경 수만 건 규모) 전체 재생성이 수 초~수십 초면 끝납니다. 이중 쓰기 불일치가 생기지 않습니다.
8. **검증**: 패치별 추출 건수, 미해결 엔티티 수, 구간 제약 위반 0건을 로그로 남깁니다.

### 4.6 하이브리드·멀티홉 검색 흐름

```
질문
 │
 ├─ 1) 질의 분석(LLM, 구조화 출력)
 │     의도(현재 값/시점 값/이력/패치 요약/멀티홉/자유 질문),
 │     엔티티 후보, 시간 범위(패치 번호, "이번", "지난번"), 방향(너프/버프)
 │
 ├─ 2) 엔티티 연결: 별칭 표 → pg_trgm → 실패 시 벡터 검색 결과의 MENTIONS로 보강
 │
 ├─ 3) 병렬 검색
 │     a. 벡터: pgvector HNSW, patch_seq 범위 필터, top-k 청크
 │     b. 키워드: PostgreSQL 전문 검색 또는 trigram (스킬명, 수치 같은 정확 일치)
 │     c. 그래프: 연결된 엔티티에서 1~3홉 Cypher 탐색
 │        예) Patch{13.1} -CONTAINS-> Change{nerf} -TARGETS-> Skill -SKILL_OF-> Character -USES-> WeaponType{망치}
 │     d. 시간 사실: attribute_fact에서 현재/시점/이력 조회
 │
 ├─ 4) 병합과 순위: RRF(Reciprocal Rank Fusion)로 a·b를 합치고,
 │     그래프 경로에 포함된 청크(EVIDENCED_BY)는 가산점
 │
 ├─ 5) 컨텍스트 구성: 시간 사실은 표(패치별 값 타임라인), 근거는 원문 청크,
 │     모든 항목에 패치 버전과 URL
 │
 └─ 6) 답변 생성: 근거에 없는 수치는 말하지 않게 지시, 패치 버전과 링크를 인용
```

멀티홉 예시 쿼리(AGE Cypher를 SQL 안에서 호출):

```sql
SELECT * FROM cypher('er', $$
  MATCH (p:Patch {version:'13.1'})-[:CONTAINS]->(c:Change {direction:'nerf'})
        -[:TARGETS]->(s:Skill)-[:SKILL_OF]->(ch:Character)-[:USES]->(:WeaponType {name:'망치'})
  RETURN ch.canonical_name, s.key, c.old_text, c.new_text
$$) AS (character agtype, skill agtype, old agtype, new agtype);
```

의도가 "현재 값"이나 "이력"처럼 구조가 분명하면 벡터 검색을 건너뛰고 3c·3d만 써서 비용과 환각을 줄입니다. 자유 질문은 3a·3b 위주로 갑니다. 평가는 질문 유형별 골든 세트(30~50문항)를 만들어 "최신 전문 통째로 넣기"(현재 방식)와 비교합니다.

### 4.7 저장소 선택지 비교

| 기준 | A. PostgreSQL + pgvector + AGE | B. 별도 Neo4j 컨테이너 | C. PostgreSQL + pgvector + 인접 리스트 테이블 |
|---|---|---|---|
| 메모리 | 300~600MiB | 1.2~2GiB (JVM) | 300~500MiB |
| ARM 이미지 | `apache/age:release_PG17_1.7.0`이 arm64 제공. 단 pgvector가 없어 **커스텀 이미지 필요**(PGDG의 `postgresql-17-pgvector` 패키지 추가) | 공식 이미지 arm64 제공 | `pgvector/pgvector:pg17` arm64 제공, 그대로 사용 |
| 그래프 질의 | Cypher(일부 기능 제한), SQL과 한 쿼리에서 조합 | 완전한 Cypher, 경로 함수, 성숙한 도구 | 재귀 CTE. 2~3홉까지는 무난, 깊어지면 쿼리가 길어짐 |
| 벡터 검색 | pgvector | 내장 벡터 인덱스 | pgvector |
| 시간 사실(구간 제약) | SQL 테이블에서 GiST 배제 제약 | 속성으로 두고 앱에서 검증(제약 없음) | SQL 테이블에서 GiST 배제 제약 |
| 백업 | pg_dump 하나(그래프는 재생성) | Community는 온라인 백업 없음, 덤프 시 DB 중지 필요 | pg_dump 하나 |
| 운영 부담 | 커스텀 이미지 관리, AGE·PG 버전 결합 | 저장소 2개(관계형 데이터가 필요하면) | 가장 낮음 |
| 면접 설득력 | "PostgreSQL 안에서 그래프 DB(Cypher)와 벡터를 함께 운영" | "업계 표준 그래프 DB" 키워드가 가장 직관적 | 그래프 DB 경험으로는 약하게 보임 |
| app-in-toss 위험 | 낮음 | 중간(메모리) | 가장 낮음 |

**추천: A. PostgreSQL 17 + pgvector + Apache AGE, 단일 컨테이너**

- 서버의 실제 제약은 CPU 2코어와 "결제 서비스와 같은 호스트"라는 점입니다. A는 프로세스 하나, 메모리 1GiB 한도 안에서 벡터·그래프·시간 사실을 모두 처리합니다.
- 공고의 약점(그래프 DB, 하이브리드·멀티홉 검색, 시간에 따라 바뀌는 지식)을 한 저장소 안에서 모두 보여 줄 수 있습니다. Cypher 멀티홉, pgvector, GiST 배제 제약 기반 유효 구간이 한 시스템에 들어갑니다.
- 정본은 관계형 테이블(C와 같은 구조)에 두고 AGE 그래프는 투영으로 재생성하므로, AGE에서 막히는 일이 생겨도 C로 바로 물러설 수 있습니다. 반대로 B로 옮길 때도 투영 대상만 Neo4j로 바꾸면 됩니다.
- B는 서버에 충분히 들어가지만 JVM 메모리가 가장 크고, Community판 백업이 오프라인이라 이 서버 조건에서는 두 번째 선택지입니다. "Neo4j 이름을 꼭 이력서에 쓰고 싶다"면 B를 고르고 메모리 한도 2GiB로 운영하면 됩니다.

## 5. 배포 방안

### 5.1 Docker Compose(추천)와 systemd의 역할 분담

- 서버의 다른 서비스가 모두 Docker로 돌고, cgroup으로 메모리·CPU 한도를 거는 것이 가장 쉬워서 **봇과 DB는 Docker Compose**로 올립니다.
- **주기 작업(수집, 백업)은 systemd 타이머**가 `docker compose run --rm ...`을 부르는 방식으로 둡니다. 서버에 cron을 쓰는 곳이 없고, 타이머가 로그(journald)와 실패 상태를 남겨 주기 때문입니다.

### 5.2 구성안(초안, 아직 서버에 쓰지 않음)

위치: `/home/opc/er-graphrag/` (app-in-toss, harness-factory 폴더와 분리)
프로젝트 이름: `er-graphrag`

```yaml
name: er-graphrag

x-logging: &logging
  driver: json-file
  options: { max-size: "10m", max-file: "3" }

services:
  db:
    build: ./db                # FROM apache/age:release_PG17_1.7.0 + postgresql-17-pgvector
    restart: unless-stopped
    env_file: .env             # POSTGRES_PASSWORD 등, 권한 600
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./db/init:/docker-entrypoint-initdb.d:ro   # database, 계정, 확장 생성
    command: >
      postgres -c shared_buffers=256MB -c effective_cache_size=768MB
               -c work_mem=8MB -c maintenance_work_mem=128MB
               -c max_connections=20 -c shared_preload_libraries=age
    mem_limit: 1g
    cpus: 0.75
    shm_size: 256m
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 10s
      retries: 5
    networks: [internal]
    logging: *logging
    # ports 없음: 외부에 열지 않음

  bot:
    build: ./bot               # python:3.12-slim, 버전 고정 requirements
    restart: unless-stopped
    env_file: .env.bot         # DISCORD_TOKEN, LLM 키, DATABASE_URL(erbot_app)
    depends_on: { db: { condition: service_healthy } }
    mem_limit: 384m
    cpus: 0.5
    networks: [internal, egress]
    logging: *logging

  ingest:
    build: ./bot
    command: ["python", "-m", "ingest"]
    profiles: ["jobs"]         # up으로는 안 뜨고, 타이머가 run --rm 으로 실행
    env_file: .env.bot
    mem_limit: 512m
    cpus: 0.75
    networks: [internal, egress]
    logging: *logging

networks:
  internal: { internal: true } # DB는 인터넷과 다른 컨테이너에서 격리
  egress: {}                   # 봇의 디스코드·LLM 아웃바운드용

volumes:
  pgdata:
```

### 5.3 재시작 정책과 한도

| 서비스 | 재시작 | 메모리 | CPU | 비고 |
|---|---|---|---|---|
| db | unless-stopped | 1g | 0.75 | 헬스체크 |
| bot | unless-stopped | 384m | 0.5 | 디스코드 재연결은 discord.py가 처리 |
| ingest | 없음(1회성) | 512m | 0.75 | 타이머가 하루 1~2회 실행. 새 글이 없으면 바로 종료 |
| 백업 | 없음(1회성) | db 컨테이너 안에서 실행 | | 매일 새벽 |

세 서비스 한도 합이 약 1.9GiB이고 가용 메모리 8.5GiB의 4분의 1 미만이라, 최악의 경우에도 app-in-toss가 쓸 메모리를 남깁니다.

### 5.4 배포 순서(제안)

1. 로컬(Mac, Apple Silicon도 arm64)에서 이미지 빌드와 테스트
2. 서버에 `/home/opc/er-graphrag/` 생성, `.env`, `.env.bot` 작성(권한 600)
3. `docker compose up -d db` → 초기화 스크립트 확인 → `docker compose run --rm ingest`로 과거 패치 백필
4. `docker compose up -d bot`
5. systemd 타이머 2개(`er-graphrag-ingest.timer`, `er-graphrag-backup.timer`) 등록
6. 배포 후 `docker stats`로 한도 내 동작 확인, app-in-toss 응답 확인

## 6. 확장: 실험체별 성과 지표 분석

패치노트 Q&A에서 한 단계 나아가, **실험체마다 버전별로 무엇이 바뀌었고, 무엇과 연결돼 있으며, 지표가 어떻게 움직였는지**를 함께 보는 분석 봇으로 키우는 설계입니다. 패치노트 그래프(4절)에 경기 기록 기반 지표를 붙입니다.

### 6.1 데이터 소스: 이터널 리턴 Open API

- 포털: https://developer.eternalreturn.io (계정은 개발자 디스코드 초대제)
- 키: 개인용 키는 계정 생성 즉시 발급, 하루 안에 사용 가능, **초당 1요청**. 디스코드 봇과 연구 용도가 허용 범위로 안내돼 있습니다. 공개 서비스 규모로 키우려면 프로덕션 키(초당 50요청)를 디스코드에서 따로 요청합니다.
- 현재 상태(2026-11-24): 포털 로그인과 API 구독이 된 상태입니다. 엔드포인트별 분석은 [ER_API.md](ER_API.md)에 정리했습니다(공식 상세 문서 2026-11-17판과 이용약관 기준, 실제 호출은 아직 안 함).
- 분석에 중요한 것만 요약하면:
  - **경기 단위 조회 `/v1/games/{gameId}`가 있습니다.** 요청 1번에 한 경기 참가자 전원의 기록이 옵니다.
  - 사용자 조회는 닉네임으로 받은 **임시 userId** 기준이고, 닉네임이 바뀌면 초기화됩니다. 유저 경기 목록은 **최근 90일**, 페이지당 약 10건입니다.
  - 상위 랭커 목록은 닉네임만 주므로 닉네임 조회를 한 번 더 거칩니다. 랭킹은 랭크 스쿼드만 지원합니다.
  - 경기 기록에 `victory`, `gameRank`, `teamNumber`, `killDetails`/`deathDetails`(상대 실험체별 킬·데스), `equipment`, 증강(`trait*`), `versionSeason`/`versionMajor`/`versionMinor`, `mmrAvg`가 있습니다.
  - `mmrBefore`, `mmrAfter`는 문서상 "일부 사용자에게만 제공"이지만, 이 계정 키로는 값이 옵니다(2026-11-24 실측).
  - 한도는 대시보드 기준 초당 1요청, burst 2, 일·월 쿼터 표기 없음입니다. 하루 이론상 86,400호출(약 7만 경기)입니다(ER_API.md 8절).
  - 랭크 스쿼드 1경기는 24명, 8팀이라 기본 승률은 12.5%입니다. 현재 시즌 ID는 43이고, 13.1 패치 경기는 `versionMajor=1`, `versionMinor=0`으로 기록됩니다.
  - `/v2/data/hash`로 데이터 테이블별 해시를, `/v1/l10n/Korean`으로 한국어 이름을 받을 수 있습니다.
- **실험체별 승률을 바로 주는 엔드포인트는 없습니다.** 경기 기록을 모아 직접 집계합니다.

### 6.2 수집 설계

1. **표본 씨앗**: 상위 랭커 목록(닉네임) → 닉네임 조회로 임시 userId → 유저 경기 목록에서 gameId를 모읍니다. 수집한 경기의 다른 참가자 닉네임으로 같은 과정을 반복해 표본을 넓힙니다. userId는 닉네임이 바뀌면 초기화되므로 저장하지 않습니다.
2. **경기 단위 수집**: `/v1/games/{gameId}`로 참가자 전원 기록을 한 번에 받습니다. 새 경기 1건당 요청이 약 1.1~1.3번이라 초당 1요청으로 시간당 약 3천 경기를 모읍니다.
3. **중복 제거**: `(gameId, teamNumber, characterNum)` 또는 경기 안 순번으로 기본키를 잡습니다(경기 기록에 영구 유저 번호가 문서상 보이지 않음). 이미 받은 경기는 다시 요청하지 않습니다.
4. **소급 불가**: 유저 경기 목록은 최근 90일까지만 나오므로 과거 시즌 지표는 모을 수 없습니다. 지표는 수집 시작 시점부터 쌓이고, 패치노트 그래프만 과거까지 갑니다.
5. **속도 제어**: 토큰 버킷으로 초당 0.9요청. 성공은 HTTP 200과 본문 `code == 200`을 둘 다 확인합니다(HTTP 200 + `code 404`가 올 수 있음). 429는 `Retry-After`를 따르고, 403은 요청 제한이 아니므로 재시도하지 않습니다.
6. **패치 매핑**: `versionSeason`, `versionMajor`, `versionMinor`를 4절의 `Patch.seq`에 맞춥니다. 대응이 맞지 않으면 `startDtm`과 패치 점검 종료 시각으로 매핑합니다. 핫픽스 경계도 이 방식으로 나눕니다.
7. **티어 구간**: 개인 `mmrBefore`로 구간을 나눕니다(이 키로 값이 옴. 빠지는 경우엔 팀 평균 `mmrAvg`로 대체). 상위 랭커에서 출발한 표본은 상위 티어에 치우치므로, 모든 지표에 "어느 티어 기준인지"를 함께 기록합니다. 봇이 섞인 경기(`botAdded > 0`)는 뺍니다.
8. **개인정보와 약관**: 약관은 "획득 정보로 개인을 식별 가능한 상태로 제3자에게 공개"를 금지합니다. 닉네임은 수집 중 메모리에서만 쓰고 저장하지 않습니다. 봇은 집계 결과만 보여 주고 닉네임 전적 검색은 넣지 않습니다. 약관에 "콘텐츠를 다운로드해 보관하거나 타인에게 제공"을 금지하는 문구도 있어, 집계 목적 저장이 괜찮은지 개발자 디스코드에서 확인받는 것을 권합니다(ER_API.md 5절).
9. **메타데이터 스냅샷**: `/v2/data/hash`를 매일 저장하고 해시가 바뀐 테이블만 다시 받습니다. 아이템·특성 같은 코드값은 버전마다 뜻이 바뀔 수 있어, 경기는 그 버전의 스냅샷으로 해석합니다. 스냅샷 사이의 행 차이는 그 자체로 "실제 데이터가 바뀐 시점"이라 4.4절 시간 사실의 두 번째 출처가 됩니다.

**필요 표본 규모(예시)**: 기본 승률을 12.5%(8팀 가정)로 잡으면, 한 실험체가 한 패치에서 1,000판이면 95% 신뢰구간이 약 ±2%p입니다. 실험체 80여 명, 픽 편차를 감안해 패치당 1만~2만 경기를 목표로 하면, 초당 1요청으로도 하루 몇 시간 안에 모읍니다.

### 6.3 저장 구조 (PostgreSQL, 4절과 같은 DB)

| 테이블 | 내용 | 규모 감 |
|---|---|---|
| `game` | gameId, patch_seq, season, mode, team_mode, started_at, duration | 패치당 1만~2만 행 |
| `game_participant` | gameId, team_no, character_id, weapon_type_id, game_rank, victory, kills, assists, deaths, damage, mmr_avg, tier_band, kill_details(jsonb), death_details(jsonb), equipment(jsonb), traits(jsonb) | 패치당 수십만 행, 약 100~300MB(인덱스 포함). `patch_seq`로 파티션 |
| `character_patch_stat` | (patch, character, weapon, tier_band, mode)별 판수, 픽률, 승률, top3 비율, 평균 순위, 평균 킬, 평균 피해량, Wilson 신뢰구간 | 집계 결과. 야간 갱신 |
| `stat_shift` | 연속한 두 패치 사이의 지표 변화량, 2비율 z검정 p값, 유의 여부 | 집계 결과 |
| `pair_stat` | 같은 팀 실험체 쌍의 판수, 승률, 기대 대비 비율(lift) | 집계 결과 |
| `kill_matrix` | 킬한 실험체 → 죽은 실험체 횟수와, 픽률로 보정한 기대 대비 비율 | 집계 결과 |
| `raw_game_json` | 원본 응답(압축), 14일 보관 | 재처리용 |

1년(패치 약 26개)이면 수 GB 수준이라 디스크 여유(166G)에 비해 작습니다.

### 6.4 "관계성"으로 볼 것

| 관계 | 계산 | 그래프 표현 |
|---|---|---|
| 직접 변경과 지표 변화 | 해당 패치에서 이 실험체를 대상으로 한 `Change`와 `stat_shift` | `(Change)-[:CO_OCCURS_WITH {path:'direct'}]->(StatShift)` |
| 간접 변경과 지표 변화(멀티홉) | 아이템이나 무기군이 바뀌었을 때, 그 무기군을 쓰는 실험체의 지표 변화 | `(Change)-[:TARGETS]->(Item)-[:FOR_WEAPON]->(WeaponType)<-[:USES]-(Character)` 경로를 찾아 `CO_OCCURS_WITH {path:'item'}` |
| 팀 조합 시너지 | 같은 경기·같은 팀 쌍의 승률을 각자 승률로 기대한 값과 비교 | `(Character)-[:SYNERGY {patch, n, lift}]->(Character)` |
| 상성 | 경기 기록의 `killDetails`, `deathDetails`(상대 실험체 코드별 킬·데스)를 모아 픽률로 보정 | `(Character)-[:PREYS_ON {patch, n, ratio}]->(Character)` |
| 대체 관계 | 같은 역할군에서 한 실험체 픽률이 떨어진 패치에 다른 실험체 픽률이 오른 경우 | `(Character)-[:SUBSTITUTED_BY {patch}]->(Character)` |
| 빌드 변화 | 아이템 변경 전후 `equipment` 채택률 | `(Item)-[:ADOPTION {patch, rate}]` 속성 |

그래프 노드 추가: `StatSnapshot`(패치·실험체·무기·티어별 지표, `IN`→Patch, `OF`→Character, `WITH_WEAPON`→WeaponType), `StatShift`(두 패치 사이 변화, `OF`→Character, `FROM`/`TO`→Patch). 4.5절의 "그래프 투영 재생성" 단계에 함께 넣습니다.

멀티홉 예시 질문과 경로:

> "13.1 이후 승률이 크게 오른 실험체와, 그 이유가 될 만한 변경을 보여 줘"

```
(Patch 13.1)<-[:TO]-(StatShift {significant:true, delta_win>0})-[:OF]->(Character)
  ├─ 직접: (Change)-[:TARGETS]->(Skill)-[:SKILL_OF]->(Character)
  └─ 간접: (Change)-[:TARGETS]->(Item)-[:FOR_WEAPON]->(WeaponType)<-[:USES]-(Character)
```

### 6.5 해석 원칙 (답변 품질과 신뢰)

- **인과가 아니라 동시 발생**으로 말합니다. "때문에"가 아니라 "같은 패치에 이런 변경이 있었고, 지표는 이렇게 움직였다"로 표현합니다.
- 숫자에는 항상 **판수(n)와 신뢰구간**을 붙이고, n이 기준(예: 300판) 미만이면 "표본 부족"으로 표시합니다.
- 함께 알려 줄 교란 요인: 시즌 시작과 MMR 초기화, 신규 실험체 출시, 패치 중간 핫픽스, 이벤트와 스킨 출시, 표본의 티어 치우침
- 유의성은 2비율 z검정 기준으로 표시하되, 여러 실험체를 동시에 비교하므로 "유의"를 과신하지 않게 다중 비교 보정(예: Benjamini-Hochberg)을 적용합니다.
- LLM은 계산하지 않습니다. 수치는 모두 아래 도구 함수의 SQL 결과에서 가져오고, LLM은 고르고 설명만 합니다.

### 6.6 봇 구조: 분석 도구 호출형

자유 형식 Text-to-SQL 대신, 검증된 분석 함수를 도구로 주고 LLM이 고르게 합니다(도구 호출). 잘못된 SQL이나 지어낸 수치를 막기 쉽습니다.

| 도구 | 입력 | 출력 |
|---|---|---|
| `character_timeline` | 실험체, 패치 범위, 티어, 모드 | 패치별 지표 표 + 같은 패치의 변경 목록 |
| `patch_impact` | 패치 | 유의하게 움직인 실험체와 직접·간접 변경 경로 |
| `compare_patches` | 실험체, 패치 2개 | 지표 차이, 신뢰구간, 그 사이 변경 이력(`attribute_fact`) |
| `related_characters` | 실험체, 패치 | 시너지, 상성, 대체 관계 상위 목록 |
| `patchnote_search` | 질문 | 4.6절 하이브리드 검색 결과(원문 근거) |

출력: 디스코드 임베드 표와, 필요할 때 matplotlib PNG(패치별 승률 선 그래프, 신뢰구간 띠, 변경이 있던 패치에 표시)를 첨부합니다.

### 6.7 배포와 리소스 영향

- 5.2절 구성에 `collector` 서비스를 추가합니다. 상시 실행(초당 0.9요청), `mem_limit: 256m`, `cpus: 0.25`, `restart: unless-stopped`, 내부·외부 네트워크 모두 연결
- 집계는 매일 새벽 systemd 타이머로 `docker compose run --rm aggregate` 실행. 집계 세션에서만 `work_mem`을 32MB로 올립니다.
- 데이터가 늘면 DB `mem_limit`를 1g에서 1.5g로 올리는 것을 검토합니다. 그래도 새 스택 전체가 2.5GiB 안쪽이라 app-in-toss 몫은 충분히 남습니다.
- API 키는 봇 전용 `.env.bot`에만 둡니다.

### 6.8 단계별 진행

1. **API 확인**: 문서 분석과 실측은 끝났습니다(ER_API.md 6~8절). 남은 것은 13.2 패치 이후 버전 필드 대응 재확인과, 개발자 디스코드에 집계 목적 저장이 괜찮은지 묻는 것입니다.
2. **메타데이터 적재**: `Character`, `CharacterMastery`, `ItemWeapon`, `ItemArmor`, `Season` 테이블과 한국어·영어 언어 파일로 엔티티 사전과 `USES`, `FOR_WEAPON` 간선을 만듭니다. 4.5절의 엔티티 정규화와 4.4절 초기값 문제를 함께 줄입니다.
3. **패치노트 그래프**(4절)
4. **경기 수집기와 집계 테이블**
5. **그래프 연결**: `StatSnapshot`, `StatShift`, `CO_OCCURS_WITH`, `SYNERGY` 등
6. **분석 도구와 차트**, 평가 세트(질문 유형별 골든 세트에 "지표 질문" 추가)

## 7. 사용자가 결정할 것

1. **전제 변경 수용**: 서버에 기존 DB가 없습니다. 봇 전용 PostgreSQL 컨테이너를 새로 띄워도 될까요?
2. **Harness Factory 상태**: 2026-10-27에 멈췄고 도메인은 지금 app-in-toss API를 보여 줍니다. 의도한 것인지, 다시 살릴 계획이 있는지 정해야 합니다. 살린다면 80/443을 Caddy와 나눠 쓰는 라우팅이 필요합니다. 메모리 기록(`harness-maker-project.md`)의 서버 설명도 갱신이 필요합니다.
3. **저장소**: A(PostgreSQL + pgvector + AGE, 추천), B(Neo4j), C(인접 리스트) 중 선택
4. **LLM 제공자와 키**: OpenAI 직접 호출 유지, 또는 OpenRouter. app-in-toss 키는 재사용하지 말고 봇 전용 키를 쓰는 것을 권합니다.
5. **임베딩 모델**: 예) OpenAI `text-embedding-3-small`(1536차원) 또는 다국어 모델. 한국어 패치노트 품질과 비용 기준으로 결정
6. **백필 범위**: 몇 시즌 전 패치부터 모을지, 핫픽스·`[수정]` 공지 포함 여부, 한국어만 할지
7. **디스코드 앱**: 기존 봇 토큰 재사용 여부, 접속할 서버, 접두사 명령(`!patchnote`) 유지 또는 슬래시 명령 전환
8. **수집 주기**: 하루 1회 / 2회 / 수동
9. **백업 위치**: 서버 로컬만, 또는 OCI Object Storage 원격 사본 추가
10. **저장소 공개**: 같은 저장소(Kimyongari/DiscordBot)를 키워 공개 포트폴리오로 쓸지, 새 저장소로 분리할지
11. **정리 제안 실행 여부**(급하지 않음): OCI 보안 목록의 8000/tcp 닫기, Docker 로그 크기 전역 설정, 빌드 캐시 정리
12. **지표 분석 대상 모드**: 랭크 스쿼드만 볼지, 일반·코발트 프로토콜 등도 볼지
13. **티어 구간과 패치당 목표 표본**: 예) 다이아 이상 / 전체, 패치당 1만 경기
14. **수집 방식**: 상시 수집기 또는 하루 몇 시간만 도는 타이머
15. **프로덕션 키 신청 여부**: 개인 디스코드 서버에서만 쓰면 개인용 키로 충분, 공개 봇으로 키우면 신청
16. **봇 출력 형태**: 표만 / 표 + 차트 이미지
17. **진행 순서**: 6.8절 순서대로 패치노트 그래프부터 할지, 지표 수집부터 할지. 지표는 90일 넘게 소급할 수 없으니 수집기를 일찍 켤수록 패치별 비교 데이터가 많이 쌓입니다.
18. **원본 응답 보관 기간**: 경기 1건 원본이 약 260KB라 1만 경기면 약 2.6GB입니다. 압축 보관 기간(예: 14일)을 정해야 합니다.
