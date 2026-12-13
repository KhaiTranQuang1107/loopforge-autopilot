/* LoopForge Autopilot Frontend Application */
(() => {
  const state = {
    auth: { reachable: false, authenticated: false, baseUrl: "http://127.0.0.1:8090" },
    authMode: "password",
    epics: [],
    selectedEpicId: null,
    selectedEpic: null,
    activeTab: "dag", // 'dag' | 'report' | 'qa'
    projects: [],
    qaSending: false,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderMarkdown(md) {
    if (!md) return "<span style='color:var(--text-dim)'>Chưa có dữ liệu.</span>";
    let html = escapeHtml(md);
    // Code blocks
    html = html.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, _lang, code) => {
      return `<pre><code>${code}</code></pre>`;
    });
    // Inline code
    html = html.replace(/`([^`\n]+)`/g, '<span class="code-inline">$1</span>');
    // Headings
    html = html.replace(/^### (.+)$/gm, "<h4>$1</h4>");
    html = html.replace(/^## (.+)$/gm, "<h3>$1</h3>");
    html = html.replace(/^# (.+)$/gm, "<h2>$1</h2>");
    // Bold
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    // Bullet lines
    html = html.replace(/^- (.+)$/gm, "• $1");
    // Newlines outside pre
    const parts = html.split(/(<pre>[\s\S]*?<\/pre>)/g);
    return parts
      .map((p) => (p.startsWith("<pre>") ? p : p.replace(/\n/g, "<br/>")))
      .join("");
  }

  function browserLoopForgeUrl(rawUrl) {
    const u = String(rawUrl || "http://localhost:8090").replace(/\/$/, "");
    return u.replace("127.0.0.1", "localhost");
  }

  function statusLabel(st) {
    const map = {
      surveying: "Đang khảo sát & chia Task",
      running: "Đang tự vận hành",
      completed: "Hoàn tất 100%",
      paused: "Đang tạm dừng",
      blocked: "Tạm dừng an toàn (Cần kiểm tra)",
      pending: "Chờ tới lượt",
      done: "Đã hoàn thành",
      failed: "Thất bại",
      skipped: "Bỏ qua",
    };
    return map[st] || st;
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    return data;
  }

  // ------------------------------------------------------------------
  // Status & Sidebar
  // ------------------------------------------------------------------
  async function refreshStatus() {
    try {
      const st = await api("/api/status");
      state.auth = st;
      const pill = $("connPill");
      const txt = $("connText");
      $("linkLoopForge").href = browserLoopForgeUrl(st.baseUrl);
      if (st.authenticated) {
        pill.className = "conn-pill ok";
        txt.textContent = `Đã kết nối LoopForge (${st.projectCount || 0} dự án)`;
      } else if (st.reachable) {
        pill.className = "conn-pill warn";
        txt.textContent = "LoopForge đang chạy — Cần đăng nhập";
      } else {
        pill.className = "conn-pill err";
        txt.textContent = "Không kết nối được LoopForge (:8090)";
      }
    } catch (e) {
      $("connPill").className = "conn-pill err";
      $("connText").textContent = "Mất kết nối Autopilot Server";
    }
  }

  async function refreshEpics() {
    const data = await api("/api/epics");
    state.epics = data.epics || [];
    renderSidebar();

    if (!state.selectedEpicId && state.epics.length > 0) {
      state.selectedEpicId = state.epics[0].id;
    }
    if (state.selectedEpicId) {
      await loadSelectedEpic(false);
    } else {
      renderMainPane();
    }
  }

  function renderSidebar() {
    const box = $("epicList");
    if (!state.epics.length) {
      box.innerHTML = `<div style="padding:14px;color:var(--text-dim);font-size:12.5px;text-align:center;">
        Chưa có dự án tự hành nào.<br/>Bấm <b>"+ Giao Đề Bài Dự Án Mới"</b> để bắt đầu.
      </div>`;
      return;
    }

    box.innerHTML = state.epics
      .map((ep) => {
        const total = ep.total_tasks || 0;
        const done = ep.done_tasks || 0;
        const pct = total > 0 ? Math.round((done / total) * 100) : ep.status === "completed" ? 100 : 8;
        const activeCls = ep.id === state.selectedEpicId ? "active" : "";
        return `
          <div class="epic-item ${activeCls}" data-epic-id="${escapeHtml(ep.id)}">
            <div class="epic-item-top">
              <div class="epic-item-title">${escapeHtml(ep.title)}</div>
              <span class="badge badge-${escapeHtml(ep.status)}">${escapeHtml(statusLabel(ep.status))}</span>
            </div>
            <div class="epic-item-meta">
              <span>${escapeHtml(ep.project_name || ep.project_id)}</span>
              <span>${done}/${total} Task (${pct}%)</span>
            </div>
            <div class="progress-track">
              <div class="progress-fill" style="width:${pct}%"></div>
            </div>
          </div>
        `;
      })
      .join("");

    box.querySelectorAll(".epic-item").forEach((el) => {
      el.addEventListener("click", () => {
        state.selectedEpicId = el.getAttribute("data-epic-id");
        renderSidebar();
        loadSelectedEpic(true);
      });
    });
  }

  async function loadSelectedEpic(scrollTop = false) {
    if (!state.selectedEpicId) return;
    try {
      // Do not overwrite user typing in Q&A box during background polling
      const activeInput = document.activeElement;
      const typingInQa = activeInput && activeInput.id === "qaQuestionInput";
      const savedDraft = typingInQa ? activeInput.value : null;

      state.selectedEpic = await api(`/api/epics/${state.selectedEpicId}`);
      renderMainPane(savedDraft);
      if (scrollTop) $("mainPane").scrollTop = 0;
    } catch (e) {
      console.error(e);
    }
  }

  // ------------------------------------------------------------------
  // Main Workspace Rendering
  // ------------------------------------------------------------------
  function renderMainPane(savedDraft = null) {
    const pane = $("mainPane");
    const ep = state.selectedEpic;

    if (!ep) {
      pane.innerHTML = `
        <div class="empty-hero">
          <h1>Hệ Thống Kỹ Sư AI Tự Hành Trên Nền LoopForge</h1>
          <p>Bạn chỉ cần giao <b>một đề bài lớn duy nhất</b>. Hệ thống sẽ tự động vận hành xuyên suốt 4 cơ chế kiểm soát chất lượng cấp doanh nghiệp mà không cần bạn nhắc lệnh giữa chừng:</p>
          <div class="mech-grid">
            <div class="mech-card">
              <h3>1. Tự khảo sát & Chia cây Task DAG</h3>
              <p>AI đọc cấu trúc code thật trong repository, tự động bóc tách đề bài thành các Task nhỏ độc lập theo đúng thứ tự phụ thuộc kỹ thuật.</p>
            </div>
            <div class="mech-card">
              <h3>2. Cổng Kiểm Chứng Cứng (Hard Gate)</h3>
              <p>Mỗi Task chạy trên LOOP không cổng duyệt tay, bắt buộc biên dịch & chạy bộ Test thực tế (exit code 0). Lỗi là tự động quay vòng sửa.</p>
            </div>
            <div class="mech-card">
              <h3>3. Review Đối Kháng & Tự Nối Tiếp</h3>
              <p>Một Agent Reviewer độc lập soi git diff, merge nhánh sạch rồi trình điều phối tự động kích hoạt Task kế tiếp kèm ngữ cảnh bàn giao.</p>
            </div>
            <div class="mech-card">
              <h3>4. Bộ Nhớ Tri Thức & Hỏi Đáp Cuối</h3>
              <p>Tự động tích lũy kiến trúc vào <code>docs/AI_PROJECT_MEMORY.md</code> và tổng hợp báo cáo để bạn chất vấn bất kỳ chi tiết nào khi xong việc.</p>
            </div>
          </div>
          <div style="display:flex;gap:12px;">
            <button class="btn btn-primary" id="heroBtnNew">+ Giao Đề Bài Dự Án Đầu Tiên</button>
            <button class="btn" id="heroBtnAuth">Cấu hình kết nối LoopForge</button>
          </div>
        </div>
      `;
      $("heroBtnNew").addEventListener("click", openCreateEpicModal);
      $("heroBtnAuth").addEventListener("click", openAuthModal);
      return;
    }

    const lfBase = browserLoopForgeUrl(ep.loopforge_url);
    const tasks = ep.tasks || [];
    const doneCnt = tasks.filter((t) => t.status === "done" || t.status === "skipped").length;

    let controlsHtml = "";
    if (ep.status === "running") {
      controlsHtml += `<button class="btn btn-sm" data-ctrl="pause">⏸ Tạm dừng tự hành</button>`;
    } else if (ep.status === "paused") {
      controlsHtml += `<button class="btn btn-sm btn-success" data-ctrl="resume">▶ Tiếp tục chạy</button>`;
    } else if (ep.status === "blocked") {
      controlsHtml += `<button class="btn btn-sm btn-primary" data-ctrl="retry">↻ Thử lại Task bị chặn</button>`;
    }

    const errBanner = ep.error_message
      ? `<div class="alert-banner"><strong>Lưu ý hệ thống:</strong> ${escapeHtml(ep.error_message)}</div>`
      : "";

    pane.innerHTML = `
      <div class="epic-header-card">
        <div class="epic-header-top">
          <div>
            <div style="display:flex;align-items:center;gap:10px;margin-bottom:6px;">
              <h1 class="epic-title-h1">${escapeHtml(ep.title)}</h1>
              <span class="badge badge-${escapeHtml(ep.status)}">${escapeHtml(statusLabel(ep.status))}</span>
            </div>
            <div class="epic-submeta">
              <span>📁 Dự án: <b>${escapeHtml(ep.project_name || ep.project_id)}</b></span>
              <span>🌿 Nhánh: <span class="code-inline">${escapeHtml(ep.target_branch)}</span></span>
              <span>🔁 LOOP: <span class="code-inline">${escapeHtml(ep.workflow_id || "Đang khởi tạo")}</span></span>
              <span>✅ Tiến độ: <b>${doneCnt}/${tasks.length} Task</b></span>
            </div>
          </div>
          <div class="epic-controls">
            ${controlsHtml}
            <a class="btn btn-sm" href="${escapeHtml(lfBase)}/#/runs" target="_blank" rel="noopener">Xem Runs trên LoopForge ↗</a>
          </div>
        </div>

        <div class="goal-box"><strong>Đề bài gốc:</strong> ${escapeHtml(ep.goal_prompt)}</div>
        ${errBanner}

        <div class="pipeline-strip">
          <div class="pipe-step"><strong>Chặng 1: Architect</strong><span>Khảo sát code & lập phương án</span></div>
          <div class="pipe-step"><strong>Chặng 2: Implementer</strong><span>Viết code chuẩn & thêm Unit Test</span></div>
          <div class="pipe-step"><strong>Chặng 3: Hard Script Gate</strong><span>Build & Test tự động (Fail → Tự sửa)</span></div>
          <div class="pipe-step"><strong>Chặng 4: Adversarial Review</strong><span>Kiểm định chéo, ghi Memory & Merge</span></div>
        </div>
      </div>

      <div class="tabs">
        <button class="tab-btn ${state.activeTab === "dag" ? "active" : ""}" data-tab="dag">
          1. Cây Task DAG & Tiến Độ (${doneCnt}/${tasks.length})
        </button>
        <button class="tab-btn ${state.activeTab === "report" ? "active" : ""}" data-tab="report">
          2. Báo Cáo Nghiệm Thu & Bộ Nhớ Dự Án
        </button>
        <button class="tab-btn ${state.activeTab === "qa" ? "active" : ""}" data-tab="qa">
          3. Hỏi Đáp Kết Quả Dự Án (${(ep.qa_messages || []).length})
        </button>
      </div>

      <div id="tabBody"></div>
    `;

    pane.querySelectorAll("[data-ctrl]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const action = btn.getAttribute("data-ctrl");
        btn.disabled = true;
        try {
          state.selectedEpic = await api(`/api/epics/${ep.id}/control`, {
            method: "POST",
            body: JSON.stringify({ action }),
          });
          renderMainPane();
          refreshEpics();
        } catch (err) {
          alert("Lỗi điều khiển: " + err.message);
          btn.disabled = false;
        }
      });
    });

    pane.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeTab = btn.getAttribute("data-tab");
        renderMainPane();
      });
    });

    const tabBody = $("tabBody");
    if (state.activeTab === "dag") {
      renderDagTab(tabBody, ep, lfBase);
    } else if (state.activeTab === "report") {
      renderReportTab(tabBody, ep);
    } else {
      renderQaTab(tabBody, ep, savedDraft);
    }
  }

  function renderDagTab(container, ep, lfBase) {
    const archHtml = ep.architecture_summary
      ? `<div class="arch-card">
           <h3>🔍 Kết quả AI khảo sát kiến trúc Repository</h3>
           <div class="markdown-body">${renderMarkdown(ep.architecture_summary)}</div>
         </div>`
      : `<div class="arch-card">
           <h3>⏳ AI đang đồng bộ mã nguồn và phân tích cấu trúc dự án để chia Task...</h3>
         </div>`;

    const tasks = ep.tasks || [];
    const tasksHtml = tasks
      .map((t) => {
        let deps = [];
        try {
          deps = JSON.parse(t.depends_on_json || "[]");
        } catch (_) {}
        const depText = deps.length ? `Phụ thuộc: Task ${deps.map((d) => "#" + d).join(", ")}` : "Độc lập (Chạy đầu tiên)";
        const runLink = t.run_id
          ? `<a class="btn btn-sm" href="${escapeHtml(lfBase)}/#/runs" target="_blank" rel="noopener">Run: ${escapeHtml(t.run_id.slice(0, 12))}… ↗</a>`
          : "";

        return `
          <div class="task-card ${escapeHtml(t.status)}">
            <div class="task-top">
              <div>
                <div class="task-title">Task #${t.seq_num}: ${escapeHtml(t.title)}</div>
              </div>
              <div style="display:flex;align-items:center;gap:8px;">
                ${runLink}
                <span class="badge badge-${escapeHtml(t.status)}">${escapeHtml(statusLabel(t.status))}</span>
              </div>
            </div>

            <div class="task-meta-row">
              <span>🔗 ${escapeHtml(depText)}</span>
              <span>🔄 Số lượt chạy: <b>${t.attempts}/${t.max_attempts}</b></span>
              ${t.issue_id ? `<span>📌 Issue: <span class="code-inline">${escapeHtml(t.issue_id)}</span></span>` : ""}
              ${t.node_summary ? `<span>⚙️ Trạng thái Node: <b>${escapeHtml(t.node_summary)}</b></span>` : ""}
            </div>

            <div class="task-body-grid">
              <div class="task-box">
                <div class="task-box-label">Đặc tả kỹ thuật chi tiết</div>
                <div class="markdown-body">${renderMarkdown(t.specification)}</div>
              </div>
              <div class="task-box">
                <div class="task-box-label">Tiêu chí nghiệm thu & Cổng kiểm chứng</div>
                <div class="markdown-body">${renderMarkdown(t.acceptance_criteria)}</div>
                ${
                  t.verify_cmd
                    ? `<div style="margin-top:8px;font-size:12px;color:var(--text-muted)">Lệnh Verify: <span class="code-inline">${escapeHtml(t.verify_cmd)}</span></div>`
                    : ""
                }
                ${
                  t.result_summary
                    ? `<div style="margin-top:8px;padding-top:8px;border-top:1px solid var(--border);color:#86efac;font-size:12px;">✓ ${escapeHtml(t.result_summary)}</div>`
                    : ""
                }
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    container.innerHTML = `${archHtml}<div class="task-list">${tasksHtml}</div>`;
  }

  function renderReportTab(container, ep) {
    const eventsHtml = (ep.events || [])
      .map(
        (ev) => `
        <div class="event-row ${escapeHtml(ev.level)}">
          <div class="event-time">${escapeHtml(ev.created_at)}</div>
          <div>${escapeHtml(ev.message)}</div>
        </div>
      `
      )
      .join("");

    container.innerHTML = `
      <div class="split-grid">
        <div>
          <div class="panel-card">
            <h3>📋 Báo Cáo Nghiệm Thu Tổng Kết Cuối Dự Án</h3>
            <div class="markdown-body">
              ${
                ep.final_report
                  ? renderMarkdown(ep.final_report)
                  : "<span style='color:var(--text-muted)'>Báo cáo nghiệm thu tổng kết sẽ tự động được biên soạn ngay khi toàn bộ các Task hoàn thành 100%.</span>"
              }
            </div>
          </div>
          <div class="panel-card">
            <h3>🧠 Sổ Tay Tri Thức Tích Lũy (<code>docs/AI_PROJECT_MEMORY.md</code>)</h3>
            <div class="markdown-body">
              ${
                ep.project_memory
                  ? renderMarkdown(ep.project_memory)
                  : "<span style='color:var(--text-muted)'>Sổ tay tri thức sẽ tự động xuất hiện sau khi Task đầu tiên được Reviewer kiểm định và merge vào nhánh chính.</span>"
              }
            </div>
          </div>
        </div>
        <div>
          <div class="panel-card">
            <h3>📡 Nhật Ký Vận Hành Tự Động (Realtime)</h3>
            <div class="event-feed">${eventsHtml || "<span style='color:var(--text-dim)'>Chưa có sự kiện.</span>"}</div>
          </div>
        </div>
      </div>
    `;
  }

  function renderQaTab(container, ep, savedDraft = null) {
    const msgs = ep.qa_messages || [];
    const msgHtml = msgs.length
      ? msgs
          .map(
            (m) => `
          <div class="qa-msg ${escapeHtml(m.role)}">
            ${m.role === "user" ? escapeHtml(m.content) : `<div class="markdown-body">${renderMarkdown(m.content)}</div>`}
          </div>
        `
          )
          .join("")
      : `<div style="margin:auto;text-align:center;color:var(--text-muted);max-width:480px;">
           <h3>Hỏi bất kỳ điều gì về dự án này</h3>
           <p>AI sẽ đọc trực tiếp mã nguồn thực tế đã được tạo ra, báo cáo nghiệm thu và sổ tay <code>docs/AI_PROJECT_MEMORY.md</code> để trả lời chính xác đến từng file, hàm, thanh ghi và kết quả test.</p>
         </div>`;

    container.innerHTML = `
      <div class="qa-container">
        <div class="qa-suggestions">
          <span style="font-size:12px;color:var(--text-dim)">Gợi ý hỏi nhanh:</span>
          <button class="qa-chip" data-q="Tóm tắt toàn bộ các file và hàm quan trọng đã được thêm hoặc sửa trong dự án này.">Các file & hàm đã sửa?</button>
          <button class="qa-chip" data-q="Các bài test kiểm chứng nào đã được chạy và kết quả cụ thể ra sao?">Kết quả kiểm thử?</button>
          <button class="qa-chip" data-q="Hướng dẫn chi tiết cách tôi build, nạp hoặc chạy thử tính năng vừa hoàn thành.">Hướng dẫn chạy & sử dụng?</button>
          <button class="qa-chip" data-q="Còn điểm giới hạn hay rủi ro kỹ thuật nào tôi cần lưu ý khi đưa vào thực tế không?">Rủi ro / lưu ý thực tế?</button>
        </div>
        <div class="qa-messages" id="qaMessagesBox">${msgHtml}</div>
        <div class="qa-input-bar">
          <textarea id="qaQuestionInput" placeholder="Nhập câu hỏi của bạn về kết quả dự án (Enter để gửi, Shift+Enter xuống dòng)..."></textarea>
          <button class="btn btn-primary" id="btnSendQa" ${state.qaSending ? "disabled" : ""}>
            ${state.qaSending ? "Đang phân tích code..." : "Gửi câu hỏi"}
          </button>
        </div>
      </div>
    `;

    const input = $("qaQuestionInput");
    if (savedDraft !== null) {
      input.value = savedDraft;
      input.focus();
    }

    const msgBox = $("qaMessagesBox");
    msgBox.scrollTop = msgBox.scrollHeight;

    container.querySelectorAll(".qa-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        input.value = chip.getAttribute("data-q");
        sendQaQuestion();
      });
    });

    $("btnSendQa").addEventListener("click", sendQaQuestion);
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey) {
        ev.preventDefault();
        sendQaQuestion();
      }
    });
  }

  async function sendQaQuestion() {
    if (state.qaSending || !state.selectedEpic) return;
    const input = $("qaQuestionInput");
    const q = (input.value || "").trim();
    if (!q) return;

    state.qaSending = true;
    state.selectedEpic.qa_messages = state.selectedEpic.qa_messages || [];
    state.selectedEpic.qa_messages.push({ role: "user", content: q });
    input.value = "";
    renderMainPane();

    try {
      const ans = await api(`/api/epics/${state.selectedEpic.id}/ask`, {
        method: "POST",
        body: JSON.stringify({ question: q }),
      });
      state.selectedEpic.qa_messages.push(ans);
    } catch (err) {
      state.selectedEpic.qa_messages.push({
        role: "assistant",
        content: `**Lỗi khi truy vấn AI:** ${err.message}`,
      });
    } finally {
      state.qaSending = false;
      renderMainPane();
    }
  }

  // ------------------------------------------------------------------
  // Auth Modal
  // ------------------------------------------------------------------
  function setAuthMode(mode) {
    state.authMode = mode;
    if (mode === "password") {
      $("tabModePwd").classList.add("btn-primary");
      $("tabModeToken").classList.remove("btn-primary");
      $("boxAuthPwd").classList.remove("hidden");
      $("boxAuthToken").classList.add("hidden");
    } else {
      $("tabModeToken").classList.add("btn-primary");
      $("tabModePwd").classList.remove("btn-primary");
      $("boxAuthToken").classList.remove("hidden");
      $("boxAuthPwd").classList.add("hidden");
    }
  }

  function openAuthModal() {
    $("authBaseUrl").value = state.auth.baseUrl || "http://127.0.0.1:8090";
    $("authError").classList.add("hidden");
    $("authModal").classList.add("open");
  }

  function closeAuthModal() {
    $("authModal").classList.remove("open");
  }

  async function saveAuth() {
    const errEl = $("authError");
    errEl.classList.add("hidden");
    const btn = $("btnSaveAuth");
    btn.disabled = true;
    btn.textContent = "Đang xác thực...";

    try {
      await api("/api/auth", {
        method: "POST",
        body: JSON.stringify({
          baseUrl: $("authBaseUrl").value.trim(),
          mode: state.authMode,
          login: $("authLogin").value.trim(),
          password: $("authPassword").value,
          token: $("authToken").value.trim(),
        }),
      });
      closeAuthModal();
      await refreshStatus();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "Lưu & Kiểm tra kết nối";
    }
  }

  // ------------------------------------------------------------------
  // Create Epic Modal
  // ------------------------------------------------------------------
  async function openCreateEpicModal() {
    if (!state.auth.authenticated) {
      openAuthModal();
      const errEl = $("authError");
      errEl.textContent = "Vui lòng đăng nhập tài khoản LoopForge trước khi giao đề bài dự án.";
      errEl.classList.remove("hidden");
      return;
    }

    $("epicCreateError").classList.add("hidden");
    $("epicModal").classList.add("open");

    try {
      const pData = await api("/api/loopforge/projects");
      state.projects = pData.projects || [];
      const pSel = $("epicProjectSelect");
      pSel.innerHTML = state.projects
        .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)} (${escapeHtml(p.key || p.id)})</option>`)
        .join("");
      if (state.projects.length > 0) {
        await loadReposForProject(state.projects[0].id);
      }
    } catch (err) {
      const errEl = $("epicCreateError");
      errEl.textContent = "Không tải được danh sách dự án LoopForge: " + err.message;
      errEl.classList.remove("hidden");
    }
  }

  async function loadReposForProject(projectId) {
    const rSel = $("epicRepoSelect");
    rSel.innerHTML = `<option value="">Đang tải repository...</option>`;
    try {
      const rData = await api(`/api/loopforge/repositories?projectId=${encodeURIComponent(projectId)}`);
      const repos = rData.repositories || [];
      if (!repos.length) {
        rSel.innerHTML = `<option value="">(Dự án này chưa gắn Repository trên LoopForge)</option>`;
        return;
      }
      rSel.innerHTML = repos
        .map((r) => `<option value="${escapeHtml(r.id)}" data-branch="${escapeHtml(r.defaultBranch || "main")}">${escapeHtml(r.name)} (${escapeHtml(r.url || "")})</option>`)
        .join("");
      const firstBranch = repos[0].defaultBranch || "main";
      $("epicBranch").value = firstBranch;
    } catch (err) {
      rSel.innerHTML = `<option value="">Lỗi tải repository</option>`;
    }
  }

  function closeCreateEpicModal() {
    $("epicModal").classList.remove("open");
  }

  async function submitNewEpic() {
    const errEl = $("epicCreateError");
    errEl.classList.add("hidden");

    const projectId = $("epicProjectSelect").value;
    const repoId = $("epicRepoSelect").value;
    const goalPrompt = $("epicGoalPrompt").value.trim();

    if (!projectId) {
      errEl.textContent = "Vui lòng chọn Dự án trên LoopForge.";
      errEl.classList.remove("hidden");
      return;
    }
    if (!goalPrompt) {
      errEl.textContent = "Vui lòng nhập Đề bài tổng của dự án.";
      errEl.classList.remove("hidden");
      return;
    }

    const btn = $("btnSubmitEpic");
    btn.disabled = true;
    btn.textContent = "Đang khởi tạo & khảo sát...";

    try {
      const created = await api("/api/epics", {
        method: "POST",
        body: JSON.stringify({
          projectId,
          repoId,
          title: $("epicTitle").value.trim(),
          goalPrompt,
          targetBranch: $("epicBranch").value.trim() || "main",
          verifyCmd: $("epicVerifyCmd").value.trim(),
          cliEngine: $("epicEngine").value,
        }),
      });
      $("epicTitle").value = "";
      $("epicGoalPrompt").value = "";
      closeCreateEpicModal();
      state.selectedEpicId = created.id;
      state.activeTab = "dag";
      await refreshEpics();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "🚀 Khởi Chạy Tự Hành A → Z";
    }
  }

  // ------------------------------------------------------------------
  // Bootstrap & Polling
  // ------------------------------------------------------------------
  function bindEvents() {
    $("btnOpenAuth").addEventListener("click", openAuthModal);
    $("btnCloseAuth").addEventListener("click", closeAuthModal);
    $("btnCancelAuth").addEventListener("click", closeAuthModal);
    $("btnSaveAuth").addEventListener("click", saveAuth);
    $("tabModePwd").addEventListener("click", () => setAuthMode("password"));
    $("tabModeToken").addEventListener("click", () => setAuthMode("token"));

    $("btnNewEpic").addEventListener("click", openCreateEpicModal);
    $("btnCloseEpic").addEventListener("click", closeCreateEpicModal);
    $("btnCancelEpic").addEventListener("click", closeCreateEpicModal);
    $("btnSubmitEpic").addEventListener("click", submitNewEpic);
    $("epicProjectSelect").addEventListener("change", (e) => loadReposForProject(e.target.value));
  }

  async function init() {
    bindEvents();
    await refreshStatus();
    await refreshEpics();
    if (!state.auth.authenticated && state.auth.reachable) {
      openAuthModal();
    }
    setInterval(async () => {
      await refreshStatus();
      await refreshEpics();
    }, 4500);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
