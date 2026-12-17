/* 冲浪课程智能分片助手 - 前端交互逻辑 */

const state = {
  systemInfo: null,
  sessionId: null,
  session: null,
  classes: [],
  students: [],
  photos: [],
  stats: null,
  filter: "all", // 'all' | 'review' | 'unassigned' | 'student:<id>' | 'class:<id>'
  selectedPhotoIds: new Set(),
  lastClickedPhotoId: null,
  inspectPhotoId: null,
  inspectFaces: [],
  inspectObjects: [],
  selectedFaceIndex: 0,
  dragType: null, // 'photos' | 'student'
  dragPayload: null,
};

const CLASS_COLORS = ["#0ea5e9", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899", "#06b6d4", "#f97316"];

async function api(url, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(url, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `请求失败 (${resp.status})`);
  }
  return data;
}

function showToast(msg, duration = 2800) {
  const box = document.getElementById("toastBox");
  box.textContent = msg;
  box.classList.add("show");
  clearTimeout(box._timer);
  box._timer = setTimeout(() => box.classList.remove("show"), duration);
}

function openModal(id) {
  document.getElementById(id).classList.add("open");
}

function closeModal(id) {
  document.getElementById(id).classList.remove("open");
}

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ==================== 初始化与系统探测 ====================

async function initApp() {
  try {
    const info = await api("/api/system/info");
    state.systemInfo = info;
    renderSessionDropdown(info.sessions || []);
    renderDriveChips();
    renderBaiduChips();

    if (info.sessions && info.sessions.length > 0) {
      await loadSession(info.sessions[0].id);
    }
  } catch (err) {
    showToast("初始化失败: " + err.message);
  }

  document.getElementById("sessionSelect").addEventListener("change", (e) => {
    const val = Number(e.target.value);
    if (val) loadSession(val);
  });

  document.addEventListener("keydown", (e) => {
    const inspectOpen = document.getElementById("inspectModal").classList.contains("open");
    if (inspectOpen && document.activeElement.tagName !== "INPUT") {
      if (e.key === "ArrowLeft") stepInspectPhoto(-1);
      if (e.key === "ArrowRight") stepInspectPhoto(1);
      if (e.key === "Escape") closeModal("inspectModal");
    }
  });
}

function renderSessionDropdown(sessions) {
  const sel = document.getElementById("sessionSelect");
  if (!sessions.length) {
    sel.innerHTML = `<option value="">-- 请先导入相机卡或照片目录 --</option>`;
    return;
  }
  sel.innerHTML = sessions
    .map(
      (s) =>
        `<option value="${s.id}" ${s.id === state.sessionId ? "selected" : ""}>${escapeHtml(s.name)} (${s.photo_count}张)</option>`
    )
    .join("");
}

function renderDriveChips() {
  const wrap = document.getElementById("cameraDrivesList");
  const drives = (state.systemInfo && state.systemInfo.camera_drives) || [];
  if (!drives.length) {
    wrap.innerHTML = `<span style="font-size:12px; color:var(--text-muted);">暂未检测到插入的相机 SD 卡，可直接点击下方“浏览...”选择电脑上的照片目录</span>`;
    return;
  }
  wrap.innerHTML = drives
    .map(
      (d) =>
        `<span class="chip" onclick="document.getElementById('scanSourceDir').value='${escapeHtml(d.recommended_path.replace(/\\/g, "\\\\"))}'">
          💾 ${escapeHtml(d.drive)} ${escapeHtml(d.label)} (${escapeHtml(d.recommended_path)})
        </span>`
    )
    .join("");
  const input = document.getElementById("scanSourceDir");
  if (!input.value && drives[0]) {
    input.value = drives[0].recommended_path;
  }
}

function renderBaiduChips() {
  const wrap = document.getElementById("baiduDirsList");
  const dirs = (state.systemInfo && state.systemInfo.baidu_dirs) || [];
  wrap.innerHTML = dirs
    .map(
      (d) =>
        `<span class="chip" onclick="document.getElementById('exportTargetDir').value='${escapeHtml(d.path.replace(/\\/g, "\\\\"))}'">
          ☁️ ${escapeHtml(d.label)}
        </span>`
    )
    .join("");
  const input = document.getElementById("exportTargetDir");
  if (!input.value && dirs[0]) {
    input.value = dirs[0].path;
  }
}

async function pickNativeFolder(inputId, title) {
  try {
    const cur = document.getElementById(inputId).value;
    const res = await api("/api/system/pick-folder", "POST", { path: cur, title });
    if (res.path) {
      document.getElementById(inputId).value = res.path;
    }
  } catch (err) {
    showToast("打开目录选择器失败: " + err.message);
  }
}

// ==================== 后台异步任务轮询 ====================

function waitJob(jobId, title) {
  return new Promise((resolve, reject) => {
    document.getElementById("progressTitle").textContent = title || "正在处理...";
    document.getElementById("progressBarFill").style.width = "2%";
    document.getElementById("progressMsg").textContent = "正在启动任务...";
    document.getElementById("progressPct").textContent = "0%";
    openModal("progressModal");

    const timer = setInterval(async () => {
      try {
        const job = await api(`/api/jobs/${jobId}`);
        document.getElementById("progressBarFill").style.width = `${job.percent || 0}%`;
        document.getElementById("progressMsg").textContent = job.message || "";
        document.getElementById("progressPct").textContent = `${job.percent || 0}%`;

        if (job.status === "done") {
          clearInterval(timer);
          closeModal("progressModal");
          resolve(job.result);
        } else if (job.status === "error") {
          clearInterval(timer);
          closeModal("progressModal");
          reject(new Error(job.error || "处理出错"));
        }
      } catch (err) {
        clearInterval(timer);
        closeModal("progressModal");
        reject(err);
      }
    }, 350);
  });
}

// ==================== 扫描导入与加载批次 ====================

async function openScanModal() {
  try {
    const info = await api("/api/system/info");
    state.systemInfo = info;
    renderDriveChips();
  } catch (_) {}
  openModal("scanModal");
}

