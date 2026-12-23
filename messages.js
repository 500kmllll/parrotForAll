(() => {
  const form = document.querySelector('#messageForm');
  const input = document.querySelector('#messageInput');
  const button = document.querySelector('#sendMessage');
  const online = document.querySelector('#onlineState');
  const status = document.querySelector('#sendState');
  const received = document.querySelector('#receivedMessage');
  const receivedLabel = received.querySelector('span');
  const userList = document.querySelector('#userList');
  let token = null, events = null, retry = null, timer = null, sending = false;
  let users = [], sendTarget = null;
  const inbox = [];

  function showNext() {
    if (timer || !inbox.length) return;
    const item = inbox.shift();
    const mine = (users.find((u) => u.token === token) || {}).uid;
    receivedLabel.textContent = item.chatter ? '鹦鹉自己念叨了一句'
      : item.echo ? '鹦鹉把你的话带回来了'
      : item.from && item.from !== mine ? item.from + ' 的鹦鹉带来的话'
      : '鹦鹉带来的话';
    received.querySelector('p').textContent = item.text;
    received.hidden = false;
    window.dispatchEvent(new Event('parrot-message'));
    /* 把话交给 3D 场景：文字以精灵形式浮在鹦鹉旁边（DOM 卡片只是兜底，样式上已隐藏） */
    window.dispatchEvent(new CustomEvent('parrot-received', {
      detail: { text: item.text, label: receivedLabel.textContent }
    }));
    timer = setTimeout(() => {
      received.hidden = true;
      timer = null;
      showNext();
    }, 7000);
  }

  function disconnected() {
    if (events) events.close();
    events = null;
    token = null;
    button.disabled = true;
    online.textContent = '连接中断';
    users = [];
    renderUsers();
    if (!retry) retry = setTimeout(() => { retry = null; connect(); }, 3000);
  }

  /* ---- 在线列表 + 拜访 ---- */
  function renderUsers() {
    if (!users.length) { userList.style.display = 'none'; return; }
    userList.style.display = 'flex';
    userList.innerHTML = '';
    for (const u of users) {
      const mine = u.token === token;
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'userItem' + (mine ? ' me' : '') + (!mine && sendTarget === u.uid ? ' active' : '');
      const c = u.colors || {};
      const dot = (col, ring) => '<i style="background:' + (col || '#6d7368') + ';'
        + (ring ? 'box-shadow:0 0 0 1px rgba(255,255,255,.5);' : '') + '"></i>';
      b.innerHTML = '<span class="uid">' + u.uid + (mine ? ' · 我' : '') + '</span>'
        + '<span class="dots">' + dot(c.body) + dot(c.wing) + dot(c.head, 1) + '</span>';
      b.addEventListener('click', () => selectUser(mine ? null : u.uid));
      userList.appendChild(b);
    }
  }

  function selectUser(uid) {
    sendTarget = (uid && sendTarget !== uid) ? uid : null;
    renderUsers();
    window.dispatchEvent(new CustomEvent('visit-user', { detail: { uid: sendTarget } }));
    if (sendTarget) {
      status.textContent = '正在拜访 ' + sendTarget + '，留言只会带给它';
      input.placeholder = '写一句话，只带给 ' + sendTarget;
    } else {
      status.textContent = '';
      input.placeholder = '写一句话，让鹦鹉带给别人';
    }
  }

  function handlePresence(data) {
    users = Array.isArray(data.users) ? data.users : [];
    online.textContent = '在线 ' + data.count + ' 人';
    if (sendTarget && !users.some((u) => u.uid === sendTarget)) {
      /* 正在拜访的朋友离开了：自动回到自己的视角 */
      status.textContent = sendTarget + ' 已离线';
      selectUser(null);
    }
    renderUsers();
    /* 告诉 3D 场景有哪些别的鹦鹉（不含自己） */
    window.dispatchEvent(new CustomEvent('parrot-users', {
      detail: users.filter((u) => u.token !== token)
    }));
  }

  /* ---- 自己鹦鹉的颜色上报（index.html 每次调色板变化都会广播） ---- */
  let lastColorKey = null, lastSentAt = 0, colorTimer = null;
  window.addEventListener('parrot-colors', (e) => {
    const colors = e.detail && e.detail.colors;
    if (!colors || !token || !events || events.readyState !== EventSource.OPEN) return;
    const key = JSON.stringify(colors);
    const now = performance.now();
    if (key === lastColorKey && now - lastSentAt < 8000) return;
    lastColorKey = key;
    clearTimeout(colorTimer);
    colorTimer = setTimeout(async () => {
      lastSentAt = performance.now();
      try {
        await fetch('./api/color', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token, colors, pattern: !!(e.detail && e.detail.pattern) })
        });
      } catch { /* 下次调色板变化会再试 */ }
    }, Math.max(0, 2500 - (now - lastSentAt)));
  });

  async function connect() {
    try {
      const res = await fetch('./api/join', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
      if (!res.ok) throw new Error('join');
      token = (await res.json()).token;
      events = new EventSource('./api/events?token=' + encodeURIComponent(token));
      events.addEventListener('ready', () => { button.disabled = false; });
      events.addEventListener('presence', (e) => handlePresence(JSON.parse(e.data)));
      events.addEventListener('message', (e) => {
        const data = JSON.parse(e.data);
        if (typeof data.text === 'string') {
          inbox.push({ text: data.text, echo: !!data.echo, chatter: !!data.chatter, from: data.from });
          if (inbox.length > 20) inbox.shift();
          showNext();
        }
      });
      /* 别的鹦鹉开口了：告诉 3D 场景在那只鹦鹉的位置也显示文字 */
      events.addEventListener('speak', (e) => {
        const data = JSON.parse(e.data);
        if (typeof data.text === 'string' && data.uid) {
          window.dispatchEvent(new CustomEvent('parrot-remote-speak', {
            detail: { uid: data.uid, text: data.text }
          }));
        }
      });
      events.onerror = disconnected;
    } catch { disconnected(); }
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || !token || sending || button.disabled) return;
    sending = true;
    button.disabled = true;
    status.textContent = sendTarget ? '鹦鹉正在听…' : '正在送出…';
    try {
      const res = await fetch('./api/send', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({ token, text, target: sendTarget || undefined })
      });
      const data = await res.json();
      if (!res.ok) { status.textContent = data.error || '发送失败，请稍后重试'; return; }
      input.value = '';
      status.textContent = sendTarget
        ? '鹦鹉记住了，' + data.delay + ' 秒后带给 ' + sendTarget
        : '鹦鹉记住了，' + data.delay + ' 秒后学出来';
    } catch { status.textContent = '网络连接失败，请稍后重试'; }
    finally { sending = false; button.disabled = !token || !events || events.readyState !== EventSource.OPEN; }
  });
  connect();
})();
