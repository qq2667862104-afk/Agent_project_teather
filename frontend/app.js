/* 数智伴学 v2.0 前端交互逻辑：框选裁题 + 五阶段防泄题状态机 + 家长周报与 A4 巩固卷 + 老师备课看板 */

const state = {
  user: null, // {role: 'student'|'teacher'|'admin', id, name, phone, ...}
  loginRole: "student",
  parentPortalToken: "", // 仅在 /p/{token} 免登家长页时非空
  isDemoMode: true,
  config: null,
  presets: {},
  teacher: null,
  students: [],
  activeStudentId: "",
  errorReasonTags: [],
  session: null,
  archivedQuestion: null,
  activeReview: null,
  tutorTimerHandle: null,
  crop: {
    image: null,
    rotation: 0,
    rect: null,
    dragging: false,
    startX: 0,
    startY: 0,
  },
};

const ROUTE_LABELS = {
  multimodal_blueprint: "多模态旗舰（原图+题干）",
  algebra_deep_sympy: "深度文本 + SymPy 验算",
  algebra_fast_sympy: "低价快路 + SymPy 验算",
  demo: "内置教研蓝图（演示）",
};

// =========================================================
// 通用工具
// =========================================================

async function api(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && !url.includes("/api/auth/") && !state.parentPortalToken) {
    showAuthScreen();
  }
  if (!res.ok) throw new Error(data.detail || `请求失败 (${res.status})`);
  return data;
}

function showLoading(text = "AI 私教正在思考与验算中...") {
  document.getElementById("loading-text").textContent = text;
  document.getElementById("loading-overlay").classList.remove("hidden");
}

function hideLoading() {
  document.getElementById("loading-overlay").classList.add("hidden");
}

function toast(msg, type = "info") {
  const box = document.getElementById("toast-box");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderMarkdownWithMath(rawText) {
  const text = String(rawText || "");
  const holders = [];
  const protectedText = text.replace(/(\$\$[\s\S]+?\$\$|\$[^\n$]+?\$)/g, (m) => {
    holders.push(m);
    return `@@MATH_${holders.length - 1}@@`;
  });
  let html = escapeHtml(protectedText)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\n/g, "<br>");
  holders.forEach((m, i) => {
    html = html.replace(`@@MATH_${i}@@`, m);
  });
  return html;
}

function typesetMath(el) {
  if (!el || typeof renderMathInElement !== "function") return;
  try {
    renderMathInElement(el, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "$", right: "$", display: false },
      ],
      throwOnError: false,
    });
  } catch (_) {}
}

function setRichHtml(el, rawText) {
  if (!el) return;
  el.innerHTML = renderMarkdownWithMath(rawText);
  typesetMath(el);
}

function insertSymbol(inputId, sym) {
  const el = document.getElementById(inputId);
  if (!el) return;
  const s = el.selectionStart ?? el.value.length;
  const e = el.selectionEnd ?? el.value.length;
  el.value = el.value.slice(0, s) + sym + el.value.slice(e);
  el.focus();
  el.selectionStart = el.selectionEnd = s + sym.length;
}

function renderStars(level) {
  const n = Math.max(0, Math.min(5, Number(level) || 0));
  return "★".repeat(n) + "☆".repeat(5 - n);
}

function fmtMMSS(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const mm = String(Math.floor(s / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return `${mm}:${ss}`;
}

// =========================================================
// 多角色登录 / 退出 / 改密 / 家长免登专属页初始化
// =========================================================

let uploadHandlersBound = false;

async function initApp() {
  // 1. 识别家长免登专属链接：/p/{parent_token}
  const m = window.location.pathname.match(/^\/p\/([^/]+)/);
  if (m && m[1]) {
    state.parentPortalToken = decodeURIComponent(m[1]);
    await enterParentPortalMode();
    return;
  }

  // 2. 检查当前登录会话
  try {
    const me = await api("/api/auth/me");
    state.isDemoMode = Boolean(me.is_demo_mode);
    if (!me.authenticated || !me.user) {
      showAuthScreen();
      return;
    }
    state.user = me.user;
    showAuthenticatedShell();
    await bootstrap(false);
  } catch (err) {
    showAuthScreen();
  }
}

function showAuthScreen() {
  stopTutorTimer();
  state.user = null;
  document.getElementById("auth-screen").classList.remove("hidden");
  document.getElementById("app-shell").classList.add("hidden");
  document.getElementById("parent-portal-bar").classList.add("hidden");
}

function selectLoginRole(role) {
  state.loginRole = role;
  document.querySelectorAll("#login-role-tabs .role-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.role === role);
  });
  const label = document.getElementById("login-account-label");
  const input = document.getElementById("login-account");
  if (role === "student") {
    label.textContent = "学生手机号";
    input.placeholder = "请输入注册手机号（如 13800000001）";
  } else if (role === "teacher") {
    label.textContent = "老师手机号";
    input.placeholder = "请输入老师手机号（如 13900000001）";
  } else {
    label.textContent = "管理员账号";
    input.placeholder = "请输入管理员用户名（如 admin）";
  }
  document.getElementById("login-error").classList.add("hidden");
}

function fillDemoCreds(role, account, pwd) {
  selectLoginRole(role);
  document.getElementById("login-account").value = account;
  document.getElementById("login-password").value = pwd;
}

async function handleLoginSubmit(e) {
  e.preventDefault();
  const account = document.getElementById("login-account").value.trim();
  const password = document.getElementById("login-password").value;
  const errEl = document.getElementById("login-error");
  errEl.classList.add("hidden");

  showLoading("正在验证身份...");
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role: state.loginRole, account, password }),
    });
    state.user = res.user;
    state.activeStudentId = "";
    state.session = null;
    document.getElementById("login-password").value = "";
    showAuthenticatedShell();
    await bootstrap(false);
    toast(`欢迎回来，${res.user.name}！`, "success");
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    hideLoading();
  }
}

async function handleLogout() {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch (_) {}
  state.activeStudentId = "";
  state.session = null;
  showAuthScreen();
  toast("已安全退出登录", "info");
}

function openChangePasswordModal() {
  document.getElementById("pwd-old").value = "";
  document.getElementById("pwd-new").value = "";
  document.getElementById("password-modal").classList.remove("hidden");
}

function closeChangePasswordModal() {
  document.getElementById("password-modal").classList.add("hidden");
}

async function submitChangePassword() {
  const old_password = document.getElementById("pwd-old").value;
  const new_password = document.getElementById("pwd-new").value.trim();
  if (!old_password || new_password.length < 6) {
    return toast("请输入原密码与不少于 6 位的新密码", "error");
  }
  try {
    await api("/api/auth/change-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ old_password, new_password }),
    });
    toast("密码修改成功！下次登录请使用新密码。", "success");
    closeChangePasswordModal();
  } catch (err) {
    toast(err.message, "error");
  }
}

function showAuthenticatedShell() {
  const role = state.user?.role || "student";
  document.getElementById("auth-screen").classList.add("hidden");
  document.getElementById("parent-portal-bar").classList.add("hidden");
  document.getElementById("main-topbar").classList.remove("hidden");
  document.getElementById("app-shell").classList.remove("hidden");

  const roleLabels = { student: "学生端", teacher: "老师端", admin: "管理员端" };
  document.getElementById("topbar-role-badge").textContent = roleLabels[role] || "v2.1";
  document.getElementById("topbar-user-name").textContent = `${state.user.name}`;

  // 严格按角色裁剪导航栏与控件
  document.querySelectorAll("#main-nav-tabs .nav-tab").forEach((btn) => {
    const allowed = (btn.dataset.roles || "").split(",");
    btn.classList.toggle("hidden", !allowed.includes(role));
  });

  const isAdmin = role === "admin";
  const isStaff = role === "teacher" || role === "admin";
  document.getElementById("student-switcher").classList.toggle("hidden", !isStaff);
  document.getElementById("mode-chip").classList.toggle("hidden", !isAdmin);
  document.getElementById("btn-admin-settings").classList.toggle("hidden", !isAdmin);
  document.getElementById("review-time-machine").classList.toggle("hidden", !isAdmin);
  document.getElementById("btn-summary-timetravel").classList.toggle("hidden", !isAdmin);
  document.getElementById("btn-summary-parent").classList.toggle("hidden", !isStaff);
  document.getElementById("due-banner-paper-btn").classList.toggle("hidden", !isStaff);
  document.getElementById("teacher-total-cost").classList.toggle("hidden", !isAdmin);
  document.getElementById("parent-wechat-card").classList.remove("hidden");
}

function switchToDefaultRoleTab() {
  const role = state.user?.role || "student";
  if (role === "admin") switchTab("admin");
  else if (role === "teacher") switchTab("teacher");
  else switchTab("study");
}

async function enterParentPortalMode() {
  document.getElementById("auth-screen").classList.add("hidden");
  document.getElementById("main-topbar").classList.add("hidden");
  document.getElementById("due-banner").classList.add("hidden");
  document.getElementById("parent-portal-bar").classList.remove("hidden");
  document.getElementById("app-shell").classList.remove("hidden");
  document.getElementById("parent-wechat-card").classList.add("hidden");

  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-parent"));
  await loadParentTab();
}

