// Agent Bridge — Chrome MV3 扩展的后台 Service Worker。
// 它主动长轮询本机桥 http://127.0.0.1:8765/poll 取命令，执行后把结果 POST 回 /result。
// 所有页面交互都走 chrome.scripting.executeScript（内容脚本隔离世界），不使用 chrome.debugger，
// 所以浏览器不会弹“正在调试此浏览器”横幅。

const BRIDGE = 'http://127.0.0.1:8765';
// 本地桥的来源校验头：普通网页无法在跨域请求里带自定义头，用来防止任意网站调用本地桥
const BRIDGE_HEADERS = { 'X-Bridge-Client': 'doushabao' };
let polling = false;
let lastBridgeOk = 0;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function getTab(tabId) {
  if (tabId !== undefined && tabId !== null) {
    return chrome.tabs.get(Number(tabId));
  }
  const active = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (active.length) return active[0];
  const anyActive = await chrome.tabs.query({ active: true });
  if (anyActive.length) return anyActive[0];
  const all = await chrome.tabs.query({});
  if (!all.length) throw new Error('没有打开的标签页');
  return all[0];
}

async function execInPage(tabId, func, args = []) {
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    func,
    args,
  });
  return results && results[0] ? results[0].result : undefined;
}

// 在页面主世界（MAIN world，能看见页面自己的 window）里执行函数
async function execInMain(tabId, func, args = []) {
  const results = await chrome.scripting.executeScript({
    target: { tabId },
    func,
    args,
    world: 'MAIN',
  });
  return results && results[0] ? results[0].result : undefined;
}

async function waitLoad(tabId, timeoutMs = 30000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab.status === 'complete') return true;
    } catch {}
    await sleep(300);
  }
  return false;
}

// ---------- in-page functions (must be self-contained) ----------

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
  const sel =
    'a[href],button,input:not([type="hidden"]),textarea,select,[role="button"],[role="link"],[role="tab"],[role="menuitem"],[role="checkbox"],[contenteditable="true"],[onclick],[class*="btn"],[class*="button"]';
  const nodes = Array.from(document.querySelectorAll(sel)).filter(visible);
  const saved = [];
  const out = [];
  // 第二轮：Vue/React 常把可点击控件做成纯 div/span（cursor:pointer，没有 role/onclick 属性），
  // 如 QQ 注册页「发送验证码」。收集最内层带文字的 pointer 元素（点击会冒泡到其处理器）。
  const ptrCand = [];
  if (nodes.filter(visible).length < maxElements) {
    for (const el of Array.from(document.querySelectorAll('body *'))) {
      if (!visible(el)) continue;
      let s;
      try { s = getComputedStyle(el); } catch { continue; }
      if (s.cursor !== 'pointer') continue;
      const t = ((el.innerText || el.textContent || '') + '').trim();
      if (!t || t.length > 40) continue;
      if (nodes.includes(el)) continue;
      ptrCand.push(el);
    }
  }
  const ptrLeaves = ptrCand.filter((el) => !ptrCand.some((o) => o !== el && el.contains(o)));
  const rawNodes = nodes.concat(ptrLeaves.filter((el) => !nodes.some((n) => n.contains(el) || el.contains(n))));
  // 去重：同一控件的嵌套包装（如 <button><span>文字</span></button> 或 <div class="xx-button"><span>文字</span></div>）
  // 只留一个——语义元素（button/a/input…）优先，否则留最内层。
  const normT = (el) => ((el.innerText || el.value || el.textContent || '') + '').replace(/\s+/g, ' ').trim();
  const semEl = (el) => {
    const tg = el.tagName;
    if (tg === 'BUTTON' || tg === 'A' || tg === 'INPUT' || tg === 'TEXTAREA' || tg === 'SELECT') return true;
    const role = (el.getAttribute('role') || '').toLowerCase();
    if (role === 'button' || role === 'link' || role === 'tab' || role === 'menuitem' || role === 'checkbox') return true;
    return el.isContentEditable || el.hasAttribute('onclick');
  };
  const allNodes = rawNodes.filter((el) => {
    const t = normT(el);
    if (!t) return true;
    const sameDesc = rawNodes.filter((o) => o !== el && el.contains(o) && normT(o) === t);
    if (sameDesc.length) return semEl(el) && !sameDesc.some(semEl);
    if (!semEl(el) && rawNodes.some((o) => o !== el && o.contains(el) && semEl(o) && normT(o) === t)) return false;
    return true;
  });
  for (const el of allNodes) {
    if (saved.length >= maxElements) break;
    const r = el.getBoundingClientRect();
    const tag = el.tagName.toLowerCase();
    const rawText = (
      el.innerText ||
      el.value ||
      el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      el.getAttribute('placeholder') ||
      ''
    )
      .toString()
      .trim()
      .replace(/\s+/g, ' ')
      .slice(0, 100);
    saved.push(el);
    out.push({
      i: saved.length - 1,
      tag,
      type: el.getAttribute('type') || undefined,
      text: rawText,
      placeholder: el.getAttribute('placeholder') || undefined,
      ariaLabel: el.getAttribute('aria-label') || undefined,
      href: tag === 'a' ? el.href : undefined,
      value: tag === 'input' || tag === 'textarea' || tag === 'select' ? String(el.value || '').slice(0, 120) : undefined,
      checked: tag === 'input' ? Boolean(el.checked) : undefined,
      x: Math.round(r.left + r.width / 2),
      y: Math.round(r.top + r.height / 2),
      w: Math.round(r.width),
      h: Math.round(r.height),
      inViewport: r.top < innerHeight && r.bottom > 0 && r.left < innerWidth && r.right > 0,
    });
  }
  globalThis.__agentEls = saved;
  return {
    url: location.href,
    title: document.title,
    readyState: document.readyState,
    viewport: { w: innerWidth, h: innerHeight, scrollX: Math.round(scrollX), scrollY: Math.round(scrollY) },
    docHeight: document.documentElement.scrollHeight,
    text: ((document.body && document.body.innerText) || '').replace(/\n{3,}/g, '\n\n').slice(0, maxText),
    elements: out,
    elementCount: nodes.length,
  };
}

