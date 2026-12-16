# 에리봇 (erbot)

이터널 리턴 패치노트와 전적을 디스코드에서 물어보면 답해 주는 봇입니다.
기능마다 MCP 서버로 도구화하고, LLM 에이전트가 질문에 맞는 도구를 골라 부르며 답합니다.
패치노트 349개를 **지식그래프(PostgreSQL + Apache AGE)와 벡터(pgvector)** 로 엮어,
내 전적에 맞춘 패치 브리핑, 여러 단계의 파급 효과, 뜻으로 찾는 검색을 합니다(GraphRAG).

```
@에리봇 이번 패치에 미르카 뭐 바뀌었어?
→ 13.1 패치(2026-11-19)에서 R 다운버스트만 바뀌었어요.
  - 사거리 5m → 5.5m
  - 에어본 지속 시간 0.8초 → 1초
```

## 기능

| 기능 | 내용 |
|---|---|
| 패치노트 질의응답 | 공식 패치노트를 버전별로 수집하고, 한 줄 한 줄을 **실험체 / 아이템 / 특성 / 아이템 스킬 / 지역 / 시스템** 대상별로 나눠 저장. 대상별 변경 이력, 버전별 요약, 키워드 검색 (함수 호출) |
| 시점 질문 | "9.5 때 가넷 E 쿨다운?", "이 값 언제부터야?", "되돌린 조정 있어?" `A → B` 줄 1만 4천여 개를 유효 구간이 있는 **시점 사실**로 정리. 버전을 안 말하면 최신 기준이고, 답 끝에 항상 기준 버전을 적음 |
| 전적 | 닉네임으로 이번 시즌 랭크와 최근 20게임 (dak.gg 구성, LLM 없이 카드 이미지) |
| **맞춤 패치 브리핑** (GraphRAG) | 내 최근 20게임의 실험체·무기군·장비·증강에서 출발해 그래프를 1~3단계 따라가, 이번 패치에서 **나와 이어진 변경만** 영향이 큰 순서로. "체이서(5회 맞춤) → 재료 VF 혈액 샘플"처럼 왜 관련 있는지 경로를 보여 줌 |
| **파급 효과** (GraphRAG) | 아이템·재료·고유 효과·무기 스킬 변경이 무기군을 거쳐 어떤 실험체에 간접 영향을 주는지 (Cypher 멀티홉) |
| **의미 검색** (GraphRAG) | "교전 능력 보완하려고 상향된 실험체"처럼 이름 없이 서술한 질문. 벡터+키워드 하이브리드(RRF) 뒤 그래프로 같은 패치의 연결 변경과 이전·이후 변경을 붙임 |
| **전체 통계** (메타) | "이번 시즌 루치아 어때?", "루치아 첫템 뭐 가?", "투척 중에 뭐가 좋아?" 에리봇이 랭크 스쿼드 경기를 표본으로 모아(하루 최대 3,000경기, 닉네임은 저장 안 함) 실험체 승률·픽률·평균 순위, 첫템·최종 장비·증강 채택률, 실험체 순위를 집계. 답에 표본 크기와 기간을 붙임 |
| **플레이 분석** | "OOO 분석해줘" 최근 랭크 40판을 공식 점수 규칙(생존 점수 + 처치 점수 − 입장료)으로 나눠 같은 점수대 평균과 비교. RP가 벌리는 곳과 새는 곳, 플레이스타일, RP와 관련이 큰 요인별 내 위치, 올리는 방법, 실험체 궁합, 빌드, 죽는 패턴 ([docs/PLAY_DIAGNOSIS.md](docs/PLAY_DIAGNOSIS.md)) |
| **이름 확인** | 닉네임은 아무 말이나 될 수 있어서(흔한 낱말, 문장, 실험체 이름), 답하기 전에 질문이 무엇을 청하는지(전적처럼 사람에게만 있는 것인지, 승률처럼 실험체에도 있는 것인지)를 읽고 그 대상을 게임 사전과 맞춰 닉네임 후보를 정한 뒤, 전적 서버에 실제로 있는지 확인해 에이전트에 알려 줌 ([docs/NAME_ROUTING.md](docs/NAME_ROUTING.md)) |
| 대화 | 멘션이나 DM으로 자유롭게 질문. "그럼 Q는?"처럼 이어지는 질문도 이해 |