async function bootstrap(keepTab = false) {
  try {
    const q = state.activeStudentId ? `?student_id=${encodeURIComponent(state.activeStudentId)}` : "";
    const data = await api(`/api/bootstrap${q}`);
    state.user = data.user || state.user;
    state.isDemoMode = Boolean(data.is_demo_mode);
    state.config = data.config || null;
    state.presets = data.config?.presets || {};
    state.teacher = data.teacher;
    state.students = data.students || [];
    state.activeStudentId = data.active_student_id || "";
    state.errorReasonTags = data.error_reason_tags || [];

    if (data.teacher?.brand_title) {
      document.getElementById("topbar-brand-sub").textContent = data.teacher.brand_title;
    }
    renderStudentSwitcher();
    if (state.user?.role === "admin") updateModeChip();
    renderSampleProblems(data.sample_problems || []);
    renderRecentSessions(data.recent_sessions || []);
    populateErrorReasonFilter();
    updateAnalyticsBadges(data.analytics);

    if (!uploadHandlersBound) {
      initUploadAndCropHandlers();
      uploadHandlersBound = true;
    }
    if (!keepTab) {
      switchToDefaultRoleTab();
    }
  } catch (err) {
    toast(`初始化失败：${err.message}`, "error");
  }
}

function renderStudentSwitcher() {
  const sel = document.getElementById("student-switcher");
  sel.innerHTML = "";
  state.students.forEach((s) => {
    const opt = document.createElement("option");
    opt.value = s.id;
    opt.textContent = `👤 ${s.name}（${s.grade}）`;
    sel.appendChild(opt);
  });
  if (state.activeStudentId) sel.value = state.activeStudentId;
}

async function onSwitchStudent() {
  state.activeStudentId = document.getElementById("student-switcher").value;
  state.session = null;
  stopTutorTimer();
  await bootstrap(true);
  const activeTab = document.querySelector(".nav-tab.active")?.dataset.tab || "study";
  if (activeTab === "study") {
    setStepperStage(0);
    showStageView("view-upload");
  } else {
    switchTab(activeTab);
  }
  toast("已切换当前学生席位", "info");
}

function updateModeChip() {
  const chip = document.getElementById("mode-chip");
  const text = document.getElementById("mode-chip-text");
  if (!state.config) return;
  if (state.config.is_demo_mode) {
    chip.classList.remove("live");
    text.textContent = "演示模式（点此填 Key）";
  } else {
    chip.classList.add("live");
    const tutorModel = state.config.slots?.tutor?.model || "已接入模型";
    text.textContent = `三插槽在线 · ${tutorModel}`;
  }
}

function updateAnalyticsBadges(analytics) {
  if (!analytics) return;
  document.getElementById("topbar-quota-pill").textContent =
    `本月额度 ${analytics.monthly_used || 0}/${analytics.monthly_quota || 150}`;

  const dueBadge = document.getElementById("nav-due-count");
  const dueBanner = document.getElementById("due-banner");
  const dueMsg = document.getElementById("due-banner-msg");
  if (analytics.due_count > 0) {
    dueBadge.textContent = analytics.due_count;
    dueBadge.classList.remove("hidden");
    dueBanner.classList.remove("hidden");
    dueMsg.textContent = `到期复习提醒（${analytics.effective_date}）：当前有 ${analytics.due_count} 道错题已到间隔复习节点，可立即在线重做或导出周末 A4 巩固卷！`;
  } else {
    dueBadge.classList.add("hidden");
    dueBanner.classList.add("hidden");
  }
}

function switchTab(tabName) {
  document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "review") loadQuestionsAndReview();
  else if (tabName === "parent") loadParentTab();
  else if (tabName === "teacher") loadTeacherBoard();
  else if (tabName === "admin") loadAdminOverview();
}

// =========================================================
// TAB 1：拍照框选裁题（Canvas）+ 五阶段状态机
// =========================================================

function initUploadAndCropHandlers() {
  const fileInput = document.getElementById("file-input");
  const zone = document.getElementById("upload-zone");

  fileInput.addEventListener("change", (e) => {
    const f = e.target.files?.[0];
    if (f) openCropperForFile(f);
    fileInput.value = "";
  });

  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    zone.classList.add("dragover");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("dragover");
    const f = e.dataTransfer.files?.[0];
    if (f) openCropperForFile(f);
  });

  window.addEventListener("paste", (e) => {
    const studyActive = document.getElementById("tab-study").classList.contains("active");
    if (!studyActive) return;
    const uploadVisible = !document.getElementById("view-upload").classList.contains("hidden");
    const tutorVisible = !document.getElementById("view-tutor").classList.contains("hidden");
    if (!uploadVisible && !tutorVisible) return;
    for (const item of e.clipboardData?.items || []) {
      if (item.type.startsWith("image/")) {
        const f = item.getAsFile();
        if (f) {
          if (uploadVisible) {
            toast("已读取剪贴板截图，请框选单道题！", "info");
            openCropperForFile(f);
          } else if (tutorVisible && state.session && !state.session.all_steps_passed) {
            toast("检测到剪贴板草稿截图，正在识别这一步推导...", "info");
            uploadTutorScratchFile(f);
          }
          break;
        }
      }
    }
  });

  // Canvas 框选拖拽事件（兼容桌面鼠标 + 手机触屏）
  const canvas = document.getElementById("crop-canvas");
  const getPt = (evt) => {
    const rect = canvas.getBoundingClientRect();
    const clientX = evt.touches ? evt.touches[0].clientX : evt.clientX;
    const clientY = evt.touches ? evt.touches[0].clientY : evt.clientY;
    return {
      x: Math.max(0, Math.min(canvas.width, ((clientX - rect.left) / rect.width) * canvas.width)),
      y: Math.max(0, Math.min(canvas.height, ((clientY - rect.top) / rect.height) * canvas.height)),
    };
  };
  const onDown = (e) => {
    if (!state.crop.image) return;
    e.preventDefault();
    const p = getPt(e);
    state.crop.dragging = true;
    state.crop.startX = p.x;
    state.crop.startY = p.y;
    state.crop.rect = { x: p.x, y: p.y, w: 0, h: 0 };
    drawCropCanvas();
  };
  const onMove = (e) => {
    if (!state.crop.dragging) return;
    e.preventDefault();
    const p = getPt(e);
    state.crop.rect = {
      x: Math.min(state.crop.startX, p.x),
      y: Math.min(state.crop.startY, p.y),
      w: Math.abs(p.x - state.crop.startX),
      h: Math.abs(p.y - state.crop.startY),
    };
    drawCropCanvas();
  };
  const onUp = () => {
    if (!state.crop.dragging) return;
    state.crop.dragging = false;
    if (!state.crop.rect || state.crop.rect.w < 24 || state.crop.rect.h < 24) {
      selectFullCrop();
    } else {
      updateCropHint();
    }
  };
  canvas.addEventListener("mousedown", onDown);
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", onUp);
  canvas.addEventListener("touchstart", onDown, { passive: false });
  canvas.addEventListener("touchmove", onMove, { passive: false });
  canvas.addEventListener("touchend", onUp);

  document.getElementById("tutor-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendTutorMessage(false);
    }
  });
}

function openCropperForFile(file) {
  const reader = new FileReader();
  reader.onload = () => {
    const img = new Image();
    img.onload = () => {
      state.crop.image = img;
      state.crop.rotation = 0;
      setStepperStage(0);
      showStageView("view-crop");
      layoutCropCanvas();
    };
    img.src = reader.result;
  };
  reader.readAsDataURL(file);
}

function layoutCropCanvas() {
  const img = state.crop.image;
  if (!img) return;
  const canvas = document.getElementById("crop-canvas");
  const rotated = state.crop.rotation % 180 !== 0;
  const srcW = rotated ? img.height : img.width;
  const srcH = rotated ? img.width : img.height;
  const maxDim = 960;
  const scale = Math.min(1, maxDim / Math.max(srcW, srcH));
  canvas.width = Math.round(srcW * scale);
  canvas.height = Math.round(srcH * scale);
  // 默认框选中心 84% 区域，引导用户直接拖动微调
  state.crop.rect = {
    x: Math.round(canvas.width * 0.08),
    y: Math.round(canvas.height * 0.08),
    w: Math.round(canvas.width * 0.84),
    h: Math.round(canvas.height * 0.84),
  };
  drawCropCanvas();
  updateCropHint();
}

function drawCropCanvas() {
  const canvas = document.getElementById("crop-canvas");
  const ctx = canvas.getContext("2d");
  const img = state.crop.image;
  if (!img) return;

  ctx.save();
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.translate(canvas.width / 2, canvas.height / 2);
  ctx.rotate((state.crop.rotation * Math.PI) / 180);
  const rotated = state.crop.rotation % 180 !== 0;
  const drawW = rotated ? canvas.height : canvas.width;
  const drawH = rotated ? canvas.width : canvas.height;
  ctx.drawImage(img, -drawW / 2, -drawH / 2, drawW, drawH);
  ctx.restore();

  const r = state.crop.rect;
  if (r && r.w > 4 && r.h > 4) {
    ctx.save();
    ctx.fillStyle = "rgba(15, 23, 42, 0.52)";
    ctx.fillRect(0, 0, canvas.width, r.y);
    ctx.fillRect(0, r.y + r.h, canvas.width, canvas.height - (r.y + r.h));
    ctx.fillRect(0, r.y, r.x, r.h);
    ctx.fillRect(r.x + r.w, r.y, canvas.width - (r.x + r.w), r.h);
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 3;
    ctx.strokeRect(r.x, r.y, r.w, r.h);
    ctx.restore();
  }
}

function updateCropHint() {
  const r = state.crop.rect;
  if (!r) return;
  document.getElementById("crop-size-hint").textContent =
    `已框选区域：${Math.round(r.w)} × ${Math.round(r.h)} px（如需重选，直接在图上重新拖拽拉框即可）`;
}

function rotateCropImage() {
  state.crop.rotation = (state.crop.rotation + 90) % 360;
  layoutCropCanvas();
}

