import json, ssl, sys, urllib.request, urllib.error, base64

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
TOK = open(SA + "/token").read().strip()
CTX = ssl.create_default_context(cafile=SA + "/ca.crt")
BASE = "https://kubernetes.default.svc"


def req(path, method="GET", body=None, ctype="application/json"):
    url = BASE + path
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Authorization": "Bearer " + TOK, "Content-Type": ctype})
    try:
        with urllib.request.urlopen(r, context=CTX, timeout=30) as resp:
            raw = resp.read()
            return resp.status, raw
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def j(path, method="GET", body=None):
    code, raw = req(path, method, body)
    try:
        return code, json.loads(raw)
    except Exception:
        return code, raw.decode("utf-8", "replace")[:500]


if __name__ == "__main__":
    cmd = sys.argv[1]
    ns = "/api/v1/namespaces/enuehak-dev"
    if cmd == "whoami":
        print(j("/apis/authentication.k8s.io/v1/selfsubjectreviews", "POST", {"spec": {"resourceAttributes": {}}}))
    elif cmd == "pods":
        c, d = j(ns + "/pods")
        if c == 200:
            for p in d["items"]:
                md = p["metadata"]
                st = p.get("status", {})
                print(md["name"], st.get("phase"), [cs.get("name") for cs in p["spec"]["containers"]],
                      [v.get("name") for v in (p["spec"].get("volumes") or [])])
        else:
            print(c, d)
    elif cmd == "deploy":
        c, d = j("/apis/apps/v1/namespaces/enuehak-dev/deployments")
        if c == 200:
            for x in d["items"]:
                print(x["metadata"]["name"], x["spec"].get("replicas"), [c0.get("image") for c0 in x["spec"]["template"]["spec"]["containers"]])
        else:
            print(c, d)
    elif cmd == "cm":
        c, d = j(ns + "/configmaps")
        if c == 200:
            for x in d["items"]:
                print(x["metadata"]["name"], len((x.get("data") or {})), list((x.get("data") or {}).keys())[:8])
        else:
            print(c, d)
    elif cmd == "routes":
        c, d = j("/apis/route.openshift.io/v1/namespaces/enuehak-dev/routes")
        if c == 200:
            for x in d["items"]:
                print(x["metadata"]["name"], [h for h in ([x["spec"]["host"]] + [s["host"] for s in (x["spec"].get("tls") or {}).get("hosts", []) if s] if False else [x["spec"]["host"]])], x["spec"]["to"]["name"])
        else:
            print(c, d)
    elif cmd == "get":
        c, d = j(sys.argv[2])
        txt = json.dumps(d, ensure_ascii=False)
        print(c, txt[:int(sys.argv[3]) if len(sys.argv) > 3 else 3000])
    elif cmd == "svc":
        c, d = j(ns + "/services")
        if c == 200:
            for x in d["items"]:
                print(x["metadata"]["name"], x["spec"].get("selector"), [p.get("port") for p in x["spec"].get("ports", [])])
        else:
            print(c, d)
    else:
        print("unknown command")
