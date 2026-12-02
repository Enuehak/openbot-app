# openbot-connect patched build: same runtime image (chromium, deps) + our sources.
FROM image-registry.openshift-image-registry.svc:5000/enuehak-dev/openbot-connect:latest

ENV APP_VERSION=openbot-2 PYTHONUNBUFFERED=1
WORKDIR /app
COPY api/main.py api/free_router.py api/campaigns.py api/video.py api/video_queue.py \
     api/browser_pool.py api/server_info.py api/diagnostics.py api/standing_memory.txt /app/
EXPOSE 8080
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080", "--timeout-keep-alive", "75"]