function pageClick(args) {
  let el = null;
  if (args && args.index !== undefined && args.index !== null) {
    el = (globalThis.__agentEls || [])[args.index] || null;
  } else if (args && args.selector) {
    try { el = document.querySelector(args.selector); } catch (e) { return { ok: false, error: 'selector 无效: ' + e.message }; }
  } else if (args && args.text) {
    const want = String(args.text);
    const all = Array.from(document.querySelectorAll('a,button,[role="button"],[role="link"],input[type="submit"],input[type="button"],input[type="checkbox"],label,li,[onclick],[class*="btn"],[class*="button"]'));
    // 兜底：纯 div/span 但 cursor:pointer 的可点击元素（无 role/onclick 属性）
    for (const el of Array.from(document.querySelectorAll('body *'))) {
      if (all.includes(el)) continue;
      try { if (getComputedStyle(el).cursor !== 'pointer') continue; } catch { continue; }
      const r0 = el.getBoundingClientRect();
      if (r0.width < 2 || r0.height < 2) continue;
      all.push(el);
    }
    const matches = all.filter((e) => {
      const t = ((e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '') + '').trim();
      return t && t.includes(want);
    });
    // 取最内层的匹配；若存在语义化控件（button/a/input…）则优先它，其次最内层（外层容器可能也含同一段文字）
    const deepest = (arr) => arr.find((e) => !arr.some((o) => o !== e && e.contains(o))) || arr[0] || null;
    const semMatch = matches.filter((e) => {
      try { return e.matches('button,a[href],input,textarea,select,[role="button"],[role="link"],[onclick]'); } catch { return false; }
    });
    el = deepest(semMatch.length ? semMatch : matches);
  }
  if (!el) return { ok: false, error: '找不到要点击的元素（先 snapshot 拿 index，或换 selector/text）' };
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
  return {
    ok: true,
    clicked: { tag: el.tagName.toLowerCase(), text: ((el.innerText || el.value || '') + '').trim().slice(0, 80), x: Math.round(x), y: Math.round(y) },
  };
}

