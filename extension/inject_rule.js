// Agent Bridge — 豆包网页版请求层注入（MAIN world，document_start）
// 作用：1) 记录发给豆包的 chat/completion 请求体（排查用：bridge call netlog）
//      2) 若规则开关打开，在请求发出前修改请求体（后续按抓到的格式补 inject 逻辑）
(() => {
  if (window.__abInjectInstalled) return;
  window.__abInjectInstalled = true;
  window.__abNet = [];
  window.__abRule = { enabled: false, text: '' };

  const MAX = 60;
  const CAP = 16000;
  const clip = (s) => {
    s = String(s == null ? '' : s);
    return s.length > CAP ? s.slice(0, CAP) + '\u2026[trunc]' : s;
  };

  // 配置由隔离世界脚本 rule_bridge.js 通过 postMessage 送进来
  window.addEventListener('message', (ev) => {
    if (ev.source !== window) return;
    const d = ev.data;
    if (!d || d.__ab !== 'rule_cfg') return;
    window.__abRule = { enabled: !!d.enabled, text: String(d.text || '') };
  });

  function rec(url, via, method, body) {
    try {
      window.__abNet.push({ t: Date.now(), via, method, url: clip(url), body: clip(body) });
      if (window.__abNet.length > MAX) window.__abNet.splice(0, window.__abNet.length - MAX);
    } catch (e) {}
  }
  const isChat = (u) => /chat\/completion|\/samantha\/chat|\/samantha\/message|\/chat\/message|\/samantha\/conversation/i.test(u || '');

  // 请求体改写入口：把规则文本注入 /chat/completion 请求里 user 消息的 text_block.text 前面
  // （页面 DOM 不变，输入框/气泡仍只显示用户原话；只改发出去的请求体）
  function inject(url, bodyStr) {
    try {
      const r = window.__abRule;
      if (!r || !r.enabled || !r.text) return bodyStr;
      if (!/\/chat\/completion/.test(url || '')) return bodyStr;
      const j = JSON.parse(bodyStr);
      // 只在新对话的第一条消息注入规则：后续消息靠会话上下文里的规则生效，不重复塞
      const cm = j.client_meta || {};
      const isNewConv = !cm.conversation_id || (j.option && j.option.need_create_conversation === true);
      if (!isNewConv) return bodyStr;
      const msgs = j.messages || [];
      let changed = false;
      for (let i = 0; i < msgs.length; i++) {
        const blocks = (msgs[i] && msgs[i].content_block) || [];
        for (let k = 0; k < blocks.length; k++) {
          const tb = blocks[k] && blocks[k].content && blocks[k].content.text_block;
          if (tb && typeof tb.text === 'string' && tb.text && tb.text.indexOf(r.text) !== 0) {
            tb.text = r.text + '\n\n' + tb.text;
            changed = true;
          }
        }
      }
      return changed ? JSON.stringify(j) : bodyStr;
    } catch (e) {
      return bodyStr;
    }
  }

  // ---- fetch ----
  const of = window.fetch;
  window.fetch = function (input, init) {
    let ret;
    try {
      const url = typeof input === 'string' ? input : (input && input.url) || '';
      const method = ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      const body = init && typeof init.body === 'string' ? init.body : '';
      if (isChat(url)) {
        rec(url, 'fetch', method, body);
        if (method === 'POST' && body) {
          const nb = inject(url, body);
          if (nb !== body) {
            init = Object.assign({}, init, { body: nb });
            rec(url, 'fetch-INJECTED', method, nb);
          }
        }
      }
      ret = arguments.length > 1 ? of.call(this, input, init) : of.call(this, input);
    } catch (e) {
      ret = of.apply(this, arguments);
    }
    return ret;
  };

  // ---- XMLHttpRequest ----
  const ox = XMLHttpRequest.prototype.open;
  const os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (m, u) {
    try { this.__ab = { method: String(m || '').toUpperCase(), url: String(u || '') }; } catch (e) {}
    return ox.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    try {
      const m = this.__ab || {};
      if (m.url && isChat(m.url)) {
        const isStr = typeof body === 'string';
        rec(m.url, 'xhr', m.method, isStr ? body : '');
        if (m.method === 'POST' && isStr) {
          const nb = inject(m.url, body);
          if (nb !== body) {
            body = nb;
            rec(m.url, 'xhr-INJECTED', m.method, nb);
          }
        }
      }
    } catch (e) {}
    return arguments.length ? os.call(this, body) : os.call(this);
  };
})();