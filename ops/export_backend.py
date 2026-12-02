#!/usr/bin/env python3
"""Export /app python sources of the running openbot-connect pod into the GitHub repo.

Usage (inside the pod): python3 /tmp/export_backend.py <token>
Fetches this script's own repo listing, then PUTs each /app/*.py via the Contents API.
"""
import base64, json, os, sys, urllib.request

TOKEN = sys.argv[1]
OWNER, REPO = "Enuehak", "openbot-app"
API = "https://api.github.com"

def gh(path, data=None, method=None):
    req = urllib.request.Request(API + path, data=None if data is None else json.dumps(data).encode(),
                                 headers={"Authorization": "Bearer " + TOKEN,
                                          "Accept": "application/vnd.github+json",
                                          "User-Agent": "openbot-export"}, method=method)
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}

src = "/app"
files = sorted(f for f in os.listdir(src) if f.endswith((".py", ".txt", ".json")))
out = []
for name in files:
    p = os.path.join(src, name)
    if not os.path.isfile(p) or os.path.getsize(p) > 3_000_000:
        continue
    content = base64.b64encode(open(p, "rb").read()).decode()
    path = "/repos/%s/%s/contents/backend/%s" % (OWNER, REPO, name)
    try:
        cur = gh(path)
        sha = cur.get("sha")
    except Exception:
        sha = None
    body = {"message": "export %s from live pod" % name, "content": content, "branch": "main"}
    if sha:
        body["sha"] = sha
    try:
        gh(path, body, "PUT")
        out.append(name + " ok")
    except Exception as exc:
        out.append(name + " FAIL " + str(exc)[:80])
print(json.dumps({"exported": out}, ensure_ascii=False))
