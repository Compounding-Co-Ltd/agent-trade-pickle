"""에이전트 직거래 — 피클 미니앱 백엔드.

피클이 이 파일을 띄운다. 하는 일은 두 가지다.
  1) 연결: 코드 연결(OAuth Device Authorization)로 에이전트 직거래 서버에 내 휴대폰 번호로 연결한다.
  2) 중계: 피클(또는 화면)이 부르는 api/tool 을 서버의 MCP 도구로 넘기고 결과를 돌려준다.

토큰은 이 기기의 DATA_DIR/agx.db 에만 둔다. 서버 주소는 AGX_BASE 로 바꿀 수 있다.
"""

import json
import os
import sqlite3
import time

import requests
from flask import Flask, g, jsonify, request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = (os.environ.get("AGX_BASE") or "https://api.compounding.co.kr/agent-trade-alpha").rstrip("/")
CLIENT_ID = "pickle-miniapp"
DATA_DIR = os.environ.get("DATA_DIR") or os.getcwd()
DB_PATH = os.path.join(DATA_DIR, "agx.db")
TIMEOUT = 15
UA = "agent-trade-pickle/0.1"

app = Flask(__name__, root_path=HERE)


# ----- 저장소 -----

def db():
    if "db" not in g:
        os.makedirs(DATA_DIR, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(_e):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def get(k, default=None):
    row = db().execute("SELECT v FROM kv WHERE k = ?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def put(k, v):
    db().execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (k, json.dumps(v)))
    db().commit()


def drop(*ks):
    for k in ks:
        db().execute("DELETE FROM kv WHERE k = ?", (k,))
    db().commit()


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


# ----- 서버 호출 -----

def post(path, payload, token=None):
    headers = {"User-Agent": UA, "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    return requests.post(BASE + path, data=json.dumps(payload), headers=headers, timeout=TIMEOUT)


def save_tokens(t):
    put("tokens", {
        "access": t["access_token"],
        "refresh": t["refresh_token"],
        "expires_at": time.time() + int(t.get("expires_in", 3600)) - 60,
    })


def access_token():
    """살아 있는 액세스 토큰. 만료됐으면 리프레시로 바꾼다. 연결이 없거나 끊겼으면 None."""
    t = get("tokens")
    if not t:
        return None
    if time.time() < t["expires_at"]:
        return t["access"]
    res = post("/oauth/token", {"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": t["refresh"]})
    if res.status_code != 200:
        drop("tokens")
        return None
    save_tokens(res.json())
    return get("tokens")["access"]


_rpc_id = [0]


def mcp(method, params=None):
    """서버 MCP 한 번 부르기. (상태, 결과 또는 오류 문구)"""
    token = access_token()
    if not token and method == "tools/call":
        return 401, "연결이 필요해요. 미니앱에서 먼저 연결해 주세요."
    _rpc_id[0] += 1
    res = post("/mcp", {"jsonrpc": "2.0", "id": _rpc_id[0], "method": method, "params": params or {}}, token)
    if res.status_code == 401:
        drop("tokens")
        return 401, "연결이 끊겼어요. 미니앱에서 다시 연결해 주세요."
    if res.status_code == 403:
        return 403, "이 작업에 필요한 권한이 없어요."
    data = res.json()
    if "error" in data:
        return 400, data["error"].get("message", "요청 오류")
    return 200, data.get("result")


def call_tool(name, arguments):
    status, result = mcp("tools/call", {"name": name, "arguments": arguments or {}})
    if status != 200:
        return status, {"ok": False, "error": result}
    if result.get("isError"):
        return 200, {"ok": False, "error": result["content"][0]["text"]}
    return 200, {"ok": True, "result": result.get("structuredContent"), "text": result["content"][0]["text"]}


# ----- 연결 -----

@app.get("/api/load")
def load():
    """첫 화면 데이터(플랫폼이 window.initialData 로 넣는다)."""
    return jsonify(status_payload())


@app.get("/api/status")
def status():
    return jsonify(status_payload())


def status_payload():
    connected = bool(get("tokens"))
    pending = get("device")
    if pending and pending["expires_at"] < time.time():
        drop("device")
        pending = None
    return {
        "connected": connected,
        "server": BASE,
        "pending": {"user_code": pending["user_code"], "url": pending["url"]} if pending and not connected else None,
    }


@app.post("/api/connect")
def connect():
    """코드 연결 시작. 화면에 코드와 링크를 보이고, 사용자가 링크에서 휴대폰 인증을 하면 된다."""
    res = post("/oauth/device_authorization", {"client_id": CLIENT_ID})
    if res.status_code != 200:
        return jsonify(ok=False, error="서버에 연결할 수 없어요. 잠시 후 다시 시도해 주세요."), 502
    d = res.json()
    put("device", {
        "device_code": d["device_code"],
        "user_code": d["user_code"],
        "url": d["verification_uri_complete"],
        "expires_at": time.time() + int(d.get("expires_in", 600)),
    })
    return jsonify(ok=True, user_code=d["user_code"], url=d["verification_uri_complete"], interval=d.get("interval", 5))


@app.post("/api/connect/poll")
def connect_poll():
    """인증이 끝났는지 확인한다. 끝났으면 토큰을 저장한다."""
    d = get("device")
    if not d:
        return jsonify(connected=bool(get("tokens")), pending=False)
    res = post("/oauth/token", {
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "client_id": CLIENT_ID,
        "device_code": d["device_code"],
    })
    if res.status_code == 200:
        save_tokens(res.json())
        drop("device", "cursor")
        return jsonify(connected=True, pending=False)
    err = (res.json() or {}).get("error")
    if err == "authorization_pending":
        return jsonify(connected=False, pending=True)
    drop("device")
    return jsonify(connected=False, pending=False, error="연결 코드가 만료됐어요. 다시 연결해 주세요.")


@app.post("/api/disconnect")
def disconnect():
    if get("tokens"):
        call_tool("disconnect", {})
    drop("tokens", "device", "cursor")
    return jsonify(ok=True)


# ----- 피클이 쓰는 도구 -----

@app.get("/api/tools")
def tools():
    """쓸 수 있는 도구 목록과 쓰는 법. 피클은 이걸 먼저 읽는다."""
    status_code, result = mcp("tools/list")
    if status_code != 200:
        return jsonify(ok=False, error=result), status_code
    _s, init = mcp("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": UA, "version": "0.1"}})
    return jsonify(
        ok=True,
        how_to_call="POST api/tool 에 {\"name\": 도구 이름, \"arguments\": {...}} 를 보낸다",
        instructions=(init or {}).get("instructions"),
        tools=[{"name": t["name"], "title": t.get("title"), "description": t["description"], "input": t["inputSchema"]} for t in result["tools"]],
    )


