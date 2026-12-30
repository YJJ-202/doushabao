# 豆沙包（Doushabao）

**把自己的豆包网页版变成能操作 Chrome 的桌面助手。** 一个 Chrome 侧边栏扩展 + 本地 Python 桥：侧边栏里就是豆包原版聊天框，你像平时一样和豆包说话，豆包就能读取/点击/输入你浏览器里的网页。不需要 API Key。

> 非官方开源项目，与豆包 / 字节跳动没有任何关联，仅供个人学习与自用，请自行评估账号与合规风险。

## 功能亮点

- **侧边栏即豆包**：Chrome Side Panel 里直接嵌入 www.doubao.com，和网页版共用同一条对话线程，不跳转、不离开当前页面。
- **像人一样操作你的 Chrome**：读页面、点击按钮、填写输入框、滚动、截图、切换标签页；不使用 `chrome.debugger`，浏览器不会出现「正在调试」横幅。
- **不用 API Key**：直接驱动你已登录的豆包网页版，通过 JSON 工具协议（`{"tool":"click","args":{...}}`）当 function calling，桥接层解析并执行。
- **豆沙包悬浮标**：侧边栏上方固定的圆形吉祥物，循环播放预渲染角色视频；干活时外圈旋转、标签变「干活中…」。
- **干净的聊天界面**：系统规则在请求层注入，工具协议消息在页面上自动隐藏，你只看到自然对话。
- **纯本地、可控制**：本地桥只监听 `127.0.0.1:8765`，只允许本扩展（`chrome-extension://` 来源 + 校验头）或本机命令行访问，拦截普通网页的跨域调用；不需要额外依赖（Python 标准库即可）。

## 快速开始

1. **加载扩展**：Chrome 地址栏输入 `chrome://extensions` → 打开右上角「开发者模式」→ 点「加载已解压的扩展程序」→ 选中本项目的 `extension` 文件夹（列表里出现「豆沙包」即成功）。
2. **配置本地桥**：复制 `agent_config.example.json` 为 `agent_config.json`，填入你的模型 API Key（若只用豆包网页版也可保持默认占位，按需填写 `web_thread_url`）。
3. **启动本地桥**：双击 `start-bridge.bat`，或命令行运行 `python bridge.py`（保持窗口开着）。
4. **打开侧边栏**：点 Chrome 工具栏的豆沙包图标，侧边栏会加载你的豆包对话。确认已登录豆包即可开始使用。
5. （可选）检查状态：`python bridge.py health` → `extensionOnline: true` 表示扩展已连上桥。

## 命令行调用（给 AI / 自动化用）

```powershell
python bridge.py call <命令> '<JSON参数>'
```

| 命令 | 参数示例 | 作用 |
|---|---|---|
| `list_tabs` | | 列出所有标签页 |
| `open` | `{"url":"https://example.com","wait":true}` | 新开标签页并等加载完 |
| `navigate` | `{"url":"https://...","tabId":123}` | 跳转 |
| `snapshot` | `{"maxElements":120,"maxText":6000}` | 页面快照：可交互元素 + 正文 |
| `click` | `{"index":3}` / `{"selector":"#login"}` / `{"text":"登录"}` | 点击元素 |
| `type` | `{"index":1,"text":"hello","submit":true}` | 往输入框填字 |
| `text` | `{}` | 页面正文 |
| `scroll` | `{"dy":800}` | 滚动 |
| `screenshot` | `{}` | 截图保存到 `screenshots/` |

所有命令的说明见 `python bridge.py help`，扩展与豆包页面的详细机制见下方更新日志与源码注释。

## 目录结构

- `extension/` — Chrome MV3 扩展（侧边栏 + 豆包 iframe 驱动 + 规则注入 + 协议隐藏 + 悬浮标）
- `bridge.py` — 本地 HTTP 桥（127.0.0.1:8765，Python 标准库）
- `agent.py` — 豆包网页版代理 / 模型调用逻辑
- `start-bridge.bat` — 双击启动桥
- `agent_config.example.json` — 配置模板（复制为 `agent_config.json` 使用）

## 安全与隐私

