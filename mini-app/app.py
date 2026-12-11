"""에이전트 직거래 — 피클 미니앱 백엔드.

피클이 이 파일을 띄운다. 하는 일은 두 가지다.
  1) 연결: 코드 연결(OAuth Device Authorization)로 에이전트 직거래 서버에 내 휴대폰 번호로 연결한다.
  2) 중계: 피클(또는 화면)이 부르는 api/tool 을 서버의 MCP 도구로 넘기고 결과를 돌려준다.

토큰은 DATA_DIR/agx.db 에 사람마다(피클이 붙여 주는 X-User 기준) 따로 둔다. 서버 주소는 AGX_BASE 로 바꿀 수 있다.
"""

import hashlib
import json
import os
import sqlite3
import threading
import time
from urllib.parse import urlparse

import requests
from flask import Flask, abort, g, jsonify, request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = (os.environ.get("AGX_BASE") or "https://api.compounding.co.kr/agent-trade-alpha").rstrip("/")
CLIENT_ID = "pickle-miniapp"
# 토큰 파일은 화면 파일(mini-app/)이 나가는 폴더 밖에 둔다.
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(os.path.dirname(HERE), ".agx-data")
DB_PATH = os.path.join(DATA_DIR, "agx.db")
TIMEOUT = 15
UA = "agent-trade-pickle/0.1"

app = Flask(__name__, root_path=HERE)
os.umask(0o077)  # 토큰 파일은 이 계정만 읽게
# 토큰 갱신·읽은 위치 갱신은 한 번에 하나만(같은 리프레시 토큰을 두 번 보내면 서버가 탈취로 보고 연결을 끊는다).
_refresh_lock = threading.Lock()
_cursor_lock = threading.Lock()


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


def user_key(k):
    """저장 칸은 사람마다 나눈다. 피클이 붙여 주는 X-User(사람마다 고정, 화면이 위조 못 함)를 쓴다."""
    uid = request.headers.get("X-User", "").strip()
    if not uid:
        abort(401, "피클 사용자 정보를 받지 못했어요. 피클 앱에서 열어 주세요.")
    return hashlib.sha256(uid.encode()).hexdigest()[:32] + ":" + k


def get(k, default=None):
    row = db().execute("SELECT v FROM kv WHERE k = ?", (user_key(k),)).fetchone()
    return json.loads(row[0]) if row else default


def put(k, v):
    db().execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (user_key(k), json.dumps(v)))
    db().commit()


def drop(*ks):
    for k in ks:
        db().execute("DELETE FROM kv WHERE k = ?", (user_key(k),))
    db().commit()


@app.before_request
def json_only_posts():
    """상태를 바꾸는 요청은 JSON 으로만 받는다(다른 사이트의 단순 POST 를 막는다)."""
    if request.method == "POST" and not (request.content_type or "").startswith("application/json"):
        return jsonify(ok=False, error="JSON 으로 보내 주세요"), 415
    return None


@app.errorhandler(Exception)
def on_error(e):
    code = getattr(e, "code", 500)
    if not isinstance(code, int):
        code = 500
    return jsonify(ok=False, error="미니앱 오류가 났어요. 다시 시도해 주세요." if code >= 500 else getattr(e, "description", None) or str(e)), code


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


# ----- 서버 호출 -----

