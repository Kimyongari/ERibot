# 이터널 리턴 Open API 분석

확인일: 2026-11-24
출처:
- 개발자 포털 API 목록(로그인 후 Swagger): https://developer.eternalreturn.io/apis
- 상세 레퍼런스(한국어, 2026-11-17 갱신): https://developer.eternalreturn.io/static/media/OpenAPI_KR_20261119.html
- API 이용 약관(2025-07-22, 2025-08-22 시행): https://support.playeternalreturn.com/hc/ko/articles/49090866623257

2026-11-24에 개인용 키로 11번 호출해 실측했습니다(7절). 키 값, 닉네임, userId는 기록하지 않았습니다.

## 1. 기본 규칙

| 항목 | 내용 |
|---|---|
| 기본 URL | `https://open-api.bser.io` |
| 인증 | 모든 요청에 `x-api-key` 헤더. 키는 포털 My Dashboard에서 확인 |
| 한도 | 이 계정 키(대시보드 표기): **초당 1요청, 순간 최대 2요청(burst), 일·월 쿼터 표기 없음.** 프로덕션 키는 초당 50요청(디스코드에서 신청) |
| 응답 형태 | `{"code", "message", <엔드포인트별 키>}`. 페이로드 키가 엔드포인트마다 다릅니다(`user`, `userGames`, `topRanks`, `data`, `result` 등). |
| 성공 판정 | HTTP 200**과** 본문 `code == 200`을 둘 다 확인. 조회 실패가 HTTP 200 + `{"code":404}`로 올 수 있습니다. |
| 오류 처리 | 429는 `Retry-After`를 따르고 제한된 횟수만 재시도. 403은 요청 제한이 아닙니다(키, 권한 문제). |
| 페이지 | 응답 최상위 `next` 커서를 그대로 넘깁니다. 커서가 없거나 배열이 비면 중단. gameId로 커서를 계산하지 말 것 |
| 버전 | 현재 v1(일부 v2). 새 버전이 나오면 이전 버전은 60일간 유지 |

## 2. 엔드포인트별 분석

Swagger에는 `userNum` 경로와 `uid`(임시 `userId`) 경로가 함께 있지만, 상세 문서는 **uid 경로만** 설명하고 "닉네임으로 임시 userId를 받아 쓰라"고 안내합니다. `userNum` 경로는 레거시로 보고, 새 코드는 uid 경로를 씁니다(동작 여부 확인 필요).

### 2.1 사용자

| 엔드포인트 | 하는 일 | 봇에서의 쓸모 |
|---|---|---|
| `GET /v1/user/nickname?query=` | 현재 닉네임 → 임시 `userId` | 수집의 입구. **닉네임이 바뀌면 userId가 초기화**되므로 장기 식별자로 저장하면 안 됨 |
| `GET /v1/user/games/uid/{userId}?next=` | 최근 **90일** 경기 목록, 페이지당 약 10건 | 상위 랭커의 경기 ID를 모으는 용도. 닉네임 변경 전 경기는 안 나옴 |
| `GET /v1/rank/uid/{userId}/{seasonId}/{matchingTeamMode}` | 시즌 랭크, MMR, 서버 순위. 팀 모드는 3(스쿼드)만 | 표본의 티어 확인 보조 |
| `GET /v2/user/stats/uid/{userId}/{seasonId}/{matchingMode}` | 유저의 시즌 통계와 실험체별 판수, 승수, top3, 평균 순위. 모드는 2(일반), 3(랭크)만 | 전체 메타 집계에는 부적합(유저 단위). 개인 전적 기능은 약관상 주의(5절) |
| `GET /v1/unionTeam/uid/{userId}/{seasonId}` | 유니온 팀 티어, 티어별 승리 수 | 이번 목표와 관련 낮음 |

### 2.2 랭킹

| 엔드포인트 | 하는 일 | 봇에서의 쓸모 |
|---|---|---|
| `GET /v1/rank/top/{seasonId}/3` | 시즌 글로벌 상위 랭커(`nickname`, `rank`, `mmr`, `userEmblems`) | **표본 씨앗.** userId는 안 주므로 닉네임 조회를 한 번 더 해야 함 |
| `GET /v1/rank/top/{seasonId}/3/{serverCode}` | 서버별 상위 랭커. 서버 코드 10 Asia, 12 NA, 13 Europe, 14 South America, 17 Asia2, 18 Asia3 | 지역별 메타 비교 |

반환 인원 수는 문서에 없습니다(확인 필요).

### 2.3 매치