function pageType(args) {
  let el = null;
  if (args && args.index !== undefined && args.index !== null) {
    el = (globalThis.__agentEls || [])[args.index] || null;
  } else if (args && args.selector) {
    try { el = document.querySelector(args.selector); } catch (e) { return { ok: false, error: 'selector 无效: ' + e.message }; }
  }
  if (!el) return { ok: false, error: '找不到输入框（先 snapshot 拿 index，或传 selector）' };
  try { el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' }); } catch {}
  try { el.focus(); } catch {}
  const text = String((args && args.text) || '');
  const clear = !args || args.clear !== false;
  try {
    if (el.isContentEditable) {
      el.textContent = text;
      el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: false, inputType: 'insertText', data: text }));
    } else if (el.tagName === 'SELECT') {
      const opt = Array.from(el.options).find((o) => o.value === text || (o.text || '').includes(text));
      if (!opt) return { ok: false, error: '下拉框里找不到选项: ' + text };
      el.value = opt.value;
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    } else {
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const desc = Object.getOwnPropertyDescriptor(proto, 'value');
      const setter = desc && desc.set;
      if (setter) setter.call(el, clear ? text : String(el.value || '') + text);
      else el.value = clear ? text : String(el.value || '') + text;
      el.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: false, inputType: 'insertText', data: text }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }
  } catch (e) {
    return { ok: false, error: '输入失败: ' + e.message };
  }
  if (args && args.submit) {
    try {
      const kopts = { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true };
      el.dispatchEvent(new KeyboardEvent('keydown', kopts));
      el.dispatchEvent(new KeyboardEvent('keypress', kopts));
      el.dispatchEvent(new KeyboardEvent('keyup', kopts));
      if (el.form && typeof el.form.requestSubmit === 'function') {
        if (args.forceFormSubmit) el.form.requestSubmit();
      }
    } catch {}
  }
  return { ok: true, value: String(el.value !== undefined ? el.value : el.textContent || '').slice(0, 200) };
}

function pageScroll(args) {
  if (args && typeof args.toY === 'number') {
    window.scrollTo({ top: args.toY, behavior: 'instant' });
  } else if (args && typeof args.dy === 'number') {
    window.scrollBy({ top: args.dy, left: Number(args.dx) || 0, behavior: 'instant' });
  } else if (args && args.selector) {
    const el = document.querySelector(args.selector);
    if (el) el.scrollIntoView({ block: args.block || 'center', behavior: 'instant' });
  }
  return { scrollY: Math.round(window.scrollY), scrollX: Math.round(window.scrollX), docHeight: document.documentElement.scrollHeight, innerHeight: innerHeight };
}

function pageEval(args) {
  // Runs in the extension's isolated world, so eval is allowed and does not
  // depend on the page's CSP. Returns the JSON-compatible result.
  try {
    // eslint-disable-next-line no-eval
    const out = (0, eval)(String((args && args.code) || 'undefined'));
    try { return JSON.parse(JSON.stringify(out === undefined ? null : out)); } catch { return String(out); }
  } catch (e) {
    return { __error: String((e && e.stack) || e) };
  }
}

