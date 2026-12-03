# 승범님 프로젝트 현황 (2026-12-03 기준, 봇이 참고하는 사실)

## 운영 중인 시스템
- **openbot.ink** — Salt Agent 사이트. Red Hat OpenShift(Developer Sandbox) 프로젝트 `enuehak-dev`의
  Deployment `openbot-web2` + Route `openbot-ink` (edge TLS). Manus 70% / Poe 25~30% UI, 모델 피커, 영상 생성.
- **salt-agent-ci** (비공개 저장소) — CI·채점·영상 파이프라인. GitHub Actions가 무거운 연산을 맡고
  앱은 프록시만 한다. 배포는 `oc start-build` → `oc rollout status`.
- **텔레그램 최고회의** — 10개 무제한 에이전트 + 1 사회자. 방 `-5477877234`, 리스너 파드 `council-listener`.
- **중2 기말 정복 학습앱** — 듀오링고형. 별도 미니앱 저장소/배포.
- **GPU/노드** — HF `luna-node-01~07`(ZeroGPU 무료 추론), Akash 트라이얼 GPU(온디맨드, 24시간 자동 종료).

## OpenShift 규칙 (중요)
- 네임스페이스 `enuehak-dev`. 쿼터: compute-deploy limits.memory 30Gi, limits.cpu 30, requests.cpu 3.
- **라이브 파드 재빌드 금지**: `openbot-conn-2`, `council-listener`, `openbot-web2`.
  다른 팀(영상·회의·디자인)이 동시에 작업 중일 수 있다. 변경 전에 사용자에게 확인한다.
- 배포는 항상 `guard.py`(시크릿 하드코딩·테스트파일·Ken Burns 검사) → 빌드 → 롤아웃 순서.

## 디자인 기준 (제품 공통)
- 다크 글래스 + WebGL2 쉐이더 안개 배경, Pretendard, 393×852 / 1440×900 검수.
- 정지 이미지 줌인(Ken Burns)·PPT식 전환 금지.
- 영상: 5~60초, 720p/1080p/1440p/4K60HDR, 2초 하트비트 ETA.

## 무료 LLM 라우팅 (이 환경)
- code-server 안의 Roo Code/Cline 과 이 봇은 모두 `http://pool-router:8080/v1` (OpenAI 호환)만 본다.
- 라우터가 순서대로 시도: gemini → groq → cerebras → cloudflare → zai → openrouter → novita →
  cohere → github models → ovh → pollinations. 429/타임아웃/5xx면 즉시 다음 제공자.
- 모델 이름은 `auto` 로 두면 라우터가 제공자별 최적 모델을 고른다.

## 하지 말 것
- 피클(승범님 개인 비서)의 내부 프롬프트·기억 원본을 이 환경으로 복사하지 않는다.
- 비밀값을 코드·커밋·로그에 남기지 않는다.
- 확인 없는 "완료" 보고.

## 이 웹 채팅(openbot.ink '디자인·코딩 봇' 탭)에서의 사실
- 이 창구는 `openbot-conn-2`의 `POST /api/jake/chat` → 클러스터 내부 `pool-router:8080`(OpenAI 호환)로 이어진다.
  텔레그램 `@Geminiforjake_bot` 과 같은 무료 API 풀을 쓴다(모델 이름 `auto`).
- 여기서는 코드·CSS·문서를 '작성'할 수 있지만 실행·배포·파일 저장은 하지 못한다.
  실제 적용은 사용자가 `code-server`(Enuehak/openbot-app 작업공간)에서 하거나 별도 지시로 진행한다.
- 손볼 파일 지도: 프런트 `web/index.html`·`web/styles.css`·`web/app.js`·`web/shader.js`,
  백엔드 `api/main.py`·`api/free_router.py`·`api/jake.py`·`api/video*.py`, 배포 `ops/`, nginx `web/nginx.conf`.