- 本地桥不带 `Access-Control-Allow-Origin: *`：带 `Origin` 的请求必须来自扩展（`chrome-extension://`）并携带 `X-Bridge-Client: doushabao` 头，普通网页无法伪造；同时校验 `Host` 防止 DNS rebinding。
- `agent_config.json`（含 API Key）、`agent_history.json`、`agent_thread.json`（聊天/工具历史）、日志、截图、旧备份均已加入 `.gitignore`，不会进入仓库。
- 本项目不会向作者或第三方服务器上传数据；使用时数据只在你本机、以及你使用的豆包网页版 / 所配置的模型接口之间流动。

## 免责声明

- 本项目为非官方工具，与豆包、字节跳动及其关联公司无任何关系。
- 通过网页自动化驱动豆包网页版属于非官方用法，可能因页面改版而失效，也可能违反平台使用条款，由此产生的账号风险、数据风险由使用者自行承担。
- 请在遵守当地法律法规与平台规则的前提下用于个人学习与效率提升。

## 许可证

[MIT](./LICENSE)

---

## 更新日志

## v1.2 新增：侧边栏对话 + 豆包网页版后端

- 点工具栏扩展图标 → 右侧滑出 **Agent Bridge** 侧边栏面板，直接在聊天框里让 AI 操作当前 Chrome。
- 右上角 ⚙ 里「模型来源」可选：
  - **API 接口（OpenAI 兼容）**：填 Base URL / 模型 / API Key（Agnes、DeepSeek、火山方舟等），走 function calling。
  - **豆包网页版**：驱动本 Chrome 里已登录的 www.doubao.com/chat。不需要 API Key；会在豆包网页版开一个新对话，用 JSON 文本协议当工具调用（{"tool":"...","args":{...}} / {"final":"..."}），桥接层解析执行后再把工具结果贴回网页对话。
- 新增扩展命令：`inputs`、`fill`、`dom`、`chat_read`（豆包网页版消息读取，读 union_message / .md-box-root）。
- 后台 service worker 每 10 秒调一次 `chrome.runtime.getPlatformInfo()` + 30 秒闹钟保活，避免空闲被回收导致掉线。
- 命令行测试：`python test_agent.py "打开 example.com 告诉我标题"`（走同一套 /agent 接口）

## v1.3 规则常驻（豆包网页版）
- `agent_config.json` 新增 `web_thread_url`（固定复用的豆包对话地址）与 `web_thread_max_turns`（默认 25）。
- 第一次任务：新建豆包对话 → 只发一次系统规则（首条消息）→ 把该对话地址写入 `web_thread_url`。
- 之后每次任务：直接打开这个固定对话发「用户请求：…」，不再重复发规则；面板「新对话」也只是清面板历史，仍复用该对话。
- 一个线程累计 25 个任务后自动新开线程并装一次规则（防上下文过长丢失规则）。
- 注：豆包工作中的「项目指令」在普通对话（快速模式）里实测不生效，故未采用。
- 容错：打开固定对话后若 15 秒内没有输入框、或页面没有消息（对话被删/失效），会自动新建一个对话、重装一次规则并把 `web_thread_url` 更新为新地址；发消息前最多等 20 秒等输入框出现（页面加载慢不再误报“没找到输入框”）。
- 防豆包页被跳走：navigate / snapshot / click / type / scroll / get_text / find / wait / screenshot / back / forward / reload / close_tab 不传 tabId 时自动作用到“工作网页”标签页（上次 open/navigate 的那个），绝不落到豆包网页版标签页；没有工作网页时 navigate 自动改走新开标签页；_web_turn 发送时若发现豆包页没输入框，会回到固定线程重试一次。
- 面板历史落盘：session 的 user/assistant 消息保存到 agent_history.json（最多 40 条/会话），桥重启或面板重开都能加载回来；「新对话」（/agent/reset）会同时清空磁盘记录。

## v1.4 请求层注入规则（不再把规则当对话消息发）

- 扩展 v1.2.0 新增 `extension/inject_rule.js`（MAIN world, document_start）与 `extension/rule_bridge.js`（隔离世界）：
  - `inject_rule.js` 钩住页面 fetch/XHR，把发往 `/chat/completion` 的 POST 请求体在发出前改写：仅当 `client_meta.conversation_id` 为空（新对话第一条）时，把 `messages[].content_block[].content.text_block.text` 前面加上规则文本 + 空行。其他消息与后续会话不注入。
  - `rule_bridge.js` 从 chrome.storage（`ab_rule_enabled` / `ab_rule_text`）读规则并 postMessage 给 MAIN world；同时用 MutationObserver 把用户气泡（`[data-testid="union_message"] [class*="send-msg-bubble"]`）里的规则前缀抹掉，页面只显示用户原话（刷新后的历史消息也一样）。
