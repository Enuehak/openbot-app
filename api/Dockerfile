# openbot-connect patched build: same runtime image (chromium, deps) + our sources.
FROM image-registry.openshift-image-registry.svc:5000/enuehak-dev/openbot-connect:latest

ENV APP_VERSION=openbot-3 PYTHONUNBUFFERED=1
WORKDIR /app

# static ffmpeg for the video master (concat / 60 fps / exact duration). The wheel carries
# the binary itself, so no system package repo is needed at build time.
RUN python3 -m pip install --no-cache-dir "imageio-ffmpeg>=0.5,<0.7" "gradio_client>=1.3,<3" || true

COPY api/main.py api/free_router.py api/pool.py api/jake.py api/self_heal.py api/campaigns.py api/video.py \
     api/video_queue.py api/video_master.py api/space_clips.py api/browser_pool.py api/server_info.py \
     api/diagnostics.py api/standing_memory.txt /app/
COPY api/context /app/context
EXPOSE 8080
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--timeout-keep-alive", "75"]