## 사용법 (디스코드)

- 봇을 멘션하거나 DM으로 물어보면 됩니다.
- 명령은 두 개뿐입니다. 기능은 모두 MCP 도구로 나뉘어 있고, 에이전트가 질문을 읽고 알맞은 도구를 고릅니다.
  - `/질문 내용` 패치 요약, 변경 이력, 시점 수치, 맞춤 브리핑("닉네임 OOO 기준 브리핑"), 파급 효과, 의미 검색 등 무엇이든
  - `/전적 닉네임` 이번 시즌 요약과 최근 20게임 카드. LLM 없이 바로 (기본은 나만 보기, `공개` 옵션으로 채널 공개)

## 구조

```
src/erbot/
├── config.py              환경변수
├── app.py                 구성 요소 조립 (CLI와 봇이 공유)
├── cli.py                 erbot sync / ask / history / graph / eval / stats / bot
├── common/                공통: PostgreSQL 연결과 테이블(db.py), ER Open API 클라이언트, 프로세스 간 요청 간격 제한
├── gamedata/              ER API 데이터 테이블 + 한국어 이름 사전 (실험체·아이템·특성·스킬)
│   ├── entities.py          게임 낱말 사전: 질문 속 말이 실험체·장비·특성·용어 중 무엇인지
│   ├── glossary.py          게임 용어와 줄임말(모드, 시스템, 능력치, 은어, 티어) 자료
│   └── rank_rules.py        시즌 랭크 점수표(생존·처치 점수, 입장료). 분석과 프롬프트가 같이 씀
├── patchnotes/            패치노트 기능
│   ├── crawler.py           공식 사이트 목록 JSON + 본문 HTML 수집
│   ├── parser.py            HTML → 카테고리/제목/목록 구조
│   ├── classifier.py        줄마다 실험체·아이템·특성 등 대상 판정 (이름 사전 매칭)
│   ├── repository.py        저장·조회 (pn_patch, pn_entity, pn_change, pn_comment)
│   ├── facts.py             "속성 A → B" 줄 → 시점 사실(pn_fact: 이전값·새값·유효 구간·상향/하향·되돌림)
│   ├── temporal.py          시점 질의 (그 버전 때 값, 수치 변화, 되돌린 조정)
│   ├── queries.py, views.py 조회 기능과 텍스트 출력
│   └── server.py            MCP 서버 (도구 9개)
├── records/               전적 기능
│   ├── service.py, views.py
│   ├── diagnosis.py         플레이 분석 리포트(RP 구조, 플레이스타일, 요인별 위치, 조언)
│   ├── insights.py          실험체 궁합, 빌드 비교, 최근 흐름
│   └── server.py            MCP 서버
├── graph/                 GraphRAG 기능
│   ├── ontology.py          관계형 테이블 → 노드·간선·검색 문서 (실험체-스킬-무기군-아이템-재료-고유 효과-특성-패치)
│   ├── store.py             PostgreSQL 연결: Apache AGE(Cypher) + pgvector
│   ├── loader.py            그래프 적재(라벨 테이블에 SQL로 대량 적재) + 임베딩(내용 해시 캐시)
│   ├── embeddings.py        OpenRouter 임베딩 (baai/bge-m3, 1024차원)
│   ├── queries.py           Cypher 멀티홉 질의, 벡터·키워드 검색
│   ├── service.py           맞춤 브리핑, 파급 효과, 하이브리드 검색과 출력
│   └── server.py            MCP 서버 (도구 3개)
├── meta/                  전체 통계(메타)
│   ├── collector.py         랭크 경기 수집기 (하루 한도, API 한도에 걸리면 쉬었다 이어 감, 닉네임 미저장)
│   ├── rollup.py            경기 -> 요약표, 오래된 패치 경기 정리(요약표는 남김)
│   ├── stats.py             실험체 성적, 빌드, 순위 조회
│   ├── factors.py           플레이 요인(시점별 팀 킬·크레딧 등)이 RP·등수와 얼마나 같이 움직이는지
│   ├── service.py           수집 -> 요약 -> 정리 한 번
│   └── server.py            MCP 서버 (도구 3개)
├── evaluation/            평가
│   ├── runner.py, rag_vs_graph.py  정답 세트로 검색 방식·답변 비교
│   ├── routing_eval.py      닉네임·게임 이름 판별과 도구 고르기 (eval/routing.json, routing_holdout.json)
│   └── base_eval.py         게임 기본 지식 (eval/base_knowledge.json)
├── agent/                 에이전트
│   ├── mcp_hub.py           MCP 서버들을 stdio로 띄우고 도구를 '서버__도구'로 모음
│   ├── names.py             이름 확인: 사전 대조 → 메시지 읽기(작은 LLM 호출 1번)와 판정표 → 전적 서버 확인
│   ├── agent.py             LLM 도구 호출 루프
│   ├── llm.py, prompts.py   Claude API 클라이언트, 시스템 프롬프트
└── discord_bot/           디스코드: 멘션 대화, 슬래시 명령, 대화 기억, 메시지 모양
```