async function submitScan() {
  const source_dir = document.getElementById("scanSourceDir").value.trim();
  if (!source_dir) {
    showToast("请先输入或选择相机卡/照片文件夹路径");
    return;
  }
  const date_filter = document.getElementById("scanDateFilter").value.trim();
  const burst_gap_sec = parseFloat(document.getElementById("scanBurstGap").value) || 2.5;
  const session_name = document.getElementById("scanSessionName").value.trim();

  closeModal("scanModal");
  try {
    const { job_id } = await api("/api/sessions/scan", "POST", {
      source_dir,
      date_filter,
      burst_gap_sec,
      session_name,
    });
    const res = await waitJob(job_id, "📂 正在扫描存储卡并聚合冲浪连拍...");
    const info = await api("/api/system/info");
    state.systemInfo = info;
    state.sessionId = res.session_id;
    renderSessionDropdown(info.sessions || []);
    await loadSession(res.session_id);
    showToast(`导入成功：共 ${res.photo_count} 张照片，自动聚合为 ${res.burst_count} 组连拍！`);
  } catch (err) {
    showToast("导入失败: " + err.message, 4200);
  }
}

async function loadSession(sessionId, keepSelection = false) {
  try {
    const data = await api(`/api/sessions/${sessionId}`);
    state.sessionId = sessionId;
    state.session = data.session;
    state.classes = data.classes;
    state.students = data.students;
    state.photos = data.photos;
    state.stats = data.stats;
    if (!keepSelection) {
      state.selectedPhotoIds.clear();
    }

    document.getElementById("sessionSelect").value = String(sessionId);
    document.getElementById("inputBurstGap").value = data.session.burst_gap_sec || 2.5;
    document.getElementById("btnAutoCluster").disabled = data.photos.length === 0;
    document.getElementById("btnAutoClassify").disabled = data.photos.length === 0;
    document.getElementById("btnExport").disabled = data.photos.length === 0;

    renderSidebar();
    renderGallery();
    updateBatchBar();
  } catch (err) {
    showToast("加载批次失败: " + err.message);
  }
}

async function applyRegroupBursts() {
  if (!state.sessionId) return;
  const gap = parseFloat(document.getElementById("inputBurstGap").value) || 2.5;
  try {
    const res = await api(`/api/sessions/${state.sessionId}/regroup-bursts`, "POST", {
      burst_gap_sec: gap,
    });
    await loadSession(state.sessionId, true);
    showToast(`已按 ${res.burst_gap_sec} 秒间隔重新切分为 ${res.burst_count} 组冲浪连拍`);
  } catch (err) {
    showToast(err.message);
  }
}

// ==================== 左侧花名册：教练课堂与学员管理 ====================

function setFilter(f) {
  state.filter = f;
  state.selectedPhotoIds.clear();
  renderSidebar();
  renderGallery();
  updateBatchBar();
}

function getStudentMap() {
  const m = new Map();
  for (const s of state.students) m.set(s.id, s);
  return m;
}

function renderSidebar() {
  const st = state.stats || { total_photos: 0, needs_review_photos: 0, unassigned_photos: 0 };
  document.getElementById("cntAll").textContent = st.total_photos;
  document.getElementById("cntReview").textContent = st.needs_review_photos;
  document.getElementById("cntUnassigned").textContent = st.unassigned_photos;

  document.getElementById("navAll").classList.toggle("active", state.filter === "all");
  document.getElementById("navReview").classList.toggle("active", state.filter === "review");
  document.getElementById("navUnassigned").classList.toggle("active", state.filter === "unassigned");

  const container = document.getElementById("rosterContainer");
  if (!state.sessionId) {
    container.innerHTML = `<div style="padding:16px; font-size:12px; color:var(--text-muted); text-align:center;">导入照片后在此建立教练课堂与学员</div>`;
    return;
  }

  const byClass = new Map();
  for (const c of state.classes) byClass.set(c.id, []);
  const unassignedStudents = [];
  for (const s of state.students) {
    if (s.class_id && byClass.has(s.class_id)) {
      byClass.get(s.class_id).push(s);
    } else {
      unassignedStudents.push(s);
    }
  }

  let html = "";
  for (const c of state.classes) {
    const list = byClass.get(c.id) || [];
    const subTitle = [c.time_slot, c.coach_name].filter(Boolean).join(" · ");
    const displayTitle = subTitle ? `${subTitle} (${c.name})` : c.name;
    html += `
      <div class="class-box"
           ondragover="onAllowDrop(event)" ondragleave="onDragLeave(event)" ondrop="onDropToClass(event, ${c.id})">
        <div class="class-header">
          <div class="class-title-wrap" style="cursor:pointer;" onclick="setFilter('class:${c.id}')">
            <span class="class-dot" style="background:${escapeHtml(c.color || "#0ea5e9")}"></span>
            <span title="${escapeHtml(displayTitle)}" style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
              ${escapeHtml(displayTitle)}
            </span>
          </div>
          <div style="display:flex; gap:2px;">
            <button class="icon-btn" title="在此课堂新增学员" onclick="openStudentModal(null, ${c.id})">＋人</button>
            <button class="icon-btn" title="编辑课堂" onclick="openClassModal(${c.id})">✎</button>
            <button class="icon-btn" title="删除课堂" onclick="deleteClass(${c.id})">✕</button>
          </div>
        </div>
        <div class="class-students">
          ${
            list.length
              ? list.map((s) => renderStudentRowHtml(s)).join("")
              : `<div style="font-size:11px; color:#64748b; padding:6px 8px;">暂无学员（可把下方自动发现的学员拖进此课堂）</div>`
          }
        </div>
      </div>
    `;
  }

  if (unassignedStudents.length > 0 || state.classes.length === 0) {
    html += `
      <div class="class-box"
           ondragover="onAllowDrop(event)" ondragleave="onDragLeave(event)" ondrop="onDropToClass(event, null)">
        <div class="class-header">
          <div class="class-title-wrap">
            <span class="class-dot" style="background:#64748b"></span>
            <span>未分班学员 (${unassignedStudents.length})</span>
          </div>
          <button class="icon-btn" onclick="openStudentModal(null, null)">＋人</button>
        </div>
        <div class="class-students">
          ${
            unassignedStudents.length
              ? unassignedStudents.map((s) => renderStudentRowHtml(s)).join("")
              : `<div style="font-size:11px; color:#64748b; padding:8px;">点击某张照片上的“🎯 定妆建档”，或点顶部“✨ 自动发现人物”快速生成学员</div>`
          }
        </div>
      </div>
    `;
  }

  container.innerHTML = html;

  // 同步更新批量工具栏的目标学员下拉框
  const batchSel = document.getElementById("batchTargetStudent");
  batchSel.innerHTML = state.students.length
    ? state.students.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("")
    : `<option value="">请先创建学员</option>`;
}

