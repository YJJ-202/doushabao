// Agent Bridge 侧边栏（v2.1）：只放豆包原版聊天框（iframe）。
// Agent Bridge 自己的聊天框/同步视图/输入框已去掉；扩展能力保留：
//   - 后台（background.js）把面板指令转发进来（ab_panel_cmd）→ 经 postMessage 交给豆包 iframe 里的 frame_driver.js 执行；
//   - 规则注入（inject_rule.js）与隐藏协议消息（rule_bridge.js）在豆包页面/iframe 里自动运行。
const BRIDGE = 'http://127.0.0.1:8765';
const BRIDGE_HEADERS = { 'X-Bridge-Client': 'doushabao' };
const frameEl = document.getElementById('doubaoFrame');
let frameLoaded = false;
frameEl.addEventListener('load', () => {
  frameLoaded = String(frameEl.src || '').startsWith('https://www.doubao.com');
});

// ---------- iframe 命令通道：background → 本页 → 豆包 iframe 里的 frame_driver.js ----------
let frameCmdSeq = 0;
const framePending = new Map();
window.addEventListener('message', (ev) => {
  const d = ev.data;
  if (!d || d.__ab !== 'res' || !d.id) return;
  if (frameEl.contentWindow && ev.source !== frameEl.contentWindow) return;
  const cb = framePending.get(d.id);
  if (cb) { framePending.delete(d.id); cb(d.res); }
});

function frameCmd(cmd, args) {
  return new Promise((resolve, reject) => {
    if (!frameLoaded || !frameEl.contentWindow) { reject(new Error('面板里的豆包聊天框还没加载好')); return; }
    const id = ++frameCmdSeq;
    const timer = setTimeout(() => { framePending.delete(id); reject(new Error('豆包聊天框没有响应（可能还在加载，或页面结构变了）')); }, 15000);
    framePending.set(id, (res) => {
      clearTimeout(timer);
      if (res && res.ok) resolve(res.data);
      else reject(new Error((res && res.error) || '豆包聊天框命令失败'));
    });
    try { frameEl.contentWindow.postMessage({ __ab: 'cmd', id, cmd, args: args || {} }, 'https://www.doubao.com'); }
    catch (e) { clearTimeout(timer); framePending.delete(id); reject(e); }
  });
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || msg.type !== 'ab_panel_cmd') return;
  const cmd = msg.cmd;
  if (cmd === 'netlog') { sendResponse({ ok: true, data: { installed: true, ruleOn: true, total: 0, log: [] } }); return; }
  if (cmd === 'netclear') { sendResponse({ ok: true, data: true }); return; }
  if (!frameLoaded) { sendResponse({ ok: false, error: '面板里的豆包聊天框还没加载好（稍等或重新打开面板）' }); return; }
  frameCmd(cmd, msg.args || {}).then(
    (data) => sendResponse({ ok: true, data }),
    (e) => sendResponse({ ok: false, error: String((e && e.message) || e) })
  );
  return true;
});

function wakeWorker() {
  try { chrome.runtime.sendMessage({ type: 'keepalive' }, () => void chrome.runtime.lastError); } catch {}
}
wakeWorker();
setInterval(wakeWorker, 15000);

// 打开面板 → 加载固定豆包线程（web_thread_url）
(async () => {
  let url = 'https://www.doubao.com/chat/';
  try {
    const c = await (await fetch(BRIDGE + '/agent/config', { cache: 'no-store', headers: BRIDGE_HEADERS })).json();
    if (c && c.web_thread_url) url = c.web_thread_url;
  } catch {}
  frameEl.src = url;
})();

// ---------- 豆沙包悬浮标（v2.3.1）循环视频 ----------
// 悬浮标里循环播放预渲染的 3D 角色 MP4（H.264 640x640 24fps，4 秒一轮，无音轨），和 Muse 悬浮头像的做法一致。
// 位置固定在侧边栏上方居中（CSS 的 left:50%; top:116px），不可拖动；点一下原地跳一下。
(() => {
  const badge = document.getElementById('abBadge');
  const mascot = document.getElementById('abMascot');
  const label = document.getElementById('abLabel');
  if (!badge || !mascot || !label) return;
  const POS_KEY = 'ab_badge_pos';
  let busy = false;

  // 确保循环自动播放（播放失败时下一轮轮询会再试）
  function ensurePlay() {
    if (mascot && mascot.tagName === 'VIDEO' && mascot.paused) {
      try { const p = mascot.play(); if (p && p.catch) p.catch(() => {}); } catch {}
    }
  }
  ensurePlay();

  function setBusy(b) {
    if (b === busy) return;
    busy = b;
    badge.classList.toggle('ab-busy', busy);
    if (!label.dataset.temp) label.textContent = busy ? '干活中…' : '豆沙包';
  }

  async function pollState() {
    try {
      const r = await fetch(BRIDGE + '/agent/watch', { cache: 'no-store', headers: BRIDGE_HEADERS });
      const w = await r.json();
      setBusy(Boolean(w && w.ok && w.busy));
    } catch {
      setBusy(false);
    }
  }
  pollState();
  setInterval(pollState, 2000);
  setInterval(ensurePlay, 1500);

  // 点一下：跳一下 + 短暂显示“我在呢”
  let tempTimer = 0;
  function hop() {
    badge.classList.remove('ab-hop');
    void badge.offsetWidth;
    badge.classList.add('ab-hop');
    label.dataset.temp = '1';
    label.textContent = busy ? '忙着呢～' : '我在呢～';
    clearTimeout(tempTimer);
    tempTimer = setTimeout(() => {
      delete label.dataset.temp;
      label.textContent = busy ? '干活中…' : '豆沙包';
      badge.classList.remove('ab-hop');
    }, 1100);
  }

  // 固定悬浮标：不可拖动（位置由 CSS 固定在侧边栏上方居中）；清掉旧版拖动保存的位置
  try { localStorage.removeItem(POS_KEY); } catch {}
  badge.addEventListener('click', hop);
})();