| 엔드포인트 | 하는 일 | 봇에서의 쓸모 |
|---|---|---|
| `GET /v1/games/{gameId}` | **한 경기의 참가자 전원** `BattleUserResult` 목록 | **지표 분석의 핵심.** 요청 1번에 경기 1건 전체. 팀 조합, 상성, 빌드 분석이 모두 가능 |

### 2.4 게임 데이터와 기타

| 엔드포인트 | 하는 일 | 봇에서의 쓸모 |
|---|---|---|
| `GET /v2/data/hash` | 모든 데이터 테이블 이름과 해시 | **테이블별 해시가 바뀌면 그 테이블이 바뀐 것.** 날마다 해시를 저장하면 "실제 데이터가 언제 바뀌었는지"를 자동으로 잡을 수 있음 |
| `GET /v2/data/{metaType}` | 테이블 행 전체 | 엔티티 사전과 그래프의 뼈대(아래 표) |
| `GET /v1/l10n/{language}` | 언어 파일 다운로드 링크(`┃` 구분 키-값). Korean, English 등 완전 지원 | 코드 → 한국어/영어 이름. **패치노트 엔티티 연결용 별칭 표의 정답지** |
| `GET /v1/weaponRoutes/recommend?next=` | 유저가 공유한 추천 루트(실험체, 무기, 아이템, 특성, 동선, 스킬 순서, 시즌 승률, 추천 수), 최대 100개씩 | 커뮤니티 빌드 지식. `routeId` 필터는 2026-11-05 기준 동작 안 함 |
| `GET /v1/freeCharacters/{matchingMode}` | 무료 로테이션 실험체 | 픽률 해석 시 교란 요인 |

주요 데이터 테이블(`/v2/data`)과 그래프에서의 역할:

| 테이블 | 내용 | 그래프 |
|---|---|---|
| `Character` | 실험체 기본 능력치 | `Character` 노드, 기본 스탯을 `attribute_fact`로 |
| `CharacterLevelUpStat` | 레벨별 능력치 증가 | 수치 이력 |
| `CharacterMastery` | 실험체별 무기 숙련(최대 4개) | `(Character)-[:USES]->(WeaponType)` 간선 |
| `CharacterModeModifier` | 모드별 보정값 | 모드별 밸런스 |
| `WeaponTypeInfo` | 무기군 기본 공속, 사거리 | `WeaponType` 속성 |
| `ItemWeapon`, `ItemArmor`, `ItemSpecial`, `ItemConsumable` | 아이템 스탯과 재료 | `Item` 노드, `(Item)-[:FOR_WEAPON]->(WeaponType)`, `(Item)-[:MADE_FROM]->(Item)` |
| `ItemSkillLinker` | 아이템 스킬 보유 아이템 | `(Item)-[:HAS_SKILL]->(ItemSkill)` |
| `Season` | 시즌 일정, `isCurrent` | `Season` 노드, 패치 구간 경계 |
| `Monster`, `ItemSpawn`, `DropGroup` 등 | 몬스터, 스폰, 드롭 | 이번 범위 밖 |

스킬 계수 테이블이 있는지는 문서에 없습니다. `hash` 목록에서 확인 필요합니다. 있으면 패치노트 없이도 스킬 수치 변화를 데이터로 추적할 수 있습니다.

## 3. 핵심 데이터: BattleUserResult

한 객체 = 한 경기의 한 플레이어 결과입니다. 경기 수는 `gameId` 고유값으로 세고, 팀·경기 단위 값은 여러 행에 반복되므로 그냥 더하면 안 됩니다. 수백 개 필드 중 분석에 쓸 것만 추렸습니다.

