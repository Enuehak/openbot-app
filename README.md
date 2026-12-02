# openbot.ink — source of truth

Frontend (static, no build step) + diagnostics service for https://openbot.ink.

- `web/` — served by nginx (index.html, styles, app.js, shader.js, diagnostics.js)
- `backend/` — FastAPI services (exported from the live pod, then patched)
- `ops/` — helper scripts