function selectFullCrop() {
  const canvas = document.getElementById("crop-canvas");
  state.crop.rect = { x: 0, y: 0, w: canvas.width, h: canvas.height };
  drawCropCanvas();
  updateCropHint();
}

function cancelCrop() {
  state.crop.image = null;
  showStageView("view-upload");
}

function submitCroppedImage() {
  const img = state.crop.image;
  const r = state.crop.rect;
  if (!img || !r || r.w < 10 || r.h < 10) return toast("请先框选一道题的区域", "error");

  // 从原图按旋转与裁剪框导出高清单道题图像
  const dispCanvas = document.getElementById("crop-canvas");
  const rotated = state.crop.rotation % 180 !== 0;
  const fullW = rotated ? img.height : img.width;
  const fullH = rotated ? img.width : img.height;
  const ratioX = fullW / dispCanvas.width;
  const ratioY = fullH / dispCanvas.height;

  const fullCanvas = document.createElement("canvas");
  fullCanvas.width = fullW;
  fullCanvas.height = fullH;
  const fctx = fullCanvas.getContext("2d");
  fctx.translate(fullW / 2, fullH / 2);
  fctx.rotate((state.crop.rotation * Math.PI) / 180);
  fctx.drawImage(img, -img.width / 2, -img.height / 2);

  const cropW = Math.max(20, Math.round(r.w * ratioX));
  const cropH = Math.max(20, Math.round(r.h * ratioY));
  // 限制最大边 1600px，兼顾清晰度与上传速度
  const outScale = Math.min(1, 1600 / Math.max(cropW, cropH));
  const outCanvas = document.createElement("canvas");
  outCanvas.width = Math.round(cropW * outScale);
  outCanvas.height = Math.round(cropH * outScale);
  outCanvas.getContext("2d").drawImage(
    fullCanvas,
    Math.round(r.x * ratioX),
    Math.round(r.y * ratioY),
    cropW,
    cropH,
    0,
    0,
    outCanvas.width,
    outCanvas.height
  );

  outCanvas.toBlob(
    async (blob) => {
      if (!blob) return toast("裁剪导出失败，请重试", "error");
      showLoading("阶段 0 轻量预审：1~2 秒提字、判图与难度分级...");
      try {
        const form = new FormData();
        form.append("file", blob, "cropped_problem.jpg");
        form.append("student_id", state.activeStudentId);
        const data = await api("/api/sessions/upload", { method: "POST", body: form });
        state.session = data.session;
        renderConfirmStage(data.session, data.precheck?.note || "", Boolean(data.precheck?.is_demo_fallback));
      } catch (err) {
        toast(err.message, "error");
      } finally {
        hideLoading();
      }
    },
    "image/jpeg",
    0.9
  );
}

function renderSampleProblems(samples) {
  const list = document.getElementById("sample-problems-list");
  list.innerHTML = "";
  samples.forEach((item) => {
    const div = document.createElement("div");
    div.className = "sample-item";
    div.innerHTML = `
      <div class="sample-title">${escapeHtml(item.title)}</div>
      <div class="sample-text">${renderMarkdownWithMath(item.text)}</div>
    `;
    div.onclick = () => startWithProblemText(item.text, item.difficulty || 2);
    list.appendChild(div);
    typesetMath(div);
  });
}

function renderRecentSessions(sessions) {
  const box = document.getElementById("recent-sessions-box");
  const list = document.getElementById("recent-sessions-list");
  if (!sessions || !sessions.length) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  const labels = {
    CONFIRM_PROBLEM: "待核对题干",
    HEURISTIC_TUTOR: "分步启发中",
    VARIANT_PRACTICE: "1道微变式验收",
    COMPLETED: "已归档",
  };
  list.innerHTML = "";
  sessions.slice(0, 5).forEach((s) => {
    const item = document.createElement("div");
    item.className = "recent-item";
    const snippet = (s.problem_text || "").replace(/\$/g, "").slice(0, 34);
    item.innerHTML = `<span>${escapeHtml(snippet)}${snippet.length >= 34 ? "..." : ""}</span><span class="tag">${labels[s.stage] || s.stage}</span>`;
    item.onclick = () => resumeSession(s.id);
    list.appendChild(item);
  });
}

function setStepperStage(stepNum) {
  document.querySelectorAll("#learning-stepper .step").forEach((el) => {
    const n = Number(el.dataset.step);
    el.classList.remove("active", "done");
    if (n < stepNum) el.classList.add("done");
    else if (n === stepNum) el.classList.add("active");
  });
}

function showStageView(viewId) {
  document.querySelectorAll(".stage-view").forEach((v) => v.classList.add("hidden"));
  document.getElementById(viewId).classList.remove("hidden");
  document.getElementById("btn-new-session").style.display = viewId === "view-upload" ? "none" : "inline-flex";
}

function resetToNewProblem() {
  stopTutorTimer();
  state.session = null;
  state.archivedQuestion = null;
  setStepperStage(0);
  showStageView("view-upload");
  bootstrap(true);
}

async function startFromTextInput() {
  const txt = document.getElementById("manual-problem-input").value.trim();
  if (!txt) return toast("请先输入题干，或拍照上传", "error");
  await startWithProblemText(txt, 2);
}

async function startWithProblemText(text, difficulty = 2) {
  showLoading("正在创建伴学会话...");
  try {
    const data = await api("/api/sessions/text", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ student_id: state.activeStudentId, problem_text: text, difficulty }),
    });
    state.session = data.session;
    renderConfirmStage(data.session, data.session.precheck_note || "", false);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