질문 하나의 흐름:

```
디스코드 메시지 → 이름 확인(게임 사전 대조, 메시지 읽기와 판정, 전적 서버 확인) → 확인한 사실을 질문 뒤에 붙임
              → Agent → Claude(Claude API)가 도구 선택
                       → McpHub → patchnotes / records / graph / meta MCP 서버 (stdio 하위 프로세스)
                       → 결과를 LLM에 돌려줌 → ... → 최종 답변 (+ 📌 기준 버전)
```

플레이 분석 리포트처럼 도구가 완성된 글을 내는 경우에는 모델이 다시 쓰지 않고 그 글을 그대로 답으로 보냅니다
(숫자가 바뀌거나 빠지지 않고, 모델 호출이 한 번 줄어듭니다).

### 저장소

데이터는 모두 PostgreSQL 데이터베이스 하나(`erbot`)에 있습니다. SQLite 파일은 쓰지 않습니다.

| 스키마 | 내용 | 코드 |
|---|---|---|
| `erbot_data` | 게임 데이터(`gd_*`)와 패치노트(`pn_*`) 테이블 | `common/db.py` |
| `public` | 검색 문서와 임베딩(`change_doc`, `embedding_cache`, `graph_meta`) | `graph/store.py` |
| `erbot` | Apache AGE 그래프(노드·간선 라벨 테이블). 그래프를 다시 만들 때 통째로 지우고 새로 만듭니다 | `graph/loader.py` |

- 이 데이터베이스는 기본 `search_path`의 맨 앞이 `ag_catalog`라서(`docker/graphdb/init.sql`), 관계형 연결은 접속할 때 `search_path`를 `erbot_data` 하나로 고정합니다. 테이블은 처음 접속할 때 만들어집니다.
- 봇 본체와 MCP 서버 3개는 서로 다른 프로세스이고, 각자 DB에 따로 접속합니다. 주소는 모두 `GRAPH_DB_URL`(로컬은 `GRAPH_DB_PASSWORD`) 하나입니다.
- `ERBOT_DATA_DIR`(기본 `data/`)에는 DB가 아닌 파일만 남습니다(ER API 요청 간격을 프로세스끼리 맞추는 `.er_api_last_call`).

### 지식그래프

```
(Character)-[:USES_WEAPON]->(Weapon)<-[:FOR_WEAPON]-(Item)<-[:MATERIAL_OF]-(Item 재료)
(Character)-[:HAS_SKILL]->(Skill)          (Item)-[:HAS_EFFECT]->(Effect 고유 효과)
(Character|Skill|Weapon|Item|Effect|Trait)-[:CHANGED_IN {mode, buff, nerf, doc}]->(Patch {seq, version})
```

