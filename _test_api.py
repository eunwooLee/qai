import json, urllib.request, sys
sys.stdout.reconfigure(encoding="utf-8")

def post(path, data, token=None):
    body = json.dumps(data).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Session-Token"] = token
    req = urllib.request.Request(f"http://localhost:8020{path}", data=body, headers=headers, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=30).read())

login = post("/api/login", {"username": "admin", "password": "admin123"})
token = login["token"]

thread = post("/api/threads", {}, token=token)
tid = thread["thread"]["id"]

resp = post(f"/api/threads/{tid}/messages", {"content": "최근 주문 보여줘"}, token=token)
last = resp["thread"]["messages"][-1]
title = last.get("payload", {}).get("table", {}).get("title")
print("title from server:", repr(title))
