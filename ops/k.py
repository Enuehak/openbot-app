"""Tiny in-cluster Kubernetes helper — runs inside a pod with its service-account token.

    python3 /tmp/k.py get /api/v1/namespaces/enuehak-dev/pods 200
    python3 /tmp/k.py can patch deployments
    python3 /tmp/k.py apply buildconfig.json
    python3 /tmp/k.py rollout openbot-web2
"""
import json
import ssl
import sys
import urllib.error
import urllib.request

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
TOK = open(SA + "/token").read().strip()
CTX = ssl.create_default_context(cafile=SA + "/ca.crt")
BASE = "https://kubernetes.default.svc"


def req(path, method="GET", body=None, ctype="application/json"):
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Authorization": "Bearer " + TOK, "Content-Type": ctype})
    try:
        with urllib.request.urlopen(r, context=CTX, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc).encode()


def jget(path):
    code, raw = req(path)
    try:
        return code, json.loads(raw)
    except Exception:  # noqa: BLE001
        return code, raw.decode("utf-8", "replace")[:600]


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    ns = "/api/v1/namespaces/enuehak-dev"
    if cmd == "whoami":
        print(jget("/apis/authentication.k8s.io/v1/selfsubjectreviews")[0])
        code, d = jget("/apis/authorization.k8s.io/v1/selfsubjectaccessreviews") if False else (0, {})
    elif cmd == "get":
        code, d = jget(sys.argv[2])
        text = json.dumps(d, ensure_ascii=False) if not isinstance(d, str) else d
        print(code, text[: int(sys.argv[3]) if len(sys.argv) > 3 else 2000])
    elif cmd == "can":
        verb, res = sys.argv[2], sys.argv[3]
        body = {"kind": "SelfSubjectAccessReview", "apiVersion": "authorization.k8s.io/v1",
                "spec": {"resourceAttributes": {"namespace": "enuehak-dev", "verb": verb, "resource": res}}}
        code, raw = req("/apis/authorization.k8s.io/v1/selfsubjectaccessreviews", "POST", body)
        try:
            d = json.loads(raw)
            print(code, "allowed=", d.get("status", {}).get("allowed"), d.get("status", {}).get("reason", ""))
        except Exception:  # noqa: BLE001
            print(code, raw[:300])
    elif cmd == "apply":
        obj = json.load(open(sys.argv[2]))
        kind, name = obj["kind"], obj["metadata"]["name"]
        group = {"Deployment": "/apis/apps/v1", "Route": "/apis/route.openshift.io/v1",
                 "BuildConfig": "/apis/build.openshift.io/v1", "ImageStream": "/apis/image.openshift.io/v1",
                 "ConfigMap": "/api/v1", "Service": "/api/v1", "PersistentVolumeClaim": "/api/v1",
                 "Secret": "/api/v1"}[kind]
        coll = {"Deployment": "deployments", "Route": "routes", "BuildConfig": "buildconfigs",
                "ImageStream": "imagestreams", "ConfigMap": "configmaps", "Service": "services",
                "PersistentVolumeClaim": "persistentvolumeclaims", "Secret": "secrets"}[kind]
        path = "%s/namespaces/enuehak-dev/%s" % (group, coll)
        code, raw = req(path + "/" + name)
        if code == 200:
            cur = json.loads(raw)
            obj["metadata"]["resourceVersion"] = cur["metadata"]["resourceVersion"]
            code, raw = req(path + "/" + name, "PUT", obj)
            print("update", code, raw[:300].decode("utf-8", "replace"))
        else:
            code, raw = req(path, "POST", obj)
            print("create", code, raw[:300].decode("utf-8", "replace"))
    elif cmd == "rollout":
        name = sys.argv[2]
        patch = {"spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime())}}}}}
        code, raw = req("/apis/apps/v1/namespaces/enuehak-dev/deployments/" + name, "PATCH", patch,
                        "application/merge-patch+json")
        print("rollout", code, raw[:200].decode("utf-8", "replace"))
    elif cmd == "delete":
        print(req(sys.argv[2], "DELETE")[0])
    else:
        print(__doc__)