async function resumeSession(sessionId) {
  showLoading("正在恢复伴学进度...");
  try {
    const data = await api(`/api/sessions/${sessionId}`);
    state.session = data.session;
    state.archivedQuestion = data.question;
    syncViewWithSession(data.session, data.question);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function syncViewWithSession(session, question = null) {
  switch (session.stage) {
    case "CONFIRM_PROBLEM":
      renderConfirmStage(session, session.precheck_note || "", false);
      break;
    case "HEURISTIC_TUTOR":
      renderTutorStage(session);
      break;
    case "VARIANT_PRACTICE":
      renderVariantStage(session);
      break;
    case "COMPLETED":
      renderSummaryStage(session, question);
      break;
    default:
      resetToNewProblem();
  }
}

// ---------- 阶段 1：识图二次确认 ----------

function renderConfirmStage(session, note, isDemoFallback) {
  stopTutorTimer();
  setStepperStage(1);
  showStageView("view-confirm");

  const noteEl = document.getElementById("confirm-ocr-note");
  if (note) {
    if (isDemoFallback) {
      noteEl.style.background = "#fffbeb";
      noteEl.style.borderColor = "#f59e0b";
      noteEl.style.color = "#92400e";
      if (state.user?.role === "admin") {
        noteEl.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;"><span>${escapeHtml(note)}</span><button class="btn btn-amber btn-sm" onclick="openSettingsModal()">⚙️ 填入 API Key</button></div>`;
      } else {
        noteEl.textContent = "⚠️ 平台当前处于免费演示模式，暂无法真实识别上传图片（已加载示例题供体验）。请联系老师或平台管理员在管理员端开启大模型服务。";
      }
    } else {
      noteEl.style.background = "";
      noteEl.style.borderColor = "";
      noteEl.style.color = "";
      noteEl.textContent = `📷 阶段 0 预审提示：${note}`;
    }
    noteEl.classList.remove("hidden");
  } else {
    noteEl.classList.add("hidden");
  }

  const imgWrap = document.getElementById("confirm-image-wrap");
  if (session.image_url) {
    document.getElementById("confirm-image").src = session.image_url;
    imgWrap.classList.remove("hidden");
  } else {
    imgWrap.classList.add("hidden");
  }

  document.getElementById("confirm-problem-text").value = session.problem_text || "";
  document.getElementById("confirm-has-diagram").value = session.has_diagram ? "true" : "false";
  document.getElementById("confirm-difficulty").value = String(session.difficulty || 2);
  document.getElementById("confirm-stuck-note").value = "";
  renderConfirmPreview();
}

function setStuckNote(text) {
  const el = document.getElementById("confirm-stuck-note");
  if (el) {
    el.value = text;
    el.focus();
  }
}

function renderConfirmPreview() {
  setRichHtml(document.getElementById("confirm-math-preview"), document.getElementById("confirm-problem-text").value);
}

async function confirmProblemAndStart() {
  if (!state.session) return;
  const problem_text = document.getElementById("confirm-problem-text").value.trim();
  const has_diagram = document.getElementById("confirm-has-diagram").value === "true";
  const difficulty = Number(document.getElementById("confirm-difficulty").value || 2);
  const student_stuck_note = document.getElementById("confirm-stuck-note").value.trim();
  if (!problem_text) return toast("题干不能为空", "error");

  showLoading(has_diagram ? "阶段 1：原图+题干联合送入多模态旗舰生成隐藏解题蓝图..." : "阶段 1：纯文本推演 + SymPy 验算生成隐藏蓝图...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ problem_text, has_diagram, difficulty, student_stuck_note }),
    });
    state.session = data.session;
    renderTutorStage(data.session);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

// ---------- 阶段 2：分步启发循环 ----------

function startTutorTimer(baseElapsedSec) {
  stopTutorTimer();
  const startedAt = Date.now() - (baseElapsedSec || 0) * 1000;
  const tick = () => {
    const el = document.getElementById("tutor-timer");
    if (!el) return;
    const sec = Math.floor((Date.now() - startedAt) / 1000);
    el.textContent = `⏱️ ${fmtMMSS(sec)} / 05:00`;
    el.classList.toggle("overtime", sec > 300);
  };
  tick();
  state.tutorTimerHandle = setInterval(tick, 1000);
}

function stopTutorTimer() {
  if (state.tutorTimerHandle) {
    clearInterval(state.tutorTimerHandle);
    state.tutorTimerHandle = null;
  }
}

function renderTutorStage(session) {
  setStepperStage(2);
  showStageView("view-tutor");
  setRichHtml(document.getElementById("tutor-problem-display"), session.problem_text);

  const total = session.total_steps || 1;
  const curDisplay = Math.min(total, (session.current_step || 0) + 1);
  document.getElementById("tutor-step-badge").textContent = session.all_steps_passed
    ? `✅ 全部 ${total} 步已过关`
    : `第 ${curDisplay}/${total} 步`;
  document.getElementById("tutor-goal-badge").textContent = session.all_steps_passed
    ? "准备进入单道微变式验收"
    : `目标：${session.current_step_goal || "思考本步关键点"}`;
  document.getElementById("tutor-route-badge").textContent = ROUTE_LABELS[session.route] || session.route || "蓝图隔离中";
  document.getElementById("tutor-hint-badge").textContent = `提示梯度 ${session.hint_level || 0}/3`;

  const shieldEl = document.getElementById("tutor-shield-badge");
  if ((session.leak_blocked_count || 0) > 0) {
    shieldEl.textContent = `🛡️ 防泄题拦截 ${session.leak_blocked_count} 次`;
    shieldEl.classList.remove("hidden");
  } else {
    shieldEl.classList.add("hidden");
  }

  startTutorTimer(session.elapsed_seconds || 0);

  const box = document.getElementById("tutor-chat-messages");
  box.innerHTML = "";
  (session.messages || []).forEach((m) => {
    const row = document.createElement("div");
    row.className = `msg-row ${m.role}`;
    const thumbHtml = m.image_url
      ? `<img class="chat-thumb" src="${escapeHtml(m.image_url)}" alt="草稿纸" onclick="window.open('${escapeHtml(m.image_url)}','_blank')" />`
      : "";
    row.innerHTML = `
      <div class="msg-avatar">${m.role === "assistant" ? "师" : "我"}</div>
      <div class="msg-bubble">${thumbHtml}${renderMarkdownWithMath(m.content)}</div>
    `;
    box.appendChild(row);
    typesetMath(row);
  });
  box.scrollTop = box.scrollHeight;

  const btnVar = document.getElementById("btn-go-variant");
  const hint = document.getElementById("tutor-unlock-hint");
  const allPassed = Boolean(session.all_steps_passed);
  btnVar.disabled = !allPassed;
  document.getElementById("btn-tutor-send").disabled = allPassed;
  document.getElementById("btn-tutor-hint").disabled = allPassed;
  const voiceBtn = document.getElementById("btn-tutor-voice");
  if (voiceBtn) voiceBtn.disabled = allPassed;
  const photoInput = document.getElementById("tutor-photo-input");
  if (photoInput) photoInput.disabled = allPassed;

  // 渲染本步低阻力点选思维卡片（不含答案标记，完全由后端裁判判定）
  const optBox = document.getElementById("tutor-options-box");
  const optGrid = document.getElementById("tutor-options-grid");
  const opts = !allPassed ? session.current_step_options || [] : [];
  if (opts.length > 0) {
    optGrid.innerHTML = "";
    opts.forEach((o) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "option-card-btn";
      btn.innerHTML = `<span class="option-letter">${escapeHtml(o.id)}</span><span class="math-content">${renderMarkdownWithMath(o.label)}</span>`;
      btn.onclick = () => selectTutorOption(o.id);
      optGrid.appendChild(btn);
      typesetMath(btn);
    });
    optBox.classList.remove("hidden");
  } else {
    optBox.classList.add("hidden");
  }

  hint.textContent = allPassed
    ? "🎉 太棒了！每一步都被独立裁判验收通过，立即做 1 道同构微变式当场巩固！"
    : "🔒 蓝图物理隔离中：可点上方卡片、语音口述或拍草稿纸提交，裁判过关才推进下一步";
}

async function selectTutorOption(optionId) {
  if (!state.session) return;
  showLoading("独立裁判正在核对你的思路选择...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/tutor`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ selected_option_id: optionId }),
    });
    state.session = data.session;
    renderTutorStage(data.session);
    if (data.all_steps_passed) toast("🎉 全部步骤过关！已解锁 1 道微变式验收！", "success");
    else if (data.judge?.passed) toast("✅ 这一步思路完全正确，进入下一步！", "success");
    else toast("再想想！看看 AI 老师给出的针对性提示", "info");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function sendTutorPhotoInput(inputEl) {
  const file = inputEl.files?.[0];
  inputEl.value = "";
  if (file) uploadTutorScratchFile(file);
}

async function uploadTutorScratchFile(file) {
  if (!state.session) return;
  showLoading("多模态视觉模型正在读取你的草稿纸推导...");
  try {
    const form = new FormData();
    form.append("file", file, file.name || "scratch.jpg");
    const data = await api(`/api/sessions/${state.session.id}/tutor/photo`, { method: "POST", body: form });
    state.session = data.session;
    renderTutorStage(data.session);
    if (data.all_steps_passed) toast("🎉 草稿纸推导验收全部通过！解锁微变式！", "success");
    else if (data.judge?.passed) toast("📷 草稿纸这一步过关！进入下一步！", "success");
    else toast("已看懂你的草稿，看看老师的精准纠错提示再改一下！", "info");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

let voiceRec = null;
let isRecordingVoice = false;

function toggleVoiceInput() {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = document.getElementById("btn-tutor-voice");
  if (!SpeechRec) {
    return toast("当前浏览器不支持原生语音识别（推荐用 Chrome / Edge，或直接使用系统键盘语音输入）", "error");
  }
  if (isRecordingVoice && voiceRec) {
    voiceRec.stop();
    return;
  }
  voiceRec = new SpeechRec();
  voiceRec.lang = "zh-CN";
  voiceRec.continuous = false;
  voiceRec.interimResults = true;
  const input = document.getElementById("tutor-input");
  const baseText = input.value ? input.value + " " : "";

  voiceRec.onstart = () => {
    isRecordingVoice = true;
    btn.classList.add("btn-recording");
    btn.textContent = "⏹️ 停止说话";
    toast("🎤 请直接口述你的思路（如：a等于1 b等于负2...）", "info");
  };
  voiceRec.onresult = (event) => {
    let transcript = "";
    for (let i = 0; i < event.results.length; i++) {
      transcript += event.results[i][0].transcript;
    }
    input.value = (baseText + transcript).trim();
  };
  voiceRec.onerror = (event) => {
    toast(`语音识别未成功（${event.error}），请检查麦克风权限或改用点选卡片/拍草稿`, "error");
  };
  voiceRec.onend = () => {
    isRecordingVoice = false;
    btn.classList.remove("btn-recording");
    btn.textContent = "🎤 语音说";
    input.focus();
  };
  voiceRec.start();
}

async function sendTutorMessage(requestHint = false) {
  if (!state.session) return;
  const input = document.getElementById("tutor-input");
  const msg = input.value.trim();
  if (!requestHint && !msg) return toast("写下你对这一步的想法，或点击「升级提示」", "error");

  showLoading(requestHint ? "正在按 3 级梯度投喂本步提示..." : "独立裁判正在验收本步思路...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/tutor`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg, request_hint: requestHint }),
    });
    input.value = "";
    state.session = data.session;
    renderTutorStage(data.session);
    if (data.judge?.leak_blocked) toast("🛡️ 防泄题机制已拦截！我们一起把思路想出来！", "info");
    else if (data.all_steps_passed) toast("🎉 全部步骤过关！已解锁 1 道微变式验收！", "success");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

// ---------- 阶段 3：严格 1 道同构微变式验收 ----------

async function goToMicroVariant() {
  if (!state.session) return;
  showLoading("正在生成 1 道高度同构微变式并用 SymPy 校验有解且数字整洁...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/variant`, { method: "POST" });
    state.session = data.session;
    renderVariantStage(data.session);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function renderVariantStage(session) {
  setStepperStage(3);
  showStageView("view-variant");
  const v = session.variant || {};
  document.getElementById("variant-title").textContent = v.title || "单道同构微变式当场验收";
  setRichHtml(document.getElementById("variant-question-box"), v.question || "");

  const ver = v.verification || {};
  const badge = document.getElementById("variant-verify-badge");
  badge.className = `verify-badge ${ver.status === "passed" ? "ok" : ""}`;
  badge.textContent = ver.status === "passed" ? `✓ ${ver.note || "SymPy 验算通过"}` : ver.note || "AI 复核";

  const ansInput = document.getElementById("variant-answer-input");
  ansInput.value = v.student_answer || "";
  const passed = v.status === "passed";
  ansInput.disabled = passed;
  document.getElementById("btn-variant-submit").disabled = passed;

  const fbBox = document.getElementById("variant-feedback-box");
  if (v.feedback) {
    fbBox.className = `variant-feedback ${passed ? "ok" : "err"} math-content`;
    setRichHtml(fbBox, v.feedback);
    fbBox.classList.remove("hidden");
  } else {
    fbBox.classList.add("hidden");
  }

  document.getElementById("btn-go-summary").disabled = !passed;
  document.getElementById("variant-lock-tip").textContent = passed
    ? "✅ 微变式已通过！点击右侧按钮生成 ≤150 字母题口诀卡片并自动归档！"
    : "🔒 单题 5 分钟闭环：只需通过这 1 道同构微变式，支持打字或拍照交卷";
}

async function submitMicroVariantText() {
  if (!state.session) return;
  const ans = document.getElementById("variant-answer-input").value.trim();
  if (!ans) return toast("请输入答案，或点右侧拍照交卷", "error");
  showLoading("正在结合 SymPy 批改微变式作答...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/variant/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ student_answer: ans }),
    });
    state.session = data.session;
    renderVariantStage(data.session);
    toast(data.is_correct ? "🎯 微变式验收通过！" : "还差一点点，看看提示再改一次！", data.is_correct ? "success" : "error");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

async function submitMicroVariantPhoto(inputEl) {
  const file = inputEl.files?.[0];
  inputEl.value = "";
  if (!file || !state.session) return;
  showLoading("正在识别手写作答照片并自动批改...");
  try {
    const form = new FormData();
    form.append("file", file);
    const data = await api(`/api/sessions/${state.session.id}/variant/photo`, { method: "POST", body: form });
    state.session = data.session;
    renderVariantStage(data.session);
    toast(data.is_correct ? "📷 拍照交卷验收通过！" : `已识别作答「${(data.recognized_answer || "").slice(0, 20)}」，再核对一下细节！`, data.is_correct ? "success" : "info");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

// ---------- 阶段 4 & 5：母题套路卡片 + 自动入库 ----------

async function goToSummaryAndArchive() {
  if (!state.session) return;
  showLoading("正在提炼 ≤150 字母题卡片并写入 2→7→21 天间隔复习队列...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/summarize`, { method: "POST" });
    state.session = data.session;
    state.archivedQuestion = data.question;
    stopTutorTimer();
    renderSummaryStage(data.session, data.question);
    toast("已自动归档至个人错题库，并排好 2 天后首次间隔复习！", "success");
    bootstrap(true);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function renderSummaryStage(session, question) {
  stopTutorTimer();
  setStepperStage(4);
  showStageView("view-summary");
  const s = session.summary || {};

  document.getElementById("summary-mother-model").textContent = `口诀：${s.mother_model || question?.mother_model || "抓核心条件，分步验结论"}`;
  setRichHtml(document.getElementById("summary-card-text"), s.summary_card || question?.summary_card || "");

  const ul = document.getElementById("summary-pitfalls");
  ul.innerHTML = "";
  (s.pitfalls || question?.pitfalls || []).forEach((p) => {
    const li = document.createElement("li");
    li.innerHTML = renderMarkdownWithMath(p);
    ul.appendChild(li);
  });
  typesetMath(ul);

  document.getElementById("summary-tags").innerHTML = `
    <span class="tag tag-grade">${escapeHtml(s.grade || question?.grade || "初中")}</span>
    <span class="tag tag-kp">${escapeHtml(s.chapter || question?.chapter || "")} · ${escapeHtml(s.knowledge_point || question?.knowledge_point || "")}</span>
    <span class="tag tag-reason">真实错因：${escapeHtml(s.error_reason_tag || question?.error_reason_tag || "")}</span>
  `;
  const indep = Math.round(Number(s.independent_rate ?? question?.independent_rate ?? 0.8) * 100);
  document.getElementById("summary-indep-rate").textContent = `🧠 本题独立思考度：${indep}% ｜ 用时 ${fmtMMSS(session.elapsed_seconds)}`;
  document.getElementById("summary-next-review").textContent =
    `⏰ 已写入遗忘曲线队列：下次复习日期 ${s.next_review_date || "2 天后"}（阶梯：2天 → 7天 → 21天）`;
}

async function quickAdvanceTwoDays() {
  await simulateTimeTravel(2, false);
  switchTab("review");
}

// =========================================================
// TAB 2：错题库 & 2→7→21 动态复习
// =========================================================

function populateErrorReasonFilter() {
  const sel = document.getElementById("filter-reason");
  const prev = sel.value;
  sel.innerHTML = `<option value="">全部细化错因</option>`;
  state.errorReasonTags.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t.name;
    opt.textContent = t.name;
    sel.appendChild(opt);
  });
  sel.value = prev;
}

let qSearchTimer = null;
function debounceLoadQuestions() {
  clearTimeout(qSearchTimer);
  qSearchTimer = setTimeout(loadQuestionsAndReview, 250);
}

async function loadQuestionsAndReview() {
  const params = new URLSearchParams({ student_id: state.activeStudentId });
  const grade = document.getElementById("filter-grade").value;
  const reason = document.getElementById("filter-reason").value;
  const search = document.getElementById("filter-search").value.trim();
  if (grade) params.set("grade", grade);
  if (reason) params.set("error_reason", reason);
  if (search) params.set("search", search);

  try {
    const [qData, revData] = await Promise.all([
      api(`/api/questions?${params.toString()}`),
      api(`/api/reviews/due?student_id=${encodeURIComponent(state.activeStudentId)}`),
    ]);
    const a = revData.analytics;
    updateAnalyticsBadges(a);

    document.getElementById("stat-total").textContent = a.total_mistakes;
    document.getElementById("stat-due").textContent = a.due_count;
    document.getElementById("stat-mastered").textContent = a.mastered_count;
    document.getElementById("stat-quota").textContent = `${a.monthly_used}/${a.monthly_quota}`;
    document.getElementById("review-effective-date").textContent = a.effective_date;
    const off = document.getElementById("review-offset-badge");
    if (a.simulated_day_offset > 0) {
      off.textContent = `时光机 +${a.simulated_day_offset} 天`;
      off.classList.remove("hidden");
    } else {
      off.classList.add("hidden");
    }

    // 到期队列
    const dueEl = document.getElementById("due-mistakes-list");
    if (!a.due_mistakes.length) {
      dueEl.innerHTML = `<div class="empty-state">🎉 当前日期（${a.effective_date}）暂无到期错题。可点击右上角 <strong>「+2 天」</strong> 立刻验证遗忘曲线到期调度！</div>`;
    } else {
      dueEl.innerHTML = "";
      a.due_mistakes.forEach((m) => dueEl.appendChild(buildQuestionCard(m, true)));
    }

    // 全部错题库
    const grid = document.getElementById("mistakes-list");
    if (!qData.items.length) {
      grid.innerHTML = `<div class="empty-state">📚 暂无错题，去「学生伴学」做完一道示例题就会自动打标入库！</div>`;
    } else {
      grid.innerHTML = "";
      qData.items.forEach((m) => grid.appendChild(buildQuestionCard(m, false)));
    }

    // 复习日志
    const logsEl = document.getElementById("review-logs-list");
    if (!revData.logs.length) {
      logsEl.innerHTML = `<div class="muted-sm">还没有复习记录。完成一次在线或巩固卷核对后，间隔演进记录（2→7→21天）会显示在这里。</div>`;
    } else {
      logsEl.innerHTML = revData.logs
        .map(
          (l) => `
          <div class="log-item">
            <div style="display:flex; justify-content:space-between; gap:8px; flex-wrap:wrap;">
              <span>${l.is_correct ? "✅ 通过" : "❌ 再错（重置2天）"} · ${l.source === "paper" ? "周末纸质巩固卷" : l.mode === "fresh_variant" ? "微变式重测" : "原题重做"}</span>
              <span class="muted-sm">${escapeHtml((l.reviewed_at || "").slice(0, 16).replace("T", " "))} ｜ 间隔 ${l.old_interval}天→${l.new_interval}天 ｜ ${l.old_mastery}★→${l.new_mastery}★</span>
            </div>
          </div>`
        )
        .join("");
    }
  } catch (err) {
    toast(`加载失败：${err.message}`, "error");
  }
}

function buildQuestionCard(m, isDueView) {
  const card = document.createElement("div");
  card.className = `mistake-card ${m.is_due ? "due" : ""}`;
  const statusTag = m.schedule_status === "exported_pdf" ? `<span class="tag tag-kp">📄 已入周末卷</span>` : "";
  card.innerHTML = `
    <div>
      <div class="tag-group" style="margin-bottom:8px;">
        <span class="tag ${m.is_due ? "tag-due" : ""}">${escapeHtml(m.due_label)}</span>
        <span class="tag tag-grade">${escapeHtml(m.grade || "初中")}</span>
        <span class="tag tag-kp">${escapeHtml(m.knowledge_point || "")}</span>
        <span class="tag tag-reason">${escapeHtml(m.error_reason_tag || "")}</span>
        ${statusTag}
      </div>
      <div class="math-content" style="font-size:14px; font-weight:500;">${renderMarkdownWithMath(m.confirmed_text)}</div>
      <details>
        <summary>查看母题口诀卡片（间隔 ${m.interval_days || 2} 天 · 已复习 ${m.review_count || 0} 次）</summary>
        <div class="math-content" style="margin-top:6px; font-size:13px; color:#334155;">${renderMarkdownWithMath(m.summary_card || m.mother_model || "")}</div>
      </details>
    </div>
    <div class="mistake-footer">
      <div>
        <span class="stars">${renderStars(m.mastery_level)}</span>
        <span class="muted-sm">下次：${escapeHtml(m.next_review_date || "-")}</span>
      </div>
      <div style="display:flex; gap:6px; flex-wrap:wrap;">
        <button class="btn btn-primary btn-sm" onclick="startReviewTask('${m.id}', 'original')">原题重做</button>
        <button class="btn btn-outline btn-sm" onclick="startReviewTask('${m.id}', 'fresh_variant')">微变式</button>
        ${
          isDueView
            ? `<button class="btn btn-emerald btn-sm" onclick="markPaperCheckoff('${m.id}', true)" title="周末纸质巩固卷做对了">卷面✓</button>
               <button class="btn btn-amber btn-sm" onclick="markPaperCheckoff('${m.id}', false)" title="周末纸质巩固卷又错了，重置2天">卷面✕</button>`
            : `<button class="btn btn-ghost btn-sm" onclick="deleteQuestionItem('${m.id}')">删除</button>`
        }
      </div>
    </div>
  `;
  typesetMath(card);
  return card;
}

async function deleteQuestionItem(id) {
  if (!confirm("确定删除这道错题吗？")) return;
  try {
    await api(`/api/questions/${id}`, { method: "DELETE" });
    toast("已删除错题", "info");
    loadQuestionsAndReview();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function simulateTimeTravel(addDays, reset) {
  try {
    const data = await api(`/api/reviews/simulate-time?student_id=${encodeURIComponent(state.activeStudentId)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ add_days: addDays, reset }),
    });
    updateAnalyticsBadges(data.analytics);
    if (document.getElementById("tab-review").classList.contains("active")) loadQuestionsAndReview();
    if (document.getElementById("tab-admin").classList.contains("active")) loadAdminOverview();
    toast(
      reset ? "已重置为真实今天" : `⏱️ 已快进 +${addDays} 天，当前到期复习 ${data.analytics.due_count} 道`,
      data.analytics.due_count > 0 ? "success" : "info"
    );
  } catch (err) {
    toast(err.message, "error");
  }
}

async function startReviewTask(questionId, mode) {
  showLoading(mode === "fresh_variant" ? "正在生成同构微变式复习题..." : "正在加载原题...");
  try {
    const task = await api(`/api/reviews/${questionId}/task`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    state.activeReview = task;
    const card = document.getElementById("active-review-card");
    card.classList.remove("hidden");
    document.getElementById("review-mode-tag").textContent = mode === "fresh_variant" ? "✨ 微变式复习" : "📝 原题重做";
    setRichHtml(document.getElementById("review-question-display"), task.question_text);
    setRichHtml(document.getElementById("review-hint-box"), `💡 提示：${task.hint}`);
    document.getElementById("review-answer-input").value = "";
    document.getElementById("review-result-box").classList.add("hidden");
    card.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function closeActiveReview() {
  state.activeReview = null;
  document.getElementById("active-review-card").classList.add("hidden");
}

async function submitReviewAnswer() {
  if (!state.activeReview) return;
  const ans = document.getElementById("review-answer-input").value.trim();
  if (!ans) return toast("请输入复习作答", "error");
  showLoading("正在批改并更新 2→7→21 间隔调度...");
  try {
    const res = await api(`/api/reviews/${state.activeReview.question_id}/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode: state.activeReview.mode,
        question_text: state.activeReview.question_text,
        student_answer: ans,
        expected_answer: state.activeReview.expected_answer || "",
      }),
    });
    const box = document.getElementById("review-result-box");
    box.className = `variant-feedback ${res.is_correct ? "ok" : "err"}`;
    box.innerHTML = `
      <div style="font-weight:700; margin-bottom:4px;">
        ${res.is_correct ? "🎉 复习通过！间隔升级" : "📌 仍需巩固！间隔已重置为 2 天"}
        （${res.old_interval}天 → ${res.next_interval_days}天，下次 ${res.next_review_date} ｜ ${renderStars(res.new_mastery)}）
      </div>
      <div class="math-content">${renderMarkdownWithMath(res.feedback)}</div>
    `;
    box.classList.remove("hidden");
    typesetMath(box);
    await loadQuestionsAndReview();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

async function markPaperCheckoff(questionId, isCorrect) {
  try {
    const res = await api(`/api/reviews/${questionId}/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: "paper", manual_result: isCorrect }),
    });
    toast(
      isCorrect
        ? `✅ 已登记卷面做对，间隔升级至 ${res.next_interval_days} 天后（${res.next_review_date}）`
        : `📌 已登记卷面再错，间隔已重置为 2 天后回炉！`,
      isCorrect ? "success" : "info"
    );
    loadQuestionsAndReview();
  } catch (err) {
    toast(err.message, "error");
  }
}

// =========================================================
// TAB 3：家长端（周报 + 每周专属 A4 巩固卷 PDF + 主动提醒 + 月度诊断）
// =========================================================

async function loadParentTab() {
  try {
    let report;
    let preview;
    if (state.parentPortalToken) {
      const data = await api(`/api/public/parent/${encodeURIComponent(state.parentPortalToken)}/report`);
      report = data.report;
      preview = data.paper;
      const bTitle = report.teacher?.brand_title || `${report.teacher?.name || "老师"} · 家长伴学周报`;
      document.getElementById("pp-brand-title").textContent = bTitle;
      document.getElementById("pp-student-sub").textContent =
        `学生：${report.student.name}（${report.student.grade}）｜ 统计截至 ${report.effective_date}`;
    } else {
      if (!state.activeStudentId) return;
      [report, preview] = await Promise.all([
        api(`/api/parent/${encodeURIComponent(state.activeStudentId)}/weekly-report`),
        api(`/api/papers/${encodeURIComponent(state.activeStudentId)}/weekly/preview`),
      ]);
    }

    const brand = report.teacher?.brand_title || `${report.teacher?.name || "老师"}专属 · 初中数学本周突破卷`;
    document.getElementById("parent-paper-title").textContent = `《${brand}》`;
    document.getElementById("parent-paper-desc").textContent =
      `已为 ${report.student.name}（${report.student.grade}）智能抽取 ${preview.questions.length} 道题（涵盖到期复习 + 本周新错题，周期 ${preview.week_label}），附末页独立解析与母题口诀。`;

    document.getElementById("p-stat-week").textContent = `${report.conquered_this_week} 题`;
    document.getElementById("p-stat-indep").textContent = `${report.independent_rate}%`;
    document.getElementById("p-stat-mins").textContent = report.avg_minutes_per_problem ? `${report.avg_minutes_per_problem} 分` : "< 5 分";
    document.getElementById("p-stat-shield").textContent = `${report.leak_blocked_total} 次`;

    // 薄弱知识点柱状图
    const weakEl = document.getElementById("parent-weak-list");
    const maxW = Math.max(1, ...(report.weak_knowledge_points || []).map((x) => x.count));
    weakEl.innerHTML = report.weak_knowledge_points?.length
      ? report.weak_knowledge_points
          .map(
            (w) => `
          <div class="bar-row">
            <div class="bar-head"><strong>${escapeHtml(w.knowledge_point)}</strong><span>${w.count} 题</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:${Math.round((w.count / maxW) * 100)}%"></div></div>
          </div>`
          )
          .join("")
      : `<div class="muted-sm">本周暂无薄弱点数据，完成错题伴学后自动生成可视化图表。</div>`;

    // 错因分布
    const reasonEl = document.getElementById("parent-reason-list");
    const maxR = Math.max(1, ...(report.error_reasons || []).map((x) => x.count));
    reasonEl.innerHTML = report.error_reasons?.length
      ? report.error_reasons
          .map(
            (r) => `
          <div class="bar-row">
            <div class="bar-head"><span class="tag tag-reason">${escapeHtml(r.reason)}</span><span>${r.count} 次</span></div>
            <div class="bar-track"><div class="bar-fill amber" style="width:${Math.round((r.count / maxR) * 100)}%"></div></div>
          </div>`
          )
          .join("")
      : `<div class="muted-sm">暂无错因统计。</div>`;

    // 顽固漏洞清单
    const stubEl = document.getElementById("parent-stubborn-list");
    if (!report.stubborn_questions?.length) {
      stubEl.innerHTML = `<div class="empty-state">🎉 暂无反复出错的顽固漏洞，继续保持！</div>`;
    } else {
      stubEl.innerHTML = "";
      report.stubborn_questions.forEach((q) => {
        const card = document.createElement("div");
        card.className = "mistake-card due";
        card.innerHTML = `
          <div>
            <div class="tag-group" style="margin-bottom:6px;">
              <span class="tag tag-reason">再错 ${q.wrong_count || 0} 次</span>
              <span class="tag tag-kp">${escapeHtml(q.knowledge_point)}</span>
              <span class="tag">${escapeHtml(q.error_reason_tag)}</span>
            </div>
            <div class="math-content" style="font-size:13.5px;">${renderMarkdownWithMath(q.confirmed_text)}</div>
          </div>
          <div class="mistake-footer">
            <span class="stars">${renderStars(q.mastery_level)}</span>
            <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
              <span class="muted-sm">口诀：${escapeHtml(q.mother_model || "")}</span>
              ${
                state.parentPortalToken
                  ? `<button class="btn btn-emerald btn-sm" onclick="parentPortalCheckoff('${q.id}', true)">✅ 卷面做对</button>
                     <button class="btn btn-amber btn-sm" onclick="parentPortalCheckoff('${q.id}', false)">❌ 再错回炉</button>`
                  : ""
              }
            </div>
          </div>
        `;
        stubEl.appendChild(card);
        typesetMath(card);
      });
    }

    document.getElementById("parent-wechat-text").value = report.wechat_summary_text || "";

    // 真人月度诊断
    const diagEl = document.getElementById("parent-diagnoses-list");
    if (!report.diagnoses?.length) {
      diagEl.innerHTML = `<div class="muted-sm">老师尚未发布月度真人诊断（可在「老师备课看板」为该学生录制/上传月度语音或文字诊断）。</div>`;
    } else {
      diagEl.innerHTML = report.diagnoses
        .map(
          (d) => `
          <div class="diag-card">
            <div style="display:flex; justify-content:space-between; font-weight:700; margin-bottom:4px;">
              <span>📅 ${escapeHtml(d.month)} 月度真人诊断</span>
              <span class="muted-sm">${escapeHtml((d.created_at || "").slice(0, 10))}</span>
            </div>
            ${d.content ? `<div>${renderMarkdownWithMath(d.content)}</div>` : ""}
            ${d.audio_url ? `<audio controls src="${escapeHtml(d.audio_url)}"></audio>` : ""}
          </div>`
        )
        .join("");
    }
  } catch (err) {
    toast(`加载家长周报失败：${err.message}`, "error");
  }
}

function openWeeklyPaperPrint() {
  if (state.parentPortalToken) {
    window.open(`/api/public/parent/${encodeURIComponent(state.parentPortalToken)}/paper/print?limit=6`, "_blank");
    return;
  }
  window.open(`/api/papers/${encodeURIComponent(state.activeStudentId)}/weekly/print?limit=6`, "_blank");
}

function downloadWeeklyPaperPdf() {
  if (state.parentPortalToken) {
    window.open(`/api/public/parent/${encodeURIComponent(state.parentPortalToken)}/paper/pdf?limit=6`, "_blank");
    return;
  }
  window.open(`/api/papers/${encodeURIComponent(state.activeStudentId)}/weekly/pdf?limit=6`, "_blank");
}

async function parentPortalCheckoff(questionId, isCorrect) {
  if (!state.parentPortalToken) return;
  try {
    const res = await api(
      `/api/public/parent/${encodeURIComponent(state.parentPortalToken)}/checkoff/${encodeURIComponent(questionId)}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_correct: isCorrect }),
      }
    );
    toast(
      isCorrect
        ? `✅ 已登记做对！下次复习顺延至 ${res.next_interval_days} 天后（${res.next_review_date}）`
        : `📌 已登记再错，系统已重置为 2 天后重点回炉！`,
      isCorrect ? "success" : "info"
    );
    loadParentTab();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function copyWechatSummary() {
  const txt = document.getElementById("parent-wechat-text").value;
  try {
    await navigator.clipboard.writeText(txt);
    toast("已复制家长微信周报文案！", "success");
  } catch (_) {
    document.getElementById("parent-wechat-text").select();
    document.execCommand("copy");
    toast("已复制家长微信周报文案！", "success");
  }
}

async function pushParentReminder() {
  showLoading("正在推送到期复习提醒...");
  try {
    const res = await api(`/api/parent/${encodeURIComponent(state.activeStudentId)}/remind`, { method: "POST" });
    toast(res.message, res.pushed ? "success" : "info");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

// =========================================================
// TAB 4：老师 3 分钟课前备课看板 + 贴牌抬头 + 学生席位管理
// =========================================================

async function loadTeacherBoard() {
  try {
    const data = await api("/api/teacher/board");
    state.teacher = data.teacher;
    document.getElementById("t-name").value = data.teacher.name || "";
    document.getElementById("t-brand-title").value = data.teacher.brand_title || "";
    const isAdmin = state.user?.role === "admin";
    const costEl = document.getElementById("teacher-total-cost");
    costEl.classList.toggle("hidden", !isAdmin);
    if (isAdmin) {
      costEl.textContent = `本月预估总 API 成本：¥${Number(data.total_estimated_cost_rmb || 0).toFixed(2)}（${data.student_count} 个学生席位）`;
    }

    // 默认席位到期日设为 31 天后
    const expInput = document.getElementById("new-stu-expire");
    if (!expInput.value) {
      const d = new Date(Date.now() + 31 * 86400000);
      expInput.value = d.toISOString().slice(0, 10);
    }

    const board = document.getElementById("teacher-students-board");
    board.innerHTML = "";
    data.students.forEach((item) => {
      const s = item.student;
      const card = document.createElement("div");
      card.className = "prep-student-card";
      const kpHtml = item.top3_knowledge_points.length
        ? item.top3_knowledge_points
            .map((k, i) => `<span class="tag tag-kp">#${i + 1} ${escapeHtml(k.knowledge_point)} (${k.count})</span>`)
            .join(" ")
        : `<span class="muted-sm">本周暂无卡壳记录</span>`;

      const stubHtml = item.top3_stubborn.length
        ? item.top3_stubborn
            .map(
              (q, i) => `
              <div class="stubborn-mini">
                <div><strong>${i + 1}. [${escapeHtml(q.error_reason_tag)}]</strong> ${renderStars(q.mastery_level)} (再错 ${q.wrong_count || 0} 次)</div>
                <div class="math-content">${renderMarkdownWithMath((q.confirmed_text || "").slice(0, 90))}</div>
              </div>`
            )
            .join("")
        : `<div class="muted-sm">暂无错题，学生完成伴学后自动汇总至此。</div>`;

      const costPart = isAdmin ? ` ｜ 本月预估 API 成本 ¥${Number(item.estimated_cost_rmb || 0).toFixed(2)}` : "";
      const pLink = item.parent_link || "";
      card.innerHTML = `
        <div class="prep-header">
          <div>
            <strong style="font-size:16px;">${escapeHtml(s.name)}</strong>
            <span class="tag tag-grade">${escapeHtml(s.grade)}</span>
            <span class="tag">📱 ${escapeHtml(s.phone || "未绑手机")}</span>
            <div class="muted-sm">有效期至 ${escapeHtml((s.expire_at || "长期").slice(0, 10))}${costPart}</div>
          </div>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            ${pLink ? `<button class="btn btn-amber btn-sm" onclick="copyTextValue('${escapeHtml(pLink)}', '已复制家长免登专属周报链接，可直接发家长微信！')">🔗 复制家长专属链接</button>` : ""}
            <button class="btn btn-outline btn-sm" onclick="resetStudentPassword('${s.id}', '${escapeHtml(s.name)}')">🔑 重置密码</button>
            <button class="btn btn-outline btn-sm" onclick="switchToStudentFromBoard('${s.id}')">周报预览</button>
            <button class="btn btn-primary btn-sm" onclick="openDiagnosisModal('${s.id}', '${escapeHtml(s.name)}')">🎙️ 发月度诊断</button>
            <a class="btn btn-emerald btn-sm" href="/api/papers/${s.id}/weekly/print" target="_blank" style="text-decoration:none;">📄 本周卷</a>
          </div>
        </div>

        <div class="bar-row">
          <div class="bar-head">
            <span>席位月度额度（防共享薅羊毛）</span>
            <span><strong>${item.monthly_used}</strong> / ${item.monthly_quota} 题 (${item.quota_percent}%)</span>
          </div>
          <div class="bar-track"><div class="bar-fill ${item.quota_percent > 85 ? "amber" : "emerald"}" style="width:${item.quota_percent}%"></div></div>
        </div>

        <div class="prep-subcard">
          <div style="font-weight:700; margin-bottom:6px;">🎯 课前 3 分钟速览 · 本周卡壳 Top 3 知识点（首要错因：${escapeHtml(item.top_error_reason)}）</div>
          <div class="tag-group">${kpHtml}</div>
        </div>

        <div class="prep-subcard">
          <div style="font-weight:700; margin-bottom:4px;">🔥 最顽固 Top 3 错题（上课直接讲这 3 道）</div>
          ${stubHtml}
        </div>
      `;
      board.appendChild(card);
      typesetMath(card);
    });
  } catch (err) {
    toast(`加载老师看板失败：${err.message}`, "error");
  }
}

async function switchToStudentFromBoard(studentId) {
  state.activeStudentId = studentId;
  document.getElementById("student-switcher").value = studentId;
  await bootstrap(true);
  switchTab("parent");
}

async function saveTeacherBranding() {
  if (!state.teacher) return;
  const name = document.getElementById("t-name").value.trim();
  const brand_title = document.getElementById("t-brand-title").value.trim();
  try {
    state.teacher = await api(`/api/teacher/${state.teacher.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, brand_title }),
    });
    document.getElementById("topbar-brand-sub").textContent = state.teacher.brand_title || state.teacher.name;
    toast("老师自定义贴牌抬头已保存！周末巩固卷与家长周报已同步更新。", "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

async function copyTextValue(val, okMsg) {
  try {
    await navigator.clipboard.writeText(val);
    toast(okMsg || "已复制", "success");
  } catch (_) {
    window.prompt("请复制以下链接：", val);
  }
}

async function resetStudentPassword(studentId, studentName) {
  const newPwd = window.prompt(`为学生「${studentName}」设置新登录密码（至少 6 位）：`, "student123");
  if (!newPwd) return;
  if (newPwd.trim().length < 6) return toast("密码长度不能少于 6 位", "error");
  try {
    await api(`/api/students/${studentId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: newPwd.trim() }),
    });
    toast(`已重置学生「${studentName}」的登录密码！`, "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

async function createStudentSeat() {
  const name = document.getElementById("new-stu-name").value.trim();
  const phone = document.getElementById("new-stu-phone").value.trim();
  const password = document.getElementById("new-stu-password").value.trim();
  if (!name) return toast("请填写学生姓名", "error");
  if (!phone) return toast("请填写学生登录手机号", "error");
  if (password.length < 6) return toast("初始密码不少于 6 位", "error");
  try {
    const stu = await api("/api/students", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        teacher_id: state.teacher?.id || "",
        name,
        grade: document.getElementById("new-stu-grade").value,
        phone,
        password,
        monthly_quota: Number(document.getElementById("new-stu-quota").value || 150),
        expire_at: document.getElementById("new-stu-expire").value,
        parent_webhook: document.getElementById("new-stu-webhook").value.trim(),
      }),
    });
    document.getElementById("new-stu-name").value = "";
    document.getElementById("new-stu-phone").value = "";
    document.getElementById("new-stu-webhook").value = "";
    toast(`已开通学生席位「${stu.name}」（登录手机：${stu.phone}，家长专属链接已生成）`, "success");
    await bootstrap(true);
    loadTeacherBoard();
  } catch (err) {
    toast(err.message, "error");
  }
}

// =========================================================
// TAB 5：平台管理员总控端（仅设计者/超级管理员可见）
// =========================================================

async function loadAdminOverview() {
  try {
    const data = await api("/api/admin/overview");
    document.getElementById("adm-stat-teachers").textContent = data.teacher_count;
    document.getElementById("adm-stat-students").textContent = data.student_count;
    document.getElementById("adm-stat-sessions").textContent = `${data.monthly_sessions} 题`;
    document.getElementById("adm-stat-cost").textContent = `¥${Number(data.platform_estimated_cost_rmb || 0).toFixed(2)}`;
    document.getElementById("adm-date-info").textContent =
      `当前有效日期：${data.effective_date}` + (data.simulated_day_offset > 0 ? `（时光机已快进 +${data.simulated_day_offset} 天）` : "");

    const list = document.getElementById("adm-teachers-list");
    list.innerHTML = "";
    data.teachers.forEach((row) => {
      const t = row.teacher;
      const active = t.is_active !== false;
      const card = document.createElement("div");
      card.className = "prep-student-card";
      card.innerHTML = `
        <div class="prep-header">
          <div>
            <strong style="font-size:16px;">${escapeHtml(t.name)}</strong>
            <span class="tag ${active ? "tag-emerald" : "tag-reason"}">${active ? "正常" : "已停用"}</span>
            <span class="tag">📱 ${escapeHtml(t.phone || "未绑手机")}</span>
            <div class="muted-sm">贴牌抬头：${escapeHtml(t.brand_title || "未设置")}</div>
          </div>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button class="btn btn-outline btn-sm" onclick="adminResetTeacherPwd('${t.id}', '${escapeHtml(t.name)}')">🔑 重置密码</button>
            <button class="btn ${active ? "btn-amber" : "btn-emerald"} btn-sm" onclick="adminToggleTeacher('${t.id}', ${!active})">${active ? "停用" : "启用"}</button>
          </div>
        </div>
        <div class="prep-subcard" style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px;">
          <span>名下学生：<strong>${row.student_count}</strong> 人</span>
          <span>本月伴学：<strong>${row.monthly_sessions}</strong> 题</span>
          <span>累计错题：<strong>${row.total_mistakes}</strong> 道</span>
          <span>本月预估 API 成本：<strong>¥${Number(row.estimated_cost_rmb || 0).toFixed(2)}</strong></span>
        </div>
      `;
      list.appendChild(card);
    });
  } catch (err) {
    toast(`加载平台大盘失败：${err.message}`, "error");
  }
}

async function adminCreateTeacher() {
  const name = document.getElementById("adm-new-t-name").value.trim();
  const phone = document.getElementById("adm-new-t-phone").value.trim();
  const password = document.getElementById("adm-new-t-pwd").value.trim() || "teacher123";
  const brand_title = document.getElementById("adm-new-t-brand").value.trim();
  if (!name || !phone) return toast("请填写老师姓名和登录手机号", "error");
  try {
    const t = await api("/api/admin/teachers", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, phone, password, brand_title }),
    });
    document.getElementById("adm-new-t-name").value = "";
    document.getElementById("adm-new-t-phone").value = "";
    document.getElementById("adm-new-t-brand").value = "";
    toast(`已开通合作老师「${t.name}」（登录手机：${t.phone}）`, "success");
    loadAdminOverview();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function adminToggleTeacher(teacherId, nextActive) {
  try {
    await api(`/api/admin/teachers/${teacherId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_active: nextActive }),
    });
    toast(nextActive ? "已启用老师账号" : "已停用老师账号", "info");
    loadAdminOverview();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function adminResetTeacherPwd(teacherId, teacherName) {
  const newPwd = window.prompt(`为老师「${teacherName}」设置新密码（至少 6 位）：`, "teacher123");
  if (!newPwd || newPwd.trim().length < 6) return;
  try {
    await api(`/api/admin/teachers/${teacherId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: newPwd.trim() }),
    });
    toast(`已重置老师「${teacherName}」密码！`, "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

function openDiagnosisModal(studentId, studentName) {
  document.getElementById("diag-student-id").value = studentId;
  document.getElementById("diag-student-name").value = studentName;
  document.getElementById("diag-month").value = new Date().toISOString().slice(0, 7);
  document.getElementById("diag-content").value = "";
  document.getElementById("diag-audio").value = "";
  document.getElementById("diagnosis-modal").classList.remove("hidden");
}

function closeDiagnosisModal() {
  document.getElementById("diagnosis-modal").classList.add("hidden");
}

async function submitMonthlyDiagnosis() {
  const form = new FormData();
  form.append("student_id", document.getElementById("diag-student-id").value);
  form.append("month", document.getElementById("diag-month").value.trim());
  form.append("content", document.getElementById("diag-content").value.trim());
  const audioFile = document.getElementById("diag-audio").files?.[0];
  if (audioFile) form.append("audio", audioFile);

  showLoading("正在发布月度真人诊断到家长端...");
  try {
    await api("/api/teacher/diagnoses", { method: "POST", body: form });
    toast("月度真人诊断已发布！家长端立即可见。", "success");
    closeDiagnosisModal();
    loadTeacherBoard();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

// =========================================================
// 三插槽模型配置弹窗
// =========================================================

async function openSettingsModal() {
  try {
    const cfg = await api("/api/settings");
    state.config = cfg;
    state.presets = cfg.presets || {};

    const sel = document.getElementById("set-provider");
    sel.innerHTML = "";
    Object.entries(state.presets).forEach(([k, p]) => {
      const opt = document.createElement("option");
      opt.value = k;
      opt.textContent = p.label;
      sel.appendChild(opt);
    });
    sel.value = cfg.provider || "qwen";
    document.getElementById("set-shared-key").value = "";

    ["pre_check", "blueprint", "tutor"].forEach((slot) => {
      const s = cfg.slots[slot] || {};
      document.getElementById(`slot-${slot}-status`).textContent = s.has_api_key ? `（已配：${s.api_key_masked}）` : "（未配 Key）";
      document.getElementById(`slot-${slot}-url`).value = s.base_url || "";
      document.getElementById(`slot-${slot}-model`).value = s.model || "";
      document.getElementById(`slot-${slot}-max`).value = s.max_tokens || 1500;
      document.getElementById(`slot-${slot}-key`).value = "";
    });

    document.getElementById("set-review-strategy").value = cfg.review_strategy || "srs_2_7_21";
    document.getElementById("set-webhook").value = cfg.notify_webhook_url || "";
    document.getElementById("settings-test-result").classList.add("hidden");
    document.getElementById("settings-modal").classList.remove("hidden");
  } catch (err) {
    toast(err.message, "error");
  }
}

function closeSettingsModal() {
  document.getElementById("settings-modal").classList.add("hidden");
}

function onProviderPresetChange() {
  const p = state.presets[document.getElementById("set-provider").value];
  if (!p) return;
  ["pre_check", "blueprint", "tutor"].forEach((slot) => {
    if (p[slot]) {
      document.getElementById(`slot-${slot}-url`).value = p[slot].base_url;
      document.getElementById(`slot-${slot}-model`).value = p[slot].model;
    }
  });
}

function collectSettingsPayload() {
  const slots = {};
  ["pre_check", "blueprint", "tutor"].forEach((slot) => {
    slots[slot] = {
      base_url: document.getElementById(`slot-${slot}-url`).value.trim(),
      model: document.getElementById(`slot-${slot}-model`).value.trim(),
      max_tokens: Number(document.getElementById(`slot-${slot}-max`).value || 1500),
      api_key: document.getElementById(`slot-${slot}-key`).value.trim(),
    };
  });
  return {
    provider: document.getElementById("set-provider").value,
    shared_api_key: document.getElementById("set-shared-key").value.trim(),
    slots,
    review_strategy: document.getElementById("set-review-strategy").value,
    notify_webhook_url: document.getElementById("set-webhook").value.trim(),
  };
}

async function saveSettings(silent = false) {
  try {
    state.config = await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(collectSettingsPayload()),
    });
    updateModeChip();
    if (!silent) {
      toast("三插槽模型与风控配置已保存生效！", "success");
      closeSettingsModal();
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function clearApiKeysToDemo() {
  if (!confirm("确定要清空所有已配置的大模型 API Key 并切回免费演示模式吗？")) return;
  try {
    state.config = await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ shared_api_key: "__CLEAR__" }),
    });
    updateModeChip();
    toast("已切回内置免费演示模式", "info");
    closeSettingsModal();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function testSettingsConnection() {
  await saveSettings(true);
  showLoading("正在并行验证三个插槽的模型连通性...");
  try {
    const res = await api("/api/settings/test", { method: "POST" });
    const box = document.getElementById("settings-test-result");
    box.className = `variant-feedback ${res.ok ? "ok" : "err"}`;
    if (res.demo) {
      box.textContent = `✅ ${res.reply}`;
    } else {
      box.innerHTML = Object.entries(res.slots || {})
        .map(([k, v]) => `<div>${v.ok ? "✅" : "❌"} <strong>${k.toUpperCase()}</strong>: ${escapeHtml(v.detail)}</div>`)
        .join("");
    }
    box.classList.remove("hidden");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

window.addEventListener("DOMContentLoaded", initApp);