- background.js 新命令：`rule_set {enabled,text}`、`rule_get`、`netlog {tabId,keep}`（读请求记录）、`netclear`、`html {selector}`。
- agent.py：`_run_task_web` 每次先 `rule_set` 同步 WEB_SYSTEM_PROMPT；`need_new` 时只 `_web_new_chat` 不再发规则消息；首条请求回复成功后把新线程 URL 写入 `web_thread_url`；`_web_wait_reply` 忽略“正在工作中/正在思考…”这类占位文本。
- 实测：新对话首条请求 body 被注入（4809B）且服务端接受（a_bogus 不校验 body）；回复仍按 JSON 协议；页面全文不含规则文本；线程复用（第二次任务）不再注入、仅靠上下文规则。

## v1.6 发送校验 + 自动重试（修“面板消息卡在豆包输入框没发出去”）

- 现象：面板发出任务后，豆包网页版输入框里躺着“用户请求：xxx”，豆包线程里没有这条消息，面板转圈到 240s 超时。根因：线程页刚刷新（_web_open_thread navigate）后第一次 fill→点“发送”会被页面吞掉（按钮/输入状态还没就绪），旧代码点完就当成功，直接进入等回复。
- `_web_send` 重写：填字 → 轮询 snapshot 最多 6s 等“发送”按钮出现 → click（找不到按钮才回车兜底）→ **校验真的发出** → 没生效自动重试（最多 3 次，每次重取输入框重新填）。
- `_web_check_sent`（新）：20s 内满足任一即算发出：① `chat_read` 末尾出现内容匹配的 user 消息 或 `generating=true`；② `netlog` 里比点击前多出的请求中出现 body 含本条文本的 `/chat/completion`（请求层证据，页面还没渲染气泡也算）。
- 实测：桥重启后首次任务 “打开 example.com 告诉我页面标题” attempt1 被吞 → attempt2 `send ok` → 工具 open/snapshot 两次发送均 `send ok (attempt 1)` → `DONE: 页面标题：Example Domain`，线程无重复消息；之前卡住的 “打开QQ邮箱” 已续跑完（最终答复：QQ 邮箱已打开，当前为登录页…）。
- 注意：调试脚本自己发工具结果时别绕过 agent.py 的工作页保护——navigate 不带 tabId 会把豆包标签页跳走（本次已踩过一次，已手动 navigate 回去）。
## v1.7 面板与豆包网页版同源同步（像 Muse：两边看到的是同一条线程）

- 之前：面板只显示"你的原话 + 最终答复"（另存一份精简历史 agent_history.json），豆包网页版显示完整过程 → 两边看起来不同步。
- 现在（provider=doubao_web）：agent.py 维护「线程镜像」agent_thread.json —— 每条真正写进豆包线程的消息（`用户请求：…`、模型回复原文 `{"tool":…}` / `{"final":…}`、`【工具结果｜name】…`）在发送成功/收到回复时同步记入（`_thread_append`，挂在 `_web_turn(on_sent=…)` 上）；桥新增 `GET /agent/thread?session=default` 返回镜像（镜像为空时先从豆包页 chat_read 播种一次）。
- 扩展 v1.3.0：sidepanel.js 在 doubao_web 模式下每 0.6–1s 拉一次 /agent/thread，有变化就重渲染（线程镜像渲染）——面板和网页版看到的是同一份消息、同一个顺序、同一段回复：
  - `用户请求：xxx` → 显示为你的原话气泡（去掉前缀）；
  - `{"tool":"open","args":{…}}` → 一行 🛠 工具调用；
  - `【工具结果｜name】{json}` → 折叠行，点开看原文；
  - `{"final":"…"}` → 正常答复气泡。
