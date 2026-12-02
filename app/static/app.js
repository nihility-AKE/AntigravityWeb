/* 反重力 Antigravity 2.0 Web 工作台 — 全中文前端交互与状态引擎 */
(() => {
  "use strict";

  const SLASH_COMMANDS = [
    { cmd: "/demo", desc: "运行反重力 2.0 全特性交互演示（步骤组、实施方案、代码审查）" },
    { cmd: "/plan ", desc: "在修改代码前先生成可审阅批注的「实施方案」" },
    { cmd: "/boost ", desc: "启用深度多视角推理与严格验证工作流" },
    { cmd: "/goal ", desc: "启动长周期自主目标执行，直到完整达成目标" },
    { cmd: "/grill-me ", desc: "通过交互式提问对齐架构细节与设计决策" },
    { cmd: "/compact", desc: "压缩并总结长对话上下文以释放窗口空间" },
    { cmd: "/teamwork ", desc: "启动多子代理协同编排解决大型复杂工程" },
    { cmd: "/learn ", desc: "将当前修正经验持久化为未来可复用的工作区技能" },
  ];

  const state = {
    authenticated: false,
    surface: "chat",
    projects: [],
    standaloneProject: null,
    collapsedProjects: {},
    activeProjectId: "",
    allConversations: [],
    activeConversationId: "",
    messages: [],
    artifacts: [],
    reviewSummary: { total_added: 0, total_deleted: 0, files: [], diff: "" },
    settings: {
      interface_layout: "software-engineering",
      global_permission_preset: "auto",
      queued_messages: "queue",
      sandbox_enabled: true,
      non_workspace_access: "deny",
      verbosity: "high",
      permission_rules: { allow: [], ask: [], deny: [] },
      overview_sections: { subagents: true, tasks: true, artifacts: true, modified_files: true, uploads: true },
    },
    runtime: null,
    quota: null,
    bridge: { connected: false, devices: [] },
    models: [],
    chatWs: null,
    isStreaming: false,
    queuedPrompt: null,

    chips: [],
    mentionItems: [],
    mentionIndex: 0,
    slashItems: [],
    slashIndex: 0,
    pendingSelectionText: "",

    overviewOpen: true,
    sidePanelOpen: false,
    sidePanelMaximized: false,
    tabs: [],
    activeTabId: "",
    closedTabs: [],
    termCounter: 0,

    isTouchDevice: window.matchMedia("(pointer: coarse)").matches,
  };

  const $ = (id) => document.getElementById(id);

  function displayProjName(name) {
    if (!name || name === "Default Workspace") return "默认工作区";
    if (name === "Standalone Scratch") return "独立临时空间";
    return name;
  }

  function displayConvTitle(title) {
    if (!title || title === "New Conversation" || title === "New Chat") return "新建对话";
    return title;
  }

  // ---- HTTP & WS 封装 ----
  async function api(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, Object.assign({}, options, { headers, credentials: "same-origin" }));
    if (resp.status === 401 && !path.startsWith("/api/auth/")) {
      showLoginView();
      throw new Error("会话已过期，请重新登录");
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `请求失败 (${resp.status})`);
    }
    return data;
  }

  function wsUrl(path) {
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${window.location.host}${path}`;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ---- 富文本 Markdown + 公式 + 流程图 + 语法高亮 ----
  function renderRichMarkdown(rawText) {
    if (!rawText) return "";
    let text = String(rawText);

    const mathBlocks = [];
    text = text.replace(/\$\$([\s\S]+?)\$\$/g, (_, expr) => {
      const idx = mathBlocks.push({ display: true, expr }) - 1;
      return `@@MATH_BLOCK_${idx}@@`;
    });
    text = text.replace(/(?<!\$)\$(?!\$)([^\n$]+?)\$(?!\$)/g, (_, expr) => {
      const idx = mathBlocks.push({ display: false, expr }) - 1;
      return `@@MATH_BLOCK_${idx}@@`;
    });

    let html = "";
    if (window.marked) {
      const renderer = new window.marked.Renderer();
      renderer.code = function (codeObjOrStr, infostring) {
        const codeText = typeof codeObjOrStr === "object" ? codeObjOrStr.text : codeObjOrStr;
        const lang = (typeof codeObjOrStr === "object" ? codeObjOrStr.lang : infostring || "").trim().toLowerCase();

        if (lang === "mermaid") {
          return `<div class="mermaid-block" data-mermaid="${encodeURIComponent(codeText)}"><pre>${esc(codeText)}</pre></div>`;
        }

        let highlighted = esc(codeText);
        if (window.hljs) {
          try {
            highlighted = lang && window.hljs.getLanguage(lang)
              ? window.hljs.highlight(codeText, { language: lang }).value
              : window.hljs.highlightAuto(codeText).value;
          } catch (_) {}
        }
        return `<pre><div class="code-block-bar"><span>${esc(lang || "代码")}</span><button type="button" class="mini-btn copy-btn" data-raw="${encodeURIComponent(codeText)}">复制</button></div><code class="hljs">${highlighted}</code></pre>`;
      };
      html = window.marked.parse(text, { renderer, breaks: true, gfm: true });
    } else {
      html = `<pre>${esc(text)}</pre>`;
    }

    if (window.DOMPurify) {
      html = window.DOMPurify.sanitize(html, { ADD_ATTR: ["data-raw", "data-mermaid", "target"] });
    }

    html = html.replace(/@@MATH_BLOCK_(\d+)@@/g, (_, idxStr) => {
      const item = mathBlocks[Number(idxStr)];
      if (!item) return "";
      if (window.katex) {
        try {
          return window.katex.renderToString(item.expr, { displayMode: item.display, throwOnError: false });
        } catch (_) {}
      }
      return esc(item.display ? `$$${item.expr}$$` : `$${item.expr}$`);
    });

    return html;
  }

  async function hydrateMermaidIn(container) {
    if (!window.mermaid || !container) return;
    const nodes = container.querySelectorAll(".mermaid-block:not([data-rendered='1'])");
    for (const node of nodes) {
      node.setAttribute("data-rendered", "1");
      const src = decodeURIComponent(node.getAttribute("data-mermaid") || "");
      try {
        const id = "mmd-" + Math.random().toString(36).slice(2, 10);
        const { svg } = await window.mermaid.render(id, src);
        node.innerHTML = svg;
      } catch (_) {}
    }
  }

  // ---- 登录与主工作台切换 ----
  function showLoginView() {
    state.authenticated = false;
    $("workbench-view").classList.add("hidden");
    $("login-view").classList.remove("hidden");
    setTimeout(() => $("login-password").focus(), 40);
  }

  async function showWorkbenchView() {
    state.authenticated = true;
    $("login-view").classList.add("hidden");
    $("workbench-view").classList.remove("hidden");

    await refreshSystemAndSettings();
    await loadSidebarData();
    ensureChatWebSocket();
    startBackgroundStatusLoop();
  }

  let bgLoopTimer = null;
  function startBackgroundStatusLoop() {
    clearInterval(bgLoopTimer);
    bgLoopTimer = setInterval(async () => {
      if (!state.authenticated) return;
      try {
        const prevConnected = !!state.bridge?.connected;
        const br = await api("/api/bridge/status");
        state.bridge = br;
        applyBridgeStatusUI();
        if (!prevConnected && br.connected) {
          await loadSidebarData();
        }
      } catch (_) {}
    }, 15000);
  }

  function ensureValidModelSelection(preferredVal) {
    const modelSel = $("composer-model-select");
    if (!modelSel || !modelSel.options.length) return;
    const target = preferredVal !== undefined ? preferredVal : modelSel.value;
    const exists = Array.from(modelSel.options).some((opt) => opt.value === target);
    modelSel.value = exists ? target : "";
    if (modelSel.selectedIndex === -1) {
      modelSel.selectedIndex = 0;
    }
  }

  function applyAuthAndQuotaUI() {
    const pill = $("engine-status-pill");
    const dot = $("engine-dot");
    const lbl = $("engine-label");
    const q = state.quota || {};
    const acct = q.account_state || (state.runtime?.agy_installed ? "signed_out" : "cli_missing");

    pill.classList.remove("state-ok", "state-warn", "state-off");
    dot.classList.remove("ready", "warn", "off");

    if (acct === "signed_in" || acct === "api_key") {
      pill.classList.add("state-ok");
      dot.classList.add("ready");
      lbl.textContent = q.badge_text || "✅ Google 账号已登录";
    } else if (acct === "signed_out") {
      pill.classList.add("state-warn");
      dot.classList.add("warn");
      lbl.textContent = "⚠️ 账号未登录 · 点此绑定";
    } else {
      pill.classList.add("state-off");
      dot.classList.add("off");
      lbl.textContent = q.badge_text || "⚪ 未安装 agy CLI";
    }

    const qBtnLbl = $("quota-btn-label");
    if (qBtnLbl) {
      if (q.primary_percent !== null && q.primary_percent !== undefined) {
        qBtnLbl.textContent = `额度 ${q.primary_percent}%`;
      } else if (acct === "signed_out") {
        qBtnLbl.textContent = "未登录";
      } else {
        qBtnLbl.textContent = "额度监控";
      }
    }

    const liveCard = $("account-live-card");
    const liveTitle = $("account-live-title");
    const logoutGoogleBtn = $("oauth-logout-btn");
    if (liveCard && liveTitle) {
      liveCard.classList.remove("ok", "warn");
      if (acct === "signed_in") {
        liveCard.classList.add("ok");
        liveTitle.textContent = q.badge_text || "✅ 已登录 Google 反重力账号（全设备共享已生效）";
        logoutGoogleBtn?.classList.remove("hidden");
      } else if (acct === "api_key") {
        liveCard.classList.add("ok");
        liveTitle.textContent = "🔑 当前已启用 Gemini API Key 免交互直连模式";
        logoutGoogleBtn?.classList.add("hidden");
      } else if (acct === "signed_out") {
        liveCard.classList.add("warn");
        liveTitle.textContent = "⚠️ 当前尚未登录 Google 账号 — 请在下方点击「获取 Google 登录链接」完成绑定";
        logoutGoogleBtn?.classList.add("hidden");
      } else {
        liveTitle.textContent = "⚪ 服务器尚未检测到 agy CLI，可使用内置终端安装或配置 API Key";
        logoutGoogleBtn?.classList.add("hidden");
      }
    }
  }

  function applyBridgeStatusUI() {
    const br = state.bridge || { connected: false };
    const dot = $("bridge-dot");
    const lbl = $("bridge-btn-label");
    const ovState = $("ov-localpc-state");

    dot?.classList.remove("ready", "warn", "off");
    if (br.connected && br.active_device) {
      dot?.classList.add("ready");
      const dname = br.active_device.device_name || "我的电脑";
      if (lbl) lbl.textContent = `本机已连 (${dname})`;
      if (ovState) ovState.innerHTML = `<span style="color:var(--success);font-weight:600;">🟢 ${esc(dname)} ›</span>`;
    } else {
      dot?.classList.add("off");
      if (lbl) lbl.textContent = "本机未接入";
      if (ovState) ovState.textContent = "未连接 ›";
    }
  }

  // ---- 系统状态、全局设置与界面布局 ----
  async function refreshSystemAndSettings(forceRefreshQuota = false) {
    const qs = forceRefreshQuota ? "?refresh_quota=true" : "";
    const data = await api(`/api/system/status${qs}`);
    state.runtime = data.runtime;
    state.quota = data.quota || null;
    state.bridge = data.bridge || { connected: false, devices: [] };
    state.models = data.models || [];
    state.standaloneProject = data.standalone_project;
    if (data.settings) {
      state.settings = Object.assign({}, state.settings, data.settings);
    }

    applyInterfaceLayout(state.settings.interface_layout || "software-engineering");
    applyAuthAndQuotaUI();
    applyBridgeStatusUI();

    const modelSel = $("composer-model-select");
    const prev = modelSel.value;
    modelSel.innerHTML = state.models
      .map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`)
      .join("");
    ensureValidModelSelection(prev);

    const ovSecs = state.settings.overview_sections || {};
    document.querySelectorAll("[data-ov-sec]").forEach((cb) => {
      const k = cb.dataset.ovSec;
      cb.checked = ovSecs[k] !== false;
    });
  }

  function applyInterfaceLayout(layout) {
    const clean = layout === "knowledge-work" ? "knowledge-work" : "software-engineering";
    state.settings.interface_layout = clean;
    document.documentElement.setAttribute("data-layout", clean);
    $("layout-mode-badge").textContent = clean === "knowledge-work" ? "知识协作模式" : "软件工程模式";
    $("ov-files-label").textContent = clean === "knowledge-work" ? "📁 文件夹" : "📂 项目文件";
    renderOverviewPanel();
  }

  // ---- 左侧项目树与独立会话 ----
  async function loadSidebarData() {
    const [projRes, convRes] = await Promise.all([
      api("/api/projects"),
      api("/api/conversations"),
    ]);
    state.projects = projRes.projects || [];
    state.standaloneProject = projRes.standalone || state.standaloneProject;
    state.allConversations = convRes.conversations || [];

    if (!state.activeProjectId) {
      state.activeProjectId = state.projects[0] ? state.projects[0].id : "standalone";
    }
    populateProjectDropdowns();
    renderSidebarTree();

    if (state.activeConversationId && state.allConversations.some((c) => c.id === state.activeConversationId)) {
      await selectConversation(state.activeConversationId);
    } else if (state.allConversations.length > 0) {
      await selectConversation(state.allConversations[0].id);
    } else {
      startBlankConversation(state.activeProjectId);
    }
  }

  function populateProjectDropdowns() {
    const compSel = $("composer-project-select");
    const opts = state.projects
      .map((p) => `<option value="${esc(p.id)}">📁 ${esc(displayProjName(p.name))}</option>`)
      .concat([`<option value="standalone">✨ 独立临时空间</option>`]);
    compSel.innerHTML = opts.join("");
    compSel.value = state.activeProjectId || (state.projects[0] && state.projects[0].id) || "standalone";

    const schedSel = $("sched-project-select");
    schedSel.innerHTML = state.projects.map((p) => `<option value="${esc(p.id)}">${esc(displayProjName(p.name))}</option>`).join("");

    const setProjSel = $("set-proj-selector");
    setProjSel.innerHTML = state.projects.map((p) => `<option value="${esc(p.id)}">${esc(displayProjName(p.name))}</option>`).join("");
  }

  function renderSidebarTree() {
    const pTree = $("projects-tree");
    pTree.innerHTML = state.projects
      .map((proj) => {
        const collapsed = !!state.collapsedProjects[proj.id];
        const pConvs = state.allConversations.filter((c) => c.project_id === proj.id);
        const pLabel = displayProjName(proj.name);
        const convHtml = collapsed
          ? ""
          : `<div class="proj-convs">${
              pConvs.length
                ? pConvs.map((c) => buildConvNodeHtml(c)).join("")
                : `<div style="font-size:0.74rem;color:var(--text-muted);padding:4px 8px;">暂无对话</div>`
            }</div>`;

        return `
          <div class="proj-node" data-pid="${esc(proj.id)}">
            <div class="proj-header" data-toggle-proj="${esc(proj.id)}">
              <div class="proj-header-left">
                <span>${collapsed ? "▸" : "▾"}</span>
                <span class="proj-name-txt">📁 ${esc(pLabel)}</span>
              </div>
              <div class="proj-header-btns">
                <button class="mini-act" data-proj-new-conv="${esc(proj.id)}" title="在「${esc(pLabel)}」下新建对话">＋</button>
                <button class="mini-act" data-proj-settings="${esc(proj.id)}" title="项目独立设置">⚙️</button>
              </div>
            </div>
            ${convHtml}
          </div>
        `;
      })
      .join("");

    const sConvs = state.allConversations.filter((c) => c.is_standalone || c.project_id === "standalone");
    $("standalone-tree").innerHTML = sConvs.length
      ? sConvs.map((c) => buildConvNodeHtml(c)).join("")
      : `<div style="font-size:0.74rem;color:var(--text-muted);padding:4px 8px;">暂无临时对话</div>`;
  }

  function buildConvNodeHtml(c) {
    const active = c.id === state.activeConversationId ? "active" : "";
    const pin = c.pinned ? "📌 " : "";
    return `
      <div class="conv-node ${active}" data-cid="${esc(c.id)}">
        <span class="conv-node-title">${pin}${esc(displayConvTitle(c.title))}</span>
        <div class="conv-node-acts">
          <button class="mini-act" data-cact="pin" data-cid="${esc(c.id)}" title="置顶/取消置顶">📌</button>
          <button class="mini-act" data-cact="rename" data-cid="${esc(c.id)}" title="重命名">✏️</button>
          <button class="mini-act" data-cact="delete" data-cid="${esc(c.id)}" title="删除对话">🗑️</button>
        </div>
      </div>
    `;
  }

  // ---- 顶层视图切换 ----
  function switchSurface(surfaceName) {
    state.surface = surfaceName;
    document.querySelectorAll(".nav-pill").forEach((b) => {
      b.classList.toggle("active", b.dataset.surface === surfaceName);
    });
    $("surface-chat").classList.toggle("hidden", surfaceName !== "chat");
    $("surface-schedules").classList.toggle("hidden", surfaceName !== "schedules");
    $("surface-customizations").classList.toggle("hidden", surfaceName !== "customizations");
    closeMobileSidebar();

    if (surfaceName === "schedules") loadSchedulesView();
    if (surfaceName === "customizations") loadCustomizationsView();
  }

  // ---- 对话与消息流渲染 ----
  function startBlankConversation(projectId) {
    switchSurface("chat");
    state.activeProjectId = projectId || state.activeProjectId || "standalone";
    state.activeConversationId = "";
    state.messages = [];
    state.artifacts = [];
    $("composer-project-select").value = state.activeProjectId;
    ensureValidModelSelection($("composer-model-select").value);

    const proj = state.projects.find((p) => p.id === state.activeProjectId);
    $("active-conv-title").textContent = "新建对话";
    $("active-scope-badge").textContent = proj ? displayProjName(proj.name) : "独立临时空间";
    $("home-welcome").classList.remove("hidden");
    $("messages-list").innerHTML = "";
    renderSidebarTree();
    refreshWorkspaceReviewAndOverview();
  }

  async function selectConversation(convId) {
    switchSurface("chat");
    state.activeConversationId = convId;
    closeMobileSidebar();

    const data = await api(`/api/conversations/${convId}`);
    const conv = data.conversation;
    state.activeProjectId = conv.is_standalone ? "standalone" : conv.project_id;
    state.messages = data.messages || [];
    state.artifacts = data.artifacts || [];

    $("active-conv-title").textContent = displayConvTitle(conv.title);
    $("active-scope-badge").textContent = conv.is_standalone ? "独立临时空间" : displayProjName(conv.project_name);
    $("composer-project-select").value = state.activeProjectId;
    ensureValidModelSelection(conv.model || "");
    $("composer-effort-select").value = conv.effort || "";
    $("composer-preset-select").value = conv.permission_mode || "inherit";

    renderSidebarTree();
    renderMessagesList();
    await refreshWorkspaceReviewAndOverview();
  }

  function renderMessagesList() {
    const list = $("messages-list");
    if (!state.messages.length) {
      $("home-welcome").classList.remove("hidden");
      list.innerHTML = "";
      return;
    }
    $("home-welcome").classList.add("hidden");
    list.innerHTML = state.messages.map((m) => buildMessageItemHtml(m)).join("");
    hydrateMermaidIn(list);
    scrollToBottom();
  }

  function buildMessageItemHtml(m) {
    if (m.role === "user") {
      const chipsHtml = (m.chips || []).length
        ? `<div class="user-chips-row">${m.chips.map((c) => `<span class="ctx-chip">${chipIcon(c.kind)} ${esc(c.label)}</span>`).join("")}</div>`
        : "";
      return `
        <div class="msg-row user" id="msg-${esc(m.id)}">
          ${chipsHtml}
          <div class="msg-bubble">${esc(m.content)}</div>
        </div>
      `;
    }

    const isKw = state.settings.interface_layout === "knowledge-work";
    const verbosity = state.settings.verbosity || "high";
    const thoughtsStr = (m.thoughts || []).join("");
    const steps = m.steps || [];
    const durLabel = m.duration_seconds ? `${Number(m.duration_seconds).toFixed(1)} 秒` : `${steps.length} 步`;

    let workHtml = "";
    if (isKw) {
      if (m.status === "streaming") {
        workHtml = `<div style="font-size:0.78rem;color:#818cf8;margin-bottom:8px;">⏳ 正在思考并整理回复…</div>`;
      }
    } else if (verbosity !== "low" && (thoughtsStr || steps.length)) {
      const openAttr = m.status === "streaming" || verbosity === "high" ? "open" : "";
      const thoughtPart = thoughtsStr
        ? `<div class="step-item"><div class="step-item-hdr"><span>🧠 思考过程</span><span>${thoughtsStr.length} 字</span></div><pre class="step-out-pre">${esc(thoughtsStr)}</pre></div>`
        : "";
      const stepsPart = steps.map((s) => buildStepItemHtml(s)).join("");
      workHtml = `
        <details class="worked-group se-only" ${openAttr}>
          <summary>
            <span>${m.status === "streaming" ? "⏳ 正在执行任务…" : `⚡ 已执行耗时 ${esc(durLabel)}`}</span>
            <span>共 ${steps.length} 个工具步骤</span>
          </summary>
          <div class="worked-group-body">${thoughtPart}${stepsPart}</div>
        </details>
      `;
    }

    const msgArts = state.artifacts.filter((a) => a.conversation_id === m.conversation_id && a.kind === "plan");
    const planCards = msgArts
      .slice(0, 1)
      .map(
        (a) => `
        <div class="inline-art-card">
          <span>📋 <strong>${esc(a.title)}</strong> · 等待审阅</span>
          <div style="display:flex;gap:6px;">
            <button type="button" class="mini-btn" data-open-art="${esc(a.id)}">查看方案</button>
            <button type="button" class="primary-btn" style="padding:4px 10px;font-size:0.76rem;" data-proceed-art="${esc(a.id)}">批准执行 ▶</button>
          </div>
        </div>
      `
      )
      .join("");

    const bodyHtml = renderRichMarkdown(m.content || (m.status === "streaming" ? "▍" : ""));
    const tok = m.usage && m.usage.total_tokens ? `Token 用量: ${m.usage.total_tokens}` : "";

    return `
      <div class="msg-row assistant" id="msg-${esc(m.id)}">
        <div class="msg-bubble">
          <div class="work-slot">${workHtml}</div>
          <div class="md-body">${bodyHtml}</div>
          ${planCards}
          <div class="msg-footer">
            <span>${esc(tok)}</span>
            <button type="button" class="mini-act copy-btn" data-raw="${encodeURIComponent(m.content || "")}">📋 复制全文</button>
          </div>
        </div>
      </div>
    `;
  }

  function buildStepItemHtml(s) {
    const icon = s.state === "DONE" ? "✅" : "⏳";
    const isSub = s.step_type === "subagent";
    const stateZh = s.state === "DONE" ? "已完成" : "运行中";
    const title = isSub
      ? `🤖 子代理 (${esc(s.subagent_type || "研究")}): ${esc(s.role || "协作节点")}`
      : `🔧 工具调用: ${esc(s.tool_name || "tool")}`;
    const diffBadge = s.file_changed
      ? `<button type="button" class="mini-btn" data-open-diff="${esc(s.file_changed)}">${esc(s.file_changed)} <span class="diff-add-num">+${s.added_lines || 0}</span> <span class="diff-del-num">-${s.deleted_lines || 0}</span></button>`
      : "";
    const out = s.output ? `<pre class="step-out-pre">${esc(s.output)}</pre>` : "";
    return `
      <div class="step-item">
        <div class="step-item-hdr">
          <span>${icon} ${title}</span>
          <div>${diffBadge} <span style="color:var(--text-muted);">${s.duration_seconds ? s.duration_seconds + "s" : stateZh}</span></div>
        </div>
        ${out}
      </div>
    `;
  }

  function scrollToBottom() {
    const el = $("messages-scroll");
    el.scrollTop = el.scrollHeight;
  }

  // ---- 上下文胶囊、@ 引用菜单与 / 斜杠菜单 ----
  function chipIcon(kind) {
    const map = { file: "📄", folder: "📁", rule: "📏", conversation: "💬", quote: "❝", terminal: "🖥️", artifact: "🎨", category: "📂" };
    return map[kind] || "📎";
  }

  function addContextChip(chip) {
    const id = "chip-" + Date.now() + "-" + Math.random().toString(36).slice(2, 6);
    state.chips.push(Object.assign({ id }, chip));
    renderContextChips();
  }

  function renderContextChips() {
    const bar = $("context-chips");
    if (!state.chips.length) {
      bar.classList.add("hidden");
      bar.innerHTML = "";
      return;
    }
    bar.classList.remove("hidden");
    bar.innerHTML = state.chips
      .map(
        (c) => `
        <span class="ctx-chip" title="${esc(c.value || "")}">
          ${chipIcon(c.kind)} <span>${esc(c.label)}</span>
          <button type="button" data-rm-chip="${esc(c.id)}" title="移除引用">✕</button>
        </span>
      `
      )
      .join("");
  }

  async function queryMentionMenu(rawQuery) {
    const pid = state.activeProjectId === "standalone" ? "standalone" : state.activeProjectId;
    const qs = new URLSearchParams({
      q: rawQuery,
      project_id: pid,
      conversation_id: state.activeConversationId || "",
    });
    const res = await api(`/api/mentions/search?${qs.toString()}`);
    state.mentionItems = res.items || [];
    state.mentionIndex = 0;
    renderMentionPopover();
  }

  function renderMentionPopover() {
    const pop = $("mention-popover");
    const list = $("mention-list");
    if (!state.mentionItems.length) {
      pop.classList.add("hidden");
      return;
    }
    pop.classList.remove("hidden");
    $("slash-popover").classList.add("hidden");

    list.innerHTML = state.mentionItems
      .map((item, idx) => {
        const sel = idx === state.mentionIndex ? "selected" : "";
        return `
          <div class="menu-opt ${sel}" data-midx="${idx}">
            <span>${chipIcon(item.kind)} <strong>${esc(item.label)}</strong> <small style="color:var(--text-muted);">[${esc(item.category)}]</small></span>
            <span class="menu-opt-sub">${esc(item.sublabel || "")}</span>
          </div>
        `;
      })
      .join("");
  }

  function applySelectedMention(idx) {
    const item = state.mentionItems[idx];
    if (!item) return;
    const inp = $("chat-input");

    if (item.kind === "category" && item.insert_query) {
      inp.value = inp.value.replace(/@([^\s@]*)$/, `@${item.insert_query}`);
      queryMentionMenu(item.insert_query);
      inp.focus();
      return;
    }

    inp.value = inp.value.replace(/@([^\s@]*)$/, "");
    addContextChip({
      kind: item.kind,
      label: item.rel_path || item.label,
      value: item.value || item.label,
    });
    $("mention-popover").classList.add("hidden");
    state.mentionItems = [];
    inp.focus();
  }

  function updateSlashPopover(queryAfterSlash) {
    const q = queryAfterSlash.toLowerCase();
    state.slashItems = SLASH_COMMANDS.filter((s) => s.cmd.slice(1).trim().startsWith(q));
    state.slashIndex = 0;
    const pop = $("slash-popover");
    if (!state.slashItems.length) {
      pop.classList.add("hidden");
      return;
    }
    pop.classList.remove("hidden");
    $("mention-popover").classList.add("hidden");
    $("slash-list").innerHTML = state.slashItems
      .map(
        (s, idx) => `
        <div class="menu-opt ${idx === state.slashIndex ? "selected" : ""}" data-sidx="${idx}">
          <code>${esc(s.cmd)}</code>
          <span class="menu-opt-sub">${esc(s.desc)}</span>
        </div>
      `
      )
      .join("");
  }

  // ---- 划词引用 (Ctrl+L) ----
  function handleSelectionQuote() {
    const sel = window.getSelection();
    const txt = (sel ? sel.toString() : state.pendingSelectionText || "").trim();
    if (!txt) return;
    const preview = txt.length > 34 ? txt.slice(0, 34) + "…" : txt;
    addContextChip({ kind: "quote", label: preview, value: txt });
    $("selection-popup").classList.add("hidden");
    sel?.removeAllRanges();
    $("chat-input").focus();
  }

  // ---- 会话概览面板与变更统计 ----
  async function refreshWorkspaceReviewAndOverview() {
    const pid = state.activeProjectId || "standalone";
    try {
      state.reviewSummary = await api(`/api/review?project_id=${encodeURIComponent(pid)}`);
    } catch (_) {
      state.reviewSummary = { total_added: 0, total_deleted: 0, files: [], diff: "" };
    }
    renderOverviewPanel();
  }

  function kindLabelZh(kind) {
    const map = { plan: "方案", html: "网页", mermaid: "图表", svg: "矢量图", markdown: "文档" };
    return map[kind] || kind;
  }

  function renderOverviewPanel() {
    const isKw = state.settings.interface_layout === "knowledge-work";
    const ov = $("overview-panel");

    const hasOutput = state.artifacts.length > 0 || state.messages.length > 0;
    const shouldShow = state.overviewOpen && (!isKw || hasOutput);
    ov.classList.toggle("hidden", !shouldShow);
    $("toggle-overview-btn").classList.toggle("active", shouldShow);

    $("ov-review-stats").innerHTML = `<span class="diff-add-num">+${state.reviewSummary.total_added || 0}</span> <span class="diff-del-num">-${state.reviewSummary.total_deleted || 0}</span>`;

    const vis = state.settings.overview_sections || {};
    const blocks = [];

    if (vis.subagents !== false && !isKw) {
      const subs = [];
      state.messages.forEach((m) => {
        (m.steps || []).forEach((s) => {
          if (s.step_type === "subagent") subs.push(s);
        });
      });
      if (subs.length) {
        blocks.push(`
          <div>
            <div class="ov-sec-title">子代理 (${subs.length})</div>
            ${subs
              .map(
                (s) => `
              <div class="ov-item">
                <span class="ov-item-name">🤖 ${esc(s.role || "子代理")}</span>
                <span style="font-size:0.7rem;color:var(--success);">${s.state === "DONE" ? "已完成" : "运行中"}</span>
              </div>
            `
              )
              .join("")}
          </div>
        `);
      }
    }

    if (vis.artifacts !== false && state.artifacts.length) {
      blocks.push(`
        <div>
          <div class="ov-sec-title">生成产物 (${state.artifacts.length})</div>
          ${state.artifacts
            .slice(0, 8)
            .map(
              (a) => `
            <div class="ov-item" data-open-art="${esc(a.id)}">
              <span class="ov-item-name">${a.kind === "plan" ? "📋" : "🎨"} ${esc(a.title)}</span>
              <span class="muted-arrow">${esc(kindLabelZh(a.kind))}</span>
            </div>
          `
            )
            .join("")}
        </div>
      `);
    }

    if (vis.modified_files !== false && !isKw && (state.reviewSummary.files || []).length) {
      blocks.push(`
        <div>
          <div class="ov-sec-title">已修改文件</div>
          ${state.reviewSummary.files
            .map(
              (f) => `
            <div class="ov-item" data-open-diff="${esc(f.rel_path)}">
              <span class="ov-item-name">📝 ${esc(f.rel_path)}</span>
              <span class="diff-stat-pill"><span class="diff-add-num">+${f.added}</span> <span class="diff-del-num">-${f.deleted}</span></span>
            </div>
          `
            )
            .join("")}
        </div>
      `);
    }

    const convObj = state.allConversations.find((c) => c.id === state.activeConversationId);
    const uploads = (convObj && convObj.uploads) || [];
    if (vis.uploads !== false && uploads.length) {
      blocks.push(`
        <div>
          <div class="ov-sec-title">已上传文件</div>
          ${uploads
            .map(
              (fn) => `
            <div class="ov-item" data-open-file="${esc(fn)}">
              <span class="ov-item-name">📎 ${esc(fn)}</span>
            </div>
          `
            )
            .join("")}
        </div>
      `);
    }

    $("overview-sections").innerHTML =
      blocks.join("") ||
      `<div style="font-size:0.78rem;color:var(--text-muted);padding:12px 4px;">对话生成的实施方案、预览产物、子代理与文件变更会自动汇总在此处。</div>`;
  }

  // ---- 多标签页辅助侧边栏引擎 ----
  function syncSidePanelVisibility() {
    const pane = $("aux-side-panel");
    const open = state.sidePanelOpen && state.tabs.length > 0;
    pane.classList.toggle("hidden", !open);
    pane.classList.toggle("maximized", open && state.sidePanelMaximized);
    $("toggle-sidepanel-btn").classList.toggle("active", open);

    const badge = $("open-tabs-badge");
    badge.textContent = String(state.tabs.length);
    badge.classList.toggle("hidden", state.tabs.length === 0);

    const act = state.tabs.find((t) => t.id === state.activeTabId);
    if (open && act && act.type === "terminal" && act.fitAddon) {
      setTimeout(() => {
        try { act.fitAddon.fit(); } catch (_) {}
      }, 60);
    }
  }

  function openOrActivateTab(tabSpec) {
    state.sidePanelOpen = true;
    const existing = state.tabs.find((t) => t.id === tabSpec.id);
    if (existing) {
      state.activeTabId = existing.id;
      if (tabSpec.data) Object.assign(existing.data, tabSpec.data);
      if (tabSpec.refresh) mountTabContent(existing, true);
      renderTabBarAndSwitch();
      return existing;
    }

    const tab = Object.assign({ id: tabSpec.id, type: tabSpec.type, title: tabSpec.title, data: tabSpec.data || {} }, tabSpec);
    state.tabs.push(tab);
    state.activeTabId = tab.id;

    const paneEl = document.createElement("div");
    paneEl.className = "tab-pane";
    paneEl.id = `pane-${tab.id}`;
    $("aux-viewports").appendChild(paneEl);

    mountTabContent(tab, false);
    renderTabBarAndSwitch();
    return tab;
  }

  function closeTab(tabId) {
    const idx = state.tabs.findIndex((t) => t.id === tabId);
    if (idx === -1) return;
    const [removed] = state.tabs.splice(idx, 1);

    if (removed.termWs) {
      try { removed.termWs.close(); } catch (_) {}
    } else {
      state.closedTabs.push({ id: removed.id, type: removed.type, title: removed.title, data: removed.data });
    }

    const dom = document.getElementById(`pane-${removed.id}`);
    if (dom) dom.remove();

    if (state.activeTabId === tabId) {
      const fallback = state.tabs[Math.min(idx, state.tabs.length - 1)];
      state.activeTabId = fallback ? fallback.id : "";
    }
    if (!state.tabs.length) {
      state.sidePanelOpen = false;
      state.sidePanelMaximized = false;
    }
    renderTabBarAndSwitch();
  }

  function reopenLastClosedTab() {
    const last = state.closedTabs.pop();
    if (last) openOrActivateTab(last);
  }

  function renderTabBarAndSwitch() {
    $("aux-tabs").innerHTML = state.tabs
      .map((t) => {
        const cls = t.id === state.activeTabId ? "active" : "";
        return `
          <div class="aux-tab ${cls}" data-tid="${esc(t.id)}">
            <span>${esc(t.title)}</span>
            <button type="button" class="aux-tab-close" data-close-tid="${esc(t.id)}" title="关闭标签页 (Ctrl+W)">✕</button>
          </div>
        `;
      })
      .join("");

    state.tabs.forEach((t) => {
      const dom = document.getElementById(`pane-${t.id}`);
      if (dom) dom.classList.toggle("hidden", t.id !== state.activeTabId);
    });
    syncSidePanelVisibility();
  }

  // ---- 各类标签页内容挂载 ----
  async function mountTabContent(tab, isRefresh) {
    const pane = document.getElementById(`pane-${tab.id}`);
    if (!pane) return;

    if (tab.type === "review") {
      await refreshWorkspaceReviewAndOverview();
      const filterPath = tab.data.rel_path || "";
      let diffText = state.reviewSummary.diff || "";
      if (filterPath) {
        const res = await api("/api/files/diff", {
          method: "POST",
          body: JSON.stringify({ project_id: state.activeProjectId, rel_path: filterPath }),
        });
        diffText = res.diff || "";
      }
      pane.innerHTML = `
        <div class="pane-toolbar">
          <span>🔀 <strong>代码变更审查</strong> ${filterPath ? `(${esc(filterPath)})` : ""}</span>
          <div style="display:flex;gap:6px;">
            ${filterPath ? `<button class="mini-btn" id="rev-all-${tab.id}">查看全部文件</button>` : ""}
            <button class="mini-btn" id="rev-ref-${tab.id}">🔄 刷新</button>
          </div>
        </div>
        <div class="pane-scroll"><pre class="diff-pre">${formatDiffHtml(diffText)}</pre></div>
      `;
      pane.querySelector(`#rev-ref-${tab.id}`)?.addEventListener("click", () => mountTabContent(tab, true));
      pane.querySelector(`#rev-all-${tab.id}`)?.addEventListener("click", () => {
        tab.data.rel_path = "";
        mountTabContent(tab, true);
      });
      return;
    }

    if (tab.type === "files") {
      await renderFilesExplorerPane(tab, pane);
      return;
    }

    if (tab.type === "editor") {
      await renderFileEditorPane(tab, pane);
      return;
    }

    if (tab.type === "local_pc") {
      await renderLocalPcExplorerPane(tab, pane);
      return;
    }

    if (tab.type === "local_editor") {
      await renderLocalPcEditorPane(tab, pane);
      return;
    }

    if (tab.type === "artifact") {
      renderArtifactTabPane(tab, pane);
      return;
    }

    if (tab.type === "terminal" && !isRefresh) {
      mountTerminalTabPane(tab, pane);
    }
  }

  function formatDiffHtml(diffText) {
    if (!diffText || !diffText.trim()) {
      return `<span style="color:var(--text-muted);">当前工作区暂无未审阅的代码修改</span>`;
    }
    return diffText
      .split("\n")
      .map((line) => {
        if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@")) {
          return `<span class="diff-line-hdr">${esc(line)}</span>`;
        }
        if (line.startsWith("+")) return `<span class="diff-line-add">${esc(line)}</span>`;
        if (line.startsWith("-")) return `<span class="diff-line-del">${esc(line)}</span>`;
        return `<span>${esc(line)}</span>\n`;
      })
      .join("");
  }

  async function renderFilesExplorerPane(tab, pane) {
    const curDir = tab.data.dir || "";
    const pid = state.activeProjectId || "standalone";
    const data = await api(`/api/files/tree?project_id=${encodeURIComponent(pid)}&rel_path=${encodeURIComponent(curDir)}`);
    pane.innerHTML = `
      <div class="pane-toolbar">
        <div style="display:flex;gap:5px;align-items:center;">
          <button class="mini-btn" data-fup="1" title="上级目录" ${data.parent_path === null ? "disabled" : ""}>⬆️</button>
          <code style="font-size:0.78rem;">/${esc(data.current_path || "")}</code>
        </div>
        <div style="display:flex;gap:5px;">
          <button class="mini-btn" data-fnew="file">＋新建文件</button>
          <button class="mini-btn" data-fnew="dir">＋新建目录</button>
          <button class="mini-btn" data-fref="1" title="刷新">🔄</button>
        </div>
      </div>
      <div class="pane-scroll">
        ${
          data.entries.length
            ? data.entries
                .map(
                  (e) => `
              <div class="ov-item" data-entry-rel="${esc(e.rel_path)}" data-entry-type="${e.type}">
                <span class="ov-item-name">${e.type === "dir" ? "📁" : "📄"} ${esc(e.name)}</span>
                <div style="display:flex;gap:4px;align-items:center;">
                  ${e.type === "file" ? `<button class="mini-act" data-fdl="${esc(e.rel_path)}" title="下载文件">⬇️</button>` : ""}
                  <button class="mini-act" data-fdel="${esc(e.rel_path)}" title="删除">🗑️</button>
                </div>
              </div>
            `
                )
                .join("")
            : `<div style="color:var(--text-muted);font-size:0.82rem;padding:16px;">当前目录为空</div>`
        }
      </div>
    `;

    pane.querySelector("[data-fup]")?.addEventListener("click", () => {
      if (data.parent_path !== null) {
        tab.data.dir = data.parent_path;
        renderFilesExplorerPane(tab, pane);
      }
    });
    pane.querySelector("[data-fref]")?.addEventListener("click", () => renderFilesExplorerPane(tab, pane));
    pane.querySelectorAll("[data-fnew]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const kind = btn.dataset.fnew;
        const name = prompt(kind === "dir" ? "请输入新建文件夹名称：" : "请输入新建文件名称：");
        if (!name || !name.trim()) return;
        const rel = curDir ? `${curDir}/${name.trim()}` : name.trim();
        await api("/api/files/create", { method: "POST", body: JSON.stringify({ project_id: pid, rel_path: rel, kind }) });
        await renderFilesExplorerPane(tab, pane);
        if (kind === "file") openFileTab(rel);
      });
    });
    pane.querySelectorAll("[data-entry-rel]").forEach((row) => {
      row.addEventListener("click", (e) => {
        const dl = e.target.closest("[data-fdl]");
        if (dl) {
          e.stopPropagation();
          window.open(`/api/files/download?project_id=${encodeURIComponent(pid)}&rel_path=${encodeURIComponent(dl.dataset.fdl)}`, "_blank");
          return;
        }
        const del = e.target.closest("[data-fdel]");
        if (del) {
          e.stopPropagation();
          if (confirm(`确认删除 "${del.dataset.fdel}" 吗？`)) {
            api(`/api/files/delete?project_id=${encodeURIComponent(pid)}&rel_path=${encodeURIComponent(del.dataset.fdel)}`, { method: "DELETE" }).then(() =>
              renderFilesExplorerPane(tab, pane)
            );
          }
          return;
        }
        if (row.dataset.entryType === "dir") {
          tab.data.dir = row.dataset.entryRel;
          renderFilesExplorerPane(tab, pane);
        } else {
          openFileTab(row.dataset.entryRel);
        }
      });
    });
  }

  function openFileTab(relPath) {
    const safeId = "file-" + relPath.replace(/[^a-zA-Z0-9_-]/g, "_");
    openOrActivateTab({
      id: safeId,
      type: "editor",
      title: `📄 ${relPath.split("/").pop()}`,
      data: { rel_path: relPath },
    });
  }

  // ---- 本机电脑免上传文件浏览器与直连编辑器 (Local PC Bridge) ----
  function openLocalPcAction() {
    if (state.bridge && state.bridge.connected) {
      openOrActivateTab({
        id: "localpc-main",
        type: "local_pc",
        title: "💻 本机文件",
        data: { path: "" },
        refresh: true,
      });
    } else {
      openBridgeModal();
    }
  }

  async function renderLocalPcExplorerPane(tab, pane) {
    const curPath = tab.data.path || "";
    pane.innerHTML = `<div class="pane-scroll" style="color:var(--text-muted);font-size:0.82rem;">⏳ 正在读取本机目录…</div>`;
    try {
      const resp = await api("/api/bridge/rpc", {
        method: "POST",
        body: JSON.stringify({ method: "pc_list_dir", params: { path: curPath } }),
      });
      const data = resp.result || { current_path: "", entries: [] };
      const devName = state.bridge?.active_device?.device_name || "本地电脑";
      const roots = state.bridge?.active_device?.allowed_dirs || [];

      const computeParent = (p) => {
        if (!p) return null;
        const norm = p.replace(/[\\/]+$/, "");
        if (roots.some((r) => r.replace(/[\\/]+$/, "").toLowerCase() === norm.toLowerCase())) {
          return "";
        }
        const idx = Math.max(norm.lastIndexOf("/"), norm.lastIndexOf("\\"));
        return idx > 0 ? norm.slice(0, idx) : "";
      };
      const parentPath = computeParent(data.current_path);

      pane.innerHTML = `
        <div class="pane-toolbar">
          <div style="display:flex;gap:5px;align-items:center;min-width:0;">
            <button class="mini-btn" data-pcup="1" title="返回上级" ${parentPath === null ? "disabled" : ""}>⬆️</button>
            <code style="font-size:0.76rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(data.current_path || `💻 ${devName} 授权根目录`)}</code>
          </div>
          <div style="display:flex;gap:5px;">
            <button class="mini-btn" data-pcguide="1">📖 连接设置</button>
            <button class="mini-btn" data-pcref="1" title="刷新">🔄</button>
          </div>
        </div>
        <div class="pane-scroll">
          ${
            data.entries.length
              ? data.entries
                  .map(
                    (e) => `
                <div class="ov-item" data-pcentry="${esc(e.path)}" data-pctype="${esc(e.type)}">
                  <span class="ov-item-name">${e.type === "dir" ? "📁" : "📄"} ${esc(e.name)}</span>
                  <div style="display:flex;gap:4px;align-items:center;">
                    <button class="mini-act" data-pcquote="${esc(e.path)}" title="引用该本机路径到对话输入框">@ 引用</button>
                  </div>
                </div>
              `
                  )
                  .join("")
              : `<div style="color:var(--text-muted);font-size:0.82rem;padding:16px;">该本机目录为空</div>`
          }
        </div>
      `;

      pane.querySelector("[data-pcup]")?.addEventListener("click", () => {
        if (parentPath !== null) {
          tab.data.path = parentPath;
          renderLocalPcExplorerPane(tab, pane);
        }
      });
      pane.querySelector("[data-pcref]")?.addEventListener("click", () => renderLocalPcExplorerPane(tab, pane));
      pane.querySelector("[data-pcguide]")?.addEventListener("click", () => openBridgeModal());
      pane.querySelectorAll("[data-pcentry]").forEach((row) => {
        row.addEventListener("click", (ev) => {
          const qBtn = ev.target.closest("[data-pcquote]");
          if (qBtn) {
            ev.stopPropagation();
            const fullP = qBtn.dataset.pcquote;
            const shortName = fullP.split(/[\\/]/).pop() || fullP;
            addContextChip({ kind: "file", label: `💻 ${shortName}`, value: `本机电脑路径: ${fullP}` });
            return;
          }
          if (row.dataset.pctype === "dir") {
            tab.data.path = row.dataset.pcentry;
            renderLocalPcExplorerPane(tab, pane);
          } else {
            openLocalPcFileTab(row.dataset.pcentry);
          }
        });
      });
    } catch (err) {
      pane.innerHTML = `
        <div class="pane-scroll">
          <div class="alert-error">${esc(err.message)}</div>
          <button class="primary-btn" id="pc-err-guide-${tab.id}">打开本机连接向导</button>
        </div>
      `;
      pane.querySelector(`#pc-err-guide-${tab.id}`)?.addEventListener("click", () => openBridgeModal());
    }
  }

  function openLocalPcFileTab(fullLocalPath) {
    const safeId = "pcfile-" + fullLocalPath.replace(/[^a-zA-Z0-9_-]/g, "_").slice(-48);
    const shortName = fullLocalPath.split(/[\\/]/).pop() || fullLocalPath;
    openOrActivateTab({
      id: safeId,
      type: "local_editor",
      title: `💻 ${shortName}`,
      data: { path: fullLocalPath },
      refresh: true,
    });
  }

  async function renderLocalPcEditorPane(tab, pane) {
    const fullPath = tab.data.path;
    pane.innerHTML = `<div class="pane-scroll" style="color:var(--text-muted);font-size:0.82rem;">⏳ 正在从本机读取文件…</div>`;
    try {
      const resp = await api("/api/bridge/rpc", {
        method: "POST",
        body: JSON.stringify({ method: "pc_read_file", params: { path: fullPath } }),
      });
      const fdata = resp.result || {};
      pane.innerHTML = `
        <div class="pane-toolbar">
          <code style="font-size:0.75rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">💻 ${esc(fdata.path || fullPath)}</code>
          <div style="display:flex;gap:5px;">
            <button class="mini-btn" data-pced-quote="1">@ 引用到对话</button>
            <button class="primary-btn" style="padding:4px 10px;font-size:0.78rem;" data-pced-save="1">💾 直接保存回本机</button>
          </div>
        </div>
        <textarea class="code-editor" spellcheck="false"></textarea>
      `;
      const ta = pane.querySelector(".code-editor");
      ta.value = fdata.content || "";
      const saveBtn = pane.querySelector("[data-pced-save]");
      const doSavePc = async () => {
        saveBtn.textContent = "保存中…";
        await api("/api/bridge/rpc", {
          method: "POST",
          body: JSON.stringify({ method: "pc_write_file", params: { path: fullPath, content: ta.value } }),
        });
        saveBtn.textContent = "✅ 已写回本机";
        setTimeout(() => (saveBtn.textContent = "💾 直接保存回本机"), 1400);
      };
      saveBtn.addEventListener("click", doSavePc);
      ta.addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
          e.preventDefault();
          doSavePc();
        }
      });
      pane.querySelector("[data-pced-quote]").addEventListener("click", () => {
        const shortName = fullPath.split(/[\\/]/).pop() || fullPath;
        addContextChip({ kind: "file", label: `💻 ${shortName}`, value: `本机电脑路径: ${fullPath}` });
      });
    } catch (err) {
      pane.innerHTML = `<div class="pane-scroll"><div class="alert-error">${esc(err.message)}</div></div>`;
    }
  }

  async function renderFileEditorPane(tab, pane) {
    const pid = state.activeProjectId || "standalone";
    const rel = tab.data.rel_path;
    const fdata = await api(`/api/files/read?project_id=${encodeURIComponent(pid)}&rel_path=${encodeURIComponent(rel)}`);
    if (fdata.binary) {
      pane.innerHTML = `<div class="pane-scroll">二进制文件 (${esc(fdata.name)})，请直接下载查看。</div>`;
      return;
    }

    pane.innerHTML = `
      <div class="pane-toolbar">
        <code style="font-size:0.78rem;">${esc(fdata.rel_path)}</code>
        <div style="display:flex;gap:5px;">
          <button class="mini-btn" data-ed-quote="1" title="将该文件添加到输入框上下文">@ 引用文件</button>
          <button class="mini-btn" data-ed-diff="1">🔀 对比差异</button>
          <button class="primary-btn" style="padding:4px 10px;font-size:0.78rem;" data-ed-save="1">💾 保存</button>
        </div>
      </div>
      <textarea class="code-editor" spellcheck="false"></textarea>
      <div class="pane-scroll hidden" data-ed-diffview="1"></div>
    `;

    const ta = pane.querySelector(".code-editor");
    const dv = pane.querySelector("[data-ed-diffview]");
    ta.value = fdata.content;

    const doSave = async () => {
      await api("/api/files/write", {
        method: "POST",
        body: JSON.stringify({ project_id: pid, rel_path: rel, content: ta.value }),
      });
      await refreshWorkspaceReviewAndOverview();
    };

    pane.querySelector("[data-ed-save]").addEventListener("click", doSave);
    ta.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        doSave();
      }
    });
    pane.querySelector("[data-ed-quote]").addEventListener("click", () => {
      addContextChip({ kind: "file", label: rel, value: rel });
    });
    pane.querySelector("[data-ed-diff]").addEventListener("click", async () => {
      const showing = !dv.classList.contains("hidden");
      if (showing) {
        dv.classList.add("hidden");
        ta.classList.remove("hidden");
      } else {
        const res = await api("/api/files/diff", {
          method: "POST",
          body: JSON.stringify({ project_id: pid, rel_path: rel, proposed_content: ta.value }),
        });
        dv.innerHTML = `<pre class="diff-pre">${formatDiffHtml(res.diff)}</pre>`;
        ta.classList.add("hidden");
        dv.classList.remove("hidden");
      }
    });
  }

  function spawnNewTerminalTab() {
    state.termCounter += 1;
    const n = state.termCounter;
    openOrActivateTab({
      id: `term-${n}`,
      type: "terminal",
      title: `🖥️ 终端 ${n}`,
      data: { project_id: state.activeProjectId || "standalone" },
    });
  }

  function mountTerminalTabPane(tab, pane) {
    pane.innerHTML = `
      <div class="pane-toolbar">
        <div style="display:flex;gap:5px;">
          <button class="mini-btn" data-tcmd="agy&#10;">🚀 运行 agy 登录</button>
          <button class="mini-btn" data-tcmd="ls -la&#10;">📂 查看目录</button>
        </div>
        <div style="display:flex;gap:5px;">
          <button class="mini-btn" data-tquote="1">❝ 引用终端输出</button>
          <button class="mini-btn" data-tclear="1">🧹 清屏</button>
        </div>
      </div>
      <div class="xterm-box"></div>
    `;

    const box = pane.querySelector(".xterm-box");
    let recentBuf = "";

    if (window.Terminal) {
      const term = new window.Terminal({
        cursorBlink: true,
        fontSize: 13,
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
        theme: { background: "#070a12", foreground: "#e2e8f0" },
      });
      const fitAddon = window.FitAddon ? new window.FitAddon.FitAddon() : null;
      if (fitAddon) term.loadAddon(fitAddon);
      term.open(box);
      tab.termObj = term;
      tab.fitAddon = fitAddon;

      const ws = new WebSocket(wsUrl(`/ws/terminal?project_id=${encodeURIComponent(tab.data.project_id)}`));
      tab.termWs = ws;

      ws.onopen = () => {
        if (fitAddon) {
          try {
            fitAddon.fit();
            ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
          } catch (_) {}
        }
      };
      ws.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === "output") {
            term.write(msg.data);
            recentBuf = (recentBuf + msg.data).slice(-4000);
          }
        } catch (_) {}
      };
      term.onData((d) => {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "input", data: d }));
      });
    }

    pane.querySelectorAll("[data-tcmd]").forEach((b) => {
      b.addEventListener("click", () => {
        if (tab.termWs && tab.termWs.readyState === WebSocket.OPEN) {
          tab.termWs.send(JSON.stringify({ type: "input", data: b.dataset.tcmd }));
        }
      });
    });
    pane.querySelector("[data-tclear]")?.addEventListener("click", () => tab.termObj?.clear());
    pane.querySelector("[data-tquote]")?.addEventListener("click", () => {
      const clean = recentBuf.replace(/\x1b\[[0-9;]*[a-zA-Z]/g, "").trim();
      if (clean) addContextChip({ kind: "terminal", label: tab.title, value: clean });
    });
  }

  function openArtifactTab(artifactId) {
    const art = state.artifacts.find((a) => a.id === artifactId);
    if (!art) return;
    openOrActivateTab({
      id: `art-${art.id}`,
      type: "artifact",
      title: `${art.kind === "plan" ? "📋" : "🎨"} ${art.title}`,
      data: { artifact_id: art.id, mode: "preview" },
      refresh: true,
    });
  }

  function renderArtifactTabPane(tab, pane) {
    const art = state.artifacts.find((a) => a.id === tab.data.artifact_id);
    if (!art) {
      pane.innerHTML = `<div class="pane-scroll">未找到该预览产物</div>`;
      return;
    }
    const mode = tab.data.mode || "preview";
    const isPlan = art.kind === "plan";
    const comments = art.comments || [];

    pane.innerHTML = `
      <div class="pane-toolbar">
        <div style="display:flex;gap:5px;">
          <button class="mini-btn ${mode === "preview" ? "active" : ""}" data-amode="preview">👁️ 渲染预览</button>
          <button class="mini-btn ${mode === "code" ? "active" : ""}" data-amode="code">📝 查看源码</button>
          <button class="mini-btn" data-acomment="1">💬 批注 (${comments.length})</button>
        </div>
        <div style="display:flex;gap:6px;">
          ${isPlan ? `<button class="primary-btn" style="padding:4px 11px;font-size:0.78rem;" data-aproceed="1">批准执行 ▶</button>` : ""}
          <button class="mini-btn" data-adl="1" title="导出文件">⬇️ 导出</button>
        </div>
      </div>
      <div class="pane-scroll" style="${(art.kind === "html" || art.kind === "svg") && mode === "preview" ? "padding:0;overflow:hidden;" : ""}" data-astage="1"></div>
    `;

    const stage = pane.querySelector("[data-astage]");
    if (mode === "code") {
      stage.innerHTML = `<pre class="diff-pre">${esc(art.content)}</pre>`;
    } else if (art.kind === "html" || art.kind === "svg") {
      stage.innerHTML = `<iframe class="artifact-iframe" sandbox="allow-scripts" src="/api/artifacts/${encodeURIComponent(art.id)}/raw"></iframe>`;
    } else if (art.kind === "mermaid") {
      stage.innerHTML = `<div class="md-body"><div class="mermaid-block" data-mermaid="${encodeURIComponent(art.content)}"><pre>${esc(art.content)}</pre></div></div>`;
      hydrateMermaidIn(stage);
    } else {
      const commentsHtml = comments.length
        ? `<hr class="divider"/><h4>审阅批注记录</h4>` +
          comments.map((c) => `<div class="step-item" style="margin-bottom:6px;"><strong>💬 批注：</strong> ${esc(c.comment)}</div>`).join("")
        : "";
      stage.innerHTML = `<div class="md-body">${renderRichMarkdown(art.content)}${commentsHtml}</div>`;
      hydrateMermaidIn(stage);
    }

    pane.querySelectorAll("[data-amode]").forEach((b) => {
      b.addEventListener("click", () => {
        tab.data.mode = b.dataset.amode;
        renderArtifactTabPane(tab, pane);
      });
    });
    pane.querySelector("[data-acomment]")?.addEventListener("click", async () => {
      const text = prompt("请输入对该产物的审阅或修改意见（点击「批准执行」时将自动附带发送给 Agent）：");
      if (!text || !text.trim()) return;
      const res = await api(`/api/artifacts/${art.id}/comments`, {
        method: "POST",
        body: JSON.stringify({ quote: "", comment: text.trim() }),
      });
      Object.assign(art, res.artifact);
      renderArtifactTabPane(tab, pane);
    });
    pane.querySelector("[data-aproceed]")?.addEventListener("click", () => {
      const note = (art.comments || []).map((c) => `- ${c.comment}`).join("\n");
      const msg = note
        ? `我已审阅实施方案，请结合以下审阅批注开始执行：\n${note}`
        : `批准执行：我已确认「${art.title}」，请按此方案开始编码实施。`;
      dispatchPrompt(msg);
    });
    pane.querySelector("[data-adl]")?.addEventListener("click", () => {
      const ext = art.kind === "html" ? "html" : art.kind === "mermaid" ? "mmd" : "md";
      const blob = new Blob([art.content], { type: "text/plain;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `${art.title.replace(/\s+/g, "_")}.${ext}`;
      a.click();
    });
  }

  // ---- 流式对话 WebSocket 与消息队列 ----
  function ensureChatWebSocket() {
    if (state.chatWs && (state.chatWs.readyState === WebSocket.OPEN || state.chatWs.readyState === WebSocket.CONNECTING)) {
      return;
    }
    const ws = new WebSocket(wsUrl("/ws/chat"));
    state.chatWs = ws;
    ws.onmessage = (ev) => {
      try { handleStreamEvent(JSON.parse(ev.data)); } catch (_) {}
    };
    ws.onclose = () => {
      if (state.authenticated) setTimeout(ensureChatWebSocket, 2000);
    };
  }

  let liveTurn = null;

  function setStreamingState(flag) {
    state.isStreaming = flag;
    $("send-btn").textContent = flag && state.settings.queued_messages === "queue" ? "排队发送 ⏳" : "发送 ➤";
    $("abort-btn").classList.toggle("hidden", !flag);
  }

  async function dispatchPrompt(overrideText, forceImmediate = false) {
    const inp = $("chat-input");
    const prompt = (overrideText !== undefined ? overrideText : inp.value).trim();
    if (!prompt) return;

    const outgoingChips = overrideText !== undefined ? [] : state.chips.slice();
    if (overrideText === undefined) {
      inp.value = "";
      state.chips = [];
      renderContextChips();
      $("mention-popover").classList.add("hidden");
      $("slash-popover").classList.add("hidden");
    }

    if (state.isStreaming) {
      if (state.settings.queued_messages === "send-immediately" || forceImmediate) {
        if (state.activeConversationId) {
          await api(`/api/conversations/${state.activeConversationId}/abort`, { method: "POST" });
        }
        setStreamingState(false);
      } else {
        state.queuedPrompt = { prompt, chips: outgoingChips };
        $("queued-preview").textContent = prompt.slice(0, 48);
        $("queued-banner").classList.remove("hidden");
        return;
      }
    }

    const targetPid = $("composer-project-select").value || state.activeProjectId || "standalone";
    const isStandalone = targetPid === "standalone";
    const model = $("composer-model-select").value;
    const effort = $("composer-effort-select").value;
    const permission_mode = $("composer-preset-select").value;

    if (!state.activeConversationId) {
      const created = await api("/api/conversations", {
        method: "POST",
        body: JSON.stringify({
          project_id: isStandalone ? null : targetPid,
          standalone: isStandalone,
          title: "新建对话",
          model,
          effort,
          permission_mode,
        }),
      });
      state.activeConversationId = created.conversation.id;
      state.allConversations.unshift(created.conversation);
      renderSidebarTree();
    }

    $("home-welcome").classList.add("hidden");
    const uMsg = { id: "u-" + Date.now(), role: "user", content: prompt, chips: outgoingChips };
    state.messages.push(uMsg);
    $("messages-list").insertAdjacentHTML("beforeend", buildMessageItemHtml(uMsg));
    scrollToBottom();

    setStreamingState(true);
    ensureChatWebSocket();

    const payload = JSON.stringify({
      action: "send",
      conversation_id: state.activeConversationId,
      prompt,
      chips: outgoingChips,
      model,
      effort,
      permission_mode,
    });

    if (state.chatWs.readyState === WebSocket.OPEN) {
      state.chatWs.send(payload);
    } else {
      state.chatWs.addEventListener("open", () => state.chatWs.send(payload), { once: true });
    }
  }

  function handleStreamEvent(ev) {
    if (ev.type === "conversation_updated" && ev.conversation) {
      const i = state.allConversations.findIndex((c) => c.id === ev.conversation.id);
      if (i >= 0) state.allConversations[i] = ev.conversation;
      else state.allConversations.unshift(ev.conversation);
      $("active-conv-title").textContent = displayConvTitle(ev.conversation.title);
      renderSidebarTree();
      return;
    }

    if (ev.type === "turn_start") {
      liveTurn = {
        id: ev.message_id,
        conversation_id: state.activeConversationId,
        role: "assistant",
        content: "",
        thoughts: [],
        steps: [],
        usage: {},
        status: "streaming",
      };
      state.messages.push(liveTurn);
      $("messages-list").insertAdjacentHTML("beforeend", buildMessageItemHtml(liveTurn));
      scrollToBottom();
      return;
    }

    if (!liveTurn) return;

    if (ev.type === "thought") {
      liveTurn.thoughts.push(ev.delta);
      rerenderLiveMessage();
      return;
    }

    if (ev.type === "step" && ev.step) {
      const idx = liveTurn.steps.findIndex((s) => s.step_index === ev.step.step_index);
      if (idx >= 0) Object.assign(liveTurn.steps[idx], ev.step);
      else liveTurn.steps.push(ev.step);
      rerenderLiveMessage();
      renderOverviewPanel();
      return;
    }

    if (ev.type === "text_delta") {
      liveTurn.content += ev.delta;
      rerenderLiveMessage();
      return;
    }

    if (ev.type === "usage") {
      liveTurn.usage = ev.usage || {};
      return;
    }

    if (ev.type === "artifact_created" && ev.artifact) {
      state.artifacts.unshift(ev.artifact);
      renderOverviewPanel();
      openArtifactTab(ev.artifact.id);
      return;
    }

    if (ev.type === "turn_end") {
      liveTurn.status = ev.status || "done";
      liveTurn.duration_seconds = ev.duration_seconds || 0;
      if (ev.usage && Object.keys(ev.usage).length) liveTurn.usage = ev.usage;
      rerenderLiveMessage(true);
      liveTurn = null;
      setStreamingState(false);
      refreshWorkspaceReviewAndOverview();
      api("/api/system/quota?refresh=true")
        .then((q) => {
          state.quota = q;
          applyAuthAndQuotaUI();
        })
        .catch(() => {});

      if (state.queuedPrompt) {
        const next = state.queuedPrompt;
        state.queuedPrompt = null;
        $("queued-banner").classList.add("hidden");
        state.chips = next.chips || [];
        dispatchPrompt(next.prompt);
      }
    }
  }

  function rerenderLiveMessage(hydrateMermaid = false) {
    if (!liveTurn) return;
    const row = document.getElementById(`msg-${liveTurn.id}`);
    if (row) {
      row.outerHTML = buildMessageItemHtml(liveTurn);
      if (hydrateMermaid) {
        hydrateMermaidIn(document.getElementById(`msg-${liveTurn.id}`));
      }
    }
    scrollToBottom();
  }

  // ---- 视图 B：定时任务面板 ----
  async function loadSchedulesView() {
    const data = await api("/api/schedules");
    const items = data.schedules || [];
    const el = $("schedules-list");
    if (!items.length) {
      el.innerHTML = `<div class="info-card"><h4>暂无定时自动化任务</h4><p class="hint-text">点击右上角「＋ 新建定时任务」创建周期执行的后台 Agent 任务。</p></div>`;
      return;
    }
    el.innerHTML = items
      .map(
        (s) => `
        <div class="info-card">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <h4>⏰ ${esc(s.name)}</h4>
            <span class="scope-chip">${s.enabled ? "运行中" : "已暂停"}</span>
          </div>
          <p class="hint-text">所属项目: ${esc(displayProjName(s.project_name))} · 每 ${s.interval_minutes} 分钟执行一次</p>
          <pre class="step-out-pre">${esc(s.prompt)}</pre>
          <div class="row-end">
            ${s.last_conversation_id ? `<button class="mini-btn" data-sched-open="${esc(s.last_conversation_id)}">查看上次结果</button>` : ""}
            <button class="mini-btn" data-sched-run="${esc(s.id)}">▶ 立即执行</button>
            <button class="mini-btn" data-sched-toggle="${esc(s.id)}" data-en="${s.enabled ? "0" : "1"}">${s.enabled ? "暂停" : "启用"}</button>
            <button class="mini-btn" data-sched-del="${esc(s.id)}" title="删除">🗑️</button>
          </div>
        </div>
      `
      )
      .join("");
  }

  // ---- 视图 C：扩展与定制中心 ----
  function scopeLabelZh(scope) {
    const map = { workspace: "当前项目", global: "全局配置", builtin: "官方内置" };
    return map[scope] || scope;
  }

  async function loadCustomizationsView() {
    const pid = state.activeProjectId === "standalone" ? "" : state.activeProjectId;
    const data = await api(`/api/customizations?project_id=${encodeURIComponent(pid)}`);
    const isKw = state.settings.interface_layout === "knowledge-work";

    const buildGrid = (title, list, renderFn) => `
      <div>
        <h4>${title} (${list.length})</h4>
        <div class="cards-grid">
          ${list.length ? list.map(renderFn).join("") : `<div class="hint-text">暂未检测到相关配置</div>`}
        </div>
      </div>
    `;

    let html = buildGrid("🔌 已安装插件 (Plugins)", data.plugins || [], (p) => `
      <div class="info-card">
        <h4>${esc(p.name)} <span class="scope-chip">${esc(scopeLabelZh(p.scope))}</span></h4>
        <p class="hint-text">${esc(p.description || p.path)}</p>
      </div>
    `);

    if (!isKw) {
      html += buildGrid("⚡ 技能与规则 (Skills & Rules)", [...(data.skills || []), ...(data.rules || [])], (item) => `
        <div class="info-card">
          <h4>${esc(item.name)} <span class="scope-chip">${esc(scopeLabelZh(item.scope))}</span></h4>
          <p class="hint-text">${esc(item.description || item.preview || item.path)}</p>
        </div>
      `);
      html += buildGrid("🌐 MCP 服务节点", data.mcp_servers || [], (m) => `
        <div class="info-card">
          <h4>${esc(m.name)} <span class="scope-chip">${esc(m.transport)}</span></h4>
          <p class="hint-text"><code>${esc(m.endpoint)}</code></p>
        </div>
      `);
    }

    $("customizations-container").innerHTML = html;
  }

  // ---- 命令面板 (Ctrl+K) ----
  async function openCommandPalette() {
    $("palette-modal").classList.remove("hidden");
    const inp = $("palette-input");
    inp.value = "";
    inp.focus();
    await renderPaletteResults("");
  }

  async function renderPaletteResults(q) {
    const clean = q.trim().toLowerCase();
    const commands = [
      { label: "＋ 新建项目对话", sub: "在当前项目下开启新对话", act: () => startBlankConversation(state.activeProjectId) },
      { label: "✨ 新建独立临时对话", sub: "不绑定具体项目目录", act: () => startBlankConversation("standalone") },
      { label: "📊 查看模型剩余额度与重置时间", sub: "Gemini / Claude 5小时与周额度监控", act: () => openQuotaModal(true) },
      { label: "💻 本地电脑免上传文件直连 & 桌面同步", sub: "浏览读写本机目录或查看连接命令", act: () => openLocalPcAction() },
      { label: "🖥️ 打开新终端标签页", sub: "Ctrl+Shift+B", act: () => spawnNewTerminalTab() },
      { label: "🔀 打开代码变更审查 (Review)", sub: "查看工作区 Unified Diff", act: () => openOrActivateTab({ id: "review-main", type: "review", title: "🔀 变更审查", refresh: true }) },
      { label: "🌗 切换「软件工程模式 / 知识协作模式」", sub: "切换界面布局密度", act: () => toggleLayoutQuick() },
      { label: "⚙️ 打开设置中心", sub: "Ctrl+,", act: () => openSettingsModal("general") },
    ].filter((c) => !clean || c.label.toLowerCase().includes(clean) || c.sub.toLowerCase().includes(clean));

    const convMatches = state.allConversations
      .filter((c) => !clean || displayConvTitle(c.title).toLowerCase().includes(clean))
      .slice(0, 8)
      .map((c) => ({
        label: `💬 ${displayConvTitle(c.title)}`,
        sub: displayProjName(c.project_name),
        act: () => selectConversation(c.id),
      }));

    const combined = [...commands, ...convMatches];
    const box = $("palette-results");
    box.innerHTML = combined
      .map(
        (item, idx) => `
        <div class="menu-opt" data-pidx="${idx}">
          <span>${esc(item.label)}</span>
          <span class="menu-opt-sub">${esc(item.sub)}</span>
        </div>
      `
      )
      .join("");

    box.querySelectorAll("[data-pidx]").forEach((el) => {
      el.addEventListener("click", () => {
        const item = combined[Number(el.dataset.pidx)];
        $("palette-modal").classList.add("hidden");
        item?.act();
      });
    });
  }

  // ---- 设置中心弹窗 ----
  async function openSettingsModal(initialTab = "general", targetProjectId = "") {
    await refreshSystemAndSettings();
    switchSettingsTab(initialTab);

    document.querySelectorAll('input[name="iface_layout"]').forEach((r) => {
      r.checked = r.value === state.settings.interface_layout;
    });
    $("set-queued-mode").value = state.settings.queued_messages || "queue";
    $("set-verbosity").value = state.settings.verbosity || "high";

    $("set-global-preset").value = state.settings.global_permission_preset || "auto";
    $("set-sandbox-toggle").checked = state.settings.sandbox_enabled !== false;
    $("set-nonws-select").value = state.settings.non_workspace_access || "deny";
    const rules = state.settings.permission_rules || {};
    $("set-rules-allow").value = (rules.allow || []).join("\n");
    $("set-rules-ask").value = (rules.ask || []).join("\n");
    $("set-rules-deny").value = (rules.deny || []).join("\n");

    const rt = state.runtime || {};
    const engMap = { "agy-cli": "官方 agy CLI", "gemini-rest": "Gemini API 直连", "agy-sdk": "Python SDK", onboarding: "演示引导模式 (待配置)" };
    $("settings-runtime-summary").textContent =
      `当前引擎: ${engMap[rt.active_engine] || rt.active_engine} | agy 路径: ${rt.agy_installed ? rt.agy_bin : "未检测到"} | API 密钥: ${rt.has_api_key ? "已配置" : "未配置"}`;
    const isApiKey = (rt.auth_mode || "oauth") === "api_key";
    $("auth-mode-select").value = isApiKey ? "api_key" : "oauth";
    $("apikey-fields").classList.toggle("hidden", !isApiKey);
    $("oauth-wizard-box").classList.toggle("hidden", isApiKey);
    $("gemini-key-input").value = rt.has_api_key ? "********" : "";
    $("gemini-baseurl-input").value = rt.base_url || "";

    const pid = targetProjectId || (state.activeProjectId !== "standalone" ? state.activeProjectId : state.projects[0]?.id);
    if (pid) {
      $("set-proj-selector").value = pid;
      fillProjectSettingsForm(pid);
    }

    $("settings-toast").classList.add("hidden");
    $("settings-modal").classList.remove("hidden");
  }

  function fillProjectSettingsForm(pid) {
    const p = state.projects.find((x) => x.id === pid);
    if (!p) return;
    $("set-proj-path").value = p.path || "";
    $("set-proj-preset").value = p.permission_mode || "inherit";
    $("set-proj-sandbox").value = p.sandbox_mode || "inherit";
  }

  function switchSettingsTab(tabName) {
    document.querySelectorAll(".settings-tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.stab === tabName);
    });
    ["general", "permissions", "account", "project", "shortcuts"].forEach((t) => {
      $(`stab-${t}`).classList.toggle("hidden", t !== tabName);
    });
  }

  async function toggleLayoutQuick() {
    const next = state.settings.interface_layout === "software-engineering" ? "knowledge-work" : "software-engineering";
    const res = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ interface_layout: next }) });
    state.settings = res.settings;
    applyInterfaceLayout(next);
    renderMessagesList();
  }

  function showSettingsToast(msg) {
    const el = $("settings-toast");
    el.textContent = msg;
    el.classList.remove("hidden");
  }

  // ---- 模型额度实时监控弹窗 ----
  function formatResetCountdown(isoStr) {
    if (!isoStr) return "";
    const resetMs = Date.parse(isoStr);
    if (Number.isNaN(resetMs)) return "";
    const diffMin = Math.round((resetMs - Date.now()) / 60000);
    const dt = new Date(resetMs);
    const pad = (n) => String(n).padStart(2, "0");
    const clock = `${pad(dt.getMonth() + 1)}/${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
    if (diffMin <= 0) return `即将重置 (${clock})`;
    if (diffMin < 60) return `${diffMin} 分钟后重置 (${clock})`;
    const hrs = Math.floor(diffMin / 60);
    const mins = diffMin % 60;
    if (hrs < 24) return `${hrs} 小时 ${mins} 分后重置 (${clock})`;
    const days = Math.floor(hrs / 24);
    const remHrs = hrs % 24;
    return `${days} 天 ${remHrs} 小时后重置 (${clock})`;
  }

  async function openQuotaModal(forceRefresh = false) {
    $("quota-modal").classList.remove("hidden");
    renderQuotaModal();
    if (forceRefresh || !state.quota) {
      const btn = $("quota-refresh-btn");
      if (btn) btn.textContent = "⏳ 刷新中…";
      try {
        state.quota = await api("/api/system/quota?refresh=true");
        applyAuthAndQuotaUI();
        renderQuotaModal();
      } finally {
        if (btn) btn.textContent = "🔄 刷新实时额度";
      }
    }
  }

  function renderQuotaModal() {
    const q = state.quota || {};
    const banner = $("quota-account-banner");
    const wrap = $("quota-cards-wrap");
    const acct = q.account_state || "signed_out";

    if (acct === "signed_in") {
      banner.innerHTML = `
        <span>🟢 <strong>Google 反重力账号已登录</strong>（所有已登录网页的手机/电脑共享此额度）</span>
        <button type="button" class="mini-btn" id="qm-switch-acct">账号设置</button>
      `;
    } else if (acct === "api_key") {
      banner.innerHTML = `
        <span>🔑 <strong>当前使用 Gemini API Key 直连模式</strong>（按 Google AI Studio 配额计费）</span>
        <button type="button" class="mini-btn" id="qm-switch-acct">切换模式</button>
      `;
    } else if (acct === "signed_out") {
      banner.innerHTML = `
        <span style="color:#fcd34d;">⚠️ <strong>尚未登录 Google 反重力账号</strong> — 绑定后即可查看实时额度并开始对话</span>
        <button type="button" class="primary-btn" style="padding:5px 11px;font-size:0.78rem;" id="qm-bind-now">🔗 立即绑定账号</button>
      `;
    } else {
      banner.innerHTML = `<span>⚪ 服务器未检测到 <code>agy</code> CLI，请先安装或配置 API Key。</span>`;
    }

    banner.querySelector("#qm-switch-acct")?.addEventListener("click", () => {
      $("quota-modal").classList.add("hidden");
      openSettingsModal("account");
    });
    banner.querySelector("#qm-bind-now")?.addEventListener("click", () => {
      $("quota-modal").classList.add("hidden");
      openSettingsModal("account");
    });

    const quotas = q.quotas || [];
    if (!quotas.length) {
      wrap.innerHTML =
        acct === "signed_in"
          ? `<div class="quota-group-card"><div class="hint-text">暂未读取到细分模型额度数据，请点击右上角「🔄 刷新实时额度」重试。</div></div>`
          : `<div class="quota-group-card"><div class="hint-text">完成 Google OAuth 账号登录后，此处将实时展示 Gemini 系列与 Claude / GPT 模型的 5 小时窗口及每周剩余百分比与重置倒计时。</div></div>`;
    } else {
      const grouped = {};
      quotas.forEach((item) => {
        if (!grouped[item.group]) grouped[item.group] = [];
        grouped[item.group].push(item);
      });
      wrap.innerHTML = Object.entries(grouped)
        .map(([grpName, rows]) => {
          const rowsHtml = rows
            .map((r) => {
              const pct = Math.max(0, Math.min(100, Number(r.percent) || 0));
              const tier = pct >= 50 ? "high" : pct >= 20 ? "mid" : "low";
              const resetNote = formatResetCountdown(r.reset_at);
              return `
                <div class="quota-row">
                  <div class="quota-row-hdr">
                    <span>${esc(r.window)}</span>
                    <span class="quota-pct ${tier}">${pct}%</span>
                  </div>
                  <div class="quota-bar-track">
                    <div class="quota-bar-fill ${tier}" style="width:${pct}%;"></div>
                  </div>
                  ${resetNote ? `<div class="quota-reset-note">⏱ ${esc(resetNote)}</div>` : ""}
                </div>
              `;
            })
            .join("");
          return `<div class="quota-group-card"><div class="quota-group-title">🤖 ${esc(grpName)}</div>${rowsHtml}</div>`;
        })
        .join("");
    }

    $("quota-credits-label").textContent =
      q.credits_remaining !== null && q.credits_remaining !== undefined
        ? `AI 附加点数 (Credits): ${q.credits_remaining}`
        : "AI 附加点数: --";
    $("quota-checked-at").textContent = `最后更新: ${q.checked_at || "--"}`;
  }

  // ---- 本地电脑免上传直连与桌面同步向导弹窗 ----
  async function openBridgeModal() {
    $("bridge-modal").classList.remove("hidden");
    try {
      state.bridge = await api("/api/bridge/status");
      applyBridgeStatusUI();
    } catch (_) {}
    renderBridgeModal();
  }

  function renderBridgeModal() {
    const br = state.bridge || { connected: false };
    const card = $("bridge-status-card");
    const browseBtn = $("bridge-browse-btn");
    const srv = window.location.origin;
    $("bridge-cmd-pre").textContent = `python local_bridge.py --server ${srv} --allow-dir "D:\\你的本地目录"`;

    card.classList.remove("ok", "warn");
    if (br.connected && br.active_device) {
      const d = br.active_device;
      card.classList.add("ok");
      card.innerHTML = `
        <div>
          <strong>🟢 本机已在线：${esc(d.device_name)} (${esc(d.os_info)})</strong>
          <p class="hint-text" style="margin:3px 0 0;">已授权读写目录：<code>${esc((d.allowed_dirs || []).join(" , "))}</code></p>
        </div>
      `;
      browseBtn.classList.remove("hidden");
    } else {
      card.classList.add("warn");
      card.innerHTML = `
        <div>
          <strong>⚪ 当前尚未检测到本机桥接器在线</strong>
          <p class="hint-text" style="margin:3px 0 0;">在你的 Windows / Mac 电脑双击运行 <code>启动本机连接器.bat</code> 或执行下方命令即可秒连。</p>
        </div>
      `;
      browseBtn.classList.add("hidden");
    }
  }

  function closeMobileSidebar() {
    $("sidebar").classList.remove("open");
    $("sidebar-backdrop").classList.add("hidden");
  }

  // ---- 事件与全局快捷键绑定 ----
  function bindEvents() {
    if (window.mermaid) window.mermaid.initialize({ startOnLoad: false, theme: "dark" });

    const savedTheme = localStorage.getItem("agyweb_theme") || "dark";
    document.documentElement.setAttribute("data-theme", savedTheme);
    $("theme-toggle-btn").textContent = savedTheme === "dark" ? "🌙" : "☀️";
    $("theme-toggle-btn").addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("agyweb_theme", next);
      $("theme-toggle-btn").textContent = next === "dark" ? "🌙" : "☀️";
    });

    $("toggle-pw-btn").addEventListener("click", () => {
      const inp = $("login-password");
      inp.type = inp.type === "password" ? "text" : "password";
    });
    $("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("login-error").classList.add("hidden");
      try {
        await api("/api/auth/login", { method: "POST", body: JSON.stringify({ password: $("login-password").value }) });
        $("login-password").value = "";
        await showWorkbenchView();
      } catch (err) {
        $("login-error").textContent = err.message;
        $("login-error").classList.remove("hidden");
      }
    });
    $("logout-btn").addEventListener("click", async () => {
      await api("/api/auth/logout", { method: "POST" });
      showLoginView();
    });

    $("mobile-menu-btn").addEventListener("click", () => {
      $("sidebar").classList.add("open");
      $("sidebar-backdrop").classList.remove("hidden");
    });
    document.querySelectorAll(".surface-menu-trigger").forEach((b) =>
      b.addEventListener("click", () => {
        $("sidebar").classList.add("open");
        $("sidebar-backdrop").classList.remove("hidden");
      })
    );
    $("sidebar-backdrop").addEventListener("click", closeMobileSidebar);

    document.querySelectorAll(".nav-pill").forEach((b) => {
      b.addEventListener("click", () => switchSurface(b.dataset.surface));
    });

    $("open-palette-btn").addEventListener("click", openCommandPalette);
    $("new-conv-top-btn").addEventListener("click", () => startBlankConversation(state.activeProjectId));
    $("new-standalone-btn").addEventListener("click", () => startBlankConversation("standalone"));

    $("new-project-btn").addEventListener("click", () => {
      $("project-modal").classList.remove("hidden");
      $("proj-name-input").focus();
    });

    $("project-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const res = await api("/api/projects", {
        method: "POST",
        body: JSON.stringify({
          name: $("proj-name-input").value,
          path: $("proj-path-input").value || null,
          description: $("proj-desc-input").value,
        }),
      });
      $("proj-name-input").value = "";
      $("proj-path-input").value = "";
      $("proj-desc-input").value = "";
      $("project-modal").classList.add("hidden");
      state.activeProjectId = res.project.id;
      await loadSidebarData();
    });

    $("sidebar-tree-wrap").addEventListener("click", async (e) => {
      const newInProj = e.target.closest("[data-proj-new-conv]");
      if (newInProj) {
        e.stopPropagation();
        startBlankConversation(newInProj.dataset.projNewConv);
        return;
      }
      const projSet = e.target.closest("[data-proj-settings]");
      if (projSet) {
        e.stopPropagation();
        openSettingsModal("project", projSet.dataset.projSettings);
        return;
      }
      const toggleProj = e.target.closest("[data-toggle-proj]");
      if (toggleProj) {
        const pid = toggleProj.dataset.toggleProj;
        state.collapsedProjects[pid] = !state.collapsedProjects[pid];
        renderSidebarTree();
        return;
      }

      const cAct = e.target.closest("[data-cact]");
      if (cAct) {
        e.stopPropagation();
        const cid = cAct.dataset.cid;
        const act = cAct.dataset.cact;
        const conv = state.allConversations.find((c) => c.id === cid);
        if (!conv) return;
        if (act === "pin") {
          await api(`/api/conversations/${cid}`, { method: "PATCH", body: JSON.stringify({ pinned: conv.pinned ? 0 : 1 }) });
          await loadSidebarData();
        } else if (act === "rename") {
          const t = prompt("重命名对话：", displayConvTitle(conv.title));
          if (t && t.trim()) {
            await api(`/api/conversations/${cid}`, { method: "PATCH", body: JSON.stringify({ title: t.trim() }) });
            await loadSidebarData();
          }
        } else if (act === "delete") {
          if (confirm(`确认删除对话「${displayConvTitle(conv.title)}」吗？`)) {
            await api(`/api/conversations/${cid}`, { method: "DELETE" });
            if (state.activeConversationId === cid) state.activeConversationId = "";
            await loadSidebarData();
          }
        }
        return;
      }

      const cNode = e.target.closest(".conv-node");
      if (cNode && cNode.dataset.cid) {
        await selectConversation(cNode.dataset.cid);
      }
    });

    $("layout-mode-badge").addEventListener("click", toggleLayoutQuick);
    $("quota-btn").addEventListener("click", () => openQuotaModal(false));
    $("quota-refresh-btn").addEventListener("click", () => openQuotaModal(true));
    $("bridge-status-btn").addEventListener("click", () => openLocalPcAction());
    $("bridge-copy-cmd-btn").addEventListener("click", () => {
      navigator.clipboard?.writeText($("bridge-cmd-pre").textContent || "");
      const b = $("bridge-copy-cmd-btn");
      b.textContent = "已复制 ✓";
      setTimeout(() => (b.textContent = "📋 复制命令"), 1200);
    });
    $("bridge-check-btn").addEventListener("click", async () => {
      const btn = $("bridge-check-btn");
      btn.textContent = "⏳ 检测中…";
      try {
        state.bridge = await api("/api/bridge/status");
        applyBridgeStatusUI();
        renderBridgeModal();
        if (state.bridge.connected) {
          await loadSidebarData();
        }
      } finally {
        btn.textContent = "🔄 检测本机连接状态";
      }
    });
    $("bridge-browse-btn").addEventListener("click", () => {
      $("bridge-modal").classList.add("hidden");
      openOrActivateTab({ id: "localpc-main", type: "local_pc", title: "💻 本机文件", data: { path: "" }, refresh: true });
    });

    $("toggle-overview-btn").addEventListener("click", () => {
      state.overviewOpen = !state.overviewOpen;
      renderOverviewPanel();
    });
    $("overview-close-btn").addEventListener("click", () => {
      state.overviewOpen = false;
      renderOverviewPanel();
    });
    $("toggle-sidepanel-btn").addEventListener("click", () => {
      if (!state.tabs.length) {
        openOrActivateTab({ id: "files-main", type: "files", title: "📂 项目文件", data: { dir: "" } });
      } else {
        state.sidePanelOpen = !state.sidePanelOpen;
        syncSidePanelVisibility();
      }
    });

    $("overview-customize-btn").addEventListener("click", (e) => {
      e.stopPropagation();
      $("overview-customize-menu").classList.toggle("hidden");
    });
    document.querySelectorAll("[data-ov-sec]").forEach((cb) => {
      cb.addEventListener("change", async () => {
        const nextSecs = Object.assign({}, state.settings.overview_sections);
        nextSecs[cb.dataset.ovSec] = cb.checked;
        const res = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ overview_sections: nextSecs }) });
        state.settings = res.settings;
        renderOverviewPanel();
      });
    });

    $("ov-open-review").addEventListener("click", () => {
      openOrActivateTab({ id: "review-main", type: "review", title: "🔀 变更审查", data: { rel_path: "" }, refresh: true });
    });
    $("ov-open-files").addEventListener("click", () => {
      openOrActivateTab({ id: "files-main", type: "files", title: "📂 项目文件", data: { dir: "" }, refresh: true });
    });
    $("ov-open-localpc").addEventListener("click", () => openLocalPcAction());
    $("ov-open-terminal").addEventListener("click", spawnNewTerminalTab);
    $("ov-open-plugins").addEventListener("click", () => switchSurface("customizations"));

    $("aux-tabs").addEventListener("click", (e) => {
      const closeBtn = e.target.closest("[data-close-tid]");
      if (closeBtn) {
        e.stopPropagation();
        closeTab(closeBtn.dataset.closeTid);
        return;
      }
      const tabEl = e.target.closest("[data-tid]");
      if (tabEl) {
        state.activeTabId = tabEl.dataset.tid;
        renderTabBarAndSwitch();
      }
    });
    $("aux-new-term-btn").addEventListener("click", spawnNewTerminalTab);
    $("aux-maximize-btn").addEventListener("click", () => {
      state.sidePanelMaximized = !state.sidePanelMaximized;
      syncSidePanelVisibility();
    });
    $("aux-close-pane-btn").addEventListener("click", () => {
      state.sidePanelOpen = false;
      state.sidePanelMaximized = false;
      syncSidePanelVisibility();
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".dropdown-wrap")) {
        $("overview-customize-menu")?.classList.add("hidden");
      }

      const starter = e.target.closest(".starter-card");
      if (starter) {
        if (starter.dataset.action === "open-terminal") spawnNewTerminalTab();
        else if (starter.dataset.prompt) dispatchPrompt(starter.dataset.prompt);
        return;
      }

      const openArt = e.target.closest("[data-open-art]");
      if (openArt) {
        openArtifactTab(openArt.dataset.openArt);
        return;
      }

      const proceedArt = e.target.closest("[data-proceed-art]");
      if (proceedArt) {
        const art = state.artifacts.find((a) => a.id === proceedArt.dataset.proceedArt);
        dispatchPrompt(`批准执行：请按照已确认的「${art ? art.title : "实施方案"}」开始实施。`);
        return;
      }

      const openDiff = e.target.closest("[data-open-diff]");
      if (openDiff) {
        openOrActivateTab({
          id: "review-main",
          type: "review",
          title: "🔀 变更审查",
          data: { rel_path: openDiff.dataset.openDiff },
          refresh: true,
        });
        return;
      }

      const openFile = e.target.closest("[data-open-file]");
      if (openFile) {
        openFileTab(openFile.dataset.openFile);
        return;
      }

      const rmChip = e.target.closest("[data-rm-chip]");
      if (rmChip) {
        state.chips = state.chips.filter((c) => c.id !== rmChip.dataset.rmChip);
        renderContextChips();
        return;
      }

      const copyBtn = e.target.closest(".copy-btn");
      if (copyBtn) {
        navigator.clipboard?.writeText(decodeURIComponent(copyBtn.dataset.raw || ""));
        const prev = copyBtn.textContent;
        copyBtn.textContent = "已复制 ✓";
        setTimeout(() => (copyBtn.textContent = prev), 1200);
      }
    });

    document.addEventListener("mouseup", (ev) => {
      if (ev.target.closest("#selection-popup")) return;
      const sel = window.getSelection();
      const text = sel ? sel.toString().trim() : "";
      const inQuotable = ev.target.closest("#messages-list, #aux-viewports");
      if (text.length >= 3 && inQuotable) {
        state.pendingSelectionText = text;
        const rect = sel.getRangeAt(0).getBoundingClientRect();
        const pop = $("selection-popup");
        pop.style.top = `${Math.max(8, rect.top - 38)}px`;
        pop.style.left = `${Math.min(window.innerWidth - 170, Math.max(8, rect.left))}px`;
        pop.classList.remove("hidden");
      } else {
        $("selection-popup").classList.add("hidden");
      }
    });
    $("sel-quote-btn").addEventListener("click", handleSelectionQuote);

    const chatInp = $("chat-input");
    chatInp.addEventListener("input", () => {
      const val = chatInp.value;
      const atMatch = val.match(/(?:^|\s)@([^\s@]*)$/);
      if (atMatch) {
        queryMentionMenu(atMatch[1]);
        return;
      }
      $("mention-popover").classList.add("hidden");

      if (val.startsWith("/") && !val.includes("\n") && val.split(" ").length <= 1) {
        updateSlashPopover(val.slice(1));
      } else {
        $("slash-popover").classList.add("hidden");
      }
    });

    chatInp.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;

      if (!$("mention-popover").classList.contains("hidden") && state.mentionItems.length) {
        if (e.key === "ArrowDown") {
          e.preventDefault();
          state.mentionIndex = (state.mentionIndex + 1) % state.mentionItems.length;
          renderMentionPopover();
          return;
        }
        if (e.key === "ArrowUp") {
          e.preventDefault();
          state.mentionIndex = (state.mentionIndex - 1 + state.mentionItems.length) % state.mentionItems.length;
          renderMentionPopover();
          return;
        }
        if (e.key === "Enter" || e.key === "Tab") {
          e.preventDefault();
          applySelectedMention(state.mentionIndex);
          return;
        }
        if (e.key === "Escape") {
          $("mention-popover").classList.add("hidden");
          return;
        }
      }

      if (!$("slash-popover").classList.contains("hidden") && state.slashItems.length) {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          const dir = e.key === "ArrowDown" ? 1 : -1;
          state.slashIndex = (state.slashIndex + dir + state.slashItems.length) % state.slashItems.length;
          updateSlashPopover(chatInp.value.slice(1));
          return;
        }
        if (e.key === "Tab") {
          e.preventDefault();
          chatInp.value = state.slashItems[state.slashIndex].cmd;
          $("slash-popover").classList.add("hidden");
          return;
        }
        if (e.key === "Escape") {
          $("slash-popover").classList.add("hidden");
          return;
        }
      }

      if (e.key === "Enter" && !e.shiftKey && !state.isTouchDevice) {
        e.preventDefault();
        dispatchPrompt();
      }
    });

    $("mention-list").addEventListener("click", (e) => {
      const row = e.target.closest("[data-midx]");
      if (row) applySelectedMention(Number(row.dataset.midx));
    });
    $("slash-list").addEventListener("click", (e) => {
      const row = e.target.closest("[data-sidx]");
      if (row) {
        const s = state.slashItems[Number(row.dataset.sidx)];
        if (s) {
          chatInp.value = s.cmd;
          $("slash-popover").classList.add("hidden");
          chatInp.focus();
        }
      }
    });

    $("add-context-btn").addEventListener("click", () => {
      chatInp.value = (chatInp.value && !chatInp.value.endsWith(" ") ? chatInp.value + " @" : chatInp.value + "@");
      queryMentionMenu("");
      chatInp.focus();
    });

    $("composer-upload-input").addEventListener("change", async (e) => {
      const files = e.target.files;
      if (!files || !files.length) return;
      const pid = $("composer-project-select").value || state.activeProjectId || "standalone";
      const fd = new FormData();
      fd.append("project_id", pid);
      fd.append("rel_dir", "");
      fd.append("conversation_id", state.activeConversationId || "");
      for (const f of files) fd.append("files", f);
      const res = await api("/api/files/upload", { method: "POST", body: fd });
      (res.items || []).forEach((it) => addContextChip({ kind: "file", label: it.rel_path, value: it.full_path }));
      e.target.value = "";
      await refreshWorkspaceReviewAndOverview();
    });

    $("composer-project-select").addEventListener("change", (e) => {
      if (!state.activeConversationId) {
        startBlankConversation(e.target.value);
      }
    });

    $("send-btn").addEventListener("click", () => dispatchPrompt());
    $("abort-btn").addEventListener("click", async () => {
      if (state.activeConversationId) {
        await api(`/api/conversations/${state.activeConversationId}/abort`, { method: "POST" });
      }
      setStreamingState(false);
    });
    $("queued-cancel-btn").addEventListener("click", () => {
      state.queuedPrompt = null;
      $("queued-banner").classList.add("hidden");
    });
    $("queued-send-now-btn").addEventListener("click", () => {
      if (!state.queuedPrompt) return;
      const q = state.queuedPrompt;
      state.queuedPrompt = null;
      $("queued-banner").classList.add("hidden");
      state.chips = q.chips || [];
      dispatchPrompt(q.prompt, true);
    });

    $("new-schedule-btn").addEventListener("click", () => {
      $("schedule-modal").classList.remove("hidden");
      $("sched-name-input").focus();
    });
    $("schedule-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await api("/api/schedules", {
        method: "POST",
        body: JSON.stringify({
          project_id: $("sched-project-select").value,
          name: $("sched-name-input").value,
          interval_minutes: Number($("sched-interval-input").value || 60),
          prompt: $("sched-prompt-input").value,
        }),
      });
      $("sched-name-input").value = "";
      $("sched-prompt-input").value = "";
      $("schedule-modal").classList.add("hidden");
      await loadSchedulesView();
    });
    $("schedules-list").addEventListener("click", async (e) => {
      const openBtn = e.target.closest("[data-sched-open]");
      if (openBtn) {
        await loadSidebarData();
        await selectConversation(openBtn.dataset.schedOpen);
        return;
      }
      const runBtn = e.target.closest("[data-sched-run]");
      if (runBtn) {
        const res = await api(`/api/schedules/${runBtn.dataset.schedRun}/run`, { method: "POST" });
        await loadSidebarData();
        await selectConversation(res.conversation.id);
        return;
      }
      const togBtn = e.target.closest("[data-sched-toggle]");
      if (togBtn) {
        await api(`/api/schedules/${togBtn.dataset.schedToggle}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: togBtn.dataset.en === "1" }),
        });
        await loadSchedulesView();
        return;
      }
      const delBtn = e.target.closest("[data-sched-del]");
      if (delBtn) {
        await api(`/api/schedules/${delBtn.dataset.schedDel}`, { method: "DELETE" });
        await loadSchedulesView();
      }
    });

    $("refresh-cust-btn").addEventListener("click", loadCustomizationsView);
    $("palette-input").addEventListener("input", (e) => renderPaletteResults(e.target.value));

    $("open-settings-btn").addEventListener("click", () => openSettingsModal("general"));
    $("engine-status-pill").addEventListener("click", () => openSettingsModal("account"));
    $("account-open-quota-btn").addEventListener("click", () => {
      $("settings-modal").classList.add("hidden");
      openQuotaModal(true);
    });
    $("account-refresh-auth-btn").addEventListener("click", async () => {
      const btn = $("account-refresh-auth-btn");
      btn.textContent = "⏳ 检测中…";
      try {
        await refreshSystemAndSettings(true);
        showSettingsToast("✅ 已刷新 Google 账号登录状态与实时额度！");
      } finally {
        btn.textContent = "🔄 重新检测";
      }
    });
    $("oauth-logout-btn").addEventListener("click", async () => {
      if (!confirm("确认退出当前服务器绑定的 Google 反重力账号吗？退出后可重新绑定其他账号。")) return;
      const res = await api("/api/system/oauth/logout", { method: "POST" });
      state.quota = res.quota || null;
      applyAuthAndQuotaUI();
      showSettingsToast("🚪 已退出当前 Google 账号，可点击下方「获取 Google 登录链接」绑定新账号。");
    });
    document.querySelectorAll(".settings-tab-btn").forEach((b) => {
      b.addEventListener("click", () => switchSettingsTab(b.dataset.stab));
    });

    $("save-general-settings-btn").addEventListener("click", async () => {
      const layout = document.querySelector('input[name="iface_layout"]:checked')?.value || "software-engineering";
      const res = await api("/api/settings", {
        method: "PATCH",
        body: JSON.stringify({
          interface_layout: layout,
          queued_messages: $("set-queued-mode").value,
          verbosity: $("set-verbosity").value,
        }),
      });
      state.settings = res.settings;
      applyInterfaceLayout(layout);
      renderMessagesList();
      showSettingsToast("✅ 通用与界面布局设置已保存！");
    });

    $("save-perm-settings-btn").addEventListener("click", async () => {
      const splitLines = (id) => $(id).value.split("\n").map((s) => s.trim()).filter(Boolean);
      const res = await api("/api/settings", {
        method: "PATCH",
        body: JSON.stringify({
          global_permission_preset: $("set-global-preset").value,
          sandbox_enabled: $("set-sandbox-toggle").checked,
          non_workspace_access: $("set-nonws-select").value,
          permission_rules: {
            allow: splitLines("set-rules-allow"),
            ask: splitLines("set-rules-ask"),
            deny: splitLines("set-rules-deny"),
          },
        }),
      });
      state.settings = res.settings;
      showSettingsToast("✅ 权限与沙盒策略已同步至 ~/.gemini/antigravity-cli/settings.json！");
    });

    let oauthPollTimer = null;
    const renderOAuthWizardState = (st) => {
      $("oauth-step-panel").classList.remove("hidden");
      $("oauth-status-msg").textContent = st.message || "";
      $("oauth-log-pre").textContent = st.log || "(暂无输出)";
      if (st.auth_url) {
        $("oauth-open-link").href = st.auth_url;
        $("oauth-open-link").dataset.url = st.auth_url;
        $("oauth-url-card").classList.remove("hidden");
      } else {
        $("oauth-url-card").classList.add("hidden");
      }
      const hideCodeRow = st.state === "cli_missing" || st.state === "completed";
      $("oauth-code-row").classList.toggle("hidden", hideCodeRow);
      if (st.state === "completed" || st.state === "cli_missing" || st.state === "error") {
        clearInterval(oauthPollTimer);
        oauthPollTimer = null;
        if (st.state === "completed") {
          refreshSystemAndSettings();
          showSettingsToast("🎉 Google 账号绑定成功！");
        }
      }
    };

    $("auth-mode-select").addEventListener("change", async (e) => {
      const isApi = e.target.value === "api_key";
      $("apikey-fields").classList.toggle("hidden", !isApi);
      $("oauth-wizard-box").classList.toggle("hidden", isApi);
      if (!isApi) {
        await api("/api/system/credentials", {
          method: "POST",
          body: JSON.stringify({ auth_mode: "oauth" }),
        });
        await refreshSystemAndSettings();
      }
    });

    $("oauth-start-btn").addEventListener("click", async () => {
      $("oauth-start-btn").disabled = true;
      try {
        const st = await api("/api/system/oauth/start", { method: "POST" });
        renderOAuthWizardState(st);
        clearInterval(oauthPollTimer);
        if (st.state === "starting" || st.state === "awaiting_code") {
          oauthPollTimer = setInterval(async () => {
            try {
              const cur = await api("/api/system/oauth/status");
              renderOAuthWizardState(cur);
            } catch (_) {}
          }, 2000);
        }
      } finally {
        $("oauth-start-btn").disabled = false;
      }
    });

    $("oauth-copy-link-btn").addEventListener("click", () => {
      const u = $("oauth-open-link").dataset.url || "";
      if (u) {
        navigator.clipboard?.writeText(u);
        showSettingsToast("✅ 已复制 Google 授权链接！");
      }
    });

    $("oauth-submit-btn").addEventListener("click", async () => {
      const val = $("oauth-code-input").value.trim();
      if (!val) return;
      const st = await api("/api/system/oauth/submit", {
        method: "POST",
        body: JSON.stringify({ code_or_url: val }),
      });
      $("oauth-code-input").value = "";
      renderOAuthWizardState(st);
    });

    $("oauth-enter-btn").addEventListener("click", async () => {
      const st = await api("/api/system/oauth/submit", {
        method: "POST",
        body: JSON.stringify({ code_or_url: "__ENTER__" }),
      });
      renderOAuthWizardState(st);
    });

    $("save-creds-btn").addEventListener("click", async () => {
      await api("/api/system/credentials", {
        method: "POST",
        body: JSON.stringify({
          auth_mode: $("auth-mode-select").value,
          gemini_api_key: $("gemini-key-input").value,
          base_url: $("gemini-baseurl-input").value,
        }),
      });
      await refreshSystemAndSettings();
      showSettingsToast("✅ 反重力引擎授权配置已保存！");
    });

    $("change-pw-btn").addEventListener("click", async () => {
      try {
        const res = await api("/api/auth/password", {
          method: "POST",
          body: JSON.stringify({
            current_password: $("cur-pw-input").value,
            new_password: $("new-pw-input").value,
          }),
        });
        $("cur-pw-input").value = "";
        $("new-pw-input").value = "";
        showSettingsToast("✅ " + res.message);
      } catch (err) {
        showSettingsToast("❌ " + err.message);
      }
    });

    $("set-proj-selector").addEventListener("change", (e) => fillProjectSettingsForm(e.target.value));
    $("save-proj-settings-btn").addEventListener("click", async () => {
      const pid = $("set-proj-selector").value;
      if (!pid) return;
      await api(`/api/projects/${pid}`, {
        method: "PATCH",
        body: JSON.stringify({
          permission_mode: $("set-proj-preset").value,
          sandbox_mode: $("set-proj-sandbox").value,
        }),
      });
      await loadSidebarData();
      showSettingsToast("✅ 项目独立设置已保存！");
    });

    document.querySelectorAll(".modal-close").forEach((b) => {
      b.addEventListener("click", () => $(b.dataset.close)?.classList.add("hidden"));
    });
    document.querySelectorAll(".modal-overlay").forEach((ov) => {
      ov.addEventListener("click", (e) => {
        if (e.target === ov) ov.classList.add("hidden");
      });
    });

    document.addEventListener("keydown", (e) => {
      if (!state.authenticated) return;
      const mod = e.ctrlKey || e.metaKey;

      if (e.key === "Escape") {
        $("palette-modal").classList.add("hidden");
        $("settings-modal").classList.add("hidden");
        $("quota-modal").classList.add("hidden");
        $("bridge-modal").classList.add("hidden");
        $("mention-popover").classList.add("hidden");
        $("slash-popover").classList.add("hidden");
        return;
      }

      if (mod && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openCommandPalette();
      } else if (mod && e.key === ",") {
        e.preventDefault();
        openSettingsModal("general");
      } else if (mod && e.altKey && e.key.toLowerCase() === "o") {
        e.preventDefault();
        state.overviewOpen = !state.overviewOpen;
        renderOverviewPanel();
      } else if (mod && e.shiftKey && e.key.toLowerCase() === "b") {
        e.preventDefault();
        $("toggle-sidepanel-btn").click();
      } else if (mod && e.shiftKey && e.key.toLowerCase() === "m") {
        e.preventDefault();
        if (state.sidePanelOpen) {
          state.sidePanelMaximized = !state.sidePanelMaximized;
          syncSidePanelVisibility();
        }
      } else if (mod && e.shiftKey && e.key.toLowerCase() === "t") {
        e.preventDefault();
        reopenLastClosedTab();
      } else if (mod && !e.shiftKey && e.key.toLowerCase() === "l") {
        const sel = window.getSelection()?.toString().trim();
        if (sel) {
          e.preventDefault();
          handleSelectionQuote();
        }
      }
    });
  }

  async function boot() {
    bindEvents();
    try {
      const st = await api("/api/auth/status");
      if (st.authenticated) await showWorkbenchView();
      else showLoginView();
    } catch (_) {
      showLoginView();
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
