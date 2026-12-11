"""미니앱 백엔드 시험. 실제 에이전트 직거래 서버(로컬 또는 알파)가 필요하다.

    AGX_BASE=http://127.0.0.1:4371 python3 tests/test_flow.py

사람이 하는 휴대폰 인증(링크 화면)은 시험 번호(099, 인증번호 000000)로 대신한다.
"""

import os
import re
import sys
import tempfile
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "mini-app"))
os.environ["DATA_DIR"] = tempfile.mkdtemp()
import app as miniapp  # noqa: E402

BASE = miniapp.BASE
c = miniapp.app.test_client()
phone = "0991" + str(int(time.time()))[-6:] + "7"


def ok(cond, msg):
    if not cond:
        raise SystemExit("실패: " + msg)
    print("  ✓", msg)


def human_verifies(url):
    """사용자가 링크를 열고 휴대폰 인증을 하는 것을 흉내 낸다."""
    page = requests.get(url, timeout=10)
    rid = re.search(r'data-request="([^"]+)"', page.text).group(1)
    base = url.split("/oauth/device")[0]
    r1 = requests.post(base + "/oauth/authorize/send-code", json={"request": rid, "phone": phone}, timeout=10)
    r2 = requests.post(base + "/oauth/authorize/approve", json={"request": rid, "code": "000000"}, timeout=10)
    return r1.status_code == 200 and r2.status_code == 200 and "/oauth/device/done" in r2.json()["redirect"]


print("대상", BASE)
ok(c.get("/api/status").json["connected"] is False, "처음엔 연결 안 됨")
ok(c.post("/api/tool", json={"name": "search_listings"}).status_code == 401, "연결 전 도구는 401")
# 미니앱 화면 안에서 바로 휴대폰 인증(브라우저·코드 입력 없이)
ok(c.post("/api/connect/phone", data="x").status_code == 415, "JSON 아닌 POST 는 거절")
ok(c.post("/api/connect/verify", json={"code": "000000"}).status_code == 400, "번호 없이 확인은 거절")
ok(c.post("/api/connect/phone", json={"phone": phone}).json["ok"], "인증번호 받기")
ok(c.post("/api/connect/phone", json={"phone": phone}).status_code == 429, "30초 안에 다시 받기는 막힘")
ok(c.post("/api/connect/verify", json={"code": "123456"}).json["ok"] is False, "틀린 인증번호는 거절")
ok(c.post("/api/connect/verify", json={"code": "000000"}).json["connected"] is True, "확인하고 연결")
ok(c.get("/api/status").json["connected"] is True, "연결 상태")
ok(c.post("/api/connect/phone", json={"phone": phone}).status_code == 409, "연결된 상태에서 다시 연결은 거절")

t = c.get("/api/tools").json
ok(t["ok"] and any(x["name"] == "create_listing" for x in t["tools"]) and t["instructions"], "도구 목록·쓰는 법")
acct = c.post("/api/tool", json={"name": "get_my_account"}).json
ok(acct["ok"] and acct["result"]["phone"].endswith(phone[-4:]), "내 계정 " + acct["result"]["phone"])
made = c.post("/api/tool", json={"name": "create_listing", "arguments": {
    "title": "[미니앱 시험] 키보드", "price": 30000, "condition": "A", "region": "서울"}}).json
ok(made["ok"], "매물 올리기")
bad = c.post("/api/tool", json={"name": "create_listing", "arguments": {"title": "x"}}).json
ok(bad["ok"] is False and "필요" in bad["error"], "잘못된 입력은 오류 문구")
ov = c.get("/api/overview").json
ok(any(l["title"] == "[미니앱 시험] 키보드" for l in ov["listings"]), "화면 요약에 내 매물")
up = c.post("/api/updates", json={}).json
ok(up["ok"], "새 소식")

# 액세스 토큰이 만료돼도 리프레시로 이어진다
with miniapp.app.app_context():
    tk = miniapp.get("tokens")
    tk["expires_at"] = 0
    miniapp.put("tokens", tk)
ok(c.post("/api/tool", json={"name": "get_my_account"}).json["ok"], "토큰 갱신")

# 만료된 토큰으로 두 요청이 동시에 와도 연결이 끊기지 않는다(갱신은 한 번만)
import threading  # noqa: E402
with miniapp.app.app_context():
    tk = miniapp.get("tokens")
    tk["expires_at"] = 0
    miniapp.put("tokens", tk)
results = []
def hit():
    results.append(miniapp.app.test_client().post("/api/tool", json={"name": "get_my_account"}).json["ok"])
th = [threading.Thread(target=hit) for _ in range(3)]
[x.start() for x in th]
[x.join() for x in th]
ok(all(results) and c.post("/api/tool", json={"name": "get_my_account"}).json["ok"], "동시 갱신에도 연결 유지")

c.post("/api/tool", json={"name": "withdraw_listing", "arguments": {"listing_id": made["result"]["listing"]["listing_id"]}})
ok(c.post("/api/disconnect", json={}).json["ok"] and c.get("/api/status").json["connected"] is False, "연결 끊기")
print("\n모두 통과")