- 实测：「打开 baidu.com 告诉我页面标题」运行中镜像 9→10→11→12→13→14→15 逐条增长，面板无需刷新自动出现 打开 baidu…→🛠 open→工具结果→🛠 snapshot→工具结果→页面标题：百度一下，你就知道。
- 小修：sidepanel.css 加 `[hidden]{display:none!important}`（此前 `.settings{display:flex}` 盖掉了 hidden，设置区一直显示）。
- 注意：改扩展后需在 chrome://extensions 点 Agent Bridge 卡片上的 ↻ 重载，再点工具栏图标重开侧边栏。
## v1.8 侧边栏内嵌豆包原版聊天界面（iframe，类 Muse）
- 结论：豆包页的 `frame-ancestors` 只在 `Content-Security-Policy-Report-Only` 里，浏览器不拦 iframe；在扩展侧边栏页面里直接 `<iframe src="https://www.doubao.com/chat/<线程>">` 实测可正常渲染（登录态、消息、输入框、云电脑工具栏都在）。
- 扩展 1.4.0：面板标题栏新增「豆包界面」按钮 —— 点一下面板整块切成豆包原版聊天界面（iframe 加载 `web_thread_url` 当前线程，隐藏镜像气泡和底部输入框），按钮变「同步视图」，再点切回镜像视图。每次进入嵌入视图都会重新加载线程最新内容。
- 限制：在嵌入的豆包聊天框里直接打字 = 普通豆包聊天，不会触发 Agent Bridge 的"操作浏览器"工具循环（那套驱动目前还作用于后台那个豆包标签页）；要进行浏览器操作请用「同步视图」下的输入框。若要"在面板的豆包聊天框里打字也能操作浏览器"，需把驱动层（snapshot/fill/click 等）从标签页改到面板 iframe 上。
- 测试残留已清理：删掉 iframe_test.html、manifest 的 web_accessible_resources，还原 sidepanel.html 临时 embedTest 块。
## v2.0 侧边栏豆包聊天框直驱（iframe 里打字也能操作浏览器）
- 目标：像 Muse 一样，面板里嵌的豆包原版聊天框直接打字 → Agent Bridge 接管 → 调浏览器工具 → 结果回贴 → 豆包给最终答复。
- 扩展 2.0.0：
  - 新增 `frame_driver.js`（content script，all_frames）：把驱动函数（chat_read/inputs/fill/snapshot/click/type/…）挂进豆包 iframe 帧，父窗口（sidepanel）用 `postMessage {__ab:'cmd',id,cmd,args}` 下发、子帧回 `{__ab:'res',id,res}`。
  - `background.js`：`args.tabId == 'panel'` 时走 `panelRoute` → `chrome.runtime.sendMessage({type:'ab_panel_cmd'})` → sidepanel 转发给 iframe。
  - `sidepanel.js`：iframe 常驻加载（同步视图时也加载）；`setEmbed` 改成给 `#embedWrap` 加 `offscreen` 类。**不能 display:none 也不能挪出屏幕**——豆包消息列表是虚拟滚动，靠视口可见性渲染，不可见时新消息不进 DOM。现改为 `position:absolute; inset:0; opacity:0; pointer-events:none; z-index:0`（留在视口内、透明、垫底）。
- agent.py：`PANEL_TARGET='panel'`，`_panel_ok()` 优先用面板 iframe 当驱动目标（不可用回退后台豆包标签页）；`_panel_watch_loop()` 每 1.2s poll `chat_read tabId=panel`，检测到新的用户消息（非 `【工具结果｜` / `用户请求：` 前缀）就起 `_run_panel_task` 走完整工具循环；bridge.py 新增 `GET /agent/watch` 看 watcher 状态。
- 实测全链路通过：面板发“打开 example.com 告诉我页面标题” → watcher 接管 → `{"tool":"open"}` → `send ok (attempt 1, btn)` 回贴 → `{"tool":"snapshot"}` → 回贴 → `{"final":"页面标题：Example Domain"}`；镜像线程与豆包线程一致。
- 坑：`send NOT confirmed` 排查——不是发送失败，是 iframe 被挪出屏幕（left:-12000px）后虚拟列表不渲染新消息，chat_read 读不到；改回视口内透明后一次通过。
## v2.1 侧边栏只留豆包聊天框 + 隐藏工具协议消息
- 侧边栏（sidepanel.html/css/js 重写）：去掉 Agent Bridge 自己的聊天框（标题栏按钮/同步视图/镜像气泡/底部输入框/设置区都没了），整块只剩嵌入的豆包原版聊天框（iframe，加载 web_thread_url）。保留：ab_panel_cmd 命令通道（background→sidepanel→frame_driver.js postMessage）、netlog/netclear 应答、keepalive。
- rule_bridge.js 新增 maskBubbles()（在豆包页面和面板 iframe 里都跑）：
  - 用户气泡以「【工具结果｜」开头 → 整条 `display:none`；
  - 助手气泡是 `{"tool":...}` JSON → 整条隐藏；
  - 助手气泡是 `{"final":"..."}` → 只显示里面的最终答复文本（去掉 JSON 外壳）。
  - 只隐藏不删 DOM：chat_read 用 innerText/textContent 仍读得到原文，协议解析/发送校验照常。