function pageText(args) {
  const max = (args && args.max) || 20000;
  // Prefer main content, fall back to whole body.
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

// ---------- command handlers ----------

const handlers = {
  async ping(args) {
    return { pong: true, time: Date.now(), echo: args || null };
  },
  async list_tabs() {
    const tabs = await chrome.tabs.query({});
    return tabs.map((t) => ({ id: t.id, windowId: t.windowId, active: t.active, title: t.title, url: t.url, status: t.status }));
  },
  async open(args) {
    const tab = await chrome.tabs.create({ url: (args && args.url) || 'about:blank', active: !args || args.active !== false });
    if (args && args.wait) await waitLoad(tab.id, args.timeout || 30000);
    return { tabId: tab.id, url: tab.url || tab.pendingUrl };
  },
  async navigate(args) {
    const tab = await getTab(args.tabId);
    await chrome.tabs.update(tab.id, { url: args.url });
    if (!args || args.wait !== false) await waitLoad(tab.id, (args && args.timeout) || 30000);
    const after = await chrome.tabs.get(tab.id);
    return { tabId: tab.id, url: after.url, status: after.status, title: after.title };
  },
  async back(args) { const tab = await getTab(args && args.tabId); await chrome.tabs.goBack(tab.id); await sleep(500); return { tabId: tab.id }; },
  async forward(args) { const tab = await getTab(args && args.tabId); await chrome.tabs.goForward(tab.id); await sleep(500); return { tabId: tab.id }; },
  async reload(args) { const tab = await getTab(args && args.tabId); await chrome.tabs.reload(tab.id); await waitLoad(tab.id, (args && args.timeout) || 30000); return { tabId: tab.id, url: tab.url }; },
  async activate(args) { const tab = await getTab(args && args.tabId); await chrome.tabs.update(tab.id, { active: true }); await chrome.windows.update(tab.windowId, { focused: true }); return { tabId: tab.id, title: tab.title, url: tab.url }; },
  async close(args) { const tab = await getTab(args && args.tabId); await chrome.tabs.remove(tab.id); return { closed: tab.id }; },
  async snapshot(args) {
    const tab = await getTab(args && args.tabId);
    const data = await execInPage(tab.id, pageSnapshot, [args || {}]);
    return Object.assign({ tabId: tab.id }, data);
  },
  async text(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageText, [args || {}]);
  },
  async click(args) {
    const tab = await getTab(args && args.tabId);
    // 先把目标标签页切到前台再点：不少站点（如 Microsoft 登录/注册）在后台标签页里点击后
    // 会延迟/挂起跳转或校验，导致「点了没反应」；前台激活后事件与后续跳转才会正常走完。
    if (!args || args.activate !== false) {
      try { await chrome.tabs.update(tab.id, { active: true }); } catch {}
      try { await sleep(150); } catch {}
    }
    await sleep((args && args.settleMs) || 300);
    return execInPage(tab.id, pageClick, [args || {}]);
  },
  async type(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageType, [args || {}]);
  },
  async scroll(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageScroll, [args || {}]);
  },
  async eval(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageEval, [args || {}]);
  },
  async find(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageFind, [args || {}]);
  },
  async wait(args) {
    const tab = await getTab(args && args.tabId);
    const timeout = (args && args.timeout) || 15000;
    const start = Date.now();
    while (Date.now() - start < timeout) {
      try {
        const found = await execInPage(tab.id, args.text ? pageFind : pageWaitSelector, [args]);
        if (found && (args.text ? found.found : found.found)) return { ok: true, waited: Date.now() - start, detail: found };
      } catch {}
      await sleep(400);
    }
    return { ok: false, waited: Date.now() - start };
  },
  async inputs(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageInputs, []);
  },
  async fill(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageFillInput, [args || {}]);
  },
  async dom(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageDom, [args || {}]);
  },
  async netlog(args) {
    const tab = await getTab(args && args.tabId);
    const keep = Math.max(1, Math.min(Number((args && args.keep) || 30), 60));
    return execInMain(
      tab.id,
      (k) => ({
        installed: !!window.__abInjectInstalled,
        ruleOn: !!(window.__abRule && window.__abRule.enabled),
        ruleLen: ((window.__abRule && window.__abRule.text) || '').length,
        total: (window.__abNet || []).length,
        log: (window.__abNet || []).slice(-k),
      }),
      [keep]
    );
  },
  async netclear(args) {
    const tab = await getTab(args && args.tabId);
    return execInMain(tab.id, () => { window.__abNet = []; return true; });
  },
  async rule_set(args) {
    const enabled = !!(args && args.enabled);
    const text = String((args && args.text) || '');
    await chrome.storage.local.set({ ab_rule_enabled: enabled, ab_rule_text: text });
    return { enabled, len: text.length };
  },
  async rule_get() {
    const d = await chrome.storage.local.get(['ab_rule_enabled', 'ab_rule_text']);
    return { enabled: !!d.ab_rule_enabled, len: (d.ab_rule_text || '').length };
  },
  async html(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(
      tab.id,
      (a) => {
        try {
          const els = Array.from(document.querySelectorAll(a.selector || 'body')).slice(0, a.max || 3);
          return { count: els.length, html: els.map((e) => (e.outerHTML || '').slice(0, a.len || 3000)) };
        } catch (e) { return { error: String(e) }; }
      },
      [args || {}]
    );
  },
  async chat_read(args) {
    const tab = await getTab(args && args.tabId);
    return execInPage(tab.id, pageChatRead, []);
  },
  async screenshot(args) {
    const tab = await getTab(args && args.tabId);
    await chrome.tabs.update(tab.id, { active: true });
    await chrome.windows.update(tab.windowId, { focused: true });
    await sleep(350);
    const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: 'png' });
    return { tabId: tab.id, url: tab.url, title: tab.title, dataUrl };
  },
};

