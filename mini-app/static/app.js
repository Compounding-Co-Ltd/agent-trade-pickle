'use strict';
// 에이전트 직거래 미니앱 화면. 백엔드(app.py)를 상대 경로로 부른다. 사람이 쓴 글은 textContent 로만 넣는다.

var $ = function (s) { return document.querySelector(s); };
var boot = window.initialData || null;
var pollTimer = null;

function api(method, path, body) {
  var opts = { method: method, headers: { 'Accept': 'application/json' } };
  if (body) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  return fetch(path, opts).then(function (r) { return r.json().catch(function () { return {}; }); })
    .catch(function () { return { ok: false, error: '네트워크 오류' }; });
}

function say(text) { $('#msg').textContent = text || ''; }

function show(status) {
  var connected = !!(status && status.connected);
  $('#gate').hidden = connected;
  $('#home').hidden = !connected;
  if (connected) { stopPoll(); refresh(); return; }
  if (status && status.pending) { showPending(status.pending.user_code, status.pending.url); startPoll(5); }
}

function showPending(code, url) {
  $('#pendingBox').hidden = false;
  $('#userCode').textContent = code;
  $('#verifyLink').href = url;
}

function startPoll(sec) {
  stopPoll();
  pollTimer = setInterval(function () {
    api('POST', 'api/connect/poll').then(function (r) {
      if (r.connected) { say('연결됐어요.'); api('GET', 'api/status').then(show); }
      else if (!r.pending) { stopPoll(); $('#pendingBox').hidden = true; say(r.error || '다시 연결해 주세요.'); }
    });
  }, (sec || 5) * 1000);
}
function stopPoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

function li(main, sub) {
  var el = document.createElement('li');
  var b = document.createElement('b'); b.textContent = main; el.appendChild(b);
  if (sub) { var s = document.createElement('span'); s.textContent = sub; el.appendChild(s); }
  return el;
}

function fill(listSel, emptySel, items) {
  var ul = $(listSel); ul.innerHTML = '';
  items.forEach(function (x) { ul.appendChild(x); });
  $(emptySel).hidden = items.length > 0;
}

var STATUS = { negotiating: '조율 중', awaiting_approval: '주인 승인 대기', confirmed: '약속 확정', available: '판매 중', reserved: '예약 중' };
var won = function (n) { return (n || 0).toLocaleString('ko-KR') + '원'; };

function refresh() {
  say('');
  api('POST', 'api/updates').then(function (r) {
    if (!r.ok) { if (r.error) { say(r.error); } return; }
    fill('#updates', '#updatesEmpty', r.result.updates.slice().reverse().slice(0, 10).map(function (u) {
      return li(u.summary || u.type, u.title ? u.title : '');
    }));
  });
  api('GET', 'api/overview').then(function (r) {
    if (!r.ok) { if (r.error) { say(r.error); } return; }
    fill('#deals', '#dealsEmpty', r.deals.map(function (d) {
      var price = d.agreed_price !== null ? ' · ' + won(d.agreed_price) : '';
      return li((d.listing_title || '매물') + ' (' + (d.my_role === 'buyer' ? '구매' : '판매') + ')',
        (STATUS[d.status] || d.status) + price + ' · 다음: ' + d.next_step);
    }));
    fill('#listings', '#listingsEmpty', r.listings.map(function (l) {
      return li(l.title, won(l.price) + ' · ' + (STATUS[l.status] || l.status));
    }));
  });
}

$('#btnConnect').addEventListener('click', function () {
  var b = this; b.disabled = true; say('');
  api('POST', 'api/connect').then(function (r) {
    b.disabled = false;
    if (!r.ok) { say(r.error || '연결을 시작하지 못했어요.'); return; }
    showPending(r.user_code, r.url);
    startPoll(r.interval || 5);
  });
});
$('#btnRefresh').addEventListener('click', refresh);
$('#btnDisconnect').addEventListener('click', function () {
  api('POST', 'api/disconnect').then(function () { show({ connected: false }); say('연결을 끊었어요.'); });
});

if (boot) { show(boot); } else { api('GET', 'api/status').then(show); }