- 노드 2,246개, 간선 15,772개, 검색 문서 12,999개(패치 글 × 대상 × 모드, 개발자 코멘트 포함)
- 구조(무기군·조합식·스킬)는 ER Open API 데이터 테이블에서, 변경은 패치노트에서 옵니다.
  둘을 이름 사전으로 이어서 "이 재료가 바뀌면 어떤 실험체가 영향을 받나"를 질의할 수 있습니다.
- `CHANGED_IN.doc`이 pgvector 문서와 그래프를 잇습니다. 벡터로 찾은 문서에서 그래프로 넓히고, 그래프로 찾은 변경의 원문을 문서에서 꺼냅니다.
- 시점 사실(`pn_fact`)은 같은 속성의 변경을 시간순으로 이어 `valid_from ~ valid_to`(패치 순번)를 붙입니다. 예전 값으로 돌아간 변경은 `reverted`로 표시합니다.

예) 맞춤 브리핑이 쓰는 질의 하나 (내 장비의 재료가 이번 패치에 바뀌었나)

```cypher
MATCH (i:Item)<-[:MATERIAL_OF*1..2]-(x:Item) WHERE i.key IN $my_items
MATCH (x)-[c:CHANGED_IN]->(p:Patch) WHERE p.key IN $patches AND c.mode IN $modes
RETURN DISTINCT i.name, x.name, c.doc, c.buff, c.nerf, c.mode
```

### MCP 도구

| 서버 | 도구 | 하는 일 |
|---|---|---|
| patchnotes | `list_patches` | 최근 패치 목록 |
| | `get_patch_notes` | 버전별 변경을 대상별로 묶어 보기 (`entity_type`으로 좁히기) |
| | `get_change_history` | 실험체·아이템·특성 하나의 패치별 이력 (스킬 이름도 가능) |
| | `search_changes` | 변경 내용 키워드 검색 |
| | `find_entities` | 이름 일부·오타로 정확한 이름 찾기 |
| | `get_character_info` | 무기군, 스킬 이름, 마지막 변경 패치 |
| | `get_value_at` | 그 버전 시점의 수치와 언제부터 그 값인지 (기본 최신) |
| | `get_value_timeline` | 한 속성의 패치별 변화 (상향/하향, 되돌림) |
| | `find_reverted_changes` | 예전 값으로 되돌린 조정 |
| records | `get_player_summary` | 현재 시즌 랭크 요약 |
| | `get_recent_matches` | 이번 시즌 요약 + 최근 20게임 |
| graph | `get_my_patch_briefing` | 내 최근 20게임 기준 맞춤 패치 브리핑 (경로 포함) |
| | `get_patch_impact` | 패치 전체 또는 대상 하나의 파급 효과 (멀티홉) |
| | `search_patch_semantics` | 벡터+키워드+그래프 하이브리드 검색 |
| meta | `get_character_stats` | 실험체 성적(승률, 픽률, 평균 순위, 무기군별, 직전 패치 비교) |
| | `get_character_builds` | 첫템(칸별 처음 낀 에픽 이상)·최종 장비·핵심 증강 채택률과 승률 |
| | `get_meta_ranking` | 실험체(+무기군) 승률·픽·TOP3·평균 순위·RP 순위 |

각 서버는 단독으로도 실행됩니다(`python -m erbot.patchnotes.server`). Claude Desktop 같은 다른 MCP 클라이언트에 붙일 수 있습니다.
기능을 추가하려면 `src/erbot/<기능>/server.py`를 만들고 `agent/mcp_hub.py`의 `DEFAULT_SERVERS`에 한 줄을 더하면 됩니다.

## 시작하기

