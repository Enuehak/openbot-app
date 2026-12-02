# 백엔드 패치안: 소유자 비번 제거 · 길이/해상도 · 진행률/ETA · 4K60 위임

> 🎬 부대가 실측으로 확정한 변경안. `openbot-connect`는 Binary BuildConfig →
> `oc start-build openbot-connect --from-dir=<src> --follow`.
> (🩺 부대가 `openbot-conn-2`에서 비번 제거 패치를 이미 반영했다면 아래 1·2절만 추가하면 된다.)

## 1. 요청 모델

```python
class VideoIn(BaseModel):
    prompt: str
    pass_: str | None = Field(default=None, alias="pass")   # 필수 → 선택
    seconds: int = 15            # 5~60, 5초 단위로 클램프
    resolution: str = "1080p60"  # 720p60 | 1080p60 | 1440p60 | 2160p60
```

```python
seconds = max(5, min(60, int(round((body.seconds or 15) / 5.0) * 5)))
RES = {"720p60": (720, 60), "1080p60": (1080, 60), "1440p60": (1440, 60), "2160p60": (2160, 60)}
height, fps = RES.get(body.resolution, (1080, 60))
# 소유자 비번 검사 삭제 (사용자 지시: "소유자 비번 체제를 없애고")
```

## 2. 상태 응답 확장 — `GET /api/video/{id}`

```python
return {
  "state": job["state"],                    # queued | running | done | error
  "stage": job.get("stage"),                # storyboard | audio | render | upscale | encode
  "stage_label": STAGE_LABEL.get(job.get("stage")),
  "progress": round(float(job.get("progress", 0)), 3),
  "eta_seconds": job.get("eta_seconds"),
  "total_seconds": job.get("total_seconds"),
  "resolution": job.get("resolution"), "fps": job.get("fps"),
  "duration": job.get("duration"), "bytes": job.get("bytes"),
  "video_url": f"/api/video/{jid}.mp4" if job["state"] == "done" else None,
  "error": job.get("error"),
  "used": used, "cap": cap,                 # 기존 필드 유지(호환)
}

STAGE_LABEL = {
  "storyboard": "프롬프트 분석 · 장면 분할",
  "audio":      "오디오 · 내레이션",
  "render":     "장면 렌더링",
  "upscale":    "업스케일 · 합성",
  "encode":     "MP4 인코딩 · 준비",
}
```
워커가 단계를 세분화할 수 없다면 최소한 `state` 전이 시각 + `total_seconds`만 내려도 프런트가 %를 계산할 수 있다.

## 3. 2160p60 = GitHub Actions + HF (ZeroGPU 금지)

1. 중간 1080p60 결과(또는 소스 클립)를 `Enuehak/video-4k60-pipeline`에
   `workflow_dispatch`(`source_url`, `codec=hevc_10bit`, `interp=fast`)로 넘긴다.
2. 완료 아티팩트를 HF Dataset(`Enuehak/video-4k60-masters`)로 올리고 공개 URL을 받는다.
3. 그 URL을 `video_url`로 반환 → 프런트 `<video src>` 인라인 재생 + 다운로드.

## 4. 검증 curl

```bash
curl -s -X POST https://openbot.ink/api/video -H 'Content-Type: application/json' \
     -d '{"prompt":"고양이가 창가에 앉아 있는 5초 영상","seconds":5,"resolution":"720p60"}'
# → 200 {id: ...}  (pass 없이)
curl -s  https://openbot.ink/api/video/<id>        # stage/progress/eta_seconds
curl -sI https://openbot.ink/api/video/<id>.mp4    # 200 video/mp4
```

## 5. 2026-12-02 실측 메모

- `POST /api/video` {prompt, pass} → 200 → 21:26 `done` → mp4 **3.38초 / 1280x704 / 24fps / 2.1MB**.
- `VIDEO_PASS` 공백 → `configured:false` + `503 not_configured` (코드가 비번 강제). 원복 완료.
- 레플리카셋 쿼터(30) 소진으로 신규 롤아웃이 막혀 있었음 → 스케일 0→1 재생성으로 복구.