- agent.py：新增 `_same_text()`（忽略空白/引号/反斜杠的宽松比对）。隐藏气泡用 textContent 读时换行会丢（`}请继续：` 无空格），原来 `_web_wait_reply` 的 sent_seen 精确/前缀匹配会一直不命中而卡 240s 超时 → `_web_wait_reply` 与 `_web_check_sent` 都加上 `_same_text` 兜底。
- 实测：面板发“打开 example.com 告诉我页面标题” → panel task → 两次 `send ok (attempt 1, btn)` → `{"final":"页面标题：Example Domain"}`；面板 iframe 与 doubao 标签页显示的都是干净对话（用户问题 + 最终答复，无工具 JSON/【工具结果】）。
- 注意：改扩展后要在 chrome://extensions 点 ↻ 重载；已打开的豆包标签页也要刷新一次（旧页里还是旧版 content script）。
### v2.1.1 修复：带「共用时 X 秒」计时的助手气泡没被隐藏
- 现象：助手回复的工具 JSON（{"tool":"navigate"...} 等）在面板/豆包里仍然露出来 —— 只有部分被隐藏。
- 根因：豆包助手气泡在正文前多了一个「共用时 X 秒」preamble 块（data-testid="preamble-elapsed"），maskBubbles 之前用整块 `b.innerText` 判断，开头变成「共用时 3 秒 {...}」，不再以 `{` 开头，JSON 解析失败 → 漏掉；流式刚出现时还没这个块的气泡则被正常隐藏，所以有的藏了有的没藏。
- 修法：新增 `messageText(b, isUser)` —— 用户取 `[class*="send-msg-bubble"]`，助手取 `.md-box-root` 正文容器的文本（不再看整块 innerText）；parseProtocol 也加了兜底：文本不是以 `{` 开头时截取第一个 `{` 到最后一个 `}` 再解析。
- 验证：面板线程 16 个消息块全部检查——工具调用的助手块 mask=hide、工具结果用户块 mask=hide、最终答复块 mask=final（只剩干净文字），可见的裸协议块 = 0；chat_read 仍然读得到 16 条（隐藏块用 textContent）。
- 注意：改完在 chrome://extensions 点 ↻（2.1.1），重新点工具栏图标打开侧边栏（panel iframe 重新加载即生效）。
## v2.1.2 / v2.1.3（2026-12-30）— 程序填充协议文本时输入框「不跳字、不撑高」
- 现象：智能体把「【工具结果｜…】…请继续：…」贴进豆包输入框再点发送的 1~2 秒内，这段协议文字会出现在输入框里，输入框还会从 24px 撑到 144px。
- 做法（`frame_driver.js` 的 `abGhostText` + `background.js` 内联同款）：`fill`/`type` 写入的文本以 `【工具结果｜` 或 `用户请求：` 开头时，给输入框加 `ab-ghost-text` 类并注入 `<style id="ab-ghost-style">`：文字/光标全透明，且 `max-height:30px; overflow:hidden` 锁高度；150ms 轮询，输入框清空或脱离文档即移除类并停表。用户手动打字不触发。
- 实测：fill 130 字协议 → `.ab-ghost-text` count=1、输入框 341x30、截图显示空白框；清空后类自动移除、高度回 24、inputText=''。
## v2.1.4 / v2.1.5（2026-12-30）— 识别 div/span 做的「假按钮」
- 现象：QQ 注册页的「发送验证码」被豆包说“没有被识别为可点击元素”。查 DOM 发现它是 `<div class="send-code-button"><span>发送验证码</span></div>`（Vue 点击事件，无 href/role/onclick 属性）。
- 修法（`background.js` 的 `pageSnapshot` / `pageClick`）：快照选择器追加 `[class*="btn"],[class*="button"]`；再加一轮 `cursor:pointer` 且有文字的元素的兜底收集；嵌套包装按“语义元素优先、否则最内层”去重（同一按钮只出现一次）；`click` 的 text 匹配也走同样的 pointer 兜底并优先语义元素。
- 实测（QQ 注册页 ssl.zc.qq.com）：快照从 9 个元素变 13 个，出现 `span 发送验证码 (x418,y415)`，`立即注册` 只留 `button`；2.1.5 已重载。
## v2.1.6（2026-12-30）— click 前自动激活目标标签页（修「后台标签页点击无效」）
- 现象：Outlook/Microsoft 注册页在后台标签页里点「同意并继续」后不跳转，豆包反复点同一按钮直到 16 步上限，线程里看不到进展，像卡住。
- 原因：该页面在隐藏标签页里点击后不完成跳转；把标签页切到前台后立刻推进到「创建你的 Microsoft 帐户」。
- 修法：`background.js` 的 `handlers.click` 在执行 pageClick 前 `chrome.tabs.update(tab.id, { active: true })`（args.activate=false 可关闭）。
- 实测：2.1.6 重载后重发「继续」，点击「同意并继续」→ 下一步立刻出现。
## v2.2.0 / v2.2.1（2026-12-30）— 豆沙包悬浮标（固定在上方居中）
- sidepanel.html/css/js 新增 #abBadge：圆形深色底 + 吉祥物图（assets/mascot_idle.png / mascot_work.png，256px 透明底）+ 标签「豆沙包」。
- 空闲：上下轻晃；点一下：原地跳 + 标签短暂「我在呢～」；后台 busy（轮询 /agent/watch，2s）：换举手图、蹦跶、外圈转圈、标签「干活中…」。
- v2.2.1：位置固定在侧边栏上方居中（left:50%; top:116px; translateX(-50%)），撤掉拖动（旧版存 localStorage ab_badge_pos 的拖动位置会清掉）。
- v2.2.0 起 background.js 的 handleCommand 支持 reload_self：后台自己 chrome.runtime.reload()（延时 1.2s 先回执），以后改扩展不用点 chrome://extensions 的刷新按钮。
## v2.2.2
- 悬浮标形象换成用户提供的「豆沙包全身图.webp」：MediaKit 抠透明底 → 裁透明边 → 256px 高（80x256）写入 assets/mascot_idle.png；mascot_work.png 为同一形象水平镜像（干活时蹦跶）。
- sidepanel.css：.ab-mascot 改 width:auto; height:96%; max-width:92%（适配全身竖图）。