| 목적 | 필드 | 메모 |
|---|---|---|
| 식별, 패치 | `gameId`, `seasonId`, `versionSeason`, `versionMajor`, `versionMinor`, `startDtm`, `matchingMode`, `matchingTeamMode`, `serverName` | 버전 3단 필드로 패치노트 버전에 매핑(대응 규칙 확인 필요) |
| 누구로 | `characterNum`, `skinCode`, `bestWeapon`, `bestWeaponLevel`, `masteryLevel` | `bestWeapon`은 MasteryCode(1 글러브 ~ 25 VF의수) |
| 결과 | `gameRank`, `victory`, `teamNumber`, `preMade`, `premadeMatchingType`, `giveUp`, `escapeState` | 팀 수는 경기 안의 고유 `teamNumber`로 계산 |
| 전투 | `playerKill`, `playerAssistant`, `playerDeaths`, `teamKill`, `damageToPlayer`(+ 유형별), `damageFromPlayer`, `ccTimeToPlayer`, `healAmount`, `protectAbsorb` | 성과 지표 |
| **상성** | `killDetails`(<처치한 캐릭터 코드, 횟수>), `deathDetails`(<나를 죽인 캐릭터 코드, 횟수>) | **실험체 대 실험체 킬 행렬을 바로 만들 수 있음.** 레거시 `killer*` 필드는 쓰지 않음 |
| 빌드 | `equipment`(최종 장비), `equipFirstItemForLog`(슬롯별 처음 낀 에픽 이상), `traitFirstCore`, `traitFirstSub`, `traitSecondSub`(증강), `tacticalSkillGroup`, `skillOrderInfo`, `routeIdOfStart` | 아이템·특성 채택률과 승률 |
| 티어 | `mmrAvg`(팀 평균 MMR), `mmrGain`, `mmrBefore`, `mmrAfter` | `mmrBefore`, `mmrAfter`는 문서상 "민감 정보, 일부 API 사용자에게만 제공"이지만 **이 계정 키로는 값이 옴**(6절). 빠지는 경우를 대비해 `mmrAvg`를 대체값으로 둠 |
| 운영 맥락 | `mainWeather`, `subWeather`, `botAdded`, `restrictedAreaAccelerated` | 봇이 섞인 경기는 제외 필터 |
| 코발트 전용 | `finalInfusion`, `StartingItems`, `killsPhase*` 등 | 모드를 랭크로 한정하면 무시 |

주의: 몬스터 처치(`killMonsters`) 키는 Monster 테이블 코드가 아닌 MonsterType 값이고, 열거형 ID는 버전마다 바뀔 수 있어 과거 경기는 그 버전 기준으로 해석해야 합니다. 같은 원리로 **모든 코드값(아이템, 특성, 지역)은 버전별 메타데이터로 해석**해야 합니다. 4절의 해시 스냅샷이 이것을 해결합니다.

## 4. 분석 봇 수집 흐름 (요청 비용 포함)

```
1) /v2/data/hash 매일 1회 → 해시 바뀐 테이블만 /v2/data/{table} 재수집 → 버전별 스냅샷 저장
   /v1/l10n/Korean, /v1/l10n/English → 별칭 표 갱신

2) /v1/rank/top/{season}/3 (+서버별)           요청 1~6번
      ↓ nickname
3) /v1/user/nickname?query=                    랭커 1명당 1번
      ↓ userId (임시, 저장하지 않음)
4) /v1/user/games/uid/{userId}?next=            10경기당 1번
      ↓ gameId (중복 제거)
5) /v1/games/{gameId}                           경기당 1번 → 참가자 전원 기록
      ↓ 참가자 nickname으로 3)부터 반복해 표본 확장(선택)
```

- 새 경기 1건당 요청은 약 1.1~1.3번입니다. 초당 1요청이면 시간당 약 3천 경기, 패치당 1만~2만 경기는 하루 몇 시간이면 모입니다.
- 상위 랭커 경기만 모이면 상위 티어로 치우칩니다. 5)의 참가자로 표본을 넓히고, `mmrAvg` 구간별로 따로 집계합니다.
- 유저 경기 목록은 90일까지만 나오므로 **과거 시즌 지표는 소급할 수 없습니다.** 패치노트 그래프는 과거까지, 지표는 수집 시작 시점부터 쌓입니다.

## 5. 약관에서 설계에 영향을 주는 조항

| 조항 | 영향 |
|---|---|
| 개인 이용자는 "연습 및 연구 목적" | 포트폴리오용 개인 디스코드 서버 운영은 이 범위. 공개 봇으로 키우면 프로덕션 키 신청과 용례 공유가 필요 |
| 20. 획득 정보로 **개인을 식별하거나 식별 가능한 상태로 제3자에게 공개** 금지 | 닉네임을 저장하거나 보여 주지 않습니다. 집계 결과만 노출. "닉네임 전적 검색" 기능은 넣지 않는 것을 권합니다 |
| 19. 동의 없는 영리, 광고 목적 사용 금지. 수익화는 사전 승인 | 광고, 유료 기능 없음 |
| 15. 과부하를 주는 사용 금지, 과도한 트래픽 시 접근 제한 | 초당 0.9요청 토큰 버킷, 429 백오프 |
| 지식재산권: 콘텐츠를 다운로드해 보관하거나 보관한 자료를 타인에게 제공하는 행위는 위반 | **문구대로 읽으면 원본 데이터를 쌓아 두고 제공하는 것 자체가 걸릴 수 있습니다.** 통계 사이트들이 실제로 운영되고 있으니 집계 서비스는 허용하는 것으로 보이지만, 개발자 디스코드에서 "집계 목적으로 경기 데이터를 저장하고, 집계값만 디스코드 봇으로 보여 줘도 되는지" 한 번 확인받는 것을 권합니다. 원본 덤프는 저장소에 올리지 않고 공개하지 않습니다 |

## 6. 확인 필요 목록과 결과

| # | 항목 | 결과(2026-11-24 실측) |
|---|---|---|
| 1 | 데이터 테이블 목록 | 44개. `Trait`(증강), `TacticalSkillSet`, `TacticalSkillSetGroup`은 있지만 **실험체 스킬 계수 테이블은 없음.** 스킬 수치 변화는 패치노트로만 추적 |
| 2 | `mmrBefore`, `mmrAfter` | **이 키로는 옵니다.** 한 경기 24명 모두 값이 있음. 티어 구간을 개인 MMR로 나눌 수 있음 |
| 3 | 버전 필드와 패치 대응 | `versionSeason`은 응답에 없음. 2026-11-23~24 랭크 경기는 모두 `versionMajor=1`, `versionMinor=0`, `seasonId=43`. `Season` 테이블의 43번은 2026-11-19 12:00 시작(패치노트 "13.1, 시즌 13 시작"과 같은 날). **가설: 시즌 내 패치 번호 = `versionMajor`, 핫픽스 = `versionMinor`.** 13.2 이후 경기로 한 번 더 확인 필요 |
| 4 | 상위 랭커 수 | 1,001명. MMR 6,660~8,465 |
| 5 | 경기 구성 | 랭크 스쿼드 1경기 = **24명, 8팀(3인)**. `victory`가 3명(우승 팀)에게 1. **기본 승률 12.5%** |
| 6 | 레거시 경로, `next` | 경기 응답에 `userNum`, `killerUserNum` 필드가 없어 `userNum` 경로는 시험할 값이 없음. 쓰지 않음. `/v1/games/{gameId}` 응답에 `next` 없음 |
| 7 | 한도 | 대시보드: 초당 1, burst 2, 쿼터 표기 없음. 1.2초 간격 8번과 연속 3번 모두 200(연속 3번째도 통과한 것은 API Gateway 토큰 버킷의 오차로 보임). 429는 아직 받아 보지 않음 |

## 7. 실측에서 새로 알게 된 것

- **응답 크기가 큽니다.** 경기 1건(24명) 약 260KB, 유저 경기 목록 1페이지(10건) 약 110KB. 경기 1만 건이면 원본만 약 2.6GB이므로, 필요한 컬럼만 테이블에 넣고 원본은 압축해 짧게 보관합니다.
- 경기 기록 필드는 338개이고, 그중 57개는 문서에 없습니다. 분석 필터로 쓸 만한 것: `mlbot`(봇 여부로 보임), `afkDtm`, `giveupDtm`, `innocentGiveUp`, `intentionalDeathNoAttack`, `matchSize`, `rankPoint`, `equipmentGrade`. 의미는 값 분포로 확인한 뒤 씁니다.
- `Character` 92행(39개 필드: 기본 공격력, 체력, 이동 속도, 아키타입 등), `CharacterMastery` 91행(`weapon1`~`weapon4`로 실험체별 무기군, 그래프 `USES` 간선에 바로 사용).
- 현재 시즌 ID는 43(`Season` 테이블 `isCurrent=1`, 2026-11-19 ~ 2027-02-18).

## 8. 하루에 몇 번 부를 수 있나

| 기준 | 하루 호출 수 | 경기 수로 환산(경기당 약 1.2호출) |
|---|---|---|
| 이론상 최대(초당 1, 쿼터 없음) | 86,400 | 약 7만 경기 |
| 권장 운영(초당 0.9, 429 여유) | 약 77,000 | 약 6만 경기 |
| 분석 봇 목표(패치당 1만~2만 경기, 패치 주기 약 2주) | 하루 약 1,000~2,000 | 하루 1~2시간 수집이면 충분 |

- burst 2는 "한 번에 2개까지 몰아 보낼 수 있다"는 뜻이지 초당 2회가 아닙니다. 수집기는 burst를 쓰지 말고 1.1초 간격으로 고르게 보내는 것이 안전합니다.
- 2026-11-26 새 포털부터 개인 키 한도는 초당 10회(순간 10회), 하루 864,000회입니다(Standard 20회, Production 50회). 봇은 0.2초 간격(초당 5회)으로 보내고, 수집기는 호출마다 0.1초를 더 쉽니다.
- 디스코드 봇이 사용자 질문마다 API를 부르면 수집기와 한도를 나눠 씁니다. 봇은 DB 집계값만 읽고 API는 수집기만 부르도록 분리합니다.
- 쿼터 표기가 없다는 것은 대시보드 문구 기준입니다. 장시간 수집 시 429나 403이 나오면 멈추고 기록하도록 만듭니다.
