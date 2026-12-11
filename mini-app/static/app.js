'use strict';
// 에이전트 직거래 미니앱 화면. 백엔드(app.py)를 상대 경로로 부른다. 사람이 쓴 글은 textContent 로만 넣는다.

var $ = function (s) { return document.querySelector(s); };
var boot = window.initialData || null;

function api(method, path, body) {
  var opts = { method: method, headers: { 'Accept': 'application/json' } };
  if (method !== 'GET') { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body || {}); }
  return fetch(path, opts).then(function (r) { return r.json().catch(function () { return {}; }); })
    .catch(function () { return { ok: false, error: '네트워크 오류' }; });
}

function say(text, isInfo) { var m = $('#msg'); m.textContent = text || ''; m.classList.toggle('info', !!isInfo); }

function show(status) {
  var connected = !!(status && status.connected);
  $('#gate').hidden = connected;
  $('#home').hidden = !connected;
  if (connected) { refresh(); }
}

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

// 사람에게 보일 새 소식 문구(서버 summary 는 에이전트용이라 도구 이름이 섞여 있다).
var EVENT_TEXT = {
  'want.matched': '찾던 물건이 올라왔어요',
  'deal.started': '내 매물에 사고 싶다는 문의가 왔어요',
  'deal.message': '거래 상대가 메시지를 보냈어요',
  'deal.offer': '가격 제안이 왔어요',
  'deal.offer_accepted': '가격이 정해졌어요',
  'deal.offer_rejected': '가격 제안이 거절됐어요',
  'deal.meetup_proposed': '약속 제안이 왔어요',
  'deal.awaiting_approval': '약속이 잡혔어요. 문자 링크에서 승인해 주세요',
  'deal.owner_approved': '상대가 약속을 승인했어요',
  'deal.owner_rejected': '약속이 거절돼 다시 조율해요',
  'deal.approval_expired': '승인 시간이 지나 약속이 풀렸어요',
  'deal.listing_taken': '다른 사람과 먼저 약속이 잡혔어요',
  'deal.limit': '오늘 확정할 수 있는 약속 수를 넘었어요',
  'deal.confirmed': '약속이 확정됐어요. 상대 번호를 문자로 보냈어요',
  'deal.completion_marked': '상대가 거래를 마쳤다고 표시했어요',
  'deal.completed': '거래가 끝났어요',
  'deal.cancelled': '거래가 취소됐어요',
  'listing.reserved': '판매자가 다른 사람과 약속을 확정했어요',
  'sms.failed': '문자를 보내지 못했어요'
};

function nextForHuman(d) {
  if (d.status === 'awaiting_approval') { return d.approvals && d.approvals.mine ? '상대 승인 기다리는 중' : '문자 링크에서 승인해 주세요'; }
  if (d.status === 'confirmed') { return '약속대로 만나서 거래해요'; }
  if (d.pending_offer) { return d.pending_offer.from === 'me' ? '상대 답 기다리는 중' : won(d.pending_offer.price) + ' 제안에 답할 차례'; }
  if (d.agreed_price === null) { return '가격 정하는 중'; }
  if (d.meetup && d.meetup.proposed_by) { return d.meetup.proposed_by === 'me' ? '약속 답 기다리는 중' : '약속 제안에 답할 차례'; }
  return '약속 잡는 중';
}

var STATUS = { negotiating: '조율 중', awaiting_approval: '주인 승인 대기', confirmed: '약속 확정', available: '판매 중', reserved: '예약 중' };
var won = function (n) { return (n || 0).toLocaleString('ko-KR') + '원'; };

function refresh() {
  say('');
  api('GET', 'api/recent').then(function (r) {
    if (!r.ok) { if (r.error) { say(r.error); } return; }
    fill('#updates', '#updatesEmpty', r.result.updates.slice().reverse().slice(0, 10).map(function (u) {
      return li(EVENT_TEXT[u.type] || '새 소식', u.title ? u.title : '');
    }));
  });
  api('GET', 'api/overview').then(function (r) {
    if (!r.ok) { if (r.error) { say(r.error); } return; }
    fill('#deals', '#dealsEmpty', r.deals.map(function (d) {
      var price = d.agreed_price !== null ? ' · ' + won(d.agreed_price) : '';
      return li((d.listing_title || '매물') + ' (' + (d.my_role === 'buyer' ? '구매' : '판매') + ')',
        (STATUS[d.status] || d.status) + price + ' · ' + nextForHuman(d));
    }));
    fill('#listings', '#listingsEmpty', r.listings.map(function (l) {
      return li(l.title, won(l.price) + ' · ' + (STATUS[l.status] || l.status));
    }));
  });
}

$('#btnSend').addEventListener('click', function () {
  var b = this; b.disabled = true; say('');
  api('POST', 'api/connect/phone', { phone: $('#phone').value }).then(function (r) {
    if (!r.ok) { b.disabled = false; say(r.error || '인증번호를 보내지 못했어요.'); return; }
    $('#codeBox').hidden = false; $('#otp').focus();
    say('인증번호를 보냈어요. 문자로 온 6자리를 넣어 주세요.', true);
    setTimeout(function () { b.disabled = false; }, 30000);
  });
});
$('#btnVerify').addEventListener('click', function () {
  var b = this; b.disabled = true; say('');
  api('POST', 'api/connect/verify', { code: $('#otp').value }).then(function (r) {
    b.disabled = false;
    if (!r.ok) { say(r.error || '인증에 실패했어요.'); return; }
    say('연결됐어요.', true); api('GET', 'api/status').then(show);
  });
});
$('#btnRefresh').addEventListener('click', refresh);
$('#btnDisconnect').addEventListener('click', function () {
  api('POST', 'api/disconnect').then(function () { show({ connected: false }); say('연결을 끊었어요.'); });
});

// 플랫폼이 넣어 준 첫 화면 데이터(initialData)는 예전 것일 수 있어 먼저 그리고 곧바로 실제 상태로 다시 그린다(12/11 S20 확인).
if (boot) { show(boot); }
api('GET', 'api/status').then(show);
