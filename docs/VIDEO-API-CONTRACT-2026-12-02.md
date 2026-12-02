# openbot.ink 영상 API — 실측 계약서 (2026-12-02 21:30 KST)

> 작성: 🎬 사이트 영상생성 통합·배포 부대 · 모든 항목은 **실서버 curl 실측**.

## 1. nginx 라우팅 (openbot-web 파드 `/etc/nginx/conf.d/default.conf`)

```
location = /api/video                                   { proxy_pass http://openbot-connect:8080; }
location ~ ^/api/video/([A-Za-z0-9_-]{16,64})(\.mp4)?$  { proxy_pass http://openbot-connect:8080; }
location = /api/free/models                             { proxy_pass ...; }
location = /api/free/chat                               { proxy_pass ...; }
location ~ ^/api/free/jobs/([A-Za-z0-9_-]{16,64})$      { proxy_pass ...; }
location /api/                                          { return 503; }   # 그 외 전부 차단
```
`/api/video/quota`·`/api/video/gpu/quota`·`/api/server`·`/api/health`는 별도 location으로 200.

## 2. 확인된 계약

### 생성 — `POST /api/video`
```json
{ "prompt": "겨울 숲을 걷는 붉은 여우, 시네마틱", "pass": "<VIDEO_PASS>" }
```
- 200: `{"id":"6e1916126de6418b8db358cacac28e1b","prompt_en":"A crimson fox prowls through a snow‑blanketed forest, ..."}`
  → 서버가 프롬프트를 영어로 번역해 큐에 넣는다. `prompt_en`은 진행 카드에 그대로 노출 가능.
- 오류(실측): `401 bad_pass` / `422 invalid_request`(prompt 없음, **pass 빈 문자열도 422**) / `503 not_configured`(`VIDEO_PASS` 비었을 때)

### 상태 — `GET /api/video/{id}`
```json
{ "state": "running", "used": 4, "cap": 10 }
{ "state": "done",    "used": 4, "cap": 10 }
```
- 필드는 `state` / `used` / `cap` 뿐. **진행률·단계·ETA·video_url 없음** → 프런트는 경과시간 + 자체 추정 ETA로만 표시 가능.

### 재생·다운로드 — `GET /api/video/{id}.mp4`
- 200 `video/mp4` (실측 `6e1916…mp4` → **2,119,989 B**)
- ffprobe: **3.38초 · 1280x704 · H.264 High · yuv420p · 24fps · 5,025 kb/s**
- `<video controls src="/api/video/{id}.mp4">`, `<a href="…mp4" download>` 그대로 동작.

### 쿼터
- `GET /api/video/quota` → `{"used":4,"cap":10,"configured":true}`
- `GET /api/video/gpu/quota` → `{"configured":true,"week_hours":2.0,"week_cap_hours":25,"today":2,"day_cap":6,"queued":0}`
- `GET /api/server` → `{"cpus":8,"memory_bytes":33164337152,"limit_cpus":6.0,"limit_memory_bytes":15032385536,...}`

## 3. 사용자 요구 vs 현재 API

| 요구 | 현재 | 필요 |
|---|---|---|
| 소유자 비번 없이 | `pass` 필수 | `pass` optional + 검사 삭제 |
| 5~60초(5초 step) | 필드 없음(3.38초 클립) | `seconds` 수용 |
| 720p60/1080p60/1440p60/2160p60 | 필드 없음(1280x704@24) | `resolution` 수용·60fps 스케일 |
| 단계·%·ETA | state만 | `stage/progress/eta_seconds/total_seconds` 추가 |
| 완료 즉시 재생·다운로드 | `/api/video/{id}.mp4` ✅ | 그대로 사용 |
| 4K60은 GH Actions+HF | 없음 | 2160p60 → `Enuehak/video-4k60-pipeline` dispatch + HF 공개 URL |

## 4. 최소 소비 코드
```js
const r = await fetch('/api/video',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({prompt, seconds, resolution})}).then(r=>r.json());   // pass 제거 패치 후
const j = await fetch(`/api/video/${r.id}`).then(r=>r.json());             // j.state === 'done'
document.querySelector('video').src = `/api/video/${r.id}.mp4`;
```

## 5. 실측 이력
- 21:25 `POST /api/video` → id `6e1916126de6418b8db358cacac28e1b` → 21:26 `done` → mp4 2.1MB ffprobe 성공.
- 20:55~21:05 `VIDEO_PASS` 공백 시험: `configured:false` + `503 not_configured` → 코드가 비번을 강제함 확인 → 원복·재기동으로 `configured:true` 복구.
