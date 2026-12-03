# AGENTS.md — openbot.ink (Salt Agent)

This file is for any AI coding agent working in this repository (Amp, OpenHands, Jules, Kilo, Bolt, v0, Lovable, Firebase Studio, Copilot/Codespaces, or a human).

## What this project is

`openbot.ink` is 하승범's personal AI agent web app ("Salt Agent"), live at **https://openbot.ink**.
GitHub owner: **@Enuehak** (enuehak@gmail.com).

- Frontend: static files in `web/`, served by nginx. No build step. Entry `web/index.html`, styles `web/styles.css`, logic `web/app.js`, background shader `web/shader.js`.
- Backend: FastAPI in `api/` (`main.py`, `campaigns.py`, `video.py` / `video_master.py` / `video_queue.py`, `free_router.py`, `pool.py`, `self_heal.py`, `browser_pool.py`, `diagnostics.py`). Dockerfile: `api/Dockerfile`.
- `ops/` deploy and helper scripts, `tests/` checks, `tools/` utilities, `docs/` notes.

Related repositories:
- `Enuehak/salt-agent-ci` (private) — CI modules under `ci/`; entry point `python3 -m ci.run_checks`. Requires access.
- `Enuehak/video-4k60-pipeline` — 4K60 HDR video pipeline.

## Live infrastructure (Red Hat OpenShift, namespace `enuehak-dev`)

- Frontend Deployment `openbot-web2` (nginx).
- Backend Deployment `openbot-conn-2` (BuildConfig from this repo, Dockerfile `api/Dockerfile`).
- PVC `salt-data` mounted at `/data`; runtime config in Secret `salt-env`.
- Deploy only when explicitly asked: `oc start-build openbot-conn-2` → `oc rollout status deploy/openbot-conn-2`.
- Never redeploy, restart, or delete live pods on your own initiative.

## Product surface

Home chat, video generation (5–60 s with ETA), a middle-school final-exam study app, campaign (체험단) automation, library, and pool/diagnostics status.
Design standard: **Manus 70% + Poe 25–30%** — dark glass cards, WebGL shader background, iPhone 393×852 first, no AI-generated look.

## Rules

1. **Never commit secrets.** No passwords, API keys, tokens, OAuth secrets, card numbers. Read configuration through environment variable names only (`SALT_ENV`, etc.).
2. **Never push to `main` directly.** Create a branch, commit, open a pull request. Describe what changed and why.
3. **Minimal diff.** Fix the specific thing asked; do not reformat or refactor unrelated files.
4. **Verify before reporting:** `node --check` for JS, `python3 -m py_compile` for Python, `python3 -m ci.run_checks` when `salt-agent-ci` is available. If the site is reachable, check `https://openbot.ink/api/health`.
5. **Answer in Korean**, plainly, with facts and numbers — no exaggeration, no "완료" without evidence.

## When the owner says "수정해줘" (fix it)

1. Clone/pull latest `main`.
2. Identify the smallest file set that implements the request.
3. Make the change on a branch.
4. Run the relevant check (steps above).
5. Open a pull request against `main`.
6. Report in three lines:
   - 한 것: files changed, PR link, commands run
   - 증거: test output / HTTP status / screenshots
   - 남은 것: anything unfinished, blocked, or needing the owner's decision

If the request is ambiguous, ask one short clarifying question before editing.