def post(path, payload, token=None):
    """서버 호출. (상태 코드, JSON dict) — 네트워크 오류는 (0, {}), JSON 이 아니면 dict 는 비어 있다."""
    headers = {"User-Agent": UA, "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        res = requests.post(BASE + path, data=json.dumps(payload), headers=headers, timeout=TIMEOUT)
    except requests.RequestException:
        return 0, {}
    try:
        data = res.json()
    except ValueError:
        data = {}
    return res.status_code, data if isinstance(data, dict) else {}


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
    with _refresh_lock:
        t = get("tokens")  # 다른 요청이 먼저 갱신했을 수 있다
        if not t:
            return None
        if time.time() < t["expires_at"]:
            return t["access"]
        status, data = post("/oauth/token", {"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": t["refresh"]})
        if status == 200 and data.get("access_token"):
            save_tokens(data)
            return data["access_token"]
        # 서버가 토큰을 거절했을 때만 연결을 지운다. 일시 오류(429·5xx·네트워크)는 그대로 둔다.
        if status == 400 and data.get("error") == "invalid_grant":
            drop("tokens")
        return None


_rpc_id = [0]


def mcp(method, params=None):
    """서버 MCP 한 번 부르기. (상태, 결과 또는 오류 문구)"""
    token = access_token()
    if not token and method == "tools/call":
        return 401, "연결이 필요해요. 미니앱에서 먼저 연결해 주세요."
    _rpc_id[0] += 1
    status, data = post("/mcp", {"jsonrpc": "2.0", "id": _rpc_id[0], "method": method, "params": params or {}}, token)
    if status == 401:
        if token:
            drop("tokens")
        return 401, "연결이 끊겼어요. 미니앱에서 다시 연결해 주세요."
    if status == 403:
        return 403, "이 작업에 필요한 권한이 없어요."
    if status == 0 or status >= 500 or status == 429:
        return 502, "서버에 잠시 연결할 수 없어요. 조금 뒤 다시 시도해 주세요."
    err = data.get("error")
    if err:
        return 400, err.get("message", "요청 오류") if isinstance(err, dict) else str(err)
    result = data.get("result")
    if not isinstance(result, dict):
        return 502, "서버 응답을 읽지 못했어요."
    return 200, result


def call_tool(name, arguments):
    status, result = mcp("tools/call", {"name": name, "arguments": arguments or {}})
    if status != 200:
        return status, {"ok": False, "error": result}
    content = result.get("content") or [{}]
    text = content[0].get("text", "") if isinstance(content[0], dict) else ""
    if result.get("isError"):
        return 200, {"ok": False, "error": text or "요청 오류"}
    return 200, {"ok": True, "result": result.get("structuredContent"), "text": text}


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


def same_origin(url):
    """서버가 준 링크가 우리 서버 주소(https)인지."""
    a, b = urlparse(url or ""), urlparse(BASE)
    return a.scheme in ("https", b.scheme) and a.netloc == b.netloc


@app.post("/api/connect")
def connect():
    """코드 연결 시작. 화면에 코드와 링크를 보이고, 사용자가 링크에서 휴대폰 인증을 하면 된다."""
    if get("tokens"):
        return jsonify(ok=False, error="이미 연결돼 있어요. 다시 연결하려면 먼저 연결을 끊어 주세요."), 409
    status, d = post("/oauth/device_authorization", {"client_id": CLIENT_ID})
    if status != 200 or not d.get("device_code") or not same_origin(d.get("verification_uri_complete")):
        return jsonify(ok=False, error="서버에 연결할 수 없어요. 잠시 후 다시 시도해 주세요."), 502
    put("device", {
        "device_code": d["device_code"],
        "user_code": d["user_code"],
        "url": d["verification_uri_complete"],
        "expires_at": time.time() + int(d.get("expires_in", 600)),
    })
    return jsonify(ok=True, user_code=d["user_code"], url=d["verification_uri_complete"], interval=d.get("interval", 5))


def ensure_device():
    """진행 중인 연결 요청(device_code)이 없거나 만료됐으면 새로 만든다."""
    d = get("device")
    if d and d["expires_at"] > time.time() + 60:
        return d
    status, data = post("/oauth/device_authorization", {"client_id": CLIENT_ID})
    if status != 200 or not data.get("device_code"):
        return None
    d = {
        "device_code": data["device_code"],
        "user_code": data["user_code"],
        "url": data.get("verification_uri_complete", ""),
        "expires_at": time.time() + int(data.get("expires_in", 600)),
    }
    put("device", d)
    return d


@app.post("/api/connect/phone")
def connect_phone():
    """미니앱 화면에서 바로 인증번호 받기(브라우저·코드 입력 없이)."""
    if get("tokens"):
        return jsonify(ok=False, error="이미 연결돼 있어요."), 409
    phone = str(body().get("phone") or "").strip()
    if not phone:
        return jsonify(ok=False, error="휴대폰 번호를 넣어 주세요."), 400
    d = ensure_device()
    if not d:
        return jsonify(ok=False, error="서버에 연결할 수 없어요. 잠시 후 다시 시도해 주세요."), 502
    status, data = post("/oauth/device/phone/send", {"client_id": CLIENT_ID, "device_code": d["device_code"], "phone": phone})
    if status == 200:
        return jsonify(ok=True)
    if status == 400 and "만료" in str(data.get("message", "")):
        drop("device")
    return jsonify(ok=False, error=data.get("message") or data.get("error_description") or "인증번호를 보내지 못했어요."), (status or 502)


@app.post("/api/connect/verify")
def connect_verify():
    """받은 인증번호로 연결을 끝낸다."""
    code = str(body().get("code") or "").strip()
    d = get("device")
    if not d:
        return jsonify(ok=False, error="인증번호를 먼저 받아 주세요."), 400
    status, data = post("/oauth/device/phone/approve", {"client_id": CLIENT_ID, "device_code": d["device_code"], "code": code})
    if status == 200 and data.get("access_token"):
        save_tokens(data)
        drop("device", "cursor")
        return jsonify(ok=True, connected=True)
    return jsonify(ok=False, error=data.get("message") or data.get("error_description") or "인증에 실패했어요."), (status or 502)


@app.post("/api/connect/poll")
def connect_poll():
    """인증이 끝났는지 확인한다. 끝났으면 토큰을 저장한다."""
    d = get("device")
    if not d:
        return jsonify(connected=bool(get("tokens")), pending=False)
    status, data = post("/oauth/token", {
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "client_id": CLIENT_ID,
        "device_code": d["device_code"],
    })
    if status == 200 and data.get("access_token"):
        save_tokens(data)
        drop("device", "cursor")
        return jsonify(connected=True, pending=False)
    err = data.get("error")
    # 코드가 끝난 경우에만 지운다. 기다림·속도 조절·일시 오류는 계속 기다린다.
    if err in ("expired_token", "access_denied", "invalid_grant", "invalid_client"):
        drop("device")
        return jsonify(connected=False, pending=False, error="연결 코드가 만료됐어요. 다시 연결해 주세요.")
    return jsonify(connected=False, pending=True, slow_down=err == "slow_down")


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
    with _cursor_lock:
        status_code, payload = call_tool("get_updates", {"after": get("cursor", 0), "limit": 50})
        if payload.get("ok") and isinstance(payload.get("result"), dict):
            put("cursor", payload["result"].get("next_after", get("cursor", 0)))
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