function buildBoardColorOptionsHtml(emptyText = "-- 自动从海里照片识别冲浪板颜色 --") {
  const presets = (state.systemInfo && state.systemInfo.board_presets) || [];
  return (
    `<option value="">${escapeHtml(emptyText)}</option>` +
    presets.map((p) => `<option value="${escapeHtml(p.key)}">${escapeHtml(p.label)}</option>`).join("")
  );
}

function renderStudentRowHtml(s) {
  const isActive = state.filter === `student:${s.id}`;
  const avatarHtml = s.avatar_url
    ? `<img class="student-avatar" src="${escapeHtml(s.avatar_url)}" alt="" />`
    : `<div class="student-avatar">${escapeHtml(s.name.slice(0, 1))}</div>`;
  const reviewBadge =
    s.review_count > 0
      ? `<span class="badge badge-warn" title="含 ${s.review_count} 张待核对照片">${s.photo_count} (${s.review_count}?)</span>`
      : `<span class="badge">${s.photo_count}</span>`;
  const boardTag = s.board_color_label
    ? `<span style="color:#fcd34d;">${escapeHtml(s.board_color_label)}</span>`
    : `<span title="已采集冲浪板颜色特征数">🏄×${s.board_proto_count || 0}</span>`;

  return `
    <div class="student-row ${isActive ? "active" : ""}"
         draggable="true"
         ondragstart="onStudentDragStart(event, ${s.id})"
         ondragover="onAllowDrop(event)"
         ondragleave="onDragLeave(event)"
         ondrop="onDropToStudent(event, ${s.id})"
         onclick="setFilter('student:${s.id}')">
      ${avatarHtml}
      <div class="student-meta">
        <div class="student-name">${escapeHtml(s.name)}</div>
        <div class="student-protos">
          <span title="已采集正/侧脸特征数">👤×${s.face_proto_count}</span>
          ${boardTag}
          <span title="已采集防晒服外观特征数">👕×${s.cloth_proto_count}</span>
        </div>
      </div>
      <div class="student-actions" onclick="event.stopPropagation()">
        ${reviewBadge}
        <button class="icon-btn" title="改名 / 设冲浪板色 / 分班 / 合并" onclick="openStudentModal(${s.id})">✎</button>
        <button class="icon-btn" title="删除学员" onclick="deleteStudent(${s.id})">✕</button>
      </div>
    </div>
  `;
}

// 课堂与学员弹窗操作
function openClassModal(classId = null) {
  if (!state.sessionId) return showToast("请先导入照片批次");
  document.getElementById("editClassId").value = classId || "";
  if (classId) {
    const c = state.classes.find((x) => x.id === classId);
    if (!c) return;
    document.getElementById("classModalTitle").textContent = "编辑教练课堂";
    document.getElementById("classCoachInput").value = c.coach_name || "";
    document.getElementById("classTimeInput").value = c.time_slot || "";
    document.getElementById("classNameInput").value = c.name || "";
  } else {
    document.getElementById("classModalTitle").textContent = "新建教练课堂";
    document.getElementById("classCoachInput").value = "";
    document.getElementById("classTimeInput").value = "";
    document.getElementById("classNameInput").value = "";
  }
  openModal("classModal");
}

async function submitClass() {
  const cid = document.getElementById("editClassId").value;
  const coach_name = document.getElementById("classCoachInput").value.trim();
  const time_slot = document.getElementById("classTimeInput").value.trim();
  let name = document.getElementById("classNameInput").value.trim();
  if (!name && coach_name) name = `${coach_name}课堂`;
  if (!name) return showToast("请填写教练姓名或课堂名称");

  const color = CLASS_COLORS[state.classes.length % CLASS_COLORS.length];
  try {
    if (cid) {
      await api(`/api/classes/${cid}`, "PUT", { name, coach_name, time_slot, color });
    } else {
      await api(`/api/sessions/${state.sessionId}/classes`, "POST", { name, coach_name, time_slot, color });
    }
    closeModal("classModal");
    await loadSession(state.sessionId, true);
  } catch (err) {
    showToast(err.message);
  }
}

async function deleteClass(cid) {
  if (!confirm("确定删除该课堂吗？（课堂下的学员不会被删除，将变为未分班状态）")) return;
  await api(`/api/classes/${cid}`, "DELETE");
  if (state.filter === `class:${cid}`) state.filter = "all";
  await loadSession(state.sessionId, true);
}

function openStudentModal(studentId = null, defaultClassId = null) {
  if (!state.sessionId) return showToast("请先导入照片批次");
  document.getElementById("editStudentId").value = studentId || "";
  const clsSel = document.getElementById("studentClassSelect");
  clsSel.innerHTML =
    `<option value="">-- 暂不分班 --</option>` +
    state.classes
      .map((c) => {
        const label = [c.time_slot, c.coach_name, c.name].filter(Boolean).join(" · ");
        return `<option value="${c.id}">${escapeHtml(label)}</option>`;
      })
      .join("");

  const boardSel = document.getElementById("studentBoardColorSelect");
  boardSel.innerHTML = buildBoardColorOptionsHtml("-- 自动从海里照片识别冲浪板颜色 --");

  const mergeSec = document.getElementById("mergeStudentSection");
  if (studentId) {
    const s = state.students.find((x) => x.id === studentId);
    if (!s) return;
    document.getElementById("studentModalTitle").textContent = `编辑学员：${s.name}`;
    clsSel.value = s.class_id ? String(s.class_id) : "";
    boardSel.value = s.board_color || "";
    document.getElementById("studentNameInput").value = s.name;
    document.getElementById("studentNoteInput").value = s.note || "";

    const others = state.students.filter((x) => x.id !== studentId);
    if (others.length > 0) {
      mergeSec.style.display = "flex";
      document.getElementById("mergeTargetSelect").innerHTML = others
        .map((o) => `<option value="${o.id}">${escapeHtml(o.name)} (${o.photo_count}张)</option>`)
        .join("");
    } else {
      mergeSec.style.display = "none";
    }
  } else {
    document.getElementById("studentModalTitle").textContent = "新建学员";
    clsSel.value = defaultClassId ? String(defaultClassId) : "";
    boardSel.value = "";
    document.getElementById("studentNameInput").value = "";
    document.getElementById("studentNoteInput").value = "";
    mergeSec.style.display = "none";
  }
  openModal("studentModal");
}

async function submitStudent() {
  const sid = document.getElementById("editStudentId").value;
  const clsVal = document.getElementById("studentClassSelect").value;
  const class_id = clsVal ? Number(clsVal) : null;
  const name = document.getElementById("studentNameInput").value.trim();
  const note = document.getElementById("studentNoteInput").value.trim();
  const board_color = document.getElementById("studentBoardColorSelect").value;
  if (!name) return showToast("请输入学员姓名");

  try {
    if (sid) {
      await api(`/api/students/${sid}`, "PUT", { name, class_id, note, board_color });
    } else {
      await api(`/api/sessions/${state.sessionId}/students`, "POST", { name, class_id, note, board_color });
    }
    closeModal("studentModal");
    await loadSession(state.sessionId, true);
  } catch (err) {
    showToast(err.message);
  }
}

async function submitMergeStudent() {
  const srcId = Number(document.getElementById("editStudentId").value);
  const dstId = Number(document.getElementById("mergeTargetSelect").value);
  if (!srcId || !dstId) return;
  try {
    await api(`/api/sessions/${state.sessionId}/merge-students`, "POST", {
      source_student_id: srcId,
      target_student_id: dstId,
    });
    closeModal("studentModal");
    if (state.filter === `student:${srcId}`) state.filter = `student:${dstId}`;
    await loadSession(state.sessionId, true);
    showToast("已成功合并两位重复人物的全部照片与识别特征！");
  } catch (err) {
    showToast(err.message);
  }
}

async function deleteStudent(sid) {
  if (!confirm("确定删除该学员吗？（照片不会被删，仅解除与该学员的归属标签）")) return;
  await api(`/api/students/${sid}`, "DELETE");
  if (state.filter === `student:${sid}`) state.filter = "all";
  await loadSession(state.sessionId, true);
}

// ==================== 照片列表渲染与选择 ====================

function getFilteredPhotos() {
  const f = state.filter;
  if (f === "all") return state.photos;
  if (f === "unassigned") return state.photos.filter((p) => p.tags.length === 0);
  if (f === "review") return state.photos.filter((p) => p.tags.some((t) => t.needs_review));
  if (f.startsWith("student:")) {
    const sid = Number(f.split(":")[1]);
    return state.photos.filter((p) => p.tags.some((t) => t.student_id === sid));
  }
  if (f.startsWith("class:")) {
    const cid = Number(f.split(":")[1]);
    const sids = new Set(state.students.filter((s) => s.class_id === cid).map((s) => s.id));
    return state.photos.filter((p) => p.tags.some((t) => sids.has(t.student_id)));
  }
  return state.photos;
}

function renderGallery() {
  const container = document.getElementById("galleryContainer");
  if (!state.sessionId) return;

  const list = getFilteredPhotos();
  const stuMap = getStudentMap();

  // 更新当前标题与一键确认待核对按钮
  let title = `全部照片 (${list.length})`;
  let hasReviewInView = list.some((p) => p.tags.some((t) => t.needs_review));
  if (state.filter === "review") title = `⚠️ 待人工快速核对的背影/侧脸推测 (${list.length})`;
  else if (state.filter === "unassigned") title = `❓ 未归类照片 (${list.length})`;
  else if (state.filter.startsWith("student:")) {
    const s = stuMap.get(Number(state.filter.split(":")[1]));
    title = s ? `👤 ${s.name} 的专属相册 (${list.length}张)` : "学员相册";
  } else if (state.filter.startsWith("class:")) {
    const c = state.classes.find((x) => x.id === Number(state.filter.split(":")[1]));
    title = c ? `🏄 ${c.name} (${list.length}张)` : "课堂相册";
  }
  document.getElementById("currentViewTitle").textContent = title;
  document.getElementById("btnConfirmViewReview").style.display = hasReviewInView ? "inline-flex" : "none";

  if (list.length === 0) {
    container.innerHTML = `<div style="padding:60px 20px; text-align:center; color:var(--text-muted); font-size:14px;">当前筛选条件下没有照片</div>`;
    return;
  }

  const groupByBurst = document.getElementById("chkGroupBurst").checked;
  if (!groupByBurst) {
    container.innerHTML = `<div class="photo-grid">${list.map((p) => renderPhotoCardHtml(p, stuMap)).join("")}</div>`;
    return;
  }

  // 按冲浪连拍组分组渲染
  const burstGroups = [];
  let curBid = null;
  let curArr = [];
  for (const p of list) {
    if (p.burst_id !== curBid) {
      if (curArr.length) burstGroups.push({ burst_id: curBid, items: curArr });
      curBid = p.burst_id;
      curArr = [p];
    } else {
      curArr.push(p);
    }
  }
  if (curArr.length) burstGroups.push({ burst_id: curBid, items: curArr });

  container.innerHTML = burstGroups
    .map((g) => {
      const first = g.items[0];
      const totalBurstSize = first.burst_size || g.items.length;
      const pidsJson = JSON.stringify(g.items.map((x) => x.id));
      return `
        <div class="burst-section">
          <div class="burst-header">
            <div>
              <strong style="color:#e2e8f0;">🌊 连拍序列 #${g.burst_id}</strong>
              <span style="margin-left:8px;">🕒 ${escapeHtml(first.capture_str)} · 本组显示 ${g.items.length}/${totalBurstSize} 张</span>
            </div>
            <div style="display:flex; gap:6px;">
              <button class="btn btn-sm" onclick='toggleSelectBurst(${pidsJson})'>选中本组</button>
            </div>
          </div>
          <div class="photo-grid">
            ${g.items.map((p) => renderPhotoCardHtml(p, stuMap)).join("")}
          </div>
        </div>
      `;
    })
    .join("");
}

function renderPhotoCardHtml(p, stuMap) {
  const isSel = state.selectedPhotoIds.has(p.id);
  let tagsHtml = "";
  if (!p.tags.length) {
    tagsHtml = `<span class="tag-empty">未归类</span>`;
  } else {
    tagsHtml = p.tags
      .map((t) => {
        const st = stuMap.get(t.student_id);
        const name = st ? st.name : `#${t.student_id}`;
        if (t.needs_review) {
          let icon = "👀";
          let tip = `AI 侧脸推测 (${Math.round(t.confidence * 100)}%)，点击直接确认`;
          if (t.source === "burst_cloth_swap") {
            icon = "👕🔄";
            tip = `疑似中途换板：防晒服/下装高度唯一吻合 (${Math.round(t.confidence * 100)}%)，点击直接确认`;
          } else if (t.source.includes("board")) {
            icon = "🏄👕";
            tip = `该时段冲浪板色+防晒服联合匹配 (${Math.round(t.confidence * 100)}%)，点击直接确认`;
          } else if (t.source.includes("cloth")) {
            icon = "👕";
            tip = `防晒服外观匹配 (${Math.round(t.confidence * 100)}%)，点击直接确认`;
          }
          return `<span class="tag-pill tag-review" title="${tip}" onclick="event.stopPropagation(); quickConfirmSingle(${p.id}, ${t.student_id})">${icon} ${escapeHtml(name)}? ✓</span>`;
        }
        if (t.source.startsWith("burst")) {
          return `<span class="tag-pill tag-burst" title="同组冲浪连拍自动继承">🔗 ${escapeHtml(name)}</span>`;
        }
        return `<span class="tag-pill tag-confirmed" title="人脸高置信度/人工确认">✓ ${escapeHtml(name)}</span>`;
      })
      .join("");
  }

  return `
    <div id="pcard-${p.id}" class="photo-card ${isSel ? "selected" : ""}"
         draggable="true"
         ondragstart="onPhotoDragStart(event, ${p.id})"
         onclick="onPhotoCardClick(event, ${p.id})"
         ondblclick="openInspectModal(${p.id})">
      <div class="photo-thumb-wrap">
        <img class="photo-thumb" loading="lazy" src="${escapeHtml(p.thumb_url)}" alt="${escapeHtml(p.stem)}" />
        <div class="card-top-badges">
          <span class="fmt-pill">${escapeHtml(p.format)}</span>
          <span class="check-circle">✓</span>
        </div>
        <button class="anchor-hover-btn" onclick="event.stopPropagation(); openInspectModal(${p.id})">
          🎯 定妆建档 / 查看
        </button>
      </div>
      <div class="photo-footer">
        <div class="photo-meta-line">
          <strong>${escapeHtml(p.stem)}</strong>
          <span>${escapeHtml(p.time_short)}</span>
        </div>
        <div class="tag-pills">${tagsHtml}</div>
      </div>
    </div>
  `;
}

function onPhotoCardClick(event, photoId) {
  const list = getFilteredPhotos();
  if (event.shiftKey && state.lastClickedPhotoId) {
    const idx1 = list.findIndex((p) => p.id === state.lastClickedPhotoId);
    const idx2 = list.findIndex((p) => p.id === photoId);
    if (idx1 !== -1 && idx2 !== -1) {
      const [a, b] = idx1 < idx2 ? [idx1, idx2] : [idx2, idx1];
      for (let i = a; i <= b; i++) state.selectedPhotoIds.add(list[i].id);
    }
  } else if (event.ctrlKey || event.metaKey) {
    if (state.selectedPhotoIds.has(photoId)) state.selectedPhotoIds.delete(photoId);
    else state.selectedPhotoIds.add(photoId);
  } else {
    if (state.selectedPhotoIds.has(photoId) && state.selectedPhotoIds.size === 1) {
      state.selectedPhotoIds.clear();
    } else {
      state.selectedPhotoIds.clear();
      state.selectedPhotoIds.add(photoId);
    }
  }
  state.lastClickedPhotoId = photoId;
  syncSelectionClasses();
  updateBatchBar();
}

function toggleSelectBurst(pids) {
  const allIn = pids.every((id) => state.selectedPhotoIds.has(id));
  for (const id of pids) {
    if (allIn) state.selectedPhotoIds.delete(id);
    else state.selectedPhotoIds.add(id);
  }
  syncSelectionClasses();
  updateBatchBar();
}

function selectAllVisible() {
  for (const p of getFilteredPhotos()) state.selectedPhotoIds.add(p.id);
  syncSelectionClasses();
  updateBatchBar();
}

function clearSelection() {
  state.selectedPhotoIds.clear();
  syncSelectionClasses();
  updateBatchBar();
}

function syncSelectionClasses() {
  document.querySelectorAll(".photo-card").forEach((el) => {
    const pid = Number(el.id.replace("pcard-", ""));
    el.classList.toggle("selected", state.selectedPhotoIds.has(pid));
  });
}

function updateBatchBar() {
  const bar = document.getElementById("batchBar");
  const cnt = state.selectedPhotoIds.size;
  if (cnt === 0) {
    bar.style.display = "none";
  } else {
    bar.style.display = "flex";
    document.getElementById("selCountText").textContent = `已选 ${cnt} 张（可直接拖动照片到左侧学员名上归类，按住 Alt 拖动可添加为多人合照）`;
  }
}

// ==================== 拖拽交互（照片拖给学员 / 学员拖进课堂） ====================

function onPhotoDragStart(event, photoId) {
  if (!state.selectedPhotoIds.has(photoId)) {
    state.selectedPhotoIds.clear();
    state.selectedPhotoIds.add(photoId);
    syncSelectionClasses();
    updateBatchBar();
  }
  state.dragType = "photos";
  state.dragPayload = Array.from(state.selectedPhotoIds);
  event.dataTransfer.effectAllowed = "copyMove";
  event.dataTransfer.setData("text/plain", `photos:${state.dragPayload.length}`);
}

function onStudentDragStart(event, studentId) {
  state.dragType = "student";
  state.dragPayload = studentId;
  event.dataTransfer.effectAllowed = "move";
  event.dataTransfer.setData("text/plain", `student:${studentId}`);
}

function onAllowDrop(event) {
  event.preventDefault();
  event.currentTarget.classList.add("drop-hover");
}

function onDragLeave(event) {
  event.currentTarget.classList.remove("drop-hover");
}

async function onDropToStudent(event, targetStudentId) {
  event.preventDefault();
  event.stopPropagation();
  event.currentTarget.classList.remove("drop-hover");

  if (state.dragType === "photos" && state.dragPayload && state.dragPayload.length) {
    const mode = event.altKey ? "add" : "replace";
    const apply_whole_burst = document.getElementById("chkSyncBurstMove").checked;
    try {
      const res = await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
        photo_ids: state.dragPayload,
        student_id: targetStudentId,
        mode,
        apply_whole_burst,
      });
      const st = getStudentMap().get(targetStudentId);
      await loadSession(state.sessionId, false);
      showToast(
        `${mode === "add" ? "合照已追加" : "已归入"} [${st ? st.name : ""}]：共更新 ${res.updated} 张照片`
      );
    } catch (err) {
      showToast(err.message);
    }
  } else if (state.dragType === "student" && state.dragPayload && state.dragPayload !== targetStudentId) {
    if (confirm("要将拖动的学员合并到该目标学员名下吗？")) {
      await api(`/api/sessions/${state.sessionId}/merge-students`, "POST", {
        source_student_id: state.dragPayload,
        target_student_id: targetStudentId,
      });
      await loadSession(state.sessionId, true);
      showToast("两位人物已合并！");
    }
  }
}

async function onDropToUnassigned(event) {
  event.preventDefault();
  event.currentTarget.classList.remove("drop-hover");
  if (state.dragType !== "photos" || !state.dragPayload) return;
  const apply_whole_burst = document.getElementById("chkSyncBurstMove").checked;
  const res = await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
    photo_ids: state.dragPayload,
    mode: "clear",
    apply_whole_burst,
  });
  await loadSession(state.sessionId, false);
  showToast(`已将 ${res.updated} 张照片移回未归类`);
}

async function onDropToClass(event, classId) {
  event.preventDefault();
  event.currentTarget.classList.remove("drop-hover");
  if (state.dragType === "student" && state.dragPayload) {
    await api(`/api/students/${state.dragPayload}`, "PUT", { class_id: classId });
    await loadSession(state.sessionId, true);
    showToast("已更新学员所属教练课堂");
  }
}

async function batchAssignSelected(mode) {
  const pids = Array.from(state.selectedPhotoIds);
  if (!pids.length) return;
  const sidVal = document.getElementById("batchTargetStudent").value;
  const student_id = sidVal ? Number(sidVal) : null;
  if ((mode === "replace" || mode === "add") && !student_id) {
    return showToast("请先在左侧创建至少一位学员");
  }
  const apply_whole_burst = document.getElementById("chkSyncBurstMove").checked;
  try {
    const res = await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
      photo_ids: pids,
      student_id,
      mode,
      apply_whole_burst,
    });
    await loadSession(state.sessionId, false);
    showToast(`批量操作完成：共更新 ${res.updated} 张照片`);
  } catch (err) {
    showToast(err.message);
  }
}

async function quickConfirmSingle(photoId, studentId) {
  await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
    photo_ids: [photoId],
    student_id: studentId,
    mode: "confirm",
    apply_whole_burst: false,
  });
  await loadSession(state.sessionId, true);
}

async function confirmCurrentReview() {
  let url = `/api/sessions/${state.sessionId}/confirm-all-review`;
  if (state.filter.startsWith("student:")) {
    const sid = Number(state.filter.split(":")[1]);
    url += `?student_id=${sid}`;
  }
  const res = await api(url, "POST");
  await loadSession(state.sessionId, true);
  showToast(`已一键确认 ${res.confirmed} 条待核对归类！`);
}

// ==================== 大图灯箱 + 岸边合照点选人脸极速建档 ====================

async function openInspectModal(photoId) {
  const p = state.photos.find((x) => x.id === photoId);
  if (!p) return;
  state.inspectPhotoId = photoId;
  state.inspectFaces = [];
  state.inspectObjects = [];
  state.selectedFaceIndex = 0;

  document.getElementById("inspectTitle").textContent = `🎯 ${p.stem} (${p.capture_str} · 连拍#${p.burst_id})`;
  document.getElementById("inspectImg").src = p.thumb_url;
  document.getElementById("faceBoxesLayer").innerHTML = "";
  document.getElementById("inspectStatusText").textContent = "🔍 正在检测画面中的面孔、冲浪板与防晒服特征...";
  document.getElementById("selectedFaceAvatar").style.display = "none";
  document.getElementById("selectedFaceLabel").textContent = "正在分析...";

  // 填充课堂、板色与已有学员下拉列表
  const anchorBoardSel = document.getElementById("anchorBoardColorSelect");
  anchorBoardSel.innerHTML = buildBoardColorOptionsHtml("-- 冲浪板颜色：自动从画面识别 (或手动指定) --");
  const clsSel = document.getElementById("anchorNewClassSelect");
  const prevCls = clsSel.value;
  clsSel.innerHTML =
    `<option value="">-- 选择所属教练课堂 (可稍后分班) --</option>` +
    state.classes
      .map((c) => `<option value="${c.id}">${escapeHtml([c.time_slot, c.coach_name, c.name].filter(Boolean).join(" · "))}</option>`)
      .join("");
  if (prevCls) clsSel.value = prevCls;

  const existSel = document.getElementById("anchorExistingStudentSelect");
  existSel.innerHTML = state.students.length
    ? state.students.map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`).join("")
    : `<option value="">-- 暂无已有学员 --</option>`;

  renderInspectCurrentTags(p);
  openModal("inspectModal");

  try {
    const res = await api(`/api/photos/${photoId}/inspect-faces`, "POST");
    if (state.inspectPhotoId !== photoId) return;
    state.inspectFaces = res.faces || [];
    state.inspectObjects = res.objects || [];
    const boardBoxesCount = state.inspectObjects.filter((o) => o.type === "surfboard").length;

    if (state.inspectFaces.length > 0) {
      const boardHint = boardBoxesCount > 0 || res.has_board ? `，并检出 🏄 冲浪板特征` : "";
      document.getElementById("inspectStatusText").textContent =
        `✅ 检测到 ${state.inspectFaces.length} 张面孔${boardHint}（点击绿/蓝框切换人物，输入名字一键建档！）`;
      selectInspectFace(0);
    } else {
      renderInspectOverlays(-1);
      if (res.has_board || res.has_body_cloth) {
        document.getElementById("inspectStatusText").textContent =
          `🏄👕 未露正脸，已提取画面【${res.has_board ? "冲浪板颜色 + " : ""}防晒服】特征！可直接绑定给学员以识别所有同板同衣背影`;
      } else {
        document.getElementById("inspectStatusText").textContent = "⚠️ 未检测到清晰正脸（仍可手动将此图归入指定学员）";
      }
      document.getElementById("selectedFaceLabel").textContent = res.has_board
        ? "当前选中：冲浪板颜色 + 防晒服背影特征"
        : "当前选中：全身防晒服/背影特征";
    }
  } catch (err) {
    document.getElementById("inspectStatusText").textContent = "检测失败: " + err.message;
  }
}

function renderInspectOverlays(activeFaceIdx) {
  const layer = document.getElementById("faceBoxesLayer");
  const boardHtml = (state.inspectObjects || [])
    .filter((o) => o.type === "surfboard")
    .map((b) => {
      const [bx, by, bw, bh] = b.bbox_norm;
      return `
        <div class="board-box-overlay"
             style="left:${bx * 100}%; top:${by * 100}%; width:${bw * 100}%; height:${bh * 100}%;">
          <span class="board-box-label">🏄 冲浪板 (${Math.round(b.score * 100)}%)</span>
        </div>
      `;
    })
    .join("");

  const faceHtml = state.inspectFaces
    .map((f, i) => {
      const [nx, ny, nw, nh] = f.bbox_norm;
      const isAct = i === activeFaceIdx;
      return `
        <div class="face-box-overlay ${isAct ? "active" : ""}"
             style="left:${nx * 100}%; top:${ny * 100}%; width:${nw * 100}%; height:${nh * 100}%;"
             onclick="selectInspectFace(${i})">
          <span class="face-box-label">人物 #${i + 1}${f.has_board ? " 🏄" : ""}</span>
        </div>
      `;
    })
    .join("");

  layer.innerHTML = boardHtml + faceHtml;
}

function selectInspectFace(idx) {
  state.selectedFaceIndex = idx;
  renderInspectOverlays(idx);

  const cur = state.inspectFaces[idx];
  if (cur) {
    const av = document.getElementById("selectedFaceAvatar");
    if (cur.avatar_url) {
      av.src = cur.avatar_url;
      av.style.display = "block";
    }
    document.getElementById("selectedFaceLabel").textContent = `当前选中：人物 #${idx + 1} (清晰度 ${Math.round(cur.score * 100)}%)`;
    document.getElementById("anchorNewStudentName").focus();
  }
}

function renderInspectCurrentTags(photo) {
  const wrap = document.getElementById("inspectCurrentTags");
  const stuMap = getStudentMap();
  if (!photo || !photo.tags.length) {
    wrap.innerHTML = `<span class="tag-empty">尚未绑定任何学员</span>`;
    return;
  }
  wrap.innerHTML = photo.tags
    .map((t) => {
      const st = stuMap.get(t.student_id);
      return `<span class="tag-pill tag-confirmed">${escapeHtml(st ? st.name : "")} <span style="cursor:pointer;margin-left:3px;" onclick="removeSingleTagInInspect(${photo.id}, ${t.student_id})">✕</span></span>`;
    })
    .join("");
}

async function removeSingleTagInInspect(photoId, studentId) {
  await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
    photo_ids: [photoId],
    student_id: studentId,
    mode: "remove",
    apply_whole_burst: false,
  });
  await loadSession(state.sessionId, true);
  renderInspectCurrentTags(state.photos.find((x) => x.id === photoId));
}

async function bindToNewStudent() {
  const nameInput = document.getElementById("anchorNewStudentName");
  const new_student_name = nameInput.value.trim();
  if (!new_student_name) return showToast("请输入新学员姓名");
  const clsVal = document.getElementById("anchorNewClassSelect").value;
  const class_id = clsVal ? Number(clsVal) : null;
  const board_color = document.getElementById("anchorBoardColorSelect").value || "";
  const propagate_burst = document.getElementById("chkAnchorPropagateBurst").checked;

  try {
    const res = await api(`/api/sessions/${state.sessionId}/bind-anchor`, "POST", {
      photo_id: state.inspectPhotoId,
      new_student_name,
      class_id,
      board_color,
      face_index: state.selectedFaceIndex,
      propagate_burst,
    });
    nameInput.value = "";
    document.getElementById("anchorBoardColorSelect").value = "";
    await loadSession(state.sessionId, true);
    renderInspectCurrentTags(state.photos.find((x) => x.id === state.inspectPhotoId));
    // 更新已有学员下拉框
    document.getElementById("anchorExistingStudentSelect").innerHTML = state.students
      .map((s) => `<option value="${s.id}" ${s.id === res.student_id ? "selected" : ""}>${escapeHtml(s.name)}</option>`)
      .join("");

    // 若是多人合照，绑定完第 1 个人自动跳到下一个人脸框！
    if (state.inspectFaces.length > 1 && state.selectedFaceIndex + 1 < state.inspectFaces.length) {
      selectInspectFace(state.selectedFaceIndex + 1);
      showToast(`已创建并绑定 [${new_student_name}]！已自动切换到合照下一位人物 #${state.selectedFaceIndex + 1}`);
    } else {
      showToast(`已创建 [${new_student_name}] 并采集人脸+防晒服特征！`);
    }
  } catch (err) {
    showToast(err.message);
  }
}

async function bindToExistingStudent() {
  const sidVal = document.getElementById("anchorExistingStudentSelect").value;
  if (!sidVal) return showToast("请先新建学员");
  const student_id = Number(sidVal);
  const propagate_burst = document.getElementById("chkAnchorPropagateBurst").checked;

  try {
    await api(`/api/sessions/${state.sessionId}/bind-anchor`, "POST", {
      photo_id: state.inspectPhotoId,
      student_id,
      face_index: state.selectedFaceIndex,
      propagate_burst,
    });
    await loadSession(state.sessionId, true);
    renderInspectCurrentTags(state.photos.find((x) => x.id === state.inspectPhotoId));
    const st = getStudentMap().get(student_id);
    showToast(`已将该样本特征补充至 [${st ? st.name : ""}]！`);
  } catch (err) {
    showToast(err.message);
  }
}

function stepInspectPhoto(delta) {
  const list = getFilteredPhotos();
  const idx = list.findIndex((p) => p.id === state.inspectPhotoId);
  if (idx === -1) return;
  const nextIdx = idx + delta;
  if (nextIdx >= 0 && nextIdx < list.length) {
    openInspectModal(list[nextIdx].id);
  }
}

// ==================== AI 自动发现人物与三重信号智能分拣 ====================

async function runAutoCluster() {
  if (!state.sessionId) return;
  try {
    const { job_id } = await api(`/api/sessions/${state.sessionId}/auto-cluster`, "POST", {
      default_class_id: state.classes.length === 1 ? state.classes[0].id : null,
      max_new_students: 25,
    });
    const res = await waitJob(job_id, "✨ 正在抽帧扫描全卡面孔并自动聚类归档...");
    await loadSession(state.sessionId, false);
    showToast(`自动发现 ${res.created_students} 位冲浪人物并已完成全卡连拍初步分拣！可在左侧改名并拖入对应教练课堂`, 4500);
  } catch (err) {
    showToast("自动发现人物失败: " + err.message, 4200);
  }
}

async function runAutoClassify() {
  if (!state.sessionId) return;
  if (state.students.length === 0) {
    return showToast("请先点开几张岸边定妆照绑定学员，或点击“✨ 自动发现人物”！", 3800);
  }
  try {
    const { job_id } = await api(`/api/sessions/${state.sessionId}/auto-classify`, "POST", {
      fast_burst_mode: true,
      enable_clothing_fallback: true,
      clear_previous_auto: true,
    });
    const res = await waitJob(job_id, "🚀 正在运行人脸 + 连拍传播 + 防晒服衣着三重识别...");
    await loadSession(state.sessionId, false);
    const swapNote = res.board_swap_rescued ? `（含中途换板自动豁免找回 ${res.board_swap_rescued} 张）` : "";
    showToast(
      `分拣完成！仅推理 ${res.ai_inferred_frames} 张代表帧：人脸命中 ${res.face_direct_matched} 处，连拍关联 ${res.burst_propagated} 张，板色+衣着找回背影 ${res.board_cloth_matched ?? res.clothing_fallback_matched} 张${swapNote}！`,
      5600
    );
  } catch (err) {
    showToast("智能分拣失败: " + err.message, 4200);
  }
}

// ==================== 导出与百度网盘直出 ====================

async function openExportModal() {
  if (!state.sessionId) return;
  document.getElementById("exportResultBox").style.display = "none";
  try {
    const info = await api("/api/system/info");
    state.systemInfo = info;
    renderBaiduChips();
  } catch (_) {}
  openModal("exportModal");
}

async function submitExport() {
  const target_root = document.getElementById("exportTargetDir").value.trim();
  const format_mode = document.getElementById("exportFormatMode").value;
  const resize_max_px = parseInt(document.getElementById("exportResizePx").value, 10) || 0;
  const include_unconfirmed = document.getElementById("chkExportIncludeReview").checked;
  const create_zip = document.getElementById("chkExportZip").checked;
  const include_unassigned = document.getElementById("chkExportUnassigned").checked;

  try {
    const { job_id } = await api(`/api/sessions/${state.sessionId}/export`, "POST", {
      target_root,
      format_mode,
      resize_max_px,
      include_unconfirmed,
      create_zip,
      include_unassigned,
    });
    const res = await waitJob(job_id, "📦 正在按教练课堂与学员整理打包原片...");
    const box = document.getElementById("exportResultBox");
    const safePath = escapeHtml(res.export_root.replace(/\\/g, "\\\\"));
    box.style.display = "block";
    box.innerHTML = `
      <div style="font-weight:700; color:#34d399; font-size:13px; margin-bottom:4px;">
        ✅ 导出完成！共整理 ${res.students_exported} 位学员，输出 ${res.files_copied} 个文件
      </div>
      <div>📁 输出位置：<code>${escapeHtml(res.export_root)}</code></div>
      <div>📋 已自动生成：《分发清单与核对表.csv》与《百度网盘分享与微信群发模板.txt》</div>
      <div style="margin-top:8px;">
        <button class="btn btn-sm btn-primary" onclick="openNativeExplorer('${safePath}')">📂 立即打开导出文件夹</button>
      </div>
    `;
  } catch (err) {
    showToast("导出失败: " + err.message, 4200);
  }
}

async function openNativeExplorer(folderPath) {
  try {
    await api("/api/system/open-folder", "POST", { path: folderPath });
  } catch (err) {
    showToast(err.message);
  }
}

window.addEventListener("DOMContentLoaded", initApp);
