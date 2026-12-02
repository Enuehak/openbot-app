# 안정화 변경 노트 — 2026-12-02 (🛡️ openbot.ink 전체 기능·인프라 안정화)

## 1. 무료 모델 풀 v3 (`api/pool.py` + `api/free_router.py`)

* **429 자동 폴백**: `/api/free/chat` 이 이제 후보 체인을 순서대로 시도한다.
  `선택한 모델 → 실측 지능순(ORDER) → OpenRouter 카탈로그 나머지 → Groq → Gemini → 자동선택`.
  한 모델이 429/5xx/타임아웃이면 조용히 다음 모델로 넘어가고, 사용자에게는 정상 답변이 간다.
* **응답에 실제 모델 표시**: JSON 응답과 스트리밍 첫 이벤트에 `model`, `provider` 가 실린다.
  (스트리밍: `data: {"model": "...", "provider": "..."}` 가 첫 이벤트)
* **불량 모델 자동 삭제/격리**: 401/402/403/404/410·모델 삭제는 2회 연속이면 `pruned`,
  5xx/타임아웃은 4회 연속이면 `pruned`, 429 는 지수 쿨다운(90s~30m).
  `/api/free/models` 는 살아있는 모델만 순위대로 주고, `pruned`/`cooling` 을 함께 알린다.
  `/api/free/pruned`, `/api/free/prune`, `/api/free/pool` 로 상태 확인·즉시 점검.
* **키 로테이션**: `GEMINI_API_KEYS`/`GROQ_API_KEYS`/`OPENROUTER_API_KEYS`(콤마 구분)를 넣으면
  일일 한도(429 daily limit)에서 다음 키로 자동 전환한다.
* **전멸 시에도 오류 없음**: 모든 후보가 막히면 200 + 짧은 안내문(`degraded: true`)으로 답한다.
  프런트는 오류 버블 대신 안내 문장을 보여준다.

## 2. 자가복원 워치독 (`api/self_heal.py`)

`lifespan` 에서 60초마다 자동 실행된다.

| 감시 | 복구 |
|---|---|
| 모델 429/5xx/하드 실패 | 쿨다운·격리, 6시간 뒤 재프로브로 복구, OpenRouter 전멸 시 Groq/Gemini 로 전환 |
| 영상 큐 job 정지(45분) | 실패 처리 + 임시 폴더 삭제 + `prune()` |
| 영상 워커死亡 | 큐에 일이 남아 있으면 워커 재기동 |
| `video.active` 고착(15분) | 상태 초기화 |
| 임시 파일(6시간 초과) | `/tmp/openbot-video`·대용량 `/tmp` 정리 |

* 상태: `GET /api/heal/status`, 수동 실행: `POST /api/heal/run`
* 이력은 `/api/diagnostics/full` 의 `healing.watchdog.history`, `healing.pool` 에 들어간다.
* `POST /api/diagnostics/run {"heal": true}` 는 **실제 복구를 수행**하고 `healed`/`actions` 로 남긴다.

## 3. 풀 상태 점검 속도 (`api/diagnostics.py`)

* 게이트웨이 점검을 `/gateway`(656개 후보 전수, 20초+) → **`/gateway/site`(샘플 12개, ~1초)** 로 교체,
  타임아웃 **4초**, 타임아웃은 `bad` 가 아니라 `warn`("사이트·채팅은 정상, 미러 상태만 미확인").
* 점검 목록에 `heal`(자가복원 워치독) 항목 추가 → 총 8항목.

## 4. 배포 메모

* BuildConfig `openbot-conn-2` 는 이 저장소의 `api/Dockerfile` 로 빌드된다 (`oc start-build openbot-conn-2`).
* 새 파일 `api/pool.py`, `api/self_heal.py` 는 Dockerfile COPY 목록에 포함되어 있어야 한다.
