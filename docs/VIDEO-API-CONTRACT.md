# openbot.ink 영상 API 계약 — v3 (2026-12-02 23:10 KST)

> 백엔드 `openbot-conn-2`(`Enuehak/openbot-app` → `api/`) 기준. 프런트(`🎨`)는 이 문서만 보고 붙이면 된다.
> 소유자 비밀번호(`VIDEO_PASS`)는 **영구 제거**됐다. 요청에 `pass`가 남아 있어도 무시된다.

## 1. 생성 `POST /api/video`

```json
{
  "prompt": "겨울 숲을 걷는 붉은 여우, 시네마틱",
  "duration": 60,          // 초. 5/10/…/60 로 스냅(기본 10)
  "resolution": "1080p60", // 또는 height:1080, fps:60
  "fps": 60,
  "interp": "fast"         // fast(기본) | motion(짧은 클립 모션보간)
}
```

* `duration` 별칭: `seconds`, `duration_seconds`, `durationSec` — 아무거나 OK.
* `resolution`은 `"720p60"`, `"1080p"`, `"1440p60"`, `"2160p60"`, `"4k"` 모두 인식.
* `height`는 720/1080/1440/2160 중 가장 가까운 값으로 보정된다.
* **프롬프트 안의 문장도 읽는다** — `"60초로 영상 생성해줘"`, `"1분짜리 4k"`, `"1080p 30프레임"`처럼
  채팅창에 그냥 말해도 길이·해상도·fps가 파싱된다. (요청 필드가 있으면 그쪽이 우선)

응답 200:
```json
{ "id": "9f…", "prompt_en": "A crimson fox…", "duration": 60, "resolution": "1080p60",
  "queued": true, "position": 1 }
```
* `queued`/`position`은 앞선 영상이 아직 생성 중일 때만 나온다(동시 1건 + 대기 2건).
* 오류: `422 invalid_request`(prompt 없음) · `429 busy`(대기 2건 초과) · `429 monthly_cap` · `503 not_configured`

## 2. 상태 `GET /api/video/{id}`  (2.5초 간격 폴링 권장)

```json
{
  "id": "9f…", "state": "running",
  "stage": "segments", "stage_label": "AI 클립 생성",
  "progress": 37, "percent": 37, "eta_sec": 84, "eta_seconds": 84,
  "elapsed": 61.2,
  "duration": 60, "height": 1080, "fps": 60, "resolution": "1080p60",
  "segments": 12, "segments_done": 4,
  "producer": "", "github": "pending",
  "used": 7, "cap": 10
}
```

* `state`: `queued` | `running` | `done` | `error`
* `stage`: `queued` → `prompt` → `segments` → `concat` → `master` → `done`
  (`github`는 마스터 후 GitHub Actions 보정 대기 표시용)
* `progress`(=`percent`)는 단계·클립 개수 기반 실측치, `eta_sec`는 남은 클립 수 × 실측 클립 시간.
* 완료 시 추가 필드:
```json
{
  "state": "done", "progress": 100, "video_url": "/api/video/9f….mp4",
  "download_url": "/api/video/9f….mp4?download=1",
  "media": { "duration": 60.0, "width": 1920, "height": 1080, "fps": 60.0, "bytes": 41234567 },
  "bytes": 41234567, "meta": "60초 · 1080p60 · 12개 클립",
  "producer": "pod", "github": "queued",
  "hf_url": "https://huggingface.co/datasets/…"   // 아카이브 성공 시
}
```
* `producer`: `pod`(파드 인코딩) → GitHub Actions 마스터가 도착하면 `github`로 바뀐다. 파일 URL은 그대로다.
* `error`: `timeout` | `generation_failed` | `master_failed` | …

## 3. 재생·다운로드 `GET /api/video/{id}.mp4`

* `200 video/mp4`, Range 요청 지원(플레이어 탐색 가능), `Cache-Control: public, max-age=600`
* `?download=1` → `Content-Disposition: attachment; filename="openbot-60s-1080.mp4"`
* 상태가 `done` 전이면 `409 not_ready`.

## 4. 그 밖

* `GET /api/video/quota` → `{used, cap, configured, durations[], heights[], fps[], pending_masters[]}`
* `GET /api/video/gpu/quota` — Kaggle GPU 경로(기존 유지)
* **`GET /api/video/queue`** — GitHub Actions가 볼 대기 목록(웹 tier가 막으면 `quota.pending_masters` 사용)

## 5. 프런트 최소 소비 코드

```js
const r = await fetch('/api/video', {
  method: 'POST', headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({prompt, duration: S.videoSeconds, resolution: S.videoResolution}) // "1080p60"
}).then(r => r.json());

const t = setInterval(async () => {
  const j = await fetch(`/api/video/${r.id}`, {cache: 'no-store'}).then(x => x.json());
  bar.style.width = j.progress + '%';            // 0~100
  note.textContent = `${j.stage_label} · 남은 약 ${Math.ceil(j.eta_sec/60)}분`;
  if (j.state === 'done') {
    clearInterval(t);
    video.src = j.video_url;                      // 인라인 재생
    dl.href = j.download_url;                     // 다운로드
  }
  if (j.state === 'error') { clearInterval(t); /* j.error 표시 */ }
}, 2500);
```

## 6. 실측 기준(2026-12-02)

| 요청 | 출력 | 비고 |
|---|---|---|
| 이전(수리 전) | 3.38s · 1280x704 · 24fps | HF Wan 기본값 그대로 — **원인: duration 파라미터 미전달 + 단일 클립** |
| 10s / 1080p60 | 아래 실측 로그 참조 | 2개 클립(5.04s×2) → concat → lanczos 1080p · 60fps |
| 60s / 1080p60 | 아래 실측 로그 참조 | 12개 클립 → concat → 60.000s 보장 |