@app.post("/api/tool")
def tool():
    b = body()
    name = b.get("name")
    if not isinstance(name, str) or not name:
        return jsonify(ok=False, error="name 이 필요해요"), 400
    args = b.get("arguments") if isinstance(b.get("arguments"), dict) else {}
    status_code, payload = call_tool(name, args)
    return jsonify(payload), status_code


@app.post("/api/updates")
def updates():
    """새 소식(이전에 본 것 다음부터). 피클이 쓴다 — 읽은 위치를 저장한다."""
    status_code, payload = call_tool("get_updates", {"after": get("cursor", 0), "limit": 50})
    if payload.get("ok"):
        put("cursor", payload["result"]["next_after"])
    return jsonify(payload), status_code


@app.get("/api/recent")
def recent():
    """화면용 최근 소식 10개. 피클이 쓰는 api/updates 의 읽은 위치는 건드리지 않는다."""
    status_code, payload = call_tool("get_updates", {"limit": 10})
    return jsonify(payload), status_code


@app.get("/api/overview")
def overview():
    """화면용 요약: 내 매물, 진행 중 거래."""
    if not get("tokens"):
        return jsonify(ok=False, error="연결이 필요해요"), 401
    _a, listings = call_tool("list_my_listings", {})
    _b, deals = call_tool("list_my_deals", {})
    return jsonify(
        ok=True,
        listings=(listings.get("result") or {}).get("listings", []),
        deals=(deals.get("result") or {}).get("deals", []),
    )