준비물: Python 3.12+, [uv](https://docs.astral.sh/uv/), Docker, 키 3개

```bash
cp .env.example .env   # DISCORD_TOKEN, CLAUDE_API_KEY, OPENROUTER_KEY(임베딩), ER_API_KEY, GRAPH_DB_PASSWORD
uv sync
docker compose -f docker-compose.dev.yml up -d   # 로컬 DB: PostgreSQL + AGE + pgvector (127.0.0.1:5433)
uv run erbot sync      # 게임 데이터 + 패치노트 수집 + 시점 사실 + 그래프·임베딩 (처음 한 번 약 15분)
uv run erbot ask "이번 패치 요약해 줘"   # 디스코드 없이 시험
uv run erbot bot       # 봇 실행 (6시간마다 새 패치노트 수집, 바뀌면 그래프도 다시 만듦)
```

PostgreSQL이 꼭 있어야 합니다. 패치노트·게임 데이터와 지식그래프가 모두 이 DB에 들어 있어서, DB에 붙지 못하면 명령이 바로 멈춥니다.
`uv run erbot stats`로 연결을 확인할 수 있습니다(테이블이 없으면 이때 만들어집니다).

디스코드 개발자 포털 설정
1. Bot 탭에서 토큰 발급, **Message Content Intent** 켜기 (멘션 대화용)
2. OAuth2 URL Generator에서 scope `bot`, `applications.commands`, 권한 `Send Messages`, `Embed Links`, `Read Message History`로 초대

## 모델과 비용

- 답변 모델: **Claude API**의 `claude-haiku-5-5` (입력 $0.10 / 출력 $0.50, 100만 토큰당), 키는 `CLAUDE_API_KEY`. 도구 정의와 시스템 프롬프트는 프롬프트 캐시로 재사용합니다(캐시 읽기는 입력 가격의 0.1배).
- 실측: 질문 1개에 입력 약 1만 3천(그중 약 6천 캐시), 출력 약 300토큰으로 약 2원 수준
- `CLAUDE_EFFORT`(기본 medium)로 생각의 깊이를 조절합니다.
- 임베딩: OpenRouter의 `baai/bge-m3` (다국어, 1024차원). Claude API에는 임베딩이 없어 이것만 OpenRouter를 씁니다. 전체 1만 3천 문서를 한 번 만드는 데 약 6분, 수십 원. 내용 해시로 캐시해 새 패치 문서만 추가로 만듭니다.
- `CLAUDE_MODEL`, `EMBEDDING_MODEL`로 바꿀 수 있습니다.
- `/전적`은 LLM을 쓰지 않습니다.

## 데이터와 약관

- 패치노트: playeternalreturn.com 공식 패치노트. 요청 사이 1초 간격으로 수집
- 전적·이름 사전: [Eternal Return Open API](https://developer.eternalreturn.io). 개인 키 한도(초당 10회, 2026-11-26 상향)를 0.2초 간격으로 봇과 MCP 서버가 파일 잠금으로 나눠 씁니다.
- API 이용약관에 따라 요청한 닉네임 한 명의 결과만 보여 주고 다른 참가자 닉네임은 다루지 않습니다. `/전적`은 기본이 나만 보기입니다. 영리 목적 사용은 사전 승인이 필요합니다.
- 자세한 분석: [docs/ER_API.md](docs/ER_API.md), 서버 배포 분석: [docs/ANALYSIS.md](docs/ANALYSIS.md)
- 전적 분석(플레이 진단) 설계와 근거: [docs/PLAY_DIAGNOSIS.md](docs/PLAY_DIAGNOSIS.md)

## 전체 통계 수집

ER Open API에는 실험체 전체 승률 같은 집계 API가 없어서 경기를 표본으로 모읍니다.

- 출발점: 시즌 상위 랭커 -> 최근 경기 -> 경기 상세(호출 1번에 참가자 전원) -> 그 참가자로 넓혀 감. 경기 1건에 API 호출 약 1.3번
- 봇이 한 시간마다 하루 한도의 1/16씩 모읍니다(기본 하루 3,000경기). `/전적`과 같은 키라 호출 사이에 여유를 둡니다
- API 한도(429/403)에 걸려도 멈추지 않고 5분부터 최대 1시간까지 쉬었다가 이어 갑니다. 횟수는 `erbot meta-status`에 나옵니다
- 저장: 참가자 1명당 필요한 칸만(실험체, 무기, 순위, MMR, 첫템·최종 장비, 증강). **닉네임과 원본 응답은 저장하지 않습니다**
- 경기 단위 기록은 최근 2개 패치만 두고, 그 이전은 "패치 x 실험체 x 무기 x RP 구간" 요약표만 남깁니다
- 패치 구분: 경기 시각으로 정하고, 패치 당일 정오(점검 종료 무렵)부터 새 패치로 봅니다
- 표본은 상위 랭커에서 출발해 높은 티어에 치우칠 수 있어서 RP 구간(`min_rp`)으로 나눠 볼 수 있게 했습니다

## 배포 (Docker)

서버에서는 봇만 띄우고, DB는 서버의 **공용 PostgreSQL**(`~/common`, app-in-toss 저장소의 `common/`)을 씁니다.
공용 DB를 먼저 띄운 뒤(`common/deploy.sh`) 봇을 올립니다.

```bash
docker compose up -d --build    # bot(1GB), 바깥 포트 없음. common 네트워크의 postgres:5432에 접속
docker compose exec bot erbot sync
docker compose exec bot erbot stats
```

- 관계형 데이터(`erbot_data` 스키마)와 지식그래프가 공용 DB의 `erbot` 데이터베이스 하나에 들어갑니다. 봇 컨테이너의 `/data` 볼륨에는 요청 간격 기록 파일만 남습니다.
- `CLAUDE_API_KEY`는 `~/common/env/llm.env`, DB 주소(`GRAPH_DB_URL`)는 `~/common/env/db-erbot.env`에서 읽습니다. 이 저장소의 `.env`에는 봇만 쓰는 값(`DISCORD_TOKEN`, `ER_API_KEY`, `OPENROUTER_KEY`)만 둡니다.
- 공용 DB 이미지는 `apache/age:release_PG16_1.6.0`(amd64·arm64)에 pgvector를 더한 것입니다. 로컬 개발용 DB는 같은 이미지를 `docker/graphdb/`에서 빌드합니다(`docker-compose.dev.yml`).

## 평가

실제 사용 로그의 패치노트 질문으로 일반 RAG와 GraphRAG를 비교했습니다. 설계·통계·사례·한계를 포함한 전체 보고서: [docs/GRAPHRAG_EVAL.md](docs/GRAPHRAG_EVAL.md)

같은 모델(Claude Haiku 5.5), 같은 프롬프트·데이터에서 도구만 바꾼 네 시스템. 로그 기반 34문항(9문항은 로그 원문), 이름을 가린 Opus 5.5 채점.

| | 벡터 RAG | 하이브리드 RAG (BM25+벡터) | GraphRAG (그래프 도구) | **GraphRAG + 시점 사실 (운영)** |
|---|---|---|---|---|
| 점수 (95% 구간) | 53% (38~68) | 60% (46~75) | 66% (51~79) | **91% (82~100)** |
| 반복 실행 2회 평균 | 49% | 61% | 68% | **93%** |
| 환각이 있는 답 | 24% | 26% | 26% | **6%** |
| 파급 효과 12문항 재현율 | 22% | 20% | 94% | **94%** |
| 1,000문항 비용 (상한) | $2.98 | $2.74 | $3.25 | $3.93 |

- 운영 구성 − 하이브리드 RAG: +31%p (95% 구간 +13~+49), McNemar p=0.001. 그래프 도구만 더한 차이(+6%p)는 유의하지 않음. 실사용 질문은 대부분 시점 질문이라, 큰 향상은 버전·시점을 구조로 다루는 도구에서 나옴.
- 관계를 따라가는 질문(파급 효과)은 그래프 탐색만으로 재현율 20% → 94%.
- 키워드 검색은 한국어 형태소 분석 BM25(kagome + mecab-ko-dic, 게임 용어 사용자 사전). 의미 검색 시험 49문항 MRR 0.28 → 0.51(LIKE 대비), 지연 206ms → 71ms.
- 이전 평가(시점 10, 파급 6, 의미 14문항, 설계 문항): [docs/EVAL_RESULTS.md](docs/EVAL_RESULTS.md)

### v0.7.0: 이름 판별, 기본 지식, 컨텍스트 (2026-12-16)

운영 자료와 실제 전적 서버로 이전 버전(v0.6.3)과 같은 문항을 돌려 비교했습니다.

| 평가 | 이전(v0.6.3) | 지금(v0.7.0) |
|---|---|---|
| 닉네임 질문과 게임 질문 가르기 145문항 (맞는 도구, 맞는 닉네임) | 132 | **143** |
| 같은 문항의 도구 호출 / 입력 토큰 / 출력 토큰 (문항 평균) | 1.50번 / 37,143 / 949 | 1.00번 / 28,187 / 547 |
| 게임 기본 지식 30문항 (모드, 점수 규칙, 티어, 용어) | 12 | **30** |
| 같은 문항의 입력 토큰 / 걸린 시간 (문항 평균) | 34,959 / 5.0초 | 18,742 / 3.4초 |
| 패치노트 골든 세트 35문항 (Opus 채점) / 환각이 있는 답 | 88.6% / 2개 | 90.0% / 0개 |
| 요청마다 보내는 고정 컨텍스트 (시스템 + 도구 28개) | 16,610토큰 | 15,961토큰 |

- 이름 판별은 모델이 "무엇을 청하는지와 그 대상"만 읽고, 대상이 닉네임인지는 코드가 게임 사전과 표로 정합니다.
  지시문을 고칠 때 보지 않은 새 낱말 55문항에서는 53개를 맞혔습니다. 설계와 한계: [docs/NAME_ROUTING.md](docs/NAME_ROUTING.md)
- 기본 지식은 공식 점수 규칙(생존 점수 + 처치 점수 − 입장료)과 용어 사전을 코드 자료로 두고 시스템 프롬프트에 넣었습니다.
- 플레이 분석 리포트는 도구가 만든 글을 그대로 내보내 모델이 다시 쓰지 않습니다(출력 약 2,900~4,300토큰 → 60~120토큰).
- 골든 세트 46문항 가운데 "이번 패치"를 13.2로 적어 둔 11문항은 지금 패치가 13.3이라 빼고 셌습니다.
  점수 차이(88.6% → 90.0%)는 한 문항의 부분 점수라 같다고 봅니다.

## 개발

```bash
uv run pytest                    # 테스트용 PostgreSQL이 필요합니다 (아래)
uv run ruff check src tests
uv run erbot history 미르카      # LLM 없이 조회 결과 확인
uv run erbot reparse             # 분류 규칙을 고친 뒤 저장된 본문으로 다시 분류
uv run erbot graph               # 지식그래프·임베딩 다시 만들기
uv run erbot eval                # 검색 평가 (LLM 없음)
uv run erbot eval --answers      # 답변까지 비교 (LLM 비용 약 수백 원)
uv run erbot eval-rag            # 일반 RAG vs GraphRAG 평가 (docs/GRAPHRAG_EVAL.md)
uv run erbot eval-routing        # 닉네임·게임 이름 판별과 도구 고르기 평가 (--stage-only: 이름 확인 단계만)
uv run erbot eval-base           # 게임 기본 지식 평가
uv run erbot collect --games 100 # 메타 통계용 경기 수집 (하루 한도 안에서)
uv run erbot meta-status         # 메타 수집 현황(경기 수, 용량, 최근 실행, API 한도로 쉰 횟수)
```

테스트는 `TEST_DATABASE_URL`(기본 `postgresql://postgres:dev@127.0.0.1:55432/postgres`)의 PostgreSQL에 테스트마다 새 스키마를 만들고 끝나면 지웁니다.
AGE·pgvector가 없는 보통 PostgreSQL 16이면 됩니다. 연결하지 못하면 DB를 쓰는 테스트는 건너뜁니다.
그래프 질의 테스트 하나만 `GRAPH_DB_URL`의 DB(AGE)를 쓰고, 없으면 건너뜁니다.