## v2.2.3
- 悬浮标改上半身胸像（原纹理 500x500 裁切 → 320px 方形，object-fit cover 填满圆形），圆底 64→76px，去掉缩小导致的糊。

## v2.3.0
- 悬浮标改为逐帧动画：assets/frames/cheer_01..12.jpg（开心=啦啦队舞，手拿粉黄彩花球）与 ski_01..12.jpg（干活=溜冰场滑雪），320x320 高清帧，sidepanel.js 以 10fps 循环播放 12 帧（约 1.2 秒一轮）；busy 切滑雪、空闲切啦啦队，标签 busy 显示「滑雪中…」。
- 去掉静态图的浮动/旋转 CSS 动画，避免糊；保留悬浮标点击跳一下、busy 外圈转圈与标签渐变。

## v2.3.1
- 悬浮标换回预渲染循环视频：`assets/mascot_idle.mp4`（H.264 640x640 24fps 4 秒，胸像裁切特写，无音轨），像 Muse 一样用 `<video autoplay loop muted playsinline>` 播放；去掉逐帧动画。
- 修复豆包虚拟列表节点复用导致工具协议 JSON 外露的问题：`rule_bridge.js` 每次按当前文本重新判断，不再「有标记就跳过」。

## v2.3.2
- 新增扩展图标 `icons/icon16/32/48/128.png`（豆沙包头像圆形深色底），`manifest.json` 配置 `icons` 与 `action.default_icon`。
- 新增 `.gitignore` 与 `agent_config.example.json`：本地 `agent_config.json`（含 API Key）、`agent_history.json`、`agent_thread.json`、日志和旧备份不进入仓库。

## v2.3.3
- 安全加固：`bridge.py` 去掉 `Access-Control-Allow-Origin: *`，校验 Host（防 DNS rebinding）与 Origin；浏览器来源仅允许 `chrome-extension://` 且要求请求头 `X-Bridge-Client: doushabao`（扩展 background/sidepanel 已同步携带），普通网页无法再跨域调用本地桥。命令行（无 Origin）不受影响。
- 新增 MIT `LICENSE`；README 重写为项目介绍（亮点 / 快速开始 / 命令行 / 目录 / 安全隐私 / 免责声明），历史版本记录挪到「更新日志」。
