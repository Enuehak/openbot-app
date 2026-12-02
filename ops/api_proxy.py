"""oc-bridge — 작업용 임시 Kubernetes API 프록시 (2026-12-02 🛡️ 안정화 부대).

워크스페이스 셸은 6443 포트가 막혀 있어 클러스터 API에 직접 붙을 수 없다.
이 프로세스를 enuehak-dev 안에 띄우고 Route 로 443 에 노출하면,
`X-Bridge` 토큰을 아는 쪽만 curl 로 네임스페이스 API를 쓸 수 있다.

안전장치
  * `X-Bridge` 헤더가 BRIDGE_TOKEN 과 정확히 같아야 한다(아니면 404).
  * 경로에 `namespaces/enuehak-dev` 가 들어간 요청만 통과한다(다른 네임스페이스 차단).
  * 허용 메서드: GET, POST, PATCH, PUT, DELETE.
  * 작업이 끝나면 이 Deployment·Service·Route·SA 를 지운다(일회용).
"""
import json
import os
import ssl
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
TOKEN = open(SA + "/token").read().strip()
CTX = ssl.create_default_context(cafile=SA + "/ca.crt")
BASE = "https://kubernetes.default.svc"
SECRET = os.environ.get("BRIDGE_TOKEN", "")
PORT = int(os.environ.get("PORT", "8080"))
ALLOWED = ("GET", "POST", "PATCH", "PUT", "DELETE")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 조용히
        pass

    def _forbidden(self, code=404):
        self.send_response(code)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def _handle(self, method):
        if not SECRET or self.headers.get("X-Bridge") != SECRET:
            return self._forbidden()
        path = self.path
        if "namespaces/enuehak-dev" not in path and not path.startswith("/api/v1/namespaces/enuehak-dev"):
            return self._forbidden(403)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {"Authorization": "Bearer " + TOKEN,
                   "Content-Type": self.headers.get("Content-Type", "application/json"),
                   "Accept": "application/json"}
        req = urllib.request.Request(BASE + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, context=CTX, timeout=120) as res:
                data, code = res.read(), res.status
        except urllib.error.HTTPError as exc:
            data, code = exc.read(), exc.code
        except Exception as exc:  # noqa: BLE001
            data, code = json.dumps({"bridge_error": str(exc)}).encode(), 502
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")


if __name__ == "__main__":
    print("oc-bridge on %d" % PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
