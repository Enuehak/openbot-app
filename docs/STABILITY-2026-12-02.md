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

## 5. 리소스·쿼터·무중단 (클러스터에 실제 적용)

* 구 `openbot-connect` 가 `limits.memory 14Gi` 로 샌드박스 30Gi 중 절반을 잡고 있었다 → **4Gi / request 1Gi**.
  (14Gi 는 `openbot-conn-2` 가 아니라 이쪽이었다. conn-2 는 limits 4Gi / request 1Gi 로 올려 영상 인코딩 여유를 줌.)
* 죽은 ReplicaSet 22개 삭제(쿼터 30/30 포화 → 새 배포가 전부 실패하던 원인) + `revisionHistoryLimit=2`.
* replicas 1 에 `maxUnavailable 25%` 라 롤아웃 때 잠깐 503 이 났다 → **maxUnavailable 0 / maxSurge 1** +
  startup·readiness probe(`/api/health`, `/`). 2026-12-02 22:5x 두 차례 롤아웃 동안 사이트 200 유지 실측.
* 영상 사용량 ConfigMap 권한: 파드 default SA 가 못 읽어 `/api/video/gpu/quota` 503·월 카운터 휘발 →
  전용 SA `openbot-api` + Role `openbot-video-counter`(`ops/video-counter-rbac.yaml`). 지금 주 2h/25h·월 4/10 정상.

## 5-1. 회귀 기록 (같은 실수를 반복하지 않도록)

* 2026-12-02 22:5x, 풀 폴백 리팩터링에서 카탈로그를 `list` 로 넘겨 `attempt()` 의 `dict.get()` 이
  `AttributeError` → `POST /api/free/chat` 500. 같은 날 23:0x `dict` 로 고치고 회귀 테스트
  (`tests/test_pool_fallback.py` — attempt 에 dict 가 들어오는지 assert) 추가, build 14 로 복구·실측.
  **모델 풀이나 폴백 코드를 고친 뒤에는 `python3 tests/test_pool_fallback.py` 를 반드시 돌린다.**

## 5-2. www 도메인 503 수정

`route/openbot-ink-www`(www.openbot.ink)가 **폐기된 구 프런트 `openbot-web`(0/0 파드)** 을 가리켜 503 이었다
→ `openbot-web2` 로 변경, 실측 `www.openbot.ink/` 200 · `/api/health` 200.

## 6. 배포 방법

* BuildConfig `openbot-conn-2` 는 Git(`https://github.com/Enuehak/openbot-app`) → `api/Dockerfile` 빌드.
  GitHub 웹훅이 자동으로 빌드를 걸지 않으므로, push 후 `oc start-build openbot-conn-2` 로 시작한다.
* 같은 저장소를 🎬(영상)·🎨(프런트) 부대가 함께 쓰므로 push 전 `git pull --rebase` 필수.

## 7. 남은 환경 이슈 (사이트 결함 아님)

* `curl` 로 접속하면 TLS 검증 실패(`unable to get local issuer certificate`): 서버는 leaf+중간 CA(`Let's Encrypt YR1`)를
  정상 전송하지만, 이 컨테이너의 신뢰 저장소에 상위 루트가 없어서 생긴다. 브라우저(승범님 아이폰 포함)는 정상.
* 영상 GPU: `KAGGLE_CONFIG_DIR/kaggle.json` 이 파드에 없어 `configured:false` → Kaggle 경로 비활성(🎬 부대 영역).