// 豆包网页版（www.doubao.com/chat）对话读取：按 union_message 块区分 user / assistant 正文
function pageChatRead() {
  const blocks = Array.from(document.querySelectorAll('[data-testid="union_message"]'));
  const messages = blocks.map((b) => {
    const isUser = !!b.querySelector('[class*="send-msg-bubble"]');
    const roots = Array.from(b.querySelectorAll('.md-box-root'));
    let text = roots.map((r) => (r.innerText || '').trim()).filter(Boolean).join('\n').trim();
    if (!text) {
      // 兜底：取块内可见文字，去掉时间/按钮噪声
      text = (b.innerText || '').trim();
    }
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

// page helper for wait(selector)
function pageWaitSelector(args) {
  try {
    const el = document.querySelector(args.selector);
    return { found: Boolean(el), text: el ? (el.innerText || '').slice(0, 200) : '' };
  } catch { return { found: false }; }
}

// 可见的输入框候选（textarea / contenteditable / text input）
function pageInputs() {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) !== 0;
  };
  const all = Array.from(document.querySelectorAll('textarea, [contenteditable="true"], input[type="text"], input:not([type])')).filter(vis);
  globalThis.__agentInputs = all;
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

// 往输入框填文字（支持 contenteditable：execCommand 触发真实输入事件，不依赖框架私有状态）
function pageFillInput(args) {
  let el = null;
  if (args && args.i !== undefined && args.i !== null) el = (globalThis.__agentInputs || [])[args.i] || null;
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
  // 协议文本（工具结果/用户请求）由程序填进豆包输入框时把文字变透明，避免大段 JSON 在输入框里闪；清空后恢复
  try {
    if (/^(【工具结果｜|用户请求：)/.test(text)) {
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
    }
  } catch (e) {}
  return { ok: true, tag: el.tagName.toLowerCase(), value: String(el.value !== undefined && !el.isContentEditable ? el.value : el.innerText || '').slice(0, 300) };
}

// 简易 DOM 大纲（排障/摸页面结构用）
function pageDom(args) {
  const sel = (args && args.selector) || 'body *';
  const max = (args && args.maxNodes) || 150;
  let nodes = [];
  try { nodes = Array.from(document.querySelectorAll(sel)).slice(0, max); } catch (e) { return { error: String(e) }; }
  return {
    url: location.href,
    count: nodes.length,
    nodes: nodes.map((el) => {
      const r = el.getBoundingClientRect();
      const txt = ((el.innerText || el.textContent || '') + '').replace(/\s+/g, ' ').trim();
      return {
        tag: el.tagName.toLowerCase(),
        cls: String(typeof el.className === 'string' ? el.className : (el.className && el.className.baseVal) || '').slice(0, 70),
        id: el.id || undefined,
        testid: el.getAttribute('data-testid') || el.getAttribute('data-test-id') || undefined,
        role: el.getAttribute('role') || undefined,
        aria: el.getAttribute('aria-label') || undefined,
        x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
        text: txt.slice(0, 60),
      };
    }),
  };
}

async function handleCommand(cmd) {
  const args = cmd.args || {};
  // 后台自更新：扩展自己重载自己（不用再去点 chrome://extensions 的刷新按钮，不抢前台）
  if (cmd.cmd === 'reload_self') {
    setTimeout(() => { try { chrome.runtime.reload(); } catch (e) {} }, 1200);
    return { ok: true, data: { reloading: true, in_ms: 1200 } };
  }
  // 目标 = 侧边栏面板里的豆包聊天框（iframe）：转给 sidepanel 页面 → 再由它 postMessage 给 iframe 里的 frame_driver.js
  if (isPanelTarget(args.tabId)) {
    const res = await panelRoute(cmd.cmd, args);
    if (res) return res;
  }
  const fn = handlers[cmd.cmd];
  if (!fn) return { ok: false, error: '未知命令: ' + cmd.cmd };
  try {
    const data = await fn(cmd.args || {});
    return { ok: true, data };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  }
}

// ---------- 侧边栏 iframe（豆包聊天框）命令路由 ----------
const PANEL_CMDS = new Set(['snapshot', 'text', 'click', 'type', 'scroll', 'eval', 'find', 'inputs', 'fill', 'dom', 'netlog', 'netclear', 'html', 'chat_read', 'navigate', 'wait']);

function isPanelTarget(tid) {
  return tid === 'panel' || tid === 'iframe' || tid === 'panel_iframe';
}

async function panelCmd(cmd, args) {
  let resp;
  try {
    resp = await chrome.runtime.sendMessage({ type: 'ab_panel_cmd', cmd, args: args || {} });
  } catch (e) {
    throw new Error('侧边栏面板没有响应（请点工具栏图标打开 Agent Bridge 侧边栏）');
  }
  if (!resp) throw new Error('侧边栏面板没有响应（请打开侧边栏）');
  if (!resp.ok) throw new Error(resp.error || '面板 iframe 命令失败');
  return resp.data;
}

async function panelRoute(cmdName, args) {
  if (!PANEL_CMDS.has(cmdName)) return null;
  try {
    if (cmdName === 'wait') {
      const timeout = Number(args.timeout) || 15000;
      const start = Date.now();
      let detail = null;
      while (Date.now() - start < timeout) {
        try {
          detail = await panelCmd(args.text ? 'find' : 'wait_selector', args);
          if (detail && detail.found) return { ok: true, data: { ok: true, waited: Date.now() - start, detail } };
        } catch (e) {
          return { ok: false, error: String((e && e.message) || e) };
        }
        await sleep(400);
      }
      return { ok: true, data: { ok: false, waited: Date.now() - start } };
    }
    const data = await panelCmd(cmdName, args);
    return { ok: true, data };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  }
}

async function postResult(id, res) {
  await fetch(BRIDGE + '/result', {
    method: 'POST',
    headers: Object.assign({ 'content-type': 'application/json' }, BRIDGE_HEADERS),
    body: JSON.stringify({ id, ok: res.ok, data: res.data, error: res.error }),
  }).catch(() => {});
}

async function pollOnce() {
  const resp = await fetch(BRIDGE + '/poll?timeout=10', { cache: 'no-store', headers: BRIDGE_HEADERS });
  if (resp.status === 204) return false;
  if (resp.status !== 200) return false;
  const cmd = await resp.json();
  if (!cmd || !cmd.id) return false;
  lastBridgeOk = Date.now();
  const res = await handleCommand(cmd);
  await postResult(cmd.id, res);
  return true;
}

async function pollLoop() {
  if (polling) return;
  polling = true;
  try {
    while (true) {
      try {
        const did = await pollOnce();
        if (did) { chrome.action.setBadgeText({ text: 'ON' }).catch(() => {}); continue; }
        // 每轮（≤10s）调一次扩展 API，重置 service worker 的 30 秒空闲计时，避免页面空闲时被杀掉
        try { await chrome.runtime.getPlatformInfo(); } catch {}
      } catch (e) {
        await sleep(1500);
      }
    }
  } finally {
    polling = false;
  }
}

// 点工具栏图标时直接打开助手侧边栏（老版本 Chrome 没有 sidePanel 时退回只重连本地桥）
function enableSidePanel() {
  if (chrome.sidePanel && chrome.sidePanel.setPanelBehavior) {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
}
enableSidePanel();

function ensureAlarm() {
  chrome.alarms.create('agent-bridge-poll', { periodInMinutes: 0.5 });
}

chrome.runtime.onInstalled.addListener(() => {
  ensureAlarm();
  enableSidePanel();
  pollLoop();
});
chrome.runtime.onStartup.addListener(() => {
  ensureAlarm();
  enableSidePanel();
  pollLoop();
});
chrome.alarms.onAlarm.addListener((a) => { if (a.name === 'agent-bridge-poll') pollLoop(); });
chrome.action.onClicked.addListener(() => { pollLoop(); chrome.action.setBadgeText({ text: 'ON' }); });
// 侧边栏打开期间每 15 秒发一次 keepalive，唤醒并保活 service worker，让它持续长轮询本地桥。
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === 'keepalive') {
    pollLoop();
    sendResponse({ ok: true, polling });
  }
});

// Service worker is started whenever it wakes for any event; just try to poll.
ensureAlarm();
pollLoop();