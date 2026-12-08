/* 数智伴学 · 初中数学 AI 智能体前端逻辑 */

const state = {
  config: null,
  session: null,
  readyForExpand: false,
  archivedMistake: null,
  activeReview: null,
  presets: {},
  errorReasonTags: [],
};

// ==========================================
// 工具函数：API 请求、LaTeX 渲染、Toast、Loading
// ==========================================

async function api(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `请求失败 (${res.status})`);
  }
  return data;
}

function showLoading(text = "AI 老师正在认真思考与验算中...") {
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
  setTimeout(() => el.remove(), 3400);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/**
 * 轻量 Markdown -> HTML，同时完整保护 $...$ 和 $$...$$ 公式不被破坏
 */
function renderMarkdownWithMath(rawText) {
  const text = String(rawText || "");
  const mathHolders = [];
  const protectedText = text.replace(/(\$\$[\s\S]+?\$\$|\$[^\n$]+?\$)/g, (m) => {
    const idx = mathHolders.length;
    mathHolders.push(m);
    return `@@MATH_${idx}@@`;
  });

  let html = escapeHtml(protectedText)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\n/g, "<br>");

  mathHolders.forEach((math, idx) => {
    html = html.replace(`@@MATH_${idx}@@`, math);
  });
  return html;
}

function typesetMath(element) {
  if (!element || typeof renderMathInElement !== "function") return;
  try {
    renderMathInElement(element, {
      delimiters: [
        { left: "$$", right: "$$", display: true },
        { left: "$", right: "$", display: false },
      ],
      throwOnError: false,
    });
  } catch (_) {
    // 忽略局部公式解析异常
  }
}

function setRichHtml(el, rawText) {
  if (!el) return;
  el.innerHTML = renderMarkdownWithMath(rawText);
  typesetMath(el);
}

function insertSymbol(inputId, symbol) {
  const el = document.getElementById(inputId);
  if (!el) return;
  const start = el.selectionStart || el.value.length;
  const end = el.selectionEnd || el.value.length;
  el.value = el.value.slice(0, start) + symbol + el.value.slice(end);
  el.focus();
  el.selectionStart = el.selectionEnd = start + symbol.length;
}

function renderStars(level) {
  const n = Math.max(0, Math.min(5, Number(level) || 0));
  return "★".repeat(n) + "☆".repeat(5 - n);
}

// ==========================================
// 初始化与顶部导航
// ==========================================

async function bootstrap() {
  try {
    const data = await api("/api/bootstrap");
    state.config = data.config;
    state.presets = data.config.presets || {};
    state.errorReasonTags = data.error_reason_tags || [];

    updateModeChip();
    renderSampleProblems(data.sample_problems || []);
    renderRecentSessions(data.recent_sessions || []);
    populateErrorReasonFilter();
    updateAnalyticsBadges(data.analytics);
    initUploadHandlers();
  } catch (err) {
    toast(`初始化失败：${err.message}`, "error");
  }
}

function updateModeChip() {
  const chip = document.getElementById("mode-chip");
  const text = document.getElementById("mode-chip-text");
  if (!state.config) return;
  if (state.config.is_demo_mode) {
    chip.classList.remove("live");
    text.textContent = "演示模式（点此配置 API Key）";
  } else {
    chip.classList.add("live");
    text.textContent = `已接入 ${state.config.text_model}`;
  }
}

function updateAnalyticsBadges(analytics) {
  if (!analytics) return;
  document.getElementById("nav-mistake-count").textContent = analytics.total_mistakes || 0;

  const dueBadge = document.getElementById("nav-due-count");
  const dueBanner = document.getElementById("due-banner");
  const dueMsg = document.getElementById("due-banner-msg");

  if (analytics.due_count > 0) {
    dueBadge.textContent = analytics.due_count;
    dueBadge.classList.remove("hidden");
    dueBanner.classList.remove("hidden");
    dueMsg.textContent = `复习提醒：当前日期 ${analytics.effective_date}，你有 ${analytics.due_count} 道历史错题已到期，建议立即复习巩固、查漏补缺！`;
  } else {
    dueBadge.classList.add("hidden");
    dueBanner.classList.add("hidden");
  }
}

function switchTab(tabName) {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `tab-${tabName}`);
  });
  if (tabName === "mistakes") {
    loadMistakes();
  } else if (tabName === "review") {
    loadReviewCenter();
  }
}

// ==========================================
// TAB 1: 拍照传题 & 7 步学习状态机
// ==========================================

function initUploadHandlers() {
  const fileInput = document.getElementById("file-input");
  const zone = document.getElementById("upload-zone");

  fileInput.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (file) uploadImageFile(file);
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
    const file = e.dataTransfer.files?.[0];
    if (file) uploadImageFile(file);
  });

  // 支持 Ctrl+V 直接粘贴数学题截图
  window.addEventListener("paste", (e) => {
    const studyActive = document.getElementById("tab-study").classList.contains("active");
    const uploadVisible = !document.getElementById("view-upload").classList.contains("hidden");
    if (!studyActive || !uploadVisible) return;
    const items = e.clipboardData?.items || [];
    for (const item of items) {
      if (item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          toast("检测到剪贴板题目截图，正在识别...", "info");
          uploadImageFile(file);
          break;
        }
      }
    }
  });

  // 启发对话回车发送
  const tutorInput = document.getElementById("tutor-input");
  tutorInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendTutorMessage(false);
    }
  });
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
    div.onclick = () => startWithProblemText(item.text);
    list.appendChild(div);
    typesetMath(div);
  });
}

function renderRecentSessions(sessions) {
  const box = document.getElementById("recent-sessions-box");
  const list = document.getElementById("recent-sessions-list");
  if (!sessions || sessions.length === 0) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  const stageLabels = {
    CONFIRM_PROBLEM: "待核对题干",
    HEURISTIC_TUTOR: "启发讲解中",
    KNOWLEDGE_EXPAND: "知识点拓展",
    VARIANT_PRACTICE: "变式闯关中",
    COMPLETED: "已完成归档",
  };
  list.innerHTML = "";
  sessions.slice(0, 5).forEach((s) => {
    const item = document.createElement("div");
    item.className = "recent-item";
    const snippet = (s.problem_text || "").replace(/\$/g, "").slice(0, 36);
    item.innerHTML = `
      <span>${escapeHtml(snippet)}${snippet.length >= 36 ? "..." : ""}</span>
      <span class="tag">${stageLabels[s.stage] || s.stage}</span>
    `;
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
  document.getElementById("btn-new-session").style.display =
    viewId === "view-upload" ? "none" : "inline-flex";
}

function resetToNewProblem() {
  state.session = null;
  state.readyForExpand = false;
  state.archivedMistake = null;
  setStepperStage(1);
  showStageView("view-upload");
  bootstrap();
}

async function uploadImageFile(file) {
  showLoading("多模态视觉模型正在识别题目公式与图形...");
  try {
    const form = new FormData();
    form.append("file", file);
    const data = await api("/api/sessions/upload", { method: "POST", body: form });
    state.session = data.session;
    renderConfirmStage(data.session, data.ocr?.confidence_note || "", Boolean(data.ocr?.is_demo_fallback));
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

async function startFromTextInput() {
  const txt = document.getElementById("manual-problem-input").value.trim();
  if (!txt) return toast("请先输入数学题目，或直接拍照上传", "error");
  await startWithProblemText(txt);
}

async function startWithProblemText(text) {
  showLoading("正在创建伴学会话...");
  try {
    const data = await api("/api/sessions/text", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ problem_text: text }),
    });
    state.session = data.session;
    renderConfirmStage(data.session, "");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

async function resumeSession(sessionId) {
  showLoading("正在恢复学习进度...");
  try {
    const data = await api(`/api/sessions/${sessionId}`);
    state.session = data.session;
    state.archivedMistake = data.mistake;
    syncViewWithSession(data.session, data.mistake);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function syncViewWithSession(session, mistake = null) {
  switch (session.stage) {
    case "CONFIRM_PROBLEM":
      renderConfirmStage(session, "");
      break;
    case "HEURISTIC_TUTOR":
      state.readyForExpand = session.heuristic_round >= 2;
      renderTutorStage(session);
      break;
    case "KNOWLEDGE_EXPAND":
      renderExpandStage(session);
      break;
    case "VARIANT_PRACTICE":
      renderVariantsStage(session);
      break;
    case "COMPLETED":
      renderSummaryStage(session, mistake);
      break;
    default:
      resetToNewProblem();
  }
}

function renderConfirmStage(session, ocrNote, isDemoFallback = false) {
  setStepperStage(1);
  showStageView("view-confirm");

  const noteEl = document.getElementById("confirm-ocr-note");
  if (ocrNote) {
    if (isDemoFallback) {
      noteEl.style.background = "#fffbeb";
      noteEl.style.borderColor = "#f59e0b";
      noteEl.style.color = "#92400e";
      noteEl.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;"><span>${escapeHtml(ocrNote)}</span><button class="btn btn-amber btn-sm" onclick="openSettingsModal()">⚙️ 立即填入 API Key</button></div>`;
    } else {
      noteEl.style.background = "";
      noteEl.style.borderColor = "";
      noteEl.style.color = "";
      noteEl.textContent = `📷 识题说明：${ocrNote}`;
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
  document.getElementById("confirm-geometry-desc").value = session.geometry_desc || "";
  document.getElementById("confirm-stuck-note").value = session.student_stuck_note || "";
  renderConfirmPreview();
}

function renderConfirmPreview() {
  const txt = document.getElementById("confirm-problem-text").value;
  setRichHtml(document.getElementById("confirm-math-preview"), txt);
}

async function confirmProblemAndStart() {
  if (!state.session) return;
  const problemText = document.getElementById("confirm-problem-text").value.trim();
  const geometryDesc = document.getElementById("confirm-geometry-desc").value.trim();
  const stuckNote = document.getElementById("confirm-stuck-note").value.trim();
  if (!problemText) return toast("题干不能为空", "error");

  showLoading("AI 数学老师正在准备第一步启发引导...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/confirm`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        problem_text: problemText,
        geometry_desc: geometryDesc,
        student_stuck_note: stuckNote,
      }),
    });
    state.session = data.session;
    state.readyForExpand = false;
    renderTutorStage(data.session);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function renderTutorStage(session) {
  setStepperStage(2);
  showStageView("view-tutor");
  setRichHtml(document.getElementById("tutor-problem-display"), session.problem_text);

  const box = document.getElementById("tutor-chat-messages");
  box.innerHTML = "";
  (session.tutor_messages || []).forEach((m) => {
    const row = document.createElement("div");
    row.className = `msg-row ${m.role}`;
    row.innerHTML = `
      <div class="msg-avatar">${m.role === "assistant" ? "师" : "我"}</div>
      <div class="msg-bubble">${renderMarkdownWithMath(m.content)}</div>
    `;
    box.appendChild(row);
    typesetMath(row);
  });
  box.scrollTop = box.scrollHeight;

  const btnExpand = document.getElementById("btn-go-expand");
  const hintText = document.getElementById("tutor-unlock-hint");
  const canProceed = state.readyForExpand || (session.heuristic_round || 0) >= 1;
  btnExpand.disabled = !canProceed;

  if (state.readyForExpand) {
    hintText.textContent = "🎉 你已打通本题核心思路！请点击右侧按钮进入知识点与易错点拓展。";
    btnExpand.classList.add("btn-lg");
  } else if (canProceed) {
    hintText.textContent = "💡 你可以继续追问细节，或者现在点击右侧进入知识点与易错点拓展。";
  } else {
    hintText.textContent = "💡 请先回答 AI 老师的第一个启发问题，迈出独立思考第一步！";
  }
}

async function sendTutorMessage(requestHint = false) {
  if (!state.session) return;
  const input = document.getElementById("tutor-input");
  const msg = input.value.trim();
  if (!requestHint && !msg) return toast("请输入你的思考，或点「给点提示」", "error");

  showLoading(requestHint ? "AI 老师正在为你准备阶梯提示..." : "AI 老师正在点评你的思路...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/tutor`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: msg, request_hint: requestHint }),
    });
    input.value = "";
    state.session = data.session;
    if (data.ready_for_next_stage) state.readyForExpand = true;
    renderTutorStage(data.session);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

async function goToKnowledgeExpand() {
  if (!state.session) return;
  showLoading("正在梳理关联知识点与高频易错大坑...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/expand`, { method: "POST" });
    state.session = data.session;
    renderExpandStage(data.session);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function renderExpandStage(session) {
  setStepperStage(3);
  showStageView("view-expand");
  const exp = session.knowledge_expansion || {};

  document.getElementById("expand-core-point").textContent = exp.core_point || "核心知识点拓展";

  const fillList = (id, items) => {
    const ul = document.getElementById(id);
    ul.innerHTML = "";
    (items || []).forEach((txt) => {
      const li = document.createElement("li");
      li.innerHTML = renderMarkdownWithMath(txt);
      ul.appendChild(li);
    });
    typesetMath(ul);
  };

  fillList("expand-prereq", exp.prerequisite_points);
  fillList("expand-related", exp.related_points);
  fillList("expand-pitfalls", exp.pitfalls);
  setRichHtml(document.getElementById("expand-exam-patterns"), exp.exam_patterns || "");
}

async function goToVariantPractice() {
  if (!state.session) return;
  showLoading("命题引擎正在生成 3 道梯度变式题并用 SymPy 验算...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/variants`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ count: 3 }),
    });
    state.session = data.session;
    renderVariantsStage(data.session);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function renderVariantsStage(session) {
  setStepperStage(4);
  showStageView("view-variants");

  const variants = session.variants || [];
  const passedCount = variants.filter((v) => v.status === "passed").length;
  const allPassed = variants.length > 0 && passedCount === variants.length;

  document.getElementById("variant-progress-pill").textContent = `已完成 ${passedCount} / ${variants.length} 关`;

  const container = document.getElementById("variants-container");
  container.innerHTML = "";

  variants.forEach((v, idx) => {
    const prevPassed = idx === 0 || variants[idx - 1].status === "passed";
    const locked = !prevPassed && v.status !== "passed";

    const card = document.createElement("div");
    card.className = `variant-card ${locked ? "locked" : ""} ${v.status === "passed" ? "passed" : ""} ${v.status === "wrong" ? "wrong" : ""}`;

    const ver = v.verification || {};
    const verClass = ver.status === "passed" ? "ok" : "";
    const verLabel = ver.status === "passed" ? "✓ SymPy 验算通过" : ver.note || "AI 复核";

    const statusBadge =
      v.status === "passed"
        ? `<span class="tag tag-emerald">✅ 已通关</span>`
        : locked
        ? `<span class="tag">🔒 完成上一关解锁</span>`
        : `<span class="tag tag-grade">🔥 待作答</span>`;

    const inputId = `variant-input-${idx}`;
    card.innerHTML = `
      <div class="variant-top">
        <div class="variant-level">${escapeHtml(v.level)}</div>
        <div style="display:flex; gap:6px; align-items:center;">
          <span class="verify-badge ${verClass}">${escapeHtml(verLabel)}</span>
          ${statusBadge}
        </div>
      </div>
      <div class="variant-question math-content">${renderMarkdownWithMath(v.question)}</div>
      ${
        locked
          ? `<div class="muted-sm">先拿下前面一关，这道题会自动解锁！</div>`
          : `
            <div class="math-toolbar" style="margin-top:6px;">
              <button type="button" class="sym-btn" onclick="insertSymbol('${inputId}', '≠')">≠</button>
              <button type="button" class="sym-btn" onclick="insertSymbol('${inputId}', '≥')">≥</button>
              <button type="button" class="sym-btn" onclick="insertSymbol('${inputId}', '≤')">≤</button>
              <button type="button" class="sym-btn" onclick="insertSymbol('${inputId}', '±')">±</button>
              <button type="button" class="sym-btn" onclick="insertSymbol('${inputId}', '√')">√</button>
            </div>
            <div style="display:flex; gap:10px; align-items:flex-start;">
              <input id="${inputId}" class="input" value="${escapeHtml(v.student_answer || "")}" placeholder="写出你的答案（例如：k < 4 且 k ≠ 2）..." ${
                v.status === "passed" ? "disabled" : ""
              } />
              ${
                v.status === "passed"
                  ? ""
                  : `<button class="btn btn-primary" style="white-space:nowrap;" onclick="submitVariant(${idx})">提交批改</button>`
              }
            </div>
          `
      }
      ${
        v.feedback
          ? `<div class="variant-feedback ${v.status === "passed" ? "ok" : "err"} math-content">${renderMarkdownWithMath(v.feedback)}</div>`
          : ""
      }
    `;
    container.appendChild(card);
    typesetMath(card);
  });

  const btnSummary = document.getElementById("btn-go-summary");
  const lockTip = document.getElementById("variant-lock-tip");
  btnSummary.disabled = !allPassed;
  if (allPassed) {
    btnSummary.textContent = "🎉 全部通关！提炼解题套路并自动存入错题库 →";
    lockTip.textContent = "✅ 太厉害了！3 道变式题全部攻克，马上收官总结并入库！";
  } else {
    btnSummary.textContent = "🔒 全部通关后解锁总结与归档";
    lockTip.textContent = `🔒 还差 ${variants.length - passedCount} 道变式题未通关，必须全部做对才能进入总结！`;
  }
}

async function submitVariant(idx) {
  if (!state.session) return;
  const input = document.getElementById(`variant-input-${idx}`);
  const ans = input.value.trim();
  if (!ans) return toast("请写出你的答案再提交哦", "error");

  showLoading("正在结合 SymPy 验算器批改你的变式题...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/variants/submit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ variant_index: idx, student_answer: ans }),
    });
    state.session = data.session;
    renderVariantsStage(data.session);
    if (data.is_correct) {
      toast(data.all_passed ? "🎉 全部变式题通关！已解锁最终总结！" : "✅ 回答正确，已解锁下一关！", "success");
    } else {
      toast("还差一点点，看看 AI 老师的纠错提示再订正一次！", "error");
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

async function goToSummaryAndArchive() {
  if (!state.session) return;
  showLoading("正在提炼解题套路、自动打知识点/错因标签并存入错题库...");
  try {
    const data = await api(`/api/sessions/${state.session.id}/summarize`, { method: "POST" });
    state.session = data.session;
    state.archivedMistake = data.mistake;
    renderSummaryStage(data.session, data.mistake);
    toast("已自动归档至个人错题库，并排好到期复习计划！", "success");
    // 刷新顶部统计徽章
    const boot = await api("/api/bootstrap");
    updateAnalyticsBadges(boot.analytics);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

function renderSummaryStage(session, mistake) {
  setStepperStage(5);
  showStageView("view-summary");
  const s = session.summary || {};

  document.getElementById("summary-pattern-name").textContent = s.pattern_name || "解题套路总结";
  setRichHtml(document.getElementById("summary-mnemonic"), s.mnemonic || "");
  setRichHtml(document.getElementById("summary-advice"), s.personal_advice || "");

  const ol = document.getElementById("summary-key-steps");
  ol.innerHTML = "";
  (s.key_steps || []).forEach((step) => {
    const li = document.createElement("li");
    li.innerHTML = renderMarkdownWithMath(step);
    ol.appendChild(li);
  });
  typesetMath(ol);

  const tagsEl = document.getElementById("summary-archive-tags");
  tagsEl.innerHTML = `
    <span class="tag tag-grade">${escapeHtml(s.grade || mistake?.grade || "初中")}</span>
    <span class="tag tag-kp">${escapeHtml(s.chapter || mistake?.chapter || "")} · ${escapeHtml(s.knowledge_point || mistake?.knowledge_point || "")}</span>
    <span class="tag tag-reason">错因：${escapeHtml(s.error_reason || mistake?.error_reason || "")}</span>
    <span class="tag">难度：${escapeHtml(s.difficulty || mistake?.difficulty || "中等")}</span>
  `;

  const nextDate = mistake?.next_review_at ? mistake.next_review_at.slice(0, 10) : "15 天后";
  document.getElementById("summary-next-review").textContent = `⏰ 下次自动推送复习日期：${nextDate}（初始掌握度 ${renderStars(mistake?.mastery_level || 1)}）`;
}

async function quickTimeTravelToTestReview() {
  await simulateTimeTravel(15, false);
  switchTab("review");
}

// ==========================================
// TAB 2: 个人错题库与薄弱点诊断
// ==========================================

function populateErrorReasonFilter() {
  const sel = document.getElementById("filter-reason");
  sel.innerHTML = `<option value="">全部错因</option>`;
  state.errorReasonTags.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t.name;
    opt.textContent = t.name;
    sel.appendChild(opt);
  });
}

let searchTimer = null;
function debounceLoadMistakes() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadMistakes, 260);
}

async function loadMistakes() {
  const grade = document.getElementById("filter-grade").value;
  const reason = document.getElementById("filter-reason").value;
  const search = document.getElementById("filter-search").value.trim();

  const params = new URLSearchParams();
  if (grade) params.set("grade", grade);
  if (reason) params.set("error_reason", reason);
  if (search) params.set("search", search);

  try {
    const data = await api(`/api/mistakes?${params.toString()}`);
    const a = data.analytics;
    updateAnalyticsBadges(a);

    document.getElementById("stat-total").textContent = a.total_mistakes;
    document.getElementById("stat-due").textContent = a.due_count;
    document.getElementById("stat-mastered").textContent = a.mastered_count;

    // 薄弱知识点
    const weakEl = document.getElementById("weak-points-list");
    weakEl.innerHTML = a.weak_points.length
      ? a.weak_points
          .map(
            (w) => `
          <div class="analytics-row">
            <span><strong>${escapeHtml(w.knowledge_point)}</strong>（${w.count} 题）</span>
            <span class="stars" title="平均掌握度 ${w.avg_mastery}/5">${renderStars(Math.round(w.avg_mastery))} ${w.avg_mastery}</span>
          </div>`
          )
          .join("")
      : `<div class="muted-sm">暂无错题数据，去「拍照伴学」做完一道题就会自动归档到这里！</div>`;

    // 高频错因
    const reasonEl = document.getElementById("error-reasons-list");
    reasonEl.innerHTML = a.error_reasons.length
      ? a.error_reasons
          .map(
            (r) => `
          <div class="analytics-row">
            <span class="tag tag-reason">${escapeHtml(r.reason)}</span>
            <strong>${r.count} 次</strong>
          </div>`
          )
          .join("")
      : `<div class="muted-sm">完成题目学习后，系统会自动分析你的高频丢分原因。</div>`;

    // 错题卡片
    const grid = document.getElementById("mistakes-list");
    if (!data.items.length) {
      grid.innerHTML = `<div class="empty-state">📚 还没有匹配的错题。去「拍照伴学」体验一道示例题，通关后会自动打标收纳进来！</div>`;
      return;
    }

    grid.innerHTML = "";
    data.items.forEach((m) => {
      const card = document.createElement("div");
      card.className = `mistake-card ${m.is_due ? "due" : ""}`;
      card.innerHTML = `
        <div>
          <div class="tag-group" style="margin-bottom:8px;">
            <span class="tag tag-grade">${escapeHtml(m.grade)}</span>
            <span class="tag tag-kp">${escapeHtml(m.knowledge_point)}</span>
            <span class="tag tag-reason">${escapeHtml(m.error_reason)}</span>
            <span class="tag ${m.is_due ? "tag-due" : ""}">${escapeHtml(m.due_label)}</span>
          </div>
          <div class="math-content" style="font-size:14px; font-weight:500;">${renderMarkdownWithMath(m.problem_text)}</div>
          <details>
            <summary>查看解题套路与易错提醒</summary>
            <div class="math-content" style="margin-top:8px; font-size:13px; color:#334155;">
              <div><strong>套路口诀：</strong>${renderMarkdownWithMath(m.solution_template)}</div>
              ${
                (m.key_steps || []).length
                  ? `<ol style="padding-left:18px; margin-top:6px;">${m.key_steps.map((s) => `<li>${renderMarkdownWithMath(s)}</li>`).join("")}</ol>`
                  : ""
              }
            </div>
          </details>
        </div>

        <div class="mistake-footer">
          <div>
            <span class="stars">${renderStars(m.mastery_level)}</span>
            <span class="muted-sm" style="margin-left:4px;">已复习 ${m.review_count} 次</span>
          </div>
          <div style="display:flex; gap:6px;">
            <button class="btn btn-primary btn-sm" onclick="jumpAndStartReview('${m.id}', 'original')">原题重做</button>
            <button class="btn btn-outline btn-sm" onclick="jumpAndStartReview('${m.id}', 'fresh_variant')">新变式测验</button>
            <button class="btn btn-ghost btn-sm" onclick="deleteMistakeItem('${m.id}')">删除</button>
          </div>
        </div>
      `;
      grid.appendChild(card);
      typesetMath(card);
    });
  } catch (err) {
    toast(`加载错题库失败：${err.message}`, "error");
  }
}

async function deleteMistakeItem(id) {
  if (!confirm("确定从个人错题库中删除这道错题吗？")) return;
  try {
    await api(`/api/mistakes/${id}`, { method: "DELETE" });
    toast("已删除错题", "info");
    loadMistakes();
  } catch (err) {
    toast(err.message, "error");
  }
}

function jumpAndStartReview(mistakeId, mode) {
  switchTab("review");
  startReviewTask(mistakeId, mode);
}

// ==========================================
// TAB 3: 定期复习中心（半月/月度自动推送）
// ==========================================

async function loadReviewCenter() {
  try {
    const data = await api("/api/reviews/due");
    const a = data.analytics;
    updateAnalyticsBadges(a);

    document.getElementById("review-effective-date").textContent = a.effective_date;
    const offsetBadge = document.getElementById("review-offset-badge");
    if (a.simulated_day_offset > 0) {
      offsetBadge.textContent = `时光机已快进 +${a.simulated_day_offset} 天`;
      offsetBadge.classList.remove("hidden");
    } else {
      offsetBadge.classList.add("hidden");
    }

    document.getElementById("review-strategy-label").textContent =
      a.review_strategy === "ebbinghaus"
        ? "艾宾浩斯遗忘曲线（3→7→15→30天）"
        : "半月 / 月度复习（15→30→60天）";

    const dueList = document.getElementById("due-mistakes-list");
    if (!a.due_mistakes.length) {
      dueList.innerHTML = `
        <div class="empty-state">
          🎉 当前日期（${a.effective_date}）暂无到期的错题！<br/>
          <span class="muted-sm">如果你刚归档了错题，可以点击右上角 <strong>「⏱️ 快进 +15 天」</strong> 立刻模拟半个月后的自动到期推送效果！</span>
        </div>`;
    } else {
      dueList.innerHTML = "";
      a.due_mistakes.forEach((m) => {
        const card = document.createElement("div");
        card.className = "mistake-card due";
        card.innerHTML = `
          <div>
            <div class="tag-group" style="margin-bottom:8px;">
              <span class="tag tag-due">🔔 ${escapeHtml(m.due_label)}</span>
              <span class="tag tag-grade">${escapeHtml(m.grade)}</span>
              <span class="tag tag-kp">${escapeHtml(m.knowledge_point)}</span>
              <span class="tag tag-reason">${escapeHtml(m.error_reason)}</span>
            </div>
            <div class="math-content" style="font-size:14px;">${renderMarkdownWithMath(m.problem_text)}</div>
          </div>
          <div class="mistake-footer">
            <div>
              <span class="stars">${renderStars(m.mastery_level)}</span>
              <span class="muted-sm">当前掌握度 ${m.mastery_level}/5</span>
            </div>
            <div style="display:flex; gap:6px;">
              <button class="btn btn-primary btn-sm" onclick="startReviewTask('${m.id}', 'original')">原题重做</button>
              <button class="btn btn-emerald btn-sm" onclick="startReviewTask('${m.id}', 'fresh_variant')">✨ AI 新变式测验</button>
            </div>
          </div>
        `;
        dueList.appendChild(card);
        typesetMath(card);
      });
    }

    // 历史复习记录
    const logsEl = document.getElementById("review-logs-list");
    if (!data.logs.length) {
      logsEl.innerHTML = `<div class="muted-sm">还没有复习记录。完成一次到期复习后，掌握度变化轨迹会记录在这里。</div>`;
    } else {
      logsEl.innerHTML = data.logs
        .map(
          (l) => `
        <div class="log-item">
          <div style="display:flex; justify-content:space-between; gap:8px; margin-bottom:4px;">
            <span>${l.is_correct ? "✅ 复习通过" : "❌ 仍需巩固"} · ${l.review_mode === "fresh_variant" ? "新变式测验" : "原题重做"}</span>
            <span class="muted-sm">${escapeHtml(l.reviewed_at.slice(0, 16).replace("T", " "))} ｜ 掌握度 ${l.old_mastery}★ → ${l.new_mastery}★</span>
          </div>
          <div class="muted-sm">作答：${escapeHtml(l.student_answer)}</div>
        </div>`
        )
        .join("");
    }
  } catch (err) {
    toast(`加载复习中心失败：${err.message}`, "error");
  }
}

async function simulateTimeTravel(addDays, reset) {
  try {
    const data = await api("/api/reviews/simulate-time", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ add_days: addDays, reset }),
    });
    updateAnalyticsBadges(data.analytics);
    await loadReviewCenter();
    if (reset) {
      toast("已恢复为真实今天日期", "info");
    } else {
      toast(
        `⏱️ 已模拟快进 +${addDays} 天！当前到期应复习错题：${data.analytics.due_count} 道`,
        data.analytics.due_count > 0 ? "success" : "info"
      );
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function startReviewTask(mistakeId, mode) {
  showLoading(mode === "fresh_variant" ? "AI 正在围绕该错题考点现场命制一道新变式题..." : "正在加载原题复习任务...");
  try {
    const task = await api(`/api/reviews/${mistakeId}/task`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode }),
    });
    state.activeReview = task;

    const card = document.getElementById("active-review-card");
    card.classList.remove("hidden");
    document.getElementById("review-mode-tag").textContent =
      mode === "fresh_variant" ? "✨ AI 现场新变式测验" : "📝 历史错题原题重做";
    document.getElementById("review-card-kp").textContent = "到期错题专项查漏补缺";
    setRichHtml(document.getElementById("review-question-display"), task.question_text);
    setRichHtml(document.getElementById("review-hint-box"), `💡 复习提示：${task.hint}`);

    document.getElementById("review-answer-input").value = "";
    const resBox = document.getElementById("review-result-box");
    resBox.classList.add("hidden");
    resBox.innerHTML = "";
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
  if (!ans) return toast("请输入你的复习答案", "error");

  showLoading("正在批改复习作答并动态调整掌握度与下轮复习时间...");
  try {
    const res = await api(`/api/reviews/${state.activeReview.mistake_id}/submit`, {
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
      <div style="font-weight:700; margin-bottom:6px;">
        ${res.is_correct ? "🎉 复习通过！掌握度提升" : "📌 本次尚未完全过关，已安排短期回炉巩固"}
        （${renderStars(res.old_mastery)} → ${renderStars(res.new_mastery)} ｜ 下次复习：${res.next_interval_days} 天后，即 ${res.next_review_at.slice(0, 10)}）
      </div>
      <div class="math-content">${renderMarkdownWithMath(res.feedback)}</div>
      ${
        res.reference_solution
          ? `<div class="math-content" style="margin-top:8px; padding-top:8px; border-top:1px dashed currentColor;"><strong>参考解析：</strong>${renderMarkdownWithMath(res.reference_solution)}</div>`
          : ""
      }
    `;
    box.classList.remove("hidden");
    typesetMath(box);

    toast(res.is_correct ? "掌握度已升级！" : "已为你安排近期强化复习", res.is_correct ? "success" : "info");
    await loadReviewCenter();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    hideLoading();
  }
}

// ==========================================
// 模型与复习设置弹窗
// ==========================================

async function openSettingsModal() {
  try {
    const cfg = await api("/api/settings");
    state.config = cfg;
    state.presets = cfg.presets || {};

    const sel = document.getElementById("set-provider");
    sel.innerHTML = "";
    Object.entries(state.presets).forEach(([key, p]) => {
      const opt = document.createElement("option");
      opt.value = key;
      opt.textContent = p.label;
      sel.appendChild(opt);
    });
    sel.value = cfg.provider || "qwen";

    document.getElementById("set-text-key").value = "";
    document.getElementById("set-vision-key").value = "";
    document.getElementById("set-text-key-status").textContent = cfg.has_text_api_key
      ? `（已配置：${cfg.text_api_key_masked}）`
      : "（未配置，当前为演示模式）";
    document.getElementById("set-text-url").value = cfg.text_base_url || "";
    document.getElementById("set-text-model").value = cfg.text_model || "";
    document.getElementById("set-vision-url").value = cfg.vision_base_url || "";
    document.getElementById("set-vision-model").value = cfg.vision_model || "";
    document.getElementById("set-review-strategy").value = cfg.review_strategy || "half_month";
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
  const key = document.getElementById("set-provider").value;
  const p = state.presets[key];
  if (!p) return;
  document.getElementById("set-text-url").value = p.text_base_url;
  document.getElementById("set-text-model").value = p.text_model;
  document.getElementById("set-vision-url").value = p.vision_base_url;
  document.getElementById("set-vision-model").value = p.vision_model;
}

async function saveSettings() {
  const payload = {
    provider: document.getElementById("set-provider").value,
    text_api_key: document.getElementById("set-text-key").value.trim(),
    text_base_url: document.getElementById("set-text-url").value.trim(),
    text_model: document.getElementById("set-text-model").value.trim(),
    vision_api_key: document.getElementById("set-vision-key").value.trim(),
    vision_base_url: document.getElementById("set-vision-url").value.trim(),
    vision_model: document.getElementById("set-vision-model").value.trim(),
    review_strategy: document.getElementById("set-review-strategy").value,
  };
  try {
    state.config = await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    updateModeChip();
    toast("配置已保存并立即生效！", "success");
    closeSettingsModal();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function clearApiKeysToDemo() {
  try {
    state.config = await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text_api_key: "__CLEAR__", vision_api_key: "__CLEAR__" }),
    });
    updateModeChip();
    toast("已切换回免费演示模式", "info");
    closeSettingsModal();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function testSettingsConnection() {
  // 先保存再测试
  await saveSettingsSilent();
  showLoading("正在测试模型连通性...");
  try {
    const res = await api("/api/settings/test", { method: "POST" });
    const box = document.getElementById("settings-test-result");
    box.className = "variant-feedback ok";
    box.textContent = `✅ ${res.reply || "连接成功！"}`;
    box.classList.remove("hidden");
  } catch (err) {
    const box = document.getElementById("settings-test-result");
    box.className = "variant-feedback err";
    box.textContent = `❌ ${err.message}`;
    box.classList.remove("hidden");
  } finally {
    hideLoading();
  }
}

async function saveSettingsSilent() {
  const payload = {
    provider: document.getElementById("set-provider").value,
    text_api_key: document.getElementById("set-text-key").value.trim(),
    text_base_url: document.getElementById("set-text-url").value.trim(),
    text_model: document.getElementById("set-text-model").value.trim(),
    vision_api_key: document.getElementById("set-vision-key").value.trim(),
    vision_base_url: document.getElementById("set-vision-url").value.trim(),
    vision_model: document.getElementById("set-vision-model").value.trim(),
    review_strategy: document.getElementById("set-review-strategy").value,
  };
  state.config = await api("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  updateModeChip();
}

// 启动
window.addEventListener("DOMContentLoaded", bootstrap);
