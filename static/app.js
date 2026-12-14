/* LoopForge Autopilot Frontend Application (v1.1: Skills Sync, Zero-Upload Local Paths, Auto GitHub & Google Drive) */
(() => {
  const state = {
    auth: { reachable: false, authenticated: false, baseUrl: "http://127.0.0.1:8090" },
    authMode: "password",
    epics: [],
    selectedEpicId: null,
    selectedEpic: null,
    activeTab: "dag", // 'dag' | 'report' | 'qa'
    projects: [],
    githubRepos: [],
    inlineDrawerMode: "new_project", // 'new_project' | 'attach_repo'
    skillsInfo: { skills: [], total: 0 },
    skillFilter: "all",
    deliverySettings: null,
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
    html = html.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, _lang, code) => `<pre><code>${code}</code></pre>`);
    html = html.replace(/`([^`\n]+)`/g, '<span class="code-inline">$1</span>');
    html = html.replace(/^### (.+)$/gm, "<h4>$1</h4>");
    html = html.replace(/^## (.+)$/gm, "<h3>$1</h3>");
    html = html.replace(/^# (.+)$/gm, "<h2>$1</h2>");
    html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/^- (.+)$/gm, "• $1");
    const parts = html.split(/(<pre>[\s\S]*?<\/pre>)/g);
    return parts.map((p) => (p.startsWith("<pre>") ? p : p.replace(/\n/g, "<br/>"))).join("");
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
  // Status, Skills Count & Sidebar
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
    } catch (_) {
      $("connPill").className = "conn-pill err";
      $("connText").textContent = "Mất kết nối Autopilot Server";
    }
  }

  async function refreshSkillsBadge() {
    try {
      const info = await api("/api/skills");
      state.skillsInfo = info;
      $("skillCountBadge").textContent = String(info.total || 0);
    } catch (_) {}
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
          <p>Giao <b>1 đề bài lớn duy nhất</b> + trỏ thẳng đường dẫn tài liệu nặng trên máy. AI tự động chia Task, viết code, vượt cổng kiểm thử cứng, review chéo và <b>tự đẩy sản phẩm hoàn chỉnh lên GitHub & Google Drive</b> của bạn:</p>
          <div class="mech-grid">
            <div class="mech-card">
              <h3>1. Khảo sát Code + Tài liệu máy (Zero-Upload)</h3>
              <p>Đọc trực tiếp repo thật và các thư mục datasheet/tài liệu nặng ngay trên ổ cứng máy tính mà không tốn thời gian upload, tự nạp Skills của Claude & Antigravity.</p>
            </div>
            <div class="mech-card">
              <h3>2. Cổng Kiểm Chứng Cứng (Hard Gate)</h3>
              <p>Mỗi Task chạy trên LOOP không cổng duyệt tay, bắt buộc biên dịch & chạy bộ Test thực tế (exit code 0). Lỗi là tự động quay vòng sửa.</p>
            </div>
            <div class="mech-card">
              <h3>3. Review Đối Kháng & Tự Nối Tiếp</h3>
              <p>Agent Reviewer độc lập soi git diff, merge nhánh sạch rồi trình điều phối tự động kích hoạt Task kế tiếp kèm ngữ cảnh bàn giao.</p>
            </div>
            <div class="mech-card">
              <h3>4. Tự Đẩy GitHub & Google Drive + Q&A</h3>
              <p>Xong 100% Task tự động đẩy code + báo cáo lên GitHub, đóng gói <code>.zip</code> đẩy lên Google Drive và mở khung Hỏi Đáp nghiệm thu.</p>
            </div>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:10px;">
            <button class="btn btn-primary" id="heroBtnNew">+ Giao Đề Bài Dự Án Đầu Tiên</button>
            <button class="btn" id="heroBtnDelivery">☁️ Cấu hình GitHub & Google Drive</button>
            <button class="btn" id="heroBtnSkills">🧩 Xem Skills AI đã nhận diện</button>
          </div>
        </div>
      `;
      $("heroBtnNew").addEventListener("click", openCreateEpicModal);
      $("heroBtnDelivery").addEventListener("click", openDeliveryModal);
      $("heroBtnSkills").addEventListener("click", openSkillsModal);
      return;
    }

    const lfBase = browserLoopForgeUrl(ep.loopforge_url);
    const tasks = ep.tasks || [];
    const doneCnt = tasks.filter((t) => t.status === "done" || t.status === "skipped").length;

    let refPaths = [];
    try {
      refPaths = JSON.parse(ep.ref_paths_json || "[]");
    } catch (_) {}

    let controlsHtml = "";
    if (ep.status === "running") {
      controlsHtml += `<button class="btn btn-sm" data-ctrl="pause">⏸ Tạm dừng</button>`;
    } else if (ep.status === "paused") {
      controlsHtml += `<button class="btn btn-sm btn-success" data-ctrl="resume">▶ Tiếp tục</button>`;
    } else if (ep.status === "blocked") {
      controlsHtml += `<button class="btn btn-sm btn-primary" data-ctrl="retry">↻ Thử lại Task bị chặn</button>`;
    }

    if (ep.github_delivery_url) {
      controlsHtml += `<a class="btn btn-sm btn-success" href="${escapeHtml(ep.github_delivery_url)}" target="_blank" rel="noopener">🐙 GitHub đã đẩy ↗</a>`;
    }
    if (ep.gdrive_delivery_url && ep.gdrive_delivery_url.startsWith("http")) {
      controlsHtml += `<a class="btn btn-sm btn-success" href="${escapeHtml(ep.gdrive_delivery_url)}" target="_blank" rel="noopener">☁️ Mở Google Drive ↗</a>`;
    }
    controlsHtml += `<button class="btn btn-sm" id="btnManualDeliver">📤 Đẩy GitHub & Drive</button>`;

    const refsHtml = refPaths.length
      ? `<div class="ref-pill-list">
           ${refPaths.map((p) => `<span class="ref-pill">📚 <code>${escapeHtml(p)}</code></span>`).join("")}
         </div>`
      : "";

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
            <a class="btn btn-sm" href="${escapeHtml(lfBase)}/#/runs" target="_blank" rel="noopener">Runs LoopForge ↗</a>
          </div>
        </div>

        <div class="goal-box"><strong>Đề bài gốc:</strong> ${escapeHtml(ep.goal_prompt)}</div>
        ${refsHtml}
        ${errBanner}

        <div class="pipeline-strip">
          <div class="pipe-step"><strong>Chặng 1: Architect</strong><span>Đọc code + Tài liệu máy + Skills</span></div>
          <div class="pipe-step"><strong>Chặng 2: Implementer</strong><span>Viết code chuẩn & thêm Unit Test</span></div>
          <div class="pipe-step"><strong>Chặng 3: Hard Script Gate</strong><span>Build & Test tự động (Fail → Tự sửa)</span></div>
          <div class="pipe-step"><strong>Chặng 4: Ship GitHub & Drive</strong><span>Review chéo, Merge & Bàn giao Cloud</span></div>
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

    $("btnManualDeliver").addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      btn.textContent = "Đang đẩy GitHub & Drive...";
      try {
        const res = await api(`/api/epics/${ep.id}/deliver`, {
          method: "POST",
          body: JSON.stringify({ pushGithub: true, uploadGdrive: true }),
        });
        state.selectedEpic = res.epic;
        state.activeTab = "report";
        renderMainPane();
      } catch (err) {
        alert("Lỗi bàn giao: " + err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = "📤 Đẩy GitHub & Drive";
      }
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
           <h3>🔍 Kết quả AI khảo sát kiến trúc Repository & Tài liệu tham khảo</h3>
           <div class="markdown-body">${renderMarkdown(ep.architecture_summary)}</div>
         </div>`
      : `<div class="arch-card">
           <h3>⏳ AI đang đọc mã nguồn, tài liệu tham khảo trên máy và phân tích cấu trúc để chia Task...</h3>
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
              <div class="task-title">Task #${t.seq_num}: ${escapeHtml(t.title)}</div>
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

    const delivLinks = `
      <div class="panel-card">
        <h3>🚀 Trạng Thái Bàn Giao Lên GitHub & Google Drive</h3>
        <div style="display:flex;flex-direction:column;gap:8px;font-size:13px;">
          <div>
            🐙 <b>GitHub:</b> ${
              ep.github_delivery_url
                ? `<a href="${escapeHtml(ep.github_delivery_url)}" target="_blank" rel="noopener" style="color:#4ade80">${escapeHtml(ep.github_delivery_url)} ↗</a>`
                : `<span style="color:var(--text-muted)">Sẽ tự động đẩy khi hoàn tất 100% (hoặc bấm "📤 Đẩy GitHub & Drive" ở trên).</span>`
            }
          </div>
          <div>
            ☁️ <b>Google Drive:</b> ${
              ep.gdrive_delivery_url
                ? ep.gdrive_delivery_url.startsWith("http")
                  ? `<a href="${escapeHtml(ep.gdrive_delivery_url)}" target="_blank" rel="noopener" style="color:#38bdf8">${escapeHtml(ep.gdrive_delivery_url)} ↗</a>`
                  : `<span class="code-inline">${escapeHtml(ep.gdrive_delivery_url)}</span>`
                : `<span style="color:var(--text-muted)">Chưa có link tải lên (cấu hình tại nút "☁️ GitHub & Drive").</span>`
            }
          </div>
        </div>
      </div>
    `;

    container.innerHTML = `
      <div class="split-grid">
        <div>
          ${delivLinks}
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
           <p>AI sẽ đọc trực tiếp mã nguồn thực tế, tài liệu tham khảo trên máy, báo cáo nghiệm thu và sổ tay <code>docs/AI_PROJECT_MEMORY.md</code> để trả lời chính xác.</p>
         </div>`;

    container.innerHTML = `
      <div class="qa-container">
        <div class="qa-suggestions">
          <span style="font-size:12px;color:var(--text-dim)">Gợi ý hỏi nhanh:</span>
          <button class="qa-chip" data-q="Tóm tắt toàn bộ các file và hàm quan trọng đã được thêm hoặc sửa trong dự án này.">Các file & hàm đã sửa?</button>
          <button class="qa-chip" data-q="Các bài test kiểm chứng nào đã được chạy và kết quả cụ thể ra sao?">Kết quả kiểm thử?</button>
          <button class="qa-chip" data-q="Hướng dẫn chi tiết cách tôi build, nạp hoặc chạy thử tính năng vừa hoàn thành.">Hướng dẫn chạy & sử dụng?</button>
          <button class="qa-chip" data-q="Đối chiếu với tài liệu tham khảo ban đầu, còn điểm nào cần lưu ý thực tế không?">Đối chiếu tài liệu gốc?</button>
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
    $("qaMessagesBox").scrollTop = $("qaMessagesBox").scrollHeight;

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
  // Live Skills Modal (Claude.ai Cloud + Claude Code + Antigravity + LoopForge)
  // ------------------------------------------------------------------
  function providerLabel(prov) {
    const map = {
      "claude-custom": "★ Claude của bạn (My Uploads)",
      "claude-official": "Claude Official",
      "claude-cloud": "Claude Cloud",
      "claude-plugin": "Claude Plugin",
      "claude-command": "Claude Command",
      claude: "Claude Local",
      "antigravity-plugin": "Antigravity Plugin",
      "antigravity-builtin": "Antigravity Builtin",
      antigravity: "Antigravity",
    };
    return map[prov] || prov;
  }

  function renderSkillsGrid() {
    const info = state.skillsInfo || {};
    const all = info.skills || [];
    const flt = state.skillFilter || "all";
    const list = all.filter((s) => {
      if (flt === "claude") return String(s.provider || "").includes("claude");
      if (flt === "antigravity") return String(s.provider || "").includes("antigravity");
      if (flt === "loopforge") return Boolean(s.syncedLoopForge);
      return true;
    });

    if (!list.length) {
      $("skillsListBox").innerHTML = `<div style="color:var(--text-muted);padding:16px;">Không có Skill nào trong bộ lọc này.</div>`;
      return;
    }

    $("skillsListBox").innerHTML = list
      .map((s) => {
        const isCustom = s.provider === "claude-custom";
        const badgeCls = isCustom
          ? "badge-completed"
          : String(s.provider).includes("claude")
          ? "badge-running"
          : "badge-surveying";
        const lfTag = s.syncedLoopForge
          ? `<span class="badge badge-done" style="font-size:10.5px;">✓ Đã gắn vào LoopForge :8090</span>`
          : "";
        return `
          <div class="skill-card" style="${isCustom ? "border-color:var(--green);" : ""}">
            <div class="skill-card-top">
              <strong style="font-size:13.5px;">🧩 ${escapeHtml(s.name)}</strong>
              <span class="badge ${badgeCls}">${escapeHtml(providerLabel(s.provider))}</span>
            </div>
            <div style="font-size:12px;color:var(--text-muted);margin-bottom:6px;">${escapeHtml(s.description || "(Không có mô tả)")}</div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
              ${lfTag}
              <span style="font-size:10.5px;color:var(--text-dim);word-break:break-all;"><code>${escapeHtml(s.origin)}</code></span>
            </div>
          </div>
        `;
      })
      .join("");
  }

  async function openSkillsModal() {
    $("skillsModal").classList.add("open");
    await syncAndRenderSkills(false);
  }

  async function syncAndRenderSkills(pullCloud = true) {
    const btn = $("btnRefreshSkills");
    btn.disabled = true;
    $("skillsSyncSummary").textContent = pullCloud
      ? "⏳ Đang kết nối Claude.ai kéo Skills đám mây mới nhất về máy & đồng bộ sang LoopForge (:8090)..."
      : "⏳ Đang đọc danh sách Skills Claude & Antigravity và đồng bộ sang LoopForge (:8090)...";
    try {
      const info = await api(pullCloud ? "/api/skills/sync" : "/api/skills", {
        method: pullCloud ? "POST" : "GET",
        ...(pullCloud ? { body: JSON.stringify({ pullCloud: true }) } : {}),
      });
      state.skillsInfo = info;
      $("skillCountBadge").textContent = String(info.total || 0);
      $("skillsSyncSummary").textContent =
        `✓ Đã liên kết ${info.total || 0} Skills (${info.claudeCount || 0} từ Claude, ${info.antigravityCount || 0} từ Antigravity) — ` +
        `Đã đẩy trực tiếp ${info.syncedToLoopForge || 0} Skills chuyên môn vào LoopForge (:8090 → Capability assets → Skills)!`;
      renderSkillsGrid();
    } catch (err) {
      $("skillsSyncSummary").textContent = "Lỗi quét Skills: " + err.message;
    } finally {
      btn.disabled = false;
    }
  }

  // ------------------------------------------------------------------
  // GitHub & Google Drive Delivery Modal
  // ------------------------------------------------------------------
  function updateGdriveModeVisibility() {
    const m = $("delivGdriveMode").value;
    $("gdBoxAppsScript").classList.toggle("hidden", m !== "apps_script");
    $("gdBoxLocal").classList.toggle("hidden", m !== "local_folder");
    $("gdBoxOauth").classList.toggle("hidden", m !== "oauth_refresh");
    $("gdBoxRclone").classList.toggle("hidden", m !== "rclone");
  }

  async function openDeliveryModal() {
    $("delivFeedback").classList.add("hidden");
    $("deliveryModal").classList.add("open");
    try {
      const cfg = await api("/api/delivery/settings");
      state.deliverySettings = cfg;
      $("delivGdriveMode").value = cfg.gdriveMode || "apps_script";
      $("delivGdriveFolderId").value = cfg.gdriveFolderId || "";
      $("delivWebappUrl").value = cfg.gdriveWebappUrl || "";
      $("delivLocalDir").value = cfg.gdriveLocalDir || "";
      $("delivRcloneRemote").value = cfg.gdriveRcloneRemote || "";
      $("delivClientId").value = cfg.gdriveClientId || "";
      $("appsScriptCodeBox").textContent = cfg.appsScriptTemplate || "";
      updateGdriveModeVisibility();

      const ghBox = $("githubStatusBox");
      if (cfg.githubAccount && cfg.githubAccount.ok) {
        ghBox.className = "info-banner ok";
        ghBox.innerHTML = `✓ Đã kết nối sẵn tài khoản GitHub: <b>@${escapeHtml(cfg.githubAccount.login)}</b> (${escapeHtml(cfg.githubAccount.name)}). Khi dự án hoàn thành sẽ tự động đẩy lên GitHub của bạn!`;
      } else {
        ghBox.className = "info-banner";
        ghBox.textContent = "Chưa phát hiện GitHub Token. Hãy dán Personal Access Token (ghp_...) vào ô bên dưới để tự động đẩy code.";
      }
    } catch (err) {
      $("githubStatusBox").textContent = "Lỗi tải cấu hình: " + err.message;
    }
  }

  async function saveDeliverySettings(showToast = true) {
    const fb = $("delivFeedback");
    fb.classList.add("hidden");
    const payload = {
      githubToken: $("delivGithubToken").value.trim(),
      gdriveMode: $("delivGdriveMode").value,
      gdriveFolderId: $("delivGdriveFolderId").value.trim(),
      gdriveWebappUrl: $("delivWebappUrl").value.trim(),
      gdriveWebappSecret: $("delivWebappSecret").value.trim(),
      gdriveLocalDir: $("delivLocalDir").value.trim(),
      gdriveRcloneRemote: $("delivRcloneRemote").value.trim(),
      gdriveClientId: $("delivClientId").value.trim(),
      gdriveClientSecret: $("delivClientSecret").value.trim(),
      gdriveRefreshToken: $("delivRefreshToken").value.trim(),
    };
    const updated = await api("/api/delivery/settings", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.deliverySettings = updated;
    if (showToast) {
      fb.className = "info-banner ok";
      fb.textContent = "✓ Đã lưu cấu hình bàn giao tự động GitHub & Google Drive!";
      fb.classList.remove("hidden");
    }
  }

  // ------------------------------------------------------------------
  // Auth Modal
  // ------------------------------------------------------------------
  function setAuthMode(mode) {
    state.authMode = mode;
    $("tabModePwd").classList.toggle("btn-primary", mode === "password");
    $("tabModeToken").classList.toggle("btn-primary", mode !== "password");
    $("boxAuthPwd").classList.toggle("hidden", mode !== "password");
    $("boxAuthToken").classList.toggle("hidden", mode === "password");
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
  // Create Epic Modal + Zero-Upload Local Path Inspector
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
    $("refInspectResult").classList.add("hidden");
    $("inlineProjRepoBox").classList.add("hidden");
    $("inlineProjRepoToast").classList.add("hidden");
    $("epicModal").classList.add("open");

    await reloadProjectsDropdown();
  }

  async function reloadProjectsDropdown(selectProjectId = "", selectRepoId = "") {
    try {
      const pData = await api("/api/loopforge/projects");
      state.projects = pData.projects || [];
      const pSel = $("epicProjectSelect");
      pSel.innerHTML = state.projects
        .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)} (${escapeHtml(p.key || p.id)})</option>`)
        .join("");
      const chosenPid = selectProjectId || (state.projects[0] && state.projects[0].id) || "";
      if (chosenPid) {
        pSel.value = chosenPid;
        await loadReposForProject(chosenPid, selectRepoId);
      }
    } catch (err) {
      const errEl = $("epicCreateError");
      errEl.textContent = "Không tải được danh sách dự án LoopForge: " + err.message;
      errEl.classList.remove("hidden");
    }
  }

  async function loadReposForProject(projectId, selectRepoId = "") {
    const rSel = $("epicRepoSelect");
    rSel.innerHTML = `<option value="">Đang tải repository...</option>`;
    try {
      const rData = await api(`/api/loopforge/repositories?projectId=${encodeURIComponent(projectId)}`);
      const repos = rData.repositories || [];
      if (!repos.length) {
        rSel.innerHTML = `<option value="">(Dự án này chưa gắn Repo — Bấm '+ Gắn thêm Repo' ở trên)</option>`;
        return;
      }
      rSel.innerHTML = repos
        .map(
          (r) =>
            `<option value="${escapeHtml(r.id)}" data-branch="${escapeHtml(r.defaultBranch || "main")}">${escapeHtml(
              r.name
            )} (${escapeHtml(r.url || r.cloneUrl || "")})</option>`
        )
        .join("");
      if (selectRepoId) {
        rSel.value = selectRepoId;
      }
      const selectedObj = repos.find((r) => r.id === rSel.value) || repos[0];
      $("epicBranch").value = (selectedObj && selectedObj.defaultBranch) || "main";
    } catch (_) {
      rSel.innerHTML = `<option value="">Lỗi tải repository</option>`;
    }
  }

  function updateRepoModeFields() {
    const m = $("newLfRepoMode").value;
    $("repoModeBoxExistingGh").classList.toggle("hidden", m !== "existing_github");
    $("repoModeBoxCreateGh").classList.toggle("hidden", m !== "create_github");
    $("repoModeBoxCustomUrl").classList.toggle("hidden", m !== "custom_url");
  }

  async function ensureGithubReposLoaded() {
    const sel = $("newLfGithubSelect");
    sel.innerHTML = `<option value="">⏳ Đang tải danh sách Repository từ GitHub của bạn...</option>`;
    try {
      const data = await api("/api/github/repos");
      state.githubRepos = data.repositories || [];
      if (!state.githubRepos.length) {
        sel.innerHTML = `<option value="">(Không tìm thấy Repo GitHub hoặc chưa kết nối Token — hãy chọn chế độ 2 hoặc 3)</option>`;
        return;
      }
      sel.innerHTML = state.githubRepos
        .map(
          (r) =>
            `<option value="${escapeHtml(r.cloneUrl)}" data-name="${escapeHtml(r.name)}" data-branch="${escapeHtml(
              r.defaultBranch || "main"
            )}">${r.private ? "🔒" : "🌐"} ${escapeHtml(r.fullName)} (nhánh: ${escapeHtml(
              r.defaultBranch || "main"
            )})</option>`
        )
        .join("");
    } catch (err) {
      sel.innerHTML = `<option value="">Lỗi tải GitHub Repos: ${escapeHtml(err.message)}</option>`;
    }
  }

  async function openInlineProjRepoDrawer(mode) {
    state.inlineDrawerMode = mode;
    $("inlineProjRepoToast").classList.add("hidden");
    $("inlineProjRepoFeedback").classList.add("hidden");
    $("inlineProjRepoBox").classList.remove("hidden");

    if (mode === "new_project") {
      $("inlineProjRepoTitle").textContent = "✨ Tạo Dự Án Mới & Gắn Repository trực tiếp lên LoopForge";
      $("newProjFields").classList.remove("hidden");
      $("btnSaveInlineProjRepo").textContent = "✨ Tạo Dự Án & Gắn Repo ngay";
      $("newLfProjName").focus();
    } else {
      const pSel = $("epicProjectSelect");
      const pText = pSel.options[pSel.selectedIndex] ? pSel.options[pSel.selectedIndex].text : pSel.value;
      $("inlineProjRepoTitle").textContent = `🔗 Gắn thêm Repository vào dự án: ${pText}`;
      $("newProjFields").classList.add("hidden");
      $("btnSaveInlineProjRepo").textContent = "🔗 Gắn Repo vào Dự Án này";
    }
    updateRepoModeFields();
    await ensureGithubReposLoaded();
  }

  async function saveInlineProjRepo() {
    const fb = $("inlineProjRepoFeedback");
    fb.classList.add("hidden");
    const btn = $("btnSaveInlineProjRepo");
    const origText = btn.textContent;

    const repoMode = $("newLfRepoMode").value;
    let repoUrl = "";
    let repoName = "";
    let defaultBranch = "main";
    let newGithubPrivate = true;

    if (repoMode === "existing_github") {
      const ghSel = $("newLfGithubSelect");
      const opt = ghSel.options[ghSel.selectedIndex];
      repoUrl = ghSel.value;
      repoName = opt ? opt.getAttribute("data-name") || "" : "";
      defaultBranch = opt ? opt.getAttribute("data-branch") || "main" : "main";
    } else if (repoMode === "create_github") {
      repoName = $("newLfCreateGhName").value.trim() || $("newLfProjName").value.trim();
      newGithubPrivate = $("newLfCreateGhPrivate").value === "true";
    } else {
      repoUrl = $("newLfCustomUrl").value.trim();
      defaultBranch = $("newLfCustomBranch").value.trim() || "main";
    }

    btn.disabled = true;
    btn.textContent = "⏳ Đang khởi tạo trên LoopForge...";

    try {
      if (state.inlineDrawerMode === "new_project") {
        const projName = $("newLfProjName").value.trim();
        if (!projName) {
          throw new Error("Vui lòng nhập Tên Dự Án Mới.");
        }
        const res = await api("/api/loopforge/projects", {
          method: "POST",
          body: JSON.stringify({
            name: projName,
            description: $("newLfProjDesc").value.trim(),
            repoMode,
            repoUrl,
            repoName,
            defaultBranch,
            newGithubPrivate,
          }),
        });
        const newPid = (res.project && res.project.id) || "";
        const newRid = (res.repository && res.repository.id) || "";
        $("newLfProjName").value = "";
        $("newLfProjDesc").value = "";
        $("newLfCreateGhName").value = "";
        $("newLfCustomUrl").value = "";
        $("inlineProjRepoBox").classList.add("hidden");
        await reloadProjectsDropdown(newPid, newRid);
        await refreshStatus();

        const toast = $("inlineProjRepoToast");
        toast.textContent = `✓ Đã tạo dự án '${projName}' và gắn Repository '${(res.repository && res.repository.name) || ""}' lên LoopForge thành công!`;
        toast.classList.remove("hidden");
      } else {
        const pid = $("epicProjectSelect").value;
        if (!pid) {
          throw new Error("Vui lòng chọn một Dự án trước khi gắn Repo.");
        }
        const createdRepo = await api("/api/loopforge/repositories", {
          method: "POST",
          body: JSON.stringify({
            projectId: pid,
            repoMode,
            repoUrl,
            repoName,
            defaultBranch,
            newGithubPrivate,
            setAsDefault: true,
          }),
        });
        $("newLfCreateGhName").value = "";
        $("newLfCustomUrl").value = "";
        $("inlineProjRepoBox").classList.add("hidden");
        await loadReposForProject(pid, createdRepo.id || "");

        const toast = $("inlineProjRepoToast");
        toast.textContent = `✓ Đã gắn Repository '${createdRepo.name || ""}' làm mặc định cho dự án!`;
        toast.classList.remove("hidden");
      }
    } catch (err) {
      fb.className = "alert-banner";
      fb.textContent = err.message;
      fb.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  }

  async function inspectLocalRefPaths() {
    const box = $("refInspectResult");
    const raw = $("epicRefPaths").value.trim();
    if (!raw) {
      box.className = "info-banner";
      box.textContent = "Bạn chưa nhập đường dẫn nào (có thể bỏ trống nếu chỉ dùng code trong Repo).";
      box.classList.remove("hidden");
      return;
    }
    try {
      const res = await api("/api/fs/inspect", {
        method: "POST",
        body: JSON.stringify({ paths: raw }),
      });
      const lines = (res.items || []).map((it) => {
        if (!it.exists) {
          return `<div style="color:#fca5a5;">✕ <code>${escapeHtml(it.input)}</code> → ${escapeHtml(it.error)}</div>`;
        }
        return `<div style="color:#86efac;">✓ <b>${escapeHtml(it.kind === "directory" ? "Thư mục" : "File")}</b>: <code>${escapeHtml(it.resolved)}</code> — <b>${it.fileCount} file (${escapeHtml(it.sizeHuman)})</b>, đọc trực tiếp 0-upload!</div>`;
      });
      box.className = res.allValid ? "info-banner ok" : "alert-banner";
      box.innerHTML = lines.join("");
      box.classList.remove("hidden");
    } catch (err) {
      box.className = "alert-banner";
      box.textContent = err.message;
      box.classList.remove("hidden");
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
          refPaths: $("epicRefPaths").value,
          autoPushGithub: $("epicAutoGithub").checked,
          githubTargetRepo: $("epicGithubTargetRepo").value.trim(),
          githubPrivate: $("epicGithubPrivate").value === "true",
          autoUploadGdrive: $("epicAutoGdrive").checked,
        }),
      });
      $("epicTitle").value = "";
      $("epicGoalPrompt").value = "";
      $("epicRefPaths").value = "";
      $("epicGithubTargetRepo").value = "";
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
  // Bootstrap & Events
  // ------------------------------------------------------------------
  function bindEvents() {
    $("btnOpenAuth").addEventListener("click", openAuthModal);
    $("btnCloseAuth").addEventListener("click", closeAuthModal);
    $("btnCancelAuth").addEventListener("click", closeAuthModal);
    $("btnSaveAuth").addEventListener("click", saveAuth);
    $("tabModePwd").addEventListener("click", () => setAuthMode("password"));
    $("tabModeToken").addEventListener("click", () => setAuthMode("token"));

    $("btnOpenSkills").addEventListener("click", openSkillsModal);
    $("btnCloseSkills").addEventListener("click", () => $("skillsModal").classList.remove("open"));
    $("btnRefreshSkills").addEventListener("click", () => syncAndRenderSkills(true));
    document.querySelectorAll("#skillFilterBar [data-skf]").forEach((b) => {
      b.addEventListener("click", () => {
        state.skillFilter = b.getAttribute("data-skf");
        document.querySelectorAll("#skillFilterBar [data-skf]").forEach((x) => x.classList.remove("btn-primary"));
        b.classList.add("btn-primary");
        renderSkillsGrid();
      });
    });

    $("btnOpenDelivery").addEventListener("click", openDeliveryModal);
    $("btnCloseDelivery").addEventListener("click", () => $("deliveryModal").classList.remove("open"));
    $("btnCancelDelivery").addEventListener("click", () => $("deliveryModal").classList.remove("open"));
    $("delivGdriveMode").addEventListener("change", updateGdriveModeVisibility);
    $("btnSaveDelivery").addEventListener("click", () => saveDeliverySettings(true));

    $("btnCopyAppsScript").addEventListener("click", async () => {
      const code = $("appsScriptCodeBox").textContent;
      await navigator.clipboard.writeText(code);
      $("btnCopyAppsScript").textContent = "✓ Đã Copy mã Script!";
      setTimeout(() => ($("btnCopyAppsScript").textContent = "📋 Copy mã Google Apps Script"), 2000);
    });

    $("btnTestGithub").addEventListener("click", async () => {
      const fb = $("delivFeedback");
      fb.className = "info-banner";
      fb.textContent = "Đang kiểm tra kết nối tới GitHub API...";
      fb.classList.remove("hidden");
      try {
        await saveDeliverySettings(false);
        const res = await api("/api/delivery/test", { method: "POST", body: JSON.stringify({ target: "github" }) });
        if (res.ok) {
          fb.className = "info-banner ok";
          fb.innerHTML = `✓ Kết nối GitHub thành công với tài khoản <b>@${escapeHtml(res.login)}</b>!`;
        } else {
          fb.className = "alert-banner";
          fb.textContent = "GitHub lỗi: " + res.error;
        }
      } catch (err) {
        fb.className = "alert-banner";
        fb.textContent = err.message;
      }
    });

    $("btnTestGdrive").addEventListener("click", async () => {
      const fb = $("delivFeedback");
      fb.className = "info-banner";
      fb.textContent = "Đang lưu cấu hình & tải file test lên Google Drive...";
      fb.classList.remove("hidden");
      try {
        await saveDeliverySettings(false);
        const res = await api("/api/delivery/test", { method: "POST", body: JSON.stringify({ target: "gdrive" }) });
        if (res.ok) {
          fb.className = "info-banner ok";
          const linkPart = res.url && res.url.startsWith("http")
            ? ` — <a href="${escapeHtml(res.url)}" target="_blank" rel="noopener" style="color:#fff;text-decoration:underline;">Mở thư mục trên Google Drive ↗</a>`
            : ` (${escapeHtml(res.url || "")})`;
          fb.innerHTML = `✓ Tải thử lên Google Drive thành công!${linkPart}`;
        } else {
          fb.className = "alert-banner";
          fb.textContent = "Google Drive lỗi: " + res.error;
        }
      } catch (err) {
        fb.className = "alert-banner";
        fb.textContent = err.message;
      }
    });

    $("btnNewEpic").addEventListener("click", openCreateEpicModal);
    $("btnCloseEpic").addEventListener("click", closeCreateEpicModal);
    $("btnCancelEpic").addEventListener("click", closeCreateEpicModal);
    $("btnSubmitEpic").addEventListener("click", submitNewEpic);
    $("btnInspectPaths").addEventListener("click", inspectLocalRefPaths);
    $("epicProjectSelect").addEventListener("change", (e) => loadReposForProject(e.target.value));
    $("epicRepoSelect").addEventListener("change", (e) => {
      const opt = e.target.options[e.target.selectedIndex];
      if (opt && opt.getAttribute("data-branch")) {
        $("epicBranch").value = opt.getAttribute("data-branch");
      }
    });

    $("btnToggleNewProject").addEventListener("click", () => openInlineProjRepoDrawer("new_project"));
    $("btnToggleAttachRepo").addEventListener("click", () => openInlineProjRepoDrawer("attach_repo"));
    $("btnCloseInlineProjRepo").addEventListener("click", () => $("inlineProjRepoBox").classList.add("hidden"));
    $("btnCancelInlineProjRepo").addEventListener("click", () => $("inlineProjRepoBox").classList.add("hidden"));
    $("newLfRepoMode").addEventListener("change", updateRepoModeFields);
    $("btnSaveInlineProjRepo").addEventListener("click", saveInlineProjRepo);
  }

  async function init() {
    bindEvents();
    await Promise.all([refreshStatus(), refreshSkillsBadge(), refreshEpics()]);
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
