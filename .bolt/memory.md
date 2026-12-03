# Project memory

## Product intent & audience

- 프로젝트는 `web/` 폴더의 정적 웹 앱(HTML/CSS/JS)으로, OpenShift 클러스터에 컨테이너로 배포됨.
- `AGENTS.md`가 에이전트 운영 규칙(배포 정책 등)을 정의.

## Brand personality & voice

- (아직 추론된 정보 없음)

## Visual design & UX direction

- `web/index.html`에 `shader.js`가 있어 WebGL/셰이더 기반 시각 효과를 사용하는 것으로 추정.
- 단일 페이지 구성(index.html + app.js + styles.css), 미리보기용 `preview.html` 존재.

## Decisions, constraints & rationale

- **배포 규칙 (AGENTS.md)**: 배포는 명시적 요청 시에만 수행 — `oc start-build openbot-conn-2` → `oc rollout status deploy/openbot-conn-2`. 스스로 재배포·재시작·삭제 금지.
- web/ 구성: `Dockerfile`, `nginx.conf` (Nginx 기반 컨테이너 서빙), `app.js`, `shader.js`, `styles.css`, `favicon.svg`, `index.html`, `preview.html` (총 8개).
- `web/index.html` 크기: 약 16.6 KB (16,971 bytes).

## Open questions & assumptions

- 웹앱의 실제 기능/목적(도메인)은 아직 파악되지 않음.
- 셰이더가 어떤 UI 요소에 쓰이는지, `preview.html`의 용도는 확인 필요.