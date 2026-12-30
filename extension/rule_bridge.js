// Agent Bridge — 豆包网页版规则注入的“隔离世界”侧脚本（document_start）
// 1) 把 chrome.storage 里的规则配置转发给 MAIN world 的 inject_rule.js（postMessage）
// 2) DOM 伪装：请求里被塞了规则前缀的用户消息，在页面上把规则部分抹掉，只显示用户原话
// 3) DOM 隐藏 Agent Bridge 的工具协议消息（v2.1）：
//    - 用户气泡以「【工具结果｜」开头 → 整条隐藏；
//    - 助手气泡是 {"tool":...} 工具调用 JSON → 整条隐藏；
//    - 助手气泡是 {"final":"..."} → 只显示里面的最终答复文本（去掉 JSON 外壳）。
//    注意：只用 CSS 隐藏块，消息原文仍留在 DOM 里，驱动侧 chat_read（innerText/textContent）照样读得到。
(() => {
  const KEY_ON = 'ab_rule_enabled';
  const KEY_TX = 'ab_rule_text';
  let enabled = false;
  let RULE = '';

  const push = () => {
    try {
      window.postMessage({ __ab: 'rule_cfg', enabled: enabled, text: RULE }, '*');
    } catch (e) {}
  };

  function stripBubbles() {
    if (!enabled || !RULE) return;
    let bubbles;
    try {
      bubbles = document.querySelectorAll('[data-testid="union_message"] [class*="send-msg-bubble"]');
    } catch (e) { return; }
    const head = RULE.slice(0, 16);
    const tail = RULE.slice(-16);
    for (const b of bubbles) {
      try {
        if (b.getAttribute('data-ab-stripped') === '1') continue;
        const t = (b.innerText || '').replace(/\r/g, '');
        const i0 = t.indexOf(head);
        if (i0 === -1) continue;
        // 规则文本可能被 markdown 折叠了换行：用“开头 16 字 + 结尾 16 字”定位规则区间
        let cut = -1;
        const ti = t.indexOf(tail, i0 + head.length);
        if (ti !== -1) cut = ti + tail.length;
        else cut = i0 + RULE.length;
        const rest = t.slice(cut).replace(/^[\s\u200b]+/, '');
        const box = b.querySelector('.md-box-root') || b;
        box.innerText = rest;
        b.setAttribute('data-ab-stripped', '1');
      } catch (e) {}
    }
  }

  // ---------- v2.1：隐藏/美化 Agent Bridge 协议消息 ----------
  function parseProtocol(raw) {
    let t = String(raw || '').trim();
    if (t.startsWith('```')) {
      t = t.replace(/^```[a-zA-Z]*\s*/, '').replace(/\s*```\s*$/, '').trim();
    }
    if (!t.startsWith('{')) {
      // 代码块头部语言标签等情况：截取第一个 { 到最后一个 }
      const i = t.indexOf('{');
      const j = t.lastIndexOf('}');
      if (i < 0 || j <= i) return null;
      t = t.slice(i, j + 1).trim();
    }
    try {
      const o = JSON.parse(t);
      if (o && typeof o === 'object') return o;
    } catch (e) {}
    // 兜底：final 里带裸换行导致 JSON 非法
    let m = t.match(/^\{\s*"final"\s*:\s*"([\s\S]*)"\s*\}\s*$/);
    if (m) {
      let s = m[1];
      try { s = JSON.parse('"' + s + '"'); } catch (e2) {
        s = s.replace(/\\"/g, '"').replace(/\\n/g, '\n').replace(/\\\\/g, '\\');
      }
      return { final: s };
    }
    m = t.match(/^\{\s*"tool"\s*:\s*"([^"]+)"/);
    if (m) return { tool: m[1] };
    return null;
  }

  // 取这条消息的正文文本：优先正文容器（.md-box-root / 用户气泡），不取整块 innerText
  // —— 整块里还带「共用时 3 秒」之类的计时/操作栏文字，会挡住 JSON 解析
  function messageText(b, isUser) {
    try {
      if (isUser) {
        const bub = b.querySelector('[class*="send-msg-bubble"]');
        if (bub) return (bub.innerText || bub.textContent || '').trim();
      }
      const roots = Array.from(b.querySelectorAll('.md-box-root'));
      if (roots.length) {
        return roots.map((r) => (r.innerText || r.textContent || '').trim()).filter(Boolean).join('\n').trim();
      }
    } catch (e) {}
    return (b.innerText || b.textContent || '').trim();
  }

  function maskBubbles() {
    let blocks;
    try { blocks = document.querySelectorAll('[data-testid="union_message"]'); } catch (e) { return; }
    for (const b of blocks) {
      try {
        // 注意：豆包聊天是虚拟列表，DOM 节点会被回收复用，旧消息上的 data-ab-mask 会残留到新消息上。
        // 因此每次都要按当前文本重新判断，不能“有标记就跳过”。
        const prev = b.getAttribute('data-ab-mask');
        const isUser = !!b.querySelector('[class*="send-msg-bubble"]');
        const raw = messageText(b, isUser).replace(/\r/g, '');
        if (!raw) continue;
        if (isUser) {
          if (raw.startsWith('【工具结果｜')) {
            if (prev !== 'hide') b.setAttribute('data-ab-mask', 'hide');
            if (b.style.display !== 'none') b.style.display = 'none';
          } else if (prev) {
            // 节点被回收成普通用户消息：恢复显示
            b.removeAttribute('data-ab-mask');
            b.style.display = '';
          }
          continue;
        }
        const obj = parseProtocol(raw);
        if (obj && typeof obj.tool === 'string' && obj.tool.trim()) {
          if (prev !== 'hide') b.setAttribute('data-ab-mask', 'hide');
          if (b.style.display !== 'none') b.style.display = 'none';
          continue;
        }
        if (obj && typeof obj.final === 'string') {
          if (prev !== 'final') {
            const box = b.querySelector('.md-box-root') || b;
            b.setAttribute('data-ab-mask', 'final');
            try { box.innerText = obj.final; } catch (e) { box.textContent = obj.final; }
          }
          if (b.style.display === 'none') b.style.display = '';
          continue;
        }
        // 不是协议消息：清掉节点复用残留的标记/隐藏
        if (prev) {
          b.removeAttribute('data-ab-mask');
          if (b.style.display === 'none') b.style.display = '';
        }
      } catch (e) {}
    }
  }

  function tick() { stripBubbles(); maskBubbles(); }

  try {
    chrome.storage.local.get([KEY_ON, KEY_TX], (d) => {
      enabled = !!(d && d[KEY_ON]);
      RULE = (d && d[KEY_TX]) || '';
      push();
      tick();
    });
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area !== 'local') return;
      if (ch[KEY_ON]) enabled = !!ch[KEY_ON].newValue;
      if (ch[KEY_TX]) RULE = ch[KEY_TX].newValue || '';
      if (ch[KEY_ON] || ch[KEY_TX]) { push(); tick(); }
    });
  } catch (e) {}

  // 页面加载后稍等再推一次，避免 MAIN world 监听器还没挂上
  setTimeout(push, 300);
  setTimeout(push, 1500);

  try {
    new MutationObserver(() => tick()).observe(document.documentElement, {
      childList: true, subtree: true, characterData: true,
    });
  } catch (e) {}
  setInterval(() => { tick(); }, 1200);
})();