// Agent Bridge — 侧边栏 iframe 里的豆包网页版驱动（content script, all_frames, ISOLATED world）
// 作用：侧边栏页面（extension 页面）通过 iframe.contentWindow.postMessage 发来命令，
//      这里在本 iframe 的豆包页面上执行命令，再把结果 postMessage 回父窗口。
// 协议：父 → 子  { __ab: 'cmd', id, cmd, args }
//       子 → 父  { __ab: 'res', id, res: { ok, data, error } }
(() => {
  if (window.__abFrameDriver) return;
  window.__abFrameDriver = true;

  // ---------- in-page functions ----------

  function pageChatRead() {
    const blocks = Array.from(document.querySelectorAll('[data-testid="union_message"]'));
    const messages = blocks.map((b) => {
      const isUser = !!b.querySelector('[class*="send-msg-bubble"]');
      const roots = Array.from(b.querySelectorAll('.md-box-root'));
      let text = roots.map((r) => (r.innerText || '').trim()).filter(Boolean).join('\n').trim();
      if (!text) text = (b.innerText || '').trim();
      return { role: isUser ? 'user' : 'assistant', text };
    }).filter((m) => m.text);
    let generating = false;
    for (const bt of Array.from(document.querySelectorAll('button'))) {
      const label = ((bt.getAttribute('aria-label') || '') + ' ' + (bt.innerText || '')).trim();
      if (/停止|stop/i.test(label) && bt.offsetParent !== null) { generating = true; break; }
    }
    const input = document.querySelector('[contenteditable="true"].tiptap, [contenteditable="true"].ProseMirror');
    return { url: location.href, count: messages.length, messages, generating, inputText: input ? (input.innerText || '').trim() : null };
  }

  function pageInputs() {
    const vis = (el) => {
      const r = el.getBoundingClientRect();
      if (r.width < 4 || r.height < 4) return false;
      const s = getComputedStyle(el);
      return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) !== 0;
    };
    const all = Array.from(document.querySelectorAll('textarea, [contenteditable="true"], input[type="text"], input:not([type])')).filter(vis);
    globalThis.__abInputs = all;
    return {
      url: location.href,
      inputs: all.map((el, i) => {
        const r = el.getBoundingClientRect();
        return {
          i, tag: el.tagName.toLowerCase(), ce: el.getAttribute('contenteditable') || undefined,
          testid: el.getAttribute('data-testid') || undefined, ph: el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || undefined,
          aria: el.getAttribute('aria-label') || undefined, cls: String(el.className || '').slice(0, 60),
          x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), w: Math.round(r.width), h: Math.round(r.height),
          value: (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' ? String(el.value || '') : String(el.innerText || '')).slice(0, 200),
        };
      }),
    };
  }

  // Agent Bridge 自己的协议文本（工具结果/用户请求）由程序填进豆包输入框时，把输入框文字变透明，
  // 避免用户在输入框里看到大段协议 JSON 一闪而过；内容清空（发出去了）后自动恢复。
  const AB_PROTO_RE = /^(【工具结果｜|用户请求：)/;
  function abGhostText(el, text) {
    try {
      if (!AB_PROTO_RE.test(String(text || ''))) return;
      if (!document.getElementById('ab-ghost-style')) {
        const st = document.createElement('style');
        st.id = 'ab-ghost-style';
        st.textContent = '.ab-ghost-text, .ab-ghost-text * { color: transparent !important; -webkit-text-fill-color: transparent !important; caret-color: transparent !important; } .ab-ghost-text { max-height: 30px !important; overflow: hidden !important; }';
        (document.head || document.documentElement).appendChild(st);
      }
      el.classList.add('ab-ghost-text');
      if (el.__abGhostTimer) clearInterval(el.__abGhostTimer);
      el.__abGhostTimer = setInterval(() => {
        try {
          if (!document.contains(el)) { clearInterval(el.__abGhostTimer); el.__abGhostTimer = null; return; }
          const t = String(el.isContentEditable ? (el.innerText || '') : (el.value || '')).trim();
          if (!t) { el.classList.remove('ab-ghost-text'); clearInterval(el.__abGhostTimer); el.__abGhostTimer = null; }
        } catch (e) {}
      }, 150);
    } catch (e) {}
  }

  function pageFillInput(args) {
    let el = null;
    if (args && args.i !== undefined && args.i !== null) el = (globalThis.__abInputs || [])[args.i] || null;
    if (!el && args && args.selector) { try { el = document.querySelector(args.selector); } catch (e) { return { ok: false, error: 'selector 无效: ' + e.message }; } }
    if (!el) return { ok: false, error: '找不到输入框（先调 inputs 拿序号 i，或传 selector）' };
    try { el.scrollIntoView({ block: 'center', behavior: 'instant' }); } catch {}
    try { el.focus(); } catch {}
    const text = String((args && args.text) || '');
    if (el.isContentEditable) {
      try {
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(el);
        sel.removeAllRanges();
        sel.addRange(range);
      } catch {}
      let ok = false;
      try { ok = document.execCommand('insertText', false, text); } catch {}
      if (!ok) {
        try { el.textContent = text; el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: false, inputType: 'insertText', data: text })); } catch {}
      }
    } else {
      try {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
        setter.call(el, text);
        el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: false, inputType: 'insertText', data: text }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      } catch (e) { return { ok: false, error: '输入失败: ' + e.message }; }
    }
    abGhostText(el, text);
    return { ok: true, tag: el.tagName.toLowerCase(), value: String(el.value !== undefined && !el.isContentEditable ? el.value : el.innerText || '').slice(0, 300) };
  }

  function pageSnapshot(args) {
    const maxElements = (args && args.maxElements) || 120;
    const maxText = (args && args.maxText) || 6000;
    const visible = (el) => {
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) return false;
      const s = getComputedStyle(el);
      if (s.visibility === 'hidden' || s.display === 'none' || Number(s.opacity) === 0) return false;
      return true;
    };
    const sel = 'a[href],button,input:not([type="hidden"]),textarea,select,[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="checkbox"],[contenteditable="true"],[onclick]';
    const nodes = Array.from(document.querySelectorAll(sel)).filter(visible);
    const saved = [];
    const out = [];
    for (const el of nodes) {
      if (saved.length >= maxElements) break;
      const r = el.getBoundingClientRect();
      const tag = el.tagName.toLowerCase();
      const rawText = (el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || el.getAttribute('placeholder') || '').toString().trim().replace(/\s+/g, ' ').slice(0, 100);
      saved.push(el);
      out.push({
        i: saved.length - 1, tag, type: el.getAttribute('type') || undefined, text: rawText,
        placeholder: el.getAttribute('placeholder') || undefined, ariaLabel: el.getAttribute('aria-label') || undefined,
        href: tag === 'a' ? el.href : undefined,
        value: tag === 'input' || tag === 'textarea' || tag === 'select' ? String(el.value || '').slice(0, 120) : undefined,
        checked: tag === 'input' ? Boolean(el.checked) : undefined,
        x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), w: Math.round(r.width), h: Math.round(r.height),
        inViewport: r.top < innerHeight && r.bottom > 0 && r.left < innerWidth && r.right > 0,
      });
    }
    globalThis.__abEls = saved;
    return {
      url: location.href, title: document.title, readyState: document.readyState,
      viewport: { w: innerWidth, h: innerHeight, scrollX: Math.round(scrollX), scrollY: Math.round(scrollY) },
      docHeight: document.documentElement.scrollHeight,
      text: ((document.body && document.body.innerText) || '').replace(/\n{3,}/g, '\n\n').slice(0, maxText),
      elements: out, elementCount: nodes.length,
    };
  }

  function pageClick(args) {
    let el = null;
    if (args && args.index !== undefined && args.index !== null) el = (globalThis.__abEls || [])[args.index] || null;
    else if (args && args.selector) { try { el = document.querySelector(args.selector); } catch (e) { return { ok: false, error: 'selector 无效: ' + e.message }; } }
    else if (args && args.text) {
      const want = String(args.text);
      const all = Array.from(document.querySelectorAll('a,button,[role="button"],[role="link"],input[type="submit"],input[type="button"],input[type="checkbox"],label,li,[onclick]'));
      el = all.find((e) => {
        const t = ((e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '') + '').trim();
        return t && t.includes(want);
      }) || null;
    }
    if (!el) return { ok: false, error: '找不到要点击的元素' };
    try { el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch {}
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    const base = { bubbles: true, cancelable: true, clientX: x, clientY: y, view: window, button: 0 };
    try { el.dispatchEvent(new PointerEvent('pointerdown', Object.assign({ pointerId: 1, isPrimary: true, pointerType: 'mouse' }, base))); } catch {}
    try { el.dispatchEvent(new MouseEvent('mousedown', base)); } catch {}
    try { el.dispatchEvent(new PointerEvent('pointerup', Object.assign({ pointerId: 1, isPrimary: true, pointerType: 'mouse' }, base))); } catch {}
    try { el.dispatchEvent(new MouseEvent('mouseup', base)); } catch {}
    try { el.click(); } catch (e) { return { ok: false, error: 'click 抛错: ' + e.message }; }
    return { ok: true, clicked: { tag: el.tagName.toLowerCase(), text: ((el.innerText || el.value || '') + '').trim().slice(0, 80), x: Math.round(x), y: Math.round(y) } };
  }

  function pageType(args) {
    let el = null;
    if (args && args.index !== undefined && args.index !== null) el = (globalThis.__abEls || [])[args.index] || null;
    else if (args && args.selector) { try { el = document.querySelector(args.selector); } catch (e) { return { ok: false, error: 'selector 无效: ' + e.message }; } }
    if (!el) return { ok: false, error: '找不到输入框' };
    try { el.focus(); } catch {}
    const text = String((args && args.text) || '');
    try {
      if (el.isContentEditable) {
        el.textContent = text;
        el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: false, inputType: 'insertText', data: text }));
      } else {
        const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
        setter.call(el, text);
        el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: false, inputType: 'insertText', data: text }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
      }
    } catch (e) { return { ok: false, error: '输入失败: ' + e.message }; }
    abGhostText(el, text);
    if (args && args.submit) {
      try {
        const kopts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true };
        el.dispatchEvent(new KeyboardEvent('keydown', kopts));
        el.dispatchEvent(new KeyboardEvent('keypress', kopts));
        el.dispatchEvent(new KeyboardEvent('keyup', kopts));
      } catch {}
    }
    return { ok: true, value: String(el.value !== undefined ? el.value : el.textContent || '').slice(0, 200) };
  }

  function pageScroll(args) {
    if (args && typeof args.toY === 'number') window.scrollTo({ top: args.toY, behavior: 'instant' });
    else if (args && typeof args.dy === 'number') window.scrollBy({ top: args.dy, left: Number(args.dx) || 0, behavior: 'instant' });
    else if (args && args.selector) { const el = document.querySelector(args.selector); if (el) el.scrollIntoView({ block: args.block || 'center', behavior: 'instant' }); }
    return { scrollY: Math.round(window.scrollY), scrollX: Math.round(window.scrollX), docHeight: document.documentElement.scrollHeight, innerHeight };
  }

  function pageText(args) {
    const max = (args && args.max) || 20000;
    const root = document.querySelector('main,article,[role="main"]') || document.body;
    const t = (root && root.innerText ? root.innerText : '').replace(/\n{3,}/g, '\n\n').trim();
    return { url: location.href, title: document.title, text: t.slice(0, max) };
  }

  function pageFind(args) {
    const want = String((args && args.text) || '');
    const t = (document.body && document.body.innerText) || '';
    const idx = t.indexOf(want);
    return { found: idx >= 0, index: idx, snippet: idx >= 0 ? t.slice(Math.max(0, idx - 60), idx + want.length + 60) : '' };
  }

  function pageWaitSelector(args) {
    try {
      const el = document.querySelector(args.selector);
      return { found: Boolean(el), text: el ? (el.innerText || '').slice(0, 200) : '' };
    } catch { return { found: false }; }
  }

  function pageEval(args) {
    try {
      const out = (0, eval)(String((args && args.code) || 'undefined'));
      try { return JSON.parse(JSON.stringify(out === undefined ? null : out)); } catch { return String(out); }
    } catch (e) { return { __error: String((e && e.stack) || e) }; }
  }

  function pageDom(args) {
    const sel = (args && args.selector) || 'body *';
    const max = (args && args.maxNodes) || 150;
    let nodes = [];
    try { nodes = Array.from(document.querySelectorAll(sel)).slice(0, max); } catch (e) { return { error: String(e) }; }
    return {
      url: location.href, count: nodes.length,
      nodes: nodes.map((el) => {
        const r = el.getBoundingClientRect();
        const txt = ((el.innerText || el.textContent || '') + '').replace(/\s+/g, ' ').trim();
        return {
          tag: el.tagName.toLowerCase(), cls: String(typeof el.className === 'string' ? el.className : (el.className && el.className.baseVal) || '').slice(0, 70),
          id: el.id || undefined, testid: el.getAttribute('data-testid') || undefined, role: el.getAttribute('role') || undefined,
          aria: el.getAttribute('aria-label') || undefined, x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
          text: txt.slice(0, 60),
        };
      }),
    };
  }

  const fns = {
    chat_read: () => pageChatRead(),
    inputs: () => pageInputs(),
    fill: (a) => pageFillInput(a || {}),
    snapshot: (a) => pageSnapshot(a || {}),
    click: (a) => pageClick(a || {}),
    type: (a) => pageType(a || {}),
    scroll: (a) => pageScroll(a || {}),
    text: (a) => pageText(a || {}),
    find: (a) => pageFind(a || {}),
    wait_selector: (a) => pageWaitSelector(a || {}),
    eval: (a) => pageEval(a || {}),
    dom: (a) => pageDom(a || {}),
    html: (a) => {
      try {
        const els = Array.from(document.querySelectorAll((a && a.selector) || 'body')).slice(0, (a && a.max) || 3);
        return { count: els.length, html: els.map((e) => (e.outerHTML || '').slice(0, (a && a.len) || 3000)) };
      } catch (e) { return { error: String(e) }; }
    },
    navigate: (a) => {
      const url = String((a && a.url) || '');
      if (!url) return { ok: false, error: '缺少 url' };
      setTimeout(() => { try { location.href = url; } catch (e) {} }, 60);
      return { ok: true, url, navigated: true };
    },
  };

  window.addEventListener('message', (ev) => {
    const d = ev.data;
    if (!d || d.__ab !== 'cmd' || !d.id) return;
    if (ev.source !== window.parent) return;
    const fn = fns[d.cmd];
    let res;
    if (!fn) res = { ok: false, error: 'frame 不支持的命令: ' + d.cmd };
    else {
      try { res = { ok: true, data: fn(d.args || {}) }; }
      catch (e) { res = { ok: false, error: String((e && e.message) || e) }; }
    }
    try { window.parent.postMessage({ __ab: 'res', id: d.id, res }, '*'); } catch (e) {}
  });
})();
