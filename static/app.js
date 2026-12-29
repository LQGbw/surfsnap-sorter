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
  mergeCheckedIds: new Set(),
  quickPickPhotoIds: [],
  quickPickPendingSids: new Set(),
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
    const err = new Error(data.detail || `请求失败 (${resp.status})`);
    err.status = resp.status;
    throw err;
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
  if (window.applyStaticI18n) window.applyStaticI18n();
  try {
    const info = await api("/api/system/info");
    state.systemInfo = info;
    state.auth = info.auth || null;
    renderAuthTopbarBadge();
    renderSessionDropdown(info.sessions || []);
    renderSceneSelectors();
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

  document.addEventListener("click", () => {
    closeQuickPicker();
  });

  document.addEventListener("keydown", (e) => {
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && tag !== "INPUT" && tag !== "TEXTAREA") {
      e.preventDefault();
      runUndo();
      return;
    }
    const inspectOpen = document.getElementById("inspectModal").classList.contains("open");
    if (inspectOpen && tag !== "INPUT") {
      if (e.key === "ArrowLeft") stepInspectPhoto(-1);
      if (e.key === "ArrowRight") stepInspectPhoto(1);
      if (e.key === "Escape") closeModal("inspectModal");
    }
  });
}

function renderSessionDropdown(sessions) {
  const sel = document.getElementById("sessionSelect");
  const isEn = window.currentLang === "en";
  if (!sessions.length) {
    sel.style.display = "none";
    sel.innerHTML = `<option value="">${escapeHtml(window.t("dyn_no_session_opt"))}</option>`;
    return;
  }
  sel.style.display = "";
  sel.innerHTML = sessions
    .map(
      (s) =>
        `<option value="${s.id}" ${s.id === state.sessionId ? "selected" : ""}>${escapeHtml(s.name)} (${s.photo_count}${isEn ? "" : "张"})</option>`
    )
    .join("");
}

function renderDriveChips() {
  const wrap = document.getElementById("cameraDrivesList");
  const drives = (state.systemInfo && state.systemInfo.camera_drives) || [];
  if (!drives.length) {
    wrap.innerHTML = `<span style="font-size:12px; color:var(--text-muted);">${escapeHtml(window.t("dyn_no_sd_card"))}</span>`;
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
  const rawDirs = (state.systemInfo && state.systemInfo.baidu_dirs) || [];
  const isEn = window.currentLang === "en";
  // 英文模式优先把 Google Drive / Dropbox / OneDrive 排在最前；中文模式优先把百度网盘排在最前
  const dirs = [...rawDirs].sort((a, b) => {
    const score = (item) => {
      if (isEn) return item.region === "global" ? 0 : item.region === "common" ? 1 : 2;
      return item.region === "cn" ? 0 : item.region === "global" ? 1 : 2;
    };
    return score(a) - score(b);
  });
  wrap.innerHTML = dirs
    .map((d) => {
      const lbl = isEn && d.label_en ? d.label_en : d.label;
      return `<span class="chip" onclick="document.getElementById('exportTargetDir').value='${escapeHtml(d.path.replace(/\\/g, "\\\\"))}'">
          ☁️ ${escapeHtml(lbl)}
        </span>`;
    })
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
  const scene_type = (document.getElementById("scanSceneSelect") && document.getElementById("scanSceneSelect").value) || "surf";
  const min_target_photos = parseInt((document.getElementById("scanTargetPhotos") && document.getElementById("scanTargetPhotos").value) || "15", 10) || 15;

  closeModal("scanModal");
  try {
    const { job_id } = await api("/api/sessions/scan", "POST", {
      source_dir,
      date_filter,
      burst_gap_sec,
      session_name,
      scene_type,
      min_target_photos,
    });
    const res = await waitJob(job_id, "📂 正在扫描存储卡并聚合高速连拍...");
    const info = await api("/api/system/info");
    state.systemInfo = info;
    state.sessionId = res.session_id;
    renderSessionDropdown(info.sessions || []);
    await loadSession(res.session_id);
    if (res.photo_count > 0) {
      showToast(`导入成功：共 ${res.photo_count} 张照片，正在自动发现本场人物...`, 3200);
      await runAutoCluster();
    } else {
      showToast("未在该目录中扫描到可识别的照片文件", 3600);
    }
  } catch (err) {
    showToast("导入失败: " + err.message, 4200);
  }
}

async function loadSession(sessionId, keepSelection = false) {
  try {
    const data = await api(`/api/sessions/${sessionId}`);
    state.sessionId = sessionId;
    state.session = data.session;
    state.sceneProfile = data.scene_profile || null;
    state.classes = data.classes;
    state.students = data.students;
    state.photos = data.photos;
    state.stats = data.stats;
    if (!keepSelection) {
      state.selectedPhotoIds.clear();
    }

    document.getElementById("sessionSelect").value = String(sessionId);
    document.getElementById("inputBurstGap").value = data.session.burst_gap_sec || 2.5;
    const tbScene = document.getElementById("toolbarSceneSelect");
    if (tbScene && data.session.scene_type) {
      tbScene.value = data.session.scene_type;
    }
    const brandIcon = document.getElementById("brandSceneIcon");
    if (brandIcon && data.scene_profile && data.scene_profile.name) {
      brandIcon.textContent = Array.from(data.scene_profile.name)[0] || "🏄";
    }
    document.getElementById("btnAutoCluster").disabled = data.photos.length === 0;
    const btnRV = document.getElementById("btnRoleVerify");
    if (btnRV) btnRV.disabled = data.photos.length === 0;
    document.getElementById("btnAutoClassify").disabled = data.photos.length === 0;
    document.getElementById("btnExport").disabled = data.photos.length === 0;

    const undoInfo = data.undo || { count: 0, last_action: "" };
    const btnUndo = document.getElementById("btnUndo");
    if (btnUndo) {
      btnUndo.disabled = undoInfo.count === 0;
      const uBase = window.t("btn_undo");
      btnUndo.textContent = undoInfo.count > 0 ? `${uBase} (${undoInfo.count})` : uBase;
      btnUndo.title =
        undoInfo.count > 0
          ? `${uBase}: ${undoInfo.last_action} (Ctrl+Z)`
          : "Ctrl+Z";
    }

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
  const st = state.stats || { total_photos: 0, needs_review_photos: 0, unassigned_photos: 0, low_photo_students: 0, min_target_photos: 15 };
  document.getElementById("cntAll").textContent = st.total_photos;
  document.getElementById("cntReview").textContent = st.needs_review_photos;
  document.getElementById("cntUnassigned").textContent = st.unassigned_photos;

  const qThresh = document.getElementById("quotaThresholdBadge");
  if (qThresh) {
    const tNum = st.min_target_photos || 15;
    qThresh.textContent = window.currentLang === "en" ? `(<${tNum})` : `(<${tNum}张)`;
  }

  const lowBadge = document.getElementById("cntLowPhoto");
  if (lowBadge) {
    const isEn = window.currentLang === "en";
    const payingCount = state.students.filter((x) => !x.is_staff).length;
    if (!state.sessionId || payingCount === 0) {
      lowBadge.className = "badge";
      lowBadge.textContent = isEn ? `Target ${st.min_target_photos || 15}` : `目标${st.min_target_photos || 15}张`;
    } else if (st.low_photo_students > 0) {
      lowBadge.className = "badge badge-danger";
      lowBadge.textContent = window.t("dyn_low_badge", { n: st.low_photo_students });
    } else {
      lowBadge.className = "badge badge-ok";
      lowBadge.textContent = window.t("dyn_all_met_badge", { n: st.min_target_photos });
    }
  }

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
            <span>${escapeHtml(window.t("dyn_unassigned_class"))} (${unassignedStudents.length})</span>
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
  const imgSrc = s.avatar_url || s.best_photo_url || "";
  const avatarHtml = imgSrc
    ? `<img class="student-avatar" src="${escapeHtml(imgSrc)}" alt="" title="🔍 点击放大看清样貌、改名或分班" onclick="event.stopPropagation(); openAvatarZoomModal(${s.id})" />`
    : `<div class="student-avatar" title="🔍 点击查看详情与调整分班" onclick="event.stopPropagation(); openAvatarZoomModal(${s.id})">${escapeHtml(s.name.slice(0, 1))}</div>`;
  const minTarget = (state.stats && state.stats.min_target_photos) || 15;
  let reviewBadge = "";
  if (s.is_staff) {
    reviewBadge = `<span class="badge" title="教练/老师/领队（免少片预警）">🧢 ${s.photo_count}</span>`;
  } else if (s.is_low_photo) {
    reviewBadge = `<span class="badge badge-danger" title="⚠️ 少片预警：当前仅 ${s.photo_count} 张，距达标线 ${minTarget} 张还差 ${s.shortfall} 张！">⚠️ ${s.photo_count}/${minTarget}</span>`;
  } else if (s.review_count > 0) {
    reviewBadge = `<span class="badge badge-warn" title="含 ${s.review_count} 张待核对照片">${s.photo_count} (${s.review_count}?)</span>`;
  } else {
    reviewBadge = `<span class="badge badge-ok" title="出片已达标">${s.photo_count}</span>`;
  }
  const protoParts = [];
  if (s.face_proto_count > 0) protoParts.push(`🙂×${s.face_proto_count}`);
  if (s.cloth_proto_count > 0) protoParts.push(`👕×${s.cloth_proto_count}`);
  if (s.board_proto_count > 0) protoParts.push(`🏄×${s.board_proto_count}`);
  const subText = [protoParts.join(" "), s.board_color_label || s.note || ""].filter(Boolean).join(" · ");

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
        ${subText ? `<div class="student-protos"><span style="color:#94a3b8;">${escapeHtml(subText)}</span></div>` : ""}
      </div>
      <div class="student-actions" onclick="event.stopPropagation()">
        ${reviewBadge}
        <button class="icon-btn hover-only-btn" title="删除该角色 (可 Ctrl+Z 撤销)" onclick="deleteStudent(${s.id})">✕</button>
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

  const existingCls = cid ? state.classes.find((x) => x.id === Number(cid)) : null;
  const color = (existingCls && existingCls.color) || CLASS_COLORS[state.classes.length % CLASS_COLORS.length];
  try {
    if (cid) {
      await api(`/api/classes/${cid}`, "PUT", { name, coach_name, time_slot, color });
    } else {
      await api(`/api/sessions/${state.sessionId}/classes`, "POST", { name, coach_name, time_slot, color });
    }
    closeModal("classModal");
    await loadSession(state.sessionId, true);
    renderRoleVerifyGrid();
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

  const refInput = document.getElementById("studentRefFilesInput");
  if (refInput) refInput.value = "";
  const protoSum = document.getElementById("studentProtoSummary");

  const mergeSec = document.getElementById("mergeStudentSection");
  if (studentId) {
    const s = state.students.find((x) => x.id === studentId);
    if (!s) return;
    document.getElementById("studentModalTitle").textContent = `编辑角色：${s.name}`;
    clsSel.value = s.class_id ? String(s.class_id) : "";
    boardSel.value = s.board_color || "";
    document.getElementById("studentNameInput").value = s.name;
    document.getElementById("studentNoteInput").value = s.note || "";
    document.getElementById("studentIsStaffChk").checked = Boolean(s.is_staff);
    if (protoSum) {
      protoSum.textContent = `当前已学习样本：人脸 ${s.face_proto_count || 0} 张 · 衣着 ${s.cloth_proto_count || 0} 张 · 板色 ${s.board_proto_count || 0} 个（可继续选择新照片补充上传）`;
    }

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
    document.getElementById("studentModalTitle").textContent = "新建角色 / 学员（可同时上传参考定妆图）";
    clsSel.value = defaultClassId ? String(defaultClassId) : "";
    boardSel.value = "";
    document.getElementById("studentNameInput").value = "";
    document.getElementById("studentNoteInput").value = "";
    document.getElementById("studentIsStaffChk").checked = false;
    if (protoSum) {
      protoSum.textContent = "定义好本场全部角色并上传参考图后，直接点击顶部「🚀 本地分拣」，AI 将严格按你定义的角色名单精准归类！";
    }
    mergeSec.style.display = "none";
  }
  openModal("studentModal");
}

async function uploadReferenceFilesToStudent(studentId, fileList) {
  let okCnt = 0;
  let faceCnt = 0;
  for (const f of fileList) {
    const fd = new FormData();
    fd.append("file", f);
    const resp = await fetch(`/api/students/${studentId}/upload-reference`, {
      method: "POST",
      body: fd,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `上传参考图失败 (${resp.status})`);
    }
    okCnt += 1;
    if (data.has_face) faceCnt += 1;
  }
  return { okCnt, faceCnt };
}

async function uploadRefFromZoom(inputEl) {
  const sid = Number(document.getElementById("zoomStudentId").value);
  if (!sid || !inputEl.files || !inputEl.files.length) return;
  try {
    const { okCnt, faceCnt } = await uploadReferenceFilesToStudent(sid, inputEl.files);
    inputEl.value = "";
    await loadSession(state.sessionId, true);
    openAvatarZoomModal(sid);
    showToast(`📸 已成功上传 ${okCnt} 张参考图（检出清晰人脸 ${faceCnt} 张 + 衣着特征）！现在点「🚀 本地分拣」识别更准`, 4500);
  } catch (err) {
    showToast(err.message, 4200);
  }
}

async function submitStudent() {
  const sid = document.getElementById("editStudentId").value;
  const clsVal = document.getElementById("studentClassSelect").value;
  const class_id = clsVal ? Number(clsVal) : null;
  const name = document.getElementById("studentNameInput").value.trim();
  const note = document.getElementById("studentNoteInput").value.trim();
  const board_color = document.getElementById("studentBoardColorSelect").value;
  const is_staff = document.getElementById("studentIsStaffChk").checked;
  const refInput = document.getElementById("studentRefFilesInput");
  const refFiles = refInput && refInput.files ? Array.from(refInput.files) : [];
  if (!name) return showToast("请输入角色/学员姓名");

  try {
    let targetSid = sid ? Number(sid) : null;
    if (sid) {
      await api(`/api/students/${sid}`, "PUT", { name, class_id, note, board_color, is_staff });
    } else {
      const created = await api(`/api/sessions/${state.sessionId}/students`, "POST", {
        name,
        class_id,
        note,
        board_color,
        is_staff,
      });
      targetSid = created.id;
    }

    let uploadNote = "";
    if (targetSid && refFiles.length > 0) {
      const { okCnt, faceCnt } = await uploadReferenceFilesToStudent(targetSid, refFiles);
      uploadNote = `（已提取 ${okCnt} 张参考图特征，含 ${faceCnt} 张人脸）`;
    }
    closeModal("studentModal");
    await loadSession(state.sessionId, true);
    if (uploadNote) {
      showToast(`✅ 角色 [${name}] 已保存${uploadNote}！`, 4200);
    }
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
  const isEn = window.currentLang === "en";
  let title = isEn ? `All Photos (${list.length})` : `全部照片 (${list.length})`;
  let hasReviewInView = list.some((p) => p.tags.some((t) => t.needs_review));
  if (state.filter === "review") title = isEn ? `⚠️ Needs Review (${list.length})` : `⚠️ 待人工快速核对的背影/侧脸推测 (${list.length})`;
  else if (state.filter === "unassigned") title = isEn ? `❓ Unassigned (${list.length})` : `❓ 未归类照片 (${list.length})`;
  else if (state.filter.startsWith("student:")) {
    const s = stuMap.get(Number(state.filter.split(":")[1]));
    title = s ? (isEn ? `👤 ${s.name} (${list.length})` : `👤 ${s.name} 的专属相册 (${list.length}张)`) : "Album";
  } else if (state.filter.startsWith("class:")) {
    const c = state.classes.find((x) => x.id === Number(state.filter.split(":")[1]));
    title = c ? `🏄 ${c.name} (${list.length})` : "Class";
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
    .map((g, gIdx) => {
      const first = g.items[0];
      const pids = g.items.map((x) => x.id);
      const pidsJson = JSON.stringify(pids);
      const allSelected = pids.every((id) => state.selectedPhotoIds.has(id));
      const prevBid = gIdx > 0 ? burstGroups[gIdx - 1].burst_id : null;
      const mergePrevBtn = prevBid
        ? `<button class="btn btn-sm burst-hover-btn" title="与上一组连拍 #${prevBid} 合并为同一组" onclick="mergeTwoBursts(${prevBid}, ${g.burst_id})">🔗 并入上组</button>`
        : "";
      return `
        <div class="burst-section">
          <div class="burst-header">
            <label style="display:inline-flex; align-items:center; gap:7px; cursor:pointer;">
              <input type="checkbox" ${allSelected ? "checked" : ""} onchange='toggleSelectBurst(${pidsJson})' />
              <strong style="color:#e2e8f0;">${escapeHtml(window.t("dyn_burst_title", { id: g.burst_id }))}</strong>
              <span>${escapeHtml(first.time_short)} (${escapeHtml(window.t("dyn_photos_unit", { n: g.items.length }))})</span>
            </label>
            <div style="display:flex; gap:6px; align-items:center;">
              ${mergePrevBtn}
              <button class="btn btn-sm burst-hover-btn" onclick='openQuickPicker(event, ${pidsJson})'>${escapeHtml(window.t("dyn_whole_burst_assign"))}</button>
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
    tagsHtml = `<span class="tag-empty">${window.currentLang === "en" ? "Unassigned ▾" : "未归类 ▾"}</span>`;
  } else {
    tagsHtml = p.tags
      .map((t) => {
        const st = stuMap.get(t.student_id);
        const name = st ? st.name : `#${t.student_id}`;
        if (t.needs_review) {
          let icon = "👀";
          if (t.source.startsWith("cloud_ai")) icon = "☁️";
          else if (t.source === "burst_cloth_swap") icon = "👕🔄";
          else if (t.source.includes("board")) icon = "🏄👕";
          else if (t.source.includes("cloth")) icon = "👕";
          return `<span class="tag-pill tag-review" title="待核对：点击打开选人弹窗修改或确认">${icon} ${escapeHtml(name)}?</span>`;
        }
        if (t.source.startsWith("cloud_ai")) {
          return `<span class="tag-pill tag-confirmed" title="云端多模态视觉大模型识别确认">☁️ ${escapeHtml(name)}</span>`;
        }
        if (t.source.startsWith("burst")) {
          return `<span class="tag-pill tag-burst" title="点击标签可改选其他学员">🔗 ${escapeHtml(name)}</span>`;
        }
        return `<span class="tag-pill tag-confirmed" title="点击标签可改选其他学员">✓ ${escapeHtml(name)}</span>`;
      })
      .join("");
  }

  const splitBtnHtml =
    p.burst_index > 0
      ? `<button class="split-burst-btn" title="本组混进了第二个人？从这张起拆成新组" onclick="event.stopPropagation(); splitBurstAtPhoto(${p.id})">✂️ 拆组</button>`
      : "";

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
        ${splitBtnHtml}
        <button class="anchor-hover-btn" title="放大原图 / 框选人脸建档" onclick="event.stopPropagation(); openInspectModal(${p.id})">
          🔍 放大
        </button>
      </div>
      <div class="photo-footer">
        <div class="photo-meta-line">
          <strong>${escapeHtml(p.stem)}</strong>
          <span>${escapeHtml(p.time_short)}</span>
        </div>
        <div class="tag-pills clickable-tags" title="点击选择归属学员（若已勾选多张照片则批量修改）" onclick="openPhotoTagPicker(event, ${p.id})">
          ${tagsHtml}
        </div>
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
  } else {
    // 点击即选中，再次点击即取消选中（无需按住 Ctrl 即可轻松多选）
    if (state.selectedPhotoIds.has(photoId)) {
      state.selectedPhotoIds.delete(photoId);
    } else {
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
    document.getElementById("selCountText").textContent = `已选 ${cnt} 张`;
  }
}

function openQuickPickerForSelection(event) {
  const pids = Array.from(state.selectedPhotoIds);
  if (!pids.length) return;
  openQuickPicker(event, pids, false);
}

async function runUndo() {
  if (!state.sessionId) return;
  const btn = document.getElementById("btnUndo");
  if (btn && btn.disabled) return;
  try {
    const res = await api(`/api/sessions/${state.sessionId}/undo`, "POST");
    await loadSession(state.sessionId, false);
    showToast(`↩️ 已撤销：${res.action_label}`);
  } catch (err) {
    showToast(err.message);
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
    try {
      const res = await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
        photo_ids: state.dragPayload,
        student_id: targetStudentId,
        mode,
        apply_whole_burst: false,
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
    // 拖拽学员到另一位学员上时，直接打开大头像可视化对比合并面板！
    openVisualMergeModal([targetStudentId, state.dragPayload]);
  }
}

async function onDropToUnassigned(event) {
  event.preventDefault();
  event.currentTarget.classList.remove("drop-hover");
  if (state.dragType !== "photos" || !state.dragPayload) return;
  const res = await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
    photo_ids: state.dragPayload,
    mode: "clear",
    apply_whole_burst: false,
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
  try {
    const res = await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
      photo_ids: pids,
      student_id,
      mode,
      apply_whole_burst: false,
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

let _pendingClusterCanCancel = false;

async function runAutoCluster() {
  if (!state.sessionId) return;
  try {
    const { job_id } = await api(`/api/sessions/${state.sessionId}/auto-cluster`, "POST", {
      default_class_id: state.classes.length === 1 ? state.classes[0].id : null,
      max_new_students: 25,
      auto_classify_after: false,
    });
    const res = await waitJob(job_id, "✨ 正在扫描面孔...");
    await loadSession(state.sessionId, false);
    _pendingClusterCanCancel = Number(res.created_students || 0) > 0;
    const autoClsCnt = Number((res.preliminary_classes && res.preliminary_classes.classes_created) || 0);
    if (_pendingClusterCanCancel) {
      const clsHint = autoClsCnt > 0 ? `，已初步分为 ${autoClsCnt} 个班` : "";
      showToast(`新发现 ${res.created_students} 位人物${clsHint}，可核对采用或一键取消本次认人`, 4200);
    } else {
      showToast("未发现更多新人物，已打开当前人物列表", 3000);
    }
    openRoleVerifyModal(_pendingClusterCanCancel);
  } catch (err) {
    showToast("自动发现人物失败: " + err.message, 4200);
  }
}

async function cancelLastClusterRun() {
  closeModal("roleVerifyModal");
  _pendingClusterCanCancel = false;
  await runUndo();
  showToast("已取消本次自动认人，恢复到操作前的人物列表");
}

async function runAutoClassify() {
  if (!state.sessionId) return;
  if (state.students.length === 0) {
    return showToast("请先识别或添加人物后再开始分拣！", 3600);
  }
  try {
    const { job_id } = await api(`/api/sessions/${state.sessionId}/auto-classify`, "POST", {
      fast_burst_mode: true,
      enable_clothing_fallback: true,
      clear_previous_auto: true,
    });
    const res = await waitJob(job_id, "🚀 正在按人物自动分类照片...");
    await loadSession(state.sessionId, false);
    const totalMatched =
      (res.face_direct_matched || 0) +
      (res.burst_propagated || 0) +
      (res.board_cloth_matched ?? res.clothing_fallback_matched ?? 0);
    const bar = document.getElementById("classifyConfirmBar");
    const txt = document.getElementById("classifyConfirmText");
    if (bar && txt) {
      txt.textContent = `✨ 本次自动分人完成（共归类 ${totalMatched} 处）：可浏览检查效果，不满意可一键取消回退`;
      bar.style.display = "flex";
    }
    showToast(`分拣完成！如对本次结果不满意，可点击上方「取消本次分人」一键回退`, 4500);
  } catch (err) {
    showToast("智能分拣失败: " + err.message, 4200);
  }
}

async function cancelLastClassifyRun() {
  dismissClassifyConfirmBar();
  await runUndo();
  showToast("已取消本次自动分人，恢复到分拣前状态");
}

function dismissClassifyConfirmBar() {
  const bar = document.getElementById("classifyConfirmBar");
  if (bar) bar.style.display = "none";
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
  const include_staff_folders = document.getElementById("chkExportStaffFolders")
    ? document.getElementById("chkExportStaffFolders").checked
    : false;
  const create_zip = document.getElementById("chkExportZip").checked;
  const include_unassigned = document.getElementById("chkExportUnassigned").checked;

  try {
    const { job_id } = await api(`/api/sessions/${state.sessionId}/export`, "POST", {
      target_root,
      format_mode,
      resize_max_px,
      include_unconfirmed,
      include_staff_folders,
      create_zip,
      include_unassigned,
      lang: window.currentLang || "zh",
    });
    const res = await waitJob(
      job_id,
      window.currentLang === "en"
        ? "📦 Packaging photos & generating WhatsApp / Drive links..."
        : "📦 正在按教练课堂与学员整理打包原片..."
    );
    const box = document.getElementById("exportResultBox");
    const safePath = escapeHtml(res.export_root.replace(/\\/g, "\\\\"));
    box.style.display = "block";
    box.innerHTML = `
      <div style="font-weight:700; color:#34d399; font-size:13px; margin-bottom:4px;">
        ${escapeHtml(window.t("dyn_export_done_title", { students: res.students_exported, files: res.files_copied }))}
      </div>
      <div>${escapeHtml(window.t("dyn_export_dir_lbl"))}<code>${escapeHtml(res.export_root)}</code></div>
      <div>${escapeHtml(window.t("dyn_export_tpl_zh"))}</div>
      <div style="margin-top:8px;">
        <button class="btn btn-sm btn-primary" onclick="openNativeExplorer('${safePath}')">${escapeHtml(window.t("dyn_export_open_btn"))}</button>
      </div>
    `;
    await refreshAuthStatus(false);
  } catch (err) {
    if (err && err.status === 402) {
      closeModal("exportModal");
      openAuthModal(err.message);
      return;
    }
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

// ==================== 新增 1：点击头像高清样貌与代表原图放大查看器 ====================

function buildClassSelectOptionsHtml(emptyLabel = "-- 未分班 --") {
  return (
    `<option value="">${escapeHtml(emptyLabel)}</option>` +
    state.classes
      .map((c) => {
        const label = [c.time_slot, c.coach_name, c.name].filter(Boolean).join(" · ");
        return `<option value="${c.id}">${escapeHtml(label)}</option>`;
      })
      .join("")
  );
}

function openAvatarZoomModal(studentId) {
  const s = state.students.find((x) => x.id === studentId);
  if (!s) return;

  document.getElementById("zoomStudentId").value = s.id;
  document.getElementById("zoomModalTitle").textContent = `🔍 ${s.name}（${s.photo_count} 张）`;
  document.getElementById("zoomNameInput").value = s.name;

  const clsSel = document.getElementById("zoomClassSelect");
  clsSel.innerHTML = buildClassSelectOptionsHtml("-- 暂未分配教练课堂 --");
  clsSel.value = s.class_id ? String(s.class_id) : "";

  const boardSel = document.getElementById("zoomBoardSelect");
  boardSel.innerHTML = buildBoardColorOptionsHtml("-- 自动从画面识别装备颜色 --");
  boardSel.value = s.board_color || "";
  const staffChk = document.getElementById("zoomIsStaffChk");
  if (staffChk) staffChk.checked = Boolean(s.is_staff);

  const bigAvatar = document.getElementById("zoomBigAvatarImg");
  bigAvatar.src = s.avatar_url || s.best_photo_url || "";
  bigAvatar.style.display = s.avatar_url || s.best_photo_url ? "block" : "none";

  const fullImg = document.getElementById("zoomFullPhotoImg");
  let samples = s.sample_photos ? [...s.sample_photos] : [];
  // 在尚未执行全卡分拣的「核对人物」阶段，自动从该人物绑定的参考帧 (references.photo_id) 提取全身大图预览！
  if (samples.length === 0 && Array.isArray(s.references)) {
    const seenPids = new Set();
    for (const r of s.references) {
      if (r.photo_id && !seenPids.has(r.photo_id)) {
        const pObj = state.photos.find((p) => p.id === r.photo_id);
        if (pObj) {
          seenPids.add(r.photo_id);
          samples.push({ id: pObj.id, stem: pObj.stem, thumb_url: pObj.thumb_url });
        }
      }
    }
  }
  const mainUrl = (samples[0] && samples[0].thumb_url) || s.best_photo_url || s.avatar_url || "";
  fullImg.src = mainUrl;

  const strip = document.getElementById("zoomSamplesStrip");
  if (samples.length > 0) {
    strip.innerHTML = samples
      .map(
        (sp, i) => `
          <img class="zoom-sample-item ${i === 0 ? "active" : ""}"
               src="${escapeHtml(sp.thumb_url)}"
               title="${escapeHtml(sp.stem)}（点击放大查看，双击进入人脸框选）"
               onclick="switchZoomSamplePhoto(this, '${escapeHtml(sp.thumb_url)}')"
               ondblclick="closeModal('avatarZoomModal'); openInspectModal(${sp.id})" />
        `
      )
      .join("");
  } else {
    strip.innerHTML = `<span style="font-size:12px; color:#64748b;">该角色暂未归入照片</span>`;
  }

  renderZoomRefAnchors(s);
  openModal("avatarZoomModal");
}

function renderZoomRefAnchors(s) {
  const box = document.getElementById("zoomRefAnchorsStrip");
  if (!box) return;
  const refs = s.references || [];
  if (!refs.length) {
    box.innerHTML = `<span style="font-size:11px; color:#64748b;">暂无逐条记录的参考图锚点（可点上方补充上传）</span>`;
    return;
  }
  const srcMap = { manual: "人工", upload: "上传", cluster: "聚类", auto_learned: "自动学习" };
  box.innerHTML = refs
    .map(
      (r) => `
      <div style="position:relative; width:50px; height:50px; border-radius:6px; overflow:hidden; border:1px solid ${r.source === "auto_learned" ? "#f59e0b" : "#38bdf8"}; background:#0f172a;" title="${srcMap[r.source] || r.source}">
        ${r.thumb_url ? `<img src="${escapeHtml(r.thumb_url)}" style="width:100%; height:100%; object-fit:cover;" />` : `<div style="font-size:10px; color:#94a3b8; display:flex; align-items:center; justify-content:center; height:100%;">特征</div>`}
        <span style="position:absolute; left:0; bottom:0; right:0; background:rgba(0,0,0,0.68); color:#e2e8f0; font-size:9px; text-align:center;">${srcMap[r.source] || r.source}</span>
        <button onclick="deleteStudentRefAnchor(${s.id}, '${escapeHtml(r.id)}', true)" title="剔除此条参考特征" style="position:absolute; top:0; right:0; width:16px; height:16px; border:none; background:rgba(239,68,68,0.88); color:#fff; font-size:10px; cursor:pointer; line-height:1;">×</button>
      </div>`
    )
    .join("");
}

async function deleteStudentRefAnchor(studentId, refId, refreshZoom = false) {
  try {
    await api(`/api/students/${studentId}/references/${refId}`, "DELETE");
    await loadSession(state.sessionId, true);
    const updated = state.students.find((x) => x.id === studentId);
    if (refreshZoom && updated) renderZoomRefAnchors(updated);
    if (document.getElementById("roleVerifyModal")?.classList.contains("open")) {
      renderRoleVerifyGrid();
    }
    showToast("已剔除该条参考特征并重算角色向量池");
  } catch (err) {
    showToast("剔除失败: " + err.message);
  }
}

async function clearZoomAutoLearnedRefs() {
  const sid = Number(document.getElementById("zoomStudentId").value);
  if (!sid) return;
  try {
    await api(`/api/students/${sid}/clear-auto-learned`, "POST");
    await loadSession(state.sessionId, true);
    const updated = state.students.find((x) => x.id === sid);
    if (updated) renderZoomRefAnchors(updated);
    showToast("已洗掉自动学习的特征，仅保留人工确认的干净参考图！");
  } catch (err) {
    showToast(err.message);
  }
}

async function saveZoomStudentAsClubCoach() {
  const sid = Number(document.getElementById("zoomStudentId").value);
  if (!sid) return;
  try {
    const res = await api(`/api/club-coaches/from-student/${sid}`, "POST");
    await loadSession(state.sessionId, true);
    showToast(`已将 [${res.coach.name}] 存入俱乐部常驻教练库！以后每次导新卡将自动识别并隔离教练`, 4200);
  } catch (err) {
    showToast("保存常驻教练失败: " + err.message);
  }
}

function switchZoomSamplePhoto(el, url) {
  document.getElementById("zoomFullPhotoImg").src = url;
  document.querySelectorAll(".zoom-sample-item").forEach((item) => item.classList.remove("active"));
  el.classList.add("active");
}

async function saveZoomStudentEdit() {
  const sid = Number(document.getElementById("zoomStudentId").value);
  const name = document.getElementById("zoomNameInput").value.trim();
  const clsVal = document.getElementById("zoomClassSelect").value;
  const class_id = clsVal ? Number(clsVal) : null;
  const board_color = document.getElementById("zoomBoardSelect").value;
  const staffChk = document.getElementById("zoomIsStaffChk");
  const is_staff = staffChk ? staffChk.checked : undefined;
  if (!name) return showToast("姓名不能为空");

  try {
    await api(`/api/students/${sid}`, "PUT", { name, class_id, board_color, is_staff });
    closeModal("avatarZoomModal");
    await loadSession(state.sessionId, true);
    if (document.getElementById("roleVerifyModal")?.classList.contains("open")) {
      renderRoleVerifyGrid();
    }
    showToast(`已保存 [${name}]`);
  } catch (err) {
    showToast(err.message);
  }
}

function jumpToMergeFromZoom() {
  const sid = Number(document.getElementById("zoomStudentId").value);
  closeModal("avatarZoomModal");
  openVisualMergeModal([sid]);
}

function filterToZoomStudent() {
  const sid = Number(document.getElementById("zoomStudentId").value);
  closeModal("avatarZoomModal");
  setFilter(`student:${sid}`);
}

// ==================== 新增 2：大头像多角色可视化勾选合并面板 ====================

function openVisualMergeModal(preselectIds = []) {
  if (!state.sessionId) return showToast("请先导入照片批次");
  if (state.students.length < 2) {
    return showToast("当前少于 2 个识别角色，无需合并");
  }
  state.mergeCheckedIds = new Set(preselectIds.map(Number));

  const clsSel = document.getElementById("mergeFinalClass");
  clsSel.innerHTML = buildClassSelectOptionsHtml("-- 保持原课堂组别 / 未分班 --");

  renderVisualMergeGrid();
  syncMergeFooterInputs();
  openModal("visualMergeModal");
}

function renderVisualMergeGrid() {
  const grid = document.getElementById("visualMergeGrid");
  const clsMap = new Map(state.classes.map((c) => [c.id, c]));

  grid.innerHTML = state.students
    .map((s) => {
      const checked = state.mergeCheckedIds.has(s.id);
      const cls = s.class_id ? clsMap.get(s.class_id) : null;
      const clsName = cls ? [cls.coach_name, cls.name].filter(Boolean).join("·") : "未分班";
      const imgUrl = s.avatar_url || s.best_photo_url || "";
      return `
        <div class="merge-card ${checked ? "checked" : ""}" onclick="toggleMergeCard(${s.id})">
          <button class="merge-zoom-btn" title="放大看清这个人的全身代表照" onclick="event.stopPropagation(); openAvatarZoomModal(${s.id})">🔍大图</button>
          <span class="merge-check-badge">✓</span>
          ${
            imgUrl
              ? `<img class="merge-card-avatar" src="${escapeHtml(imgUrl)}" alt="${escapeHtml(s.name)}" />`
              : `<div class="merge-card-avatar" style="display:flex;align-items:center;justify-content:center;font-size:28px;font-weight:700;">${escapeHtml(s.name.slice(0, 1))}</div>`
          }
          <div style="font-weight:700; font-size:13px; text-align:center;">${escapeHtml(s.name)}</div>
          <div style="font-size:11px; color:var(--text-muted);">${escapeHtml(clsName)} · <strong>${s.photo_count}张</strong></div>
        </div>
      `;
    })
    .join("");
}

function toggleMergeCard(studentId) {
  if (state.mergeCheckedIds.has(studentId)) {
    state.mergeCheckedIds.delete(studentId);
  } else {
    state.mergeCheckedIds.add(studentId);
  }
  renderVisualMergeGrid();
  syncMergeFooterInputs();
}

function syncMergeFooterInputs() {
  const ids = Array.from(state.mergeCheckedIds);
  document.getElementById("mergeSelSummary").textContent = `已勾选 ${ids.length} 个角色`;
  if (ids.length >= 1) {
    // 默认拿第一个勾选的角色（或已有非默认名字/已分班的角色）填作合并后名字和课堂
    const chosen = ids.map((id) => state.students.find((s) => s.id === id)).filter(Boolean);
    const namedOne = chosen.find((s) => !s.name.startsWith("学员_")) || chosen[0];
    const classedOne = chosen.find((s) => s.class_id) || chosen[0];
    const nameInput = document.getElementById("mergeFinalName");
    if (!nameInput.value || nameInput.value.startsWith("学员_")) {
      nameInput.value = namedOne ? namedOne.name : "";
    }
    if (classedOne && classedOne.class_id) {
      document.getElementById("mergeFinalClass").value = String(classedOne.class_id);
    }
  }
}

async function submitVisualBatchMerge() {
  const ids = Array.from(state.mergeCheckedIds);
  if (ids.length < 2) {
    return showToast("请至少点击勾选 2 个需要合并为同一人的角色卡片！");
  }
  const target_student_id = ids[0];
  const source_student_ids = ids.slice(1);
  const new_name = document.getElementById("mergeFinalName").value.trim();
  const clsVal = document.getElementById("mergeFinalClass").value;
  const class_id = clsVal ? Number(clsVal) : null;

  try {
    const res = await api(`/api/sessions/${state.sessionId}/merge-students-batch`, "POST", {
      target_student_id,
      source_student_ids,
      new_name,
      class_id,
    });
    closeModal("visualMergeModal");
    if (state.filter.startsWith("student:")) {
      const curSid = Number(state.filter.split(":")[1]);
      if (source_student_ids.includes(curSid)) {
        state.filter = `student:${target_student_id}`;
      }
    }
    await loadSession(state.sessionId, true);
    showToast(`✅ 已成功将 ${res.merged_count} 个重复角色合并为同一人！`);
  } catch (err) {
    showToast("合并失败: " + err.message);
  }
}

// ==================== 新增 3：悬浮大头像快选改人 & 手动拆分/合并连拍分组 ====================

function openPhotoTagPicker(event, photoId) {
  // 若当前点击的这张照片处于多选勾选状态，则一并修改所有已勾选照片的归属！
  const pids =
    state.selectedPhotoIds.has(photoId) && state.selectedPhotoIds.size > 1
      ? Array.from(state.selectedPhotoIds)
      : [photoId];
  openQuickPicker(event, pids);
}

function openQuickPicker(event, photoIds) {
  event.stopPropagation();
  state.quickPickPhotoIds = photoIds;

  // 初始化弹窗内的暂存勾选集合（在点击【✅ 确定归类】前绝不提前刷新或让照片消失！）
  const targetPhotos = photoIds.map((id) => state.photos.find((p) => p.id === id)).filter(Boolean);
  const initSids = new Set();
  if (targetPhotos.length === 1) {
    for (const t of targetPhotos[0].tags) initSids.add(t.student_id);
  } else if (targetPhotos.length > 1) {
    for (const s of state.students) {
      if (targetPhotos.every((p) => p.tags.some((t) => t.student_id === s.id))) {
        initSids.add(s.id);
      }
    }
  }
  state.quickPickPendingSids = initSids;

  const pop = document.getElementById("quickPickerPopover");
  document.getElementById("qpTitle").textContent =
    photoIds.length > 1
      ? `勾选归属人物（共 ${photoIds.length} 张 · 选完点确定）`
      : "勾选人物（可选多人 · 选完点确定）";

  renderQuickPickerStudentsList();

  pop.classList.add("open");
  const rect = event.currentTarget.getBoundingClientRect();
  const popW = 290;
  const popH = 380;
  let left = Math.min(window.innerWidth - popW - 14, Math.max(12, rect.left));
  let top = rect.bottom + 6;
  if (top + popH > window.innerHeight) {
    top = Math.max(12, rect.top - popH - 6);
  }
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;
}

function renderQuickPickerStudentsList() {
  const clsMap = new Map(state.classes.map((c) => [c.id, c]));
  const listEl = document.getElementById("qpStudentList");

  if (!state.students.length) {
    listEl.innerHTML = `<div style="font-size:12px; color:var(--text-muted); padding:10px; text-align:center;">暂无学员，请点击下方“+ 新建”</div>`;
    return;
  }

  listEl.innerHTML = state.students
    .map((s) => {
      const isChecked = state.quickPickPendingSids.has(s.id);
      const cls = s.class_id ? clsMap.get(s.class_id) : null;
      const clsLabel = cls ? [cls.coach_name, cls.name].filter(Boolean).join("·") : "未分班";
      const avUrl = s.avatar_url || s.best_photo_url || "";
      return `
        <div class="qp-item ${isChecked ? "current" : ""}" onclick="toggleQuickPickStudent(${s.id})">
          <div style="width:20px; height:20px; border-radius:5px; border:1.5px solid ${isChecked ? "#10b981" : "#64748b"}; background:${isChecked ? "#10b981" : "transparent"}; color:#fff; display:flex; align-items:center; justify-content:center; font-size:12px; font-weight:700; flex-shrink:0;">
            ${isChecked ? "✓" : ""}
          </div>
          ${
            avUrl
              ? `<img class="qp-avatar" src="${escapeHtml(avUrl)}" alt="" />`
              : `<div class="qp-avatar" style="display:flex;align-items:center;justify-content:center;font-weight:700;">${escapeHtml(s.name.slice(0, 1))}</div>`
          }
          <div style="flex:1; min-width:0;">
            <div style="font-weight:600; font-size:13px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
              ${escapeHtml(s.name)}
            </div>
            <div style="font-size:11px; color:var(--text-muted);">${escapeHtml(clsLabel)} · ${s.photo_count}张</div>
          </div>
        </div>
      `;
    })
    .join("");
}

function closeQuickPicker() {
  const pop = document.getElementById("quickPickerPopover");
  if (pop) pop.classList.remove("open");
}

function toggleQuickPickStudent(studentId) {
  // 仅在弹窗本地切换勾选状态，不提前提交导致照片从待核对列表中消失
  if (state.quickPickPendingSids.has(studentId)) {
    state.quickPickPendingSids.delete(studentId);
  } else {
    state.quickPickPendingSids.add(studentId);
  }
  renderQuickPickerStudentsList();
}

function uncheckAllInQuickPicker() {
  state.quickPickPendingSids.clear();
  renderQuickPickerStudentsList();
}

async function commitQuickPicker() {
  const pids = state.quickPickPhotoIds || [];
  if (!pids.length) return;
  const student_ids = Array.from(state.quickPickPendingSids);
  closeQuickPicker();

  try {
    const res = await api(`/api/sessions/${state.sessionId}/assign-tags`, "POST", {
      photo_ids: pids,
      student_ids,
      mode: "set_exact",
      apply_whole_burst: false,
    });
    await loadSession(state.sessionId, true);
    if (student_ids.length === 0) {
      showToast(`已将 ${res.updated} 张照片设为未归类`);
    } else {
      const stuMap = getStudentMap();
      const names = student_ids.map((id) => (stuMap.get(id) ? stuMap.get(id).name : "")).filter(Boolean).join("、");
      showToast(`✅ 已确认归入 [${names}]（共 ${res.updated} 张）`);
    }
  } catch (err) {
    showToast(err.message);
  }
}

function openInspectFromQuickPick() {
  const pid = state.quickPickPhotoIds && state.quickPickPhotoIds[0];
  closeQuickPicker();
  if (pid) openInspectModal(pid);
}

async function splitBurstAtPhoto(photoId) {
  try {
    const res = await api(`/api/sessions/${state.sessionId}/split-burst`, "POST", {
      photo_id: photoId,
    });
    if (res.split) {
      await loadSession(state.sessionId, true);
      showToast("✂️ 已从该照片处拆分为两个独立的连拍组！现在可分别为两组选择不同学员");
    } else {
      showToast(res.message || "无需拆分");
    }
  } catch (err) {
    showToast("拆分连拍组失败: " + err.message);
  }
}

async function mergeTwoBursts(burstId1, burstId2) {
  try {
    await api(`/api/sessions/${state.sessionId}/merge-bursts`, "POST", {
      burst_ids: [burstId1, burstId2],
    });
    await loadSession(state.sessionId, true);
    showToast(`🔗 已将两组连拍合并为同一组！`);
  } catch (err) {
    showToast("合并连拍组失败: " + err.message);
  }
}

// ==================== 新增 4：国内外通用云端多模态视觉大模型增强 ====================

let _cloudPresetsCache = [];

async function openCloudModal() {
  document.getElementById("cloudTestStatus").style.display = "none";
  try {
    const cfg = await api("/api/cloud/config");
    _cloudPresetsCache = cfg.presets || [];
    const sel = document.getElementById("cloudProviderSelect");
    sel.innerHTML = _cloudPresetsCache
      .map(
        (p) =>
          `<option value="${escapeHtml(p.id)}" ${p.id === cfg.provider ? "selected" : ""}>${escapeHtml(p.name)}</option>`
      )
      .join("");

    document.getElementById("cloudProtocolSelect").value = cfg.protocol || "openai_compat";
    document.getElementById("cloudBaseUrlInput").value = cfg.base_url || "";
    document.getElementById("cloudApiKeyInput").value = cfg.api_key_masked || "";
    document.getElementById("cloudModelInput").value = cfg.model || "";
    document.getElementById("cloudProxyInput").value = cfg.proxy || "";
    document.getElementById("cloudConcurrencyInput").value = cfg.concurrency || 2;
    document.getElementById("btnRunCloudNow").disabled = !state.sessionId;

    renderCloudModelChips(cfg.provider);
    openModal("cloudModal");
  } catch (err) {
    showToast("读取云端配置失败: " + err.message);
  }
}

function onCloudProviderChange() {
  const pid = document.getElementById("cloudProviderSelect").value;
  const preset = _cloudPresetsCache.find((x) => x.id === pid);
  if (!preset) return;
  document.getElementById("cloudProtocolSelect").value = preset.protocol || "openai_compat";
  document.getElementById("cloudBaseUrlInput").value = preset.base_url || "";
  document.getElementById("cloudModelInput").value = preset.default_model || "";
  document.getElementById("cloudApiKeyInput").placeholder = preset.placeholder_key || "输入 API Key...";
  renderCloudModelChips(pid);
}

function renderCloudModelChips(providerId) {
  const wrap = document.getElementById("cloudModelChips");
  const preset = _cloudPresetsCache.find((x) => x.id === providerId);
  const hints = (preset && preset.models_hint) || [];
  if (!hints.length) {
    wrap.innerHTML = "";
    return;
  }
  wrap.innerHTML =
    `<span style="font-size:11px; color:var(--text-muted); line-height:24px;">推荐视觉模型(点击填入)：</span>` +
    hints
      .map(
        (m) =>
          `<span class="chip" style="padding:2px 8px; font-size:11px;" onclick="document.getElementById('cloudModelInput').value='${escapeHtml(m)}'">${escapeHtml(m)}</span>`
      )
      .join("");
}

function collectCloudFormPayload() {
  return {
    provider: document.getElementById("cloudProviderSelect").value,
    protocol: document.getElementById("cloudProtocolSelect").value,
    base_url: document.getElementById("cloudBaseUrlInput").value.trim(),
    api_key: document.getElementById("cloudApiKeyInput").value.trim(),
    model: document.getElementById("cloudModelInput").value.trim(),
    proxy: document.getElementById("cloudProxyInput").value.trim(),
    concurrency: parseInt(document.getElementById("cloudConcurrencyInput").value, 10) || 2,
    batch_size: 4,
  };
}

async function testCloudApi() {
  const box = document.getElementById("cloudTestStatus");
  box.style.display = "block";
  box.style.background = "rgba(14, 165, 233, 0.15)";
  box.style.border = "1px solid var(--accent)";
  box.style.color = "#38bdf8";
  box.textContent = "⏳ 正在发送迷你测试图像验证 API 连通性与密钥...";

  try {
    const payload = collectCloudFormPayload();
    const res = await api("/api/cloud/test", "POST", payload);
    box.style.background = "rgba(16, 185, 129, 0.16)";
    box.style.border = "1px solid var(--success)";
    box.style.color = "#34d399";
    box.textContent = `✅ 连接成功！模型 [${res.model}] 响应正常：${res.reply_preview}`;
  } catch (err) {
    box.style.background = "rgba(239, 68, 68, 0.16)";
    box.style.border = "1px solid var(--danger)";
    box.style.color = "#fca5a5";
    box.textContent = `❌ 连接失败：${err.message}`;
  }
}

async function saveCloudApiOnly() {
  try {
    const payload = collectCloudFormPayload();
    const saved = await api("/api/cloud/config", "POST", payload);
    document.getElementById("cloudApiKeyInput").value = saved.api_key_masked || "";
    showToast("💾 云端 API 配置已保存在本机！");
  } catch (err) {
    showToast("保存失败: " + err.message);
  }
}

async function saveAndRunCloudEnhance() {
  if (!state.sessionId) {
    return showToast("请先导入或选择一个照片批次！");
  }
  if (state.students.length === 0) {
    return showToast("请先点选几张定妆照建档（或先点一次“✨ 自动发现人物”），云端大模型才能对照人物特征进行精修！", 4500);
  }
  try {
    const payload = collectCloudFormPayload();
    await api("/api/cloud/config", "POST", payload);
    const scope = document.getElementById("cloudScopeSelect").value;
    closeModal("cloudModal");

    const { job_id } = await api(`/api/sessions/${state.sessionId}/cloud-enhance`, "POST", { scope });
    const res = await waitJob(job_id, "☁️ 云端多模态视觉大模型正在精修冲浪照片...");
    await loadSession(state.sessionId, false);
    if (res.queries_sent === 0) {
      showToast(res.message || "当前没有需要精修的疑难照片", 4000);
    } else {
      showToast(
        `☁️ 云端精修完成！仅请求 ${res.batches_called} 批拼图（共分析 ${res.queries_sent} 组代表帧），自动更新归类 ${res.photos_updated} 张照片！`,
        5600
      );
    }
  } catch (err) {
    showToast("云端增强识别失败: " + err.message, 4800);
  }
}

// ==================== 新增 5：多轮检测效果持续评测实验室 (Benchmark Lab) ====================

let _benchDataCache = { suites: [], active_suite_id: null, runs: [] };
let _activeBenchRunId = null;

async function openBenchmarkModal(suiteId = null) {
  openModal("benchmarkModal");
  await refreshBenchmarkView(suiteId);
}

async function refreshBenchmarkView(suiteId = null) {
  try {
    const url = suiteId ? `/api/benchmarks?suite_id=${suiteId}` : "/api/benchmarks";
    const data = await api(url);
    _benchDataCache = data;

    const sel = document.getElementById("benchSuiteSelect");
    if (!data.suites.length) {
      sel.innerHTML = `<option value="">-- 尚无标准答案集，请先点右侧“将当前批次存为标准答案集” --</option>`;
      document.getElementById("benchRunsTableWrap").innerHTML =
        `<div style="padding:28px; text-align:center; font-size:13px; color:var(--text-muted);">把当前已分拣核对好的照片存为“标准答案集”后，即可在此无限次跑多轮参数/模型对比测试！</div>`;
      document.getElementById("benchRunDetailBox").style.display = "none";
      return;
    }

    sel.innerHTML = data.suites
      .map(
        (s) =>
          `<option value="${s.id}" ${s.id === data.active_suite_id ? "selected" : ""}>#${s.id} ${escapeHtml(s.name)} (${s.labeled_photo_count}/${s.photo_count}张已标 · ${s.student_count}人)</option>`
      )
      .join("");

    renderBenchmarkRunsTable(data.runs || []);
  } catch (err) {
    showToast("加载评测数据失败: " + err.message);
  }
}

function onBenchSuiteChange() {
  const sid = Number(document.getElementById("benchSuiteSelect").value);
  if (sid) refreshBenchmarkView(sid);
}

async function createBenchmarkFromCurrent() {
  if (!state.sessionId) {
    return showToast("请先打开一个已归类核对好的照片批次");
  }
  const anchors_per_student = parseInt(document.getElementById("benchAnchorsCount").value, 10) || 1;
  const defaultName = `${state.session ? state.session.name : "冲浪批次"}_标准答案`;
  const suite_name = prompt("为这套评测标准答案集起个名字：", defaultName);
  if (suite_name === null) return;

  try {
    const res = await api("/api/benchmarks/create", "POST", {
      session_id: state.sessionId,
      suite_name,
      anchors_per_student,
    });
    showToast(`📌 已冻结创建标准答案集 [${res.name}]（含 ${res.labeled_photo_count} 张标准答案）！`);
    await refreshBenchmarkView(res.suite_id);
  } catch (err) {
    showToast("创建标准答案集失败: " + err.message, 4200);
  }
}

async function submitSingleBenchRun() {
  const suiteId = Number(document.getElementById("benchSuiteSelect").value);
  if (!suiteId) {
    return showToast("请先点击右上角“📌 将当前批次存为新标准答案集”！");
  }
  const engine_mode = document.getElementById("benchEngineMode").value;
  const burst_gap_sec = parseFloat(document.getElementById("benchBurstGap").value) || 2.5;
  const face_high_thresh = parseFloat(document.getElementById("benchFaceThresh").value) || 0.42;
  const enable_clothing_fallback = document.getElementById("benchClothEnable").value === "1";
  const round_label = document.getElementById("benchRoundLabel").value.trim();

  try {
    const { job_id } = await api(`/api/benchmarks/${suiteId}/run`, "POST", {
      round_label,
      engine_mode,
      burst_gap_sec,
      face_high_thresh,
      enable_clothing_fallback,
    });
    const res = await waitJob(job_id, "🧪 正在隔离沙盒中运行盲测与准确率核算...");
    document.getElementById("benchRoundLabel").value = "";
    _activeBenchRunId = res.run_id;
    await refreshBenchmarkView(suiteId);
    showToast(
      `评测完成！精确率 ${res.metrics.precision_pct}% | 召回率 ${res.metrics.recall_pct}% | F1 综合分 ${res.metrics.f1_pct}%`,
      4500
    );
  } catch (err) {
    showToast("评测运行失败: " + err.message, 4500);
  }
}

async function submitBenchSweep() {
  const suiteId = Number(document.getElementById("benchSuiteSelect").value);
  if (!suiteId) {
    return showToast("请先点击右上角“📌 将当前批次存为新标准答案集”！");
  }
  try {
    const { job_id } = await api(`/api/benchmarks/${suiteId}/sweep`, "POST");
    const res = await waitJob(job_id, "⚡ 正在自动连跑 4 轮参数对比实验...");
    await refreshBenchmarkView(suiteId);
    showToast(`🏆 4轮自动寻优完成！最高 F1=${res.best_f1_pct}% (${res.best_round})`, 5500);
  } catch (err) {
    showToast("自动寻优失败: " + err.message, 4500);
  }
}

function renderBenchmarkRunsTable(runs) {
  const wrap = document.getElementById("benchRunsTableWrap");
  const detailBox = document.getElementById("benchRunDetailBox");
  if (!runs.length) {
    wrap.innerHTML = `<div style="padding:22px; text-align:center; font-size:12px; color:var(--text-muted);">该基准集还没有评测记录，点击上方“▶️ 跑一轮评测”或“⚡ 4轮自动寻优”立即生成成绩单！</div>`;
    detailBox.style.display = "none";
    return;
  }

  if (!_activeBenchRunId || !runs.some((r) => r.id === _activeBenchRunId)) {
    _activeBenchRunId = runs[0].id;
  }
  const bestF1 = Math.max(...runs.map((r) => r.metrics.f1_pct || 0));

  let rowsHtml = runs
    .map((r, idx) => {
      const m = r.metrics;
      const isAct = r.id === _activeBenchRunId;
      const isBest = m.f1_pct === bestF1 && runs.length > 1;
      // 与上一轮（时间更早的一行 runs[idx+1]）对比 F1 涨跌
      let deltaHtml = "";
      if (idx + 1 < runs.length) {
        const diff = +(m.f1_pct - runs[idx + 1].metrics.f1_pct).toFixed(1);
        if (diff > 0) deltaHtml = `<span style="color:#34d399; font-size:11px; margin-left:4px;">↑+${diff}%</span>`;
        else if (diff < 0) deltaHtml = `<span style="color:#f87171; font-size:11px; margin-left:4px;">↓${diff}%</span>`;
      }
      return `
        <tr class="bench-row ${isAct ? "active" : ""}" onclick="selectBenchmarkRun(${r.id})">
          <td>
            ${isBest ? "🏆 " : ""}<strong>${escapeHtml(r.round_label)}</strong>
            <span style="color:var(--text-muted); font-size:11px; margin-left:6px;">${escapeHtml(r.created_str)}</span>
          </td>
          <td><strong style="color:#38bdf8;">${m.precision_pct}%</strong></td>
          <td><strong style="color:#a78bfa;">${m.recall_pct}%</strong></td>
          <td><strong style="color:#34d399; font-size:13px;">${m.f1_pct}%</strong>${deltaHtml}</td>
          <td>${m.exact_match_pct}%</td>
          <td style="color:${m.error_count > 0 ? "#fca5a5" : "#34d399"};">${m.error_count} 张</td>
          <td>${r.duration_sec}s</td>
        </tr>
      `;
    })
    .join("");

  wrap.innerHTML = `
    <table class="bench-table">
      <thead>
        <tr>
          <th>轮次实验名称</th>
          <th title="分给学员的照片里真正分对的比例（越高越不会发错人）">精确率(防错)</th>
          <th title="属于学员的所有照片被成功抓回的比例（越高越不漏片）">召回率(防漏)</th>
          <th>F1 综合得分</th>
          <th>整图一致率</th>
          <th>错题数</th>
          <th>耗时</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
  `;

  const selectedRun = runs.find((r) => r.id === _activeBenchRunId) || runs[0];
  renderBenchmarkRunDetails(selectedRun);
}

function selectBenchmarkRun(runId) {
  _activeBenchRunId = runId;
  renderBenchmarkRunsTable(_benchDataCache.runs || []);
}

function renderBenchmarkRunDetails(run) {
  const detailBox = document.getElementById("benchRunDetailBox");
  detailBox.style.display = "block";
  const m = run.metrics;
  const chs = m.channels || {};

  document.getElementById("benchChannelsBar").innerHTML = Object.values(chs)
    .map((c) => {
      const pTxt = c.precision_pct !== null ? `${c.precision_pct}%` : "未触发";
      return `<span class="badge" style="padding:4px 10px; font-size:12px; color:#e2e8f0;">${escapeHtml(c.label)}：<strong>${c.correct}/${c.total}</strong> (${pTxt})</span>`;
    })
    .join("");

  const errs = run.errors || [];
  document.getElementById("benchErrorHeader").textContent =
    errs.length > 0
      ? `📸 【${run.round_label}】错题本明细（共 ${m.error_count} 张差异照片，直观查看漏认或误分原因）：`
      : `🎉 【${run.round_label}】零错题！盲测照片全部 100% 命中标准答案！`;

  document.getElementById("benchErrorsGrid").innerHTML = errs
    .map(
      (e) => `
        <div class="bench-err-card">
          <img loading="lazy" src="${escapeHtml(e.thumb_url)}" alt="${escapeHtml(e.stem)}" />
          <div style="padding:6px 8px; display:flex; flex-direction:column; gap:3px;">
            <div style="display:flex; justify-content:space-between;">
              <strong>${escapeHtml(e.stem)} (#${e.burst_id})</strong>
              <span style="color:#f87171; font-weight:700;">${escapeHtml(e.error_type)}</span>
            </div>
            <div style="color:#34d399;">✅ 应为：${escapeHtml(e.gt_names.join("、") || "无(未归类)")}</div>
            <div style="color:#fbbf24;">❌ 预测：${escapeHtml(e.pred_names.join("、") || "未归类")}</div>
          </div>
        </div>
      `
    )
    .join("");
}

// ==================== 新增 6：多场景一键切换 & 中场少片防漏拍均衡预警 ====================

function renderSceneSelectors() {
  const scenes = (state.systemInfo && state.systemInfo.scenes) || [];
  if (!scenes.length) return;
  const isEn = window.currentLang === "en";
  const optsHtml = scenes
    .map((sc) => `<option value="${escapeHtml(sc.id)}">${escapeHtml(isEn && sc.name_en ? sc.name_en : sc.name)}</option>`)
    .join("");

  const scanSel = document.getElementById("scanSceneSelect");
  if (scanSel) scanSel.innerHTML = optsHtml;
  const tbSel = document.getElementById("toolbarSceneSelect");
  if (tbSel) {
    tbSel.innerHTML = optsHtml;
    if (state.session && state.session.scene_type) {
      tbSel.value = state.session.scene_type;
    }
  }
}

function onScanSceneChange() {
  const scenes = (state.systemInfo && state.systemInfo.scenes) || [];
  const val = document.getElementById("scanSceneSelect").value;
  const sc = scenes.find((x) => x.id === val);
  if (sc) {
    document.getElementById("scanBurstGap").value = sc.default_burst_gap || 2.5;
    document.getElementById("scanTargetPhotos").value = sc.default_target_photos || 15;
  }
}

async function onToolbarSceneChange() {
  if (!state.sessionId) return;
  const scene_type = document.getElementById("toolbarSceneSelect").value;
  try {
    const res = await api(`/api/sessions/${state.sessionId}/settings`, "PUT", { scene_type });
    await loadSession(state.sessionId, true);
    const scName = (state.sceneProfile && state.sceneProfile.name) || scene_type;
    showToast(
      res.scene_changed
        ? `已切换至 [${scName}] 识别策略！点击顶部“🚀 本地分拣”或“☁️ 云端AI”即可按新场景规则重算`
        : `当前场景：${scName}`,
      4200
    );
  } catch (err) {
    showToast(err.message);
  }
}

function openQuotaWarningModal() {
  if (!state.sessionId) return showToast("请先导入照片批次");
  const minTarget = (state.stats && state.stats.min_target_photos) || 15;
  document.getElementById("quotaTargetInput").value = minTarget;
  renderQuotaList();
  openModal("quotaWarningModal");
}

function renderQuotaList() {
  const minTarget = (state.stats && state.stats.min_target_photos) || 15;
  const banner = document.getElementById("quotaSummaryBanner");
  const listWrap = document.getElementById("quotaListContainer");
  const clsMap = new Map(state.classes.map((c) => [c.id, c]));

  const payingStudents = state.students.filter((s) => !s.is_staff);
  const staffList = state.students.filter((s) => s.is_staff);
  const lowList = payingStudents.filter((s) => s.photo_count < minTarget);

  if (payingStudents.length === 0) {
    banner.style.background = "rgba(148,163,184,0.14)";
    banner.style.color = "#cbd5e1";
    banner.textContent = "当前还没有学员数据，请先运行自动发现人物或建立学员档案。";
    listWrap.innerHTML = "";
    return;
  }

  if (lowList.length > 0) {
    banner.style.background = "rgba(239, 68, 68, 0.16)";
    banner.style.border = "1px solid rgba(239, 68, 68, 0.45)";
    banner.style.color = "#fca5a5";
    banner.innerHTML = `⚠️ <strong>防漏拍预警</strong>：共有 <strong>${lowList.length}</strong> 位学员出片不足 ${minTarget} 张（中场休息请优先补拍下方标红学员）！`;
  } else {
    banner.style.background = "rgba(16, 185, 129, 0.16)";
    banner.style.border = "1px solid rgba(16, 185, 129, 0.45)";
    banner.style.color = "#34d399";
    banner.innerHTML = `🎉 <strong>全员出片达标</strong>：所有 ${payingStudents.length} 位学员均已满 ${minTarget} 张以上，无漏拍风险！`;
  }

  const ordered = [
    ...[...payingStudents].sort((a, b) => a.photo_count - b.photo_count),
    ...staffList,
  ];

  listWrap.innerHTML = ordered
    .map((s) => {
      const cls = s.class_id ? clsMap.get(s.class_id) : null;
      const clsLabel = cls ? [cls.coach_name, cls.name].filter(Boolean).join("·") : "未分班";
      const avUrl = s.avatar_url || s.best_photo_url || "";
      const pct = Math.min(100, Math.round((s.photo_count / Math.max(1, minTarget)) * 100));
      const barColor = s.is_staff ? "#64748b" : s.is_low_photo ? "#ef4444" : "#10b981";
      const statusHtml = s.is_staff
        ? `<span style="color:#94a3b8;">🧢 教练/老师 (免预警 · ${s.photo_count}张)</span>`
        : s.is_low_photo
        ? `<strong style="color:#fca5a5;">⚠️ 仅 ${s.photo_count}/${minTarget} 张 (还差 ${s.shortfall} 张)</strong>`
        : `<strong style="color:#34d399;">✓ 已拍 ${s.photo_count} 张 (达标)</strong>`;

      return `
        <div style="display:flex; align-items:center; gap:10px; background:var(--bg-app); border:1px solid ${s.is_low_photo ? "rgba(239,68,68,0.45)" : "var(--border)"}; padding:8px 10px; border-radius:8px;">
          ${
            avUrl
              ? `<img class="qp-avatar" style="cursor:zoom-in;" src="${escapeHtml(avUrl)}" onclick="closeModal('quotaWarningModal'); openAvatarZoomModal(${s.id})" />`
              : `<div class="qp-avatar" style="display:flex;align-items:center;justify-content:center;font-weight:700;">${escapeHtml(s.name.slice(0, 1))}</div>`
          }
          <div style="flex:1; min-width:0;">
            <div style="display:flex; justify-content:space-between; font-size:13px; margin-bottom:4px;">
              <strong>${escapeHtml(s.name)} <span style="font-weight:400; font-size:11px; color:var(--text-muted);">(${escapeHtml(clsLabel)})</span></strong>
              ${statusHtml}
            </div>
            <div class="progress-track" style="height:6px;">
              <div style="height:100%; width:${pct}%; background:${barColor}; border-radius:99px;"></div>
            </div>
          </div>
          <button class="btn btn-sm" title="切换该角色是否为教练/工作人员" onclick="toggleStudentStaffRole(${s.id}, ${!s.is_staff})">
            ${s.is_staff ? "改回学员" : "设为教练"}
          </button>
        </div>
      `;
    })
    .join("");
}

async function saveQuotaTarget() {
  if (!state.sessionId) return;
  const min_target_photos = Math.max(1, parseInt(document.getElementById("quotaTargetInput").value, 10) || 15);
  try {
    await api(`/api/sessions/${state.sessionId}/settings`, "PUT", { min_target_photos });
    await loadSession(state.sessionId, true);
    renderQuotaList();
    showToast(`🎯 已将单人防漏拍达标线更新为 ${min_target_photos} 张`);
  } catch (err) {
    showToast(err.message);
  }
}

async function toggleStudentStaffRole(studentId, makeStaff) {
  try {
    await api(`/api/students/${studentId}`, "PUT", { is_staff: makeStaff });
    await loadSession(state.sessionId, true);
    renderQuotaList();
  } catch (err) {
    showToast(err.message);
  }
}

async function copyShortfallReport() {
  const minTarget = (state.stats && state.stats.min_target_photos) || 15;
  const paying = state.students.filter((s) => !s.is_staff).sort((a, b) => a.photo_count - b.photo_count);
  const low = paying.filter((s) => s.photo_count < minTarget);
  const ok = paying.filter((s) => s.photo_count >= minTarget);
  const isEn = window.currentLang === "en";

  const lines = isEn
    ? [
        `📸 [${state.session ? state.session.name : "Surf Session"}] Mid-Session Photo Quota Check (Target: ${minTarget}/surfer)`,
        low.length > 0
          ? `⚠️ Priority Reshoot (${low.length}): ` + low.map((s) => `${s.name} (${s.photo_count} shots, need +${s.shortfall})`).join(", ")
          : `🎉 All surfers met the ${minTarget}-photo target!`,
        ...(ok.length > 0 ? [`✅ Target Met (${ok.length}): ` + ok.map((s) => `${s.name} (${s.photo_count})`).join(", ")] : []),
      ]
    : [
        `📸 【${state.session ? state.session.name : "当前场次"}】中场出片均衡统计（达标线 ${minTarget} 张/人）`,
        low.length > 0
          ? `⚠️ 需重点补拍 (${low.length}人)：` + low.map((s) => `${s.name}(仅${s.photo_count}张,差${s.shortfall}张)`).join("、")
          : `🎉 全员均已达标（满 ${minTarget} 张）！`,
        ...(ok.length > 0 ? [`✅ 已达标 (${ok.length}人)：` + ok.map((s) => `${s.name}(${s.photo_count}张)`).join("、")] : []),
      ];

  const txt = lines.join("\n");
  try {
    await navigator.clipboard.writeText(txt);
    showToast(
      isEn
        ? "📋 Reshoot checklist copied! Paste directly into WhatsApp / group chat."
        : "📋 补拍提醒清单已复制到剪贴板，可直接粘贴发给摄影师/教练微信群！"
    );
  } catch (_) {
    prompt("Copy checklist:", txt);
  }
}

// ==================== 新增 7：海内外双通道登录（微信公众号 + Email 验证码）& 兑换码激活 ====================

let _activeAuthLoginTab = null; // 'wechat' | 'email'
let _emailCountdownTimer = null;

function toggleAppLanguage() {
  window.currentLang = window.currentLang === "en" ? "zh" : "en";
  localStorage.setItem("surfsnap_lang", window.currentLang);
  // 切换语言时自动把未登录弹窗默认切到对应市场主流登录 Tab（中文默认微信，英文默认 Email）
  _activeAuthLoginTab = window.currentLang === "en" ? "email" : "wechat";
  if (window.applyStaticI18n) window.applyStaticI18n();
  renderAuthTopbarBadge();
  if (state.systemInfo) {
    renderSessionDropdown(state.systemInfo.sessions || []);
    renderSceneSelectors();
    renderDriveChips();
    renderBaiduChips();
  }
  if (state.sessionId) {
    renderSidebar();
    renderGallery();
    updateBatchBar();
  }
  if (document.getElementById("authModal").classList.contains("open")) {
    renderAuthModalContent();
  }
}

function switchAuthLoginTab(tab) {
  _activeAuthLoginTab = tab === "email" ? "email" : "wechat";
  const isEmail = _activeAuthLoginTab === "email";
  const btnW = document.getElementById("tabBtnWechat");
  const btnE = document.getElementById("tabBtnEmail");
  const panelW = document.getElementById("authTabWechatPanel");
  const panelE = document.getElementById("authTabEmailPanel");
  if (!btnW || !btnE) return;

  btnW.classList.toggle("btn-primary", !isEmail);
  btnE.classList.toggle("btn-primary", isEmail);
  panelW.style.display = isEmail ? "none" : "flex";
  panelE.style.display = isEmail ? "flex" : "none";
}

function renderAuthTopbarBadge() {
  const btn = document.getElementById("btnAuthAccount");
  if (!btn) return;
  const a = state.auth;
  if (!a) {
    btn.textContent = window.currentLang === "en" ? "👤 Sign In" : "👤 登录 / 激活";
    return;
  }
  if (a.is_vip) {
    btn.style.borderColor = "#10b981";
    btn.style.color = "#6ee7b7";
    btn.innerHTML = escapeHtml(window.t("dyn_login_btn_vip", { days: a.vip_days_left }));
    btn.title = `${a.nickname} · ${a.vip_expire_str} · AI: ${a.ai_credits}`;
  } else if (a.is_logged_in) {
    btn.style.borderColor = "#f59e0b";
    btn.style.color = "#fcd34d";
    btn.innerHTML = escapeHtml(window.t("dyn_login_btn_logged", { left: a.trial_exports_left }));
  } else {
    btn.style.borderColor = "#f59e0b";
    btn.style.color = "#fcd34d";
    btn.innerHTML = escapeHtml(window.t("dyn_login_btn_guest", { left: a.trial_exports_left }));
  }
}

async function refreshAuthStatus(forceOnline = false) {
  try {
    const a = await api(`/api/auth/status?force_online=${forceOnline ? "true" : "false"}`);
    state.auth = a;
    renderAuthTopbarBadge();
    if (document.getElementById("authModal").classList.contains("open")) {
      renderAuthModalContent();
    }
    if (forceOnline) {
      showToast(a.online_notice || (window.currentLang === "en" ? "✅ License synced" : "✅ 会员授权状态已同步刷新"));
    }
  } catch (err) {
    if (forceOnline) showToast(err.message);
  }
}

async function openAuthModal(interceptReason = "") {
  const banner = document.getElementById("authInterceptBanner");
  if (interceptReason) {
    banner.style.display = "block";
    banner.innerHTML = `<strong>${escapeHtml(window.t("dyn_intercept_prefix"))}</strong>${escapeHtml(interceptReason)}`;
  } else {
    banner.style.display = "none";
  }
  if (!_activeAuthLoginTab) {
    _activeAuthLoginTab = window.currentLang === "en" ? "email" : "wechat";
  }
  await refreshAuthStatus(false);
  renderAuthModalContent();
  openModal("authModal");
}

function renderAuthModalContent() {
  const a = state.auth;
  if (!a) return;
  const isEn = window.currentLang === "en";

  document.getElementById("authMachineIdText").textContent = a.machine_id || "--";
  const badgeBox = document.getElementById("authBackendBadge");
  if (a.backend_mode === "supabase") {
    badgeBox.innerHTML = `<span class="badge" style="background:rgba(16,185,129,0.2); color:#6ee7b7;">${escapeHtml(window.t("dyn_cloud_connected"))}</span>`;
  } else {
    badgeBox.innerHTML = `<span class="badge" style="background:rgba(139,92,246,0.22); color:#ddd6fe;">${escapeHtml(window.t("dyn_sandbox_mode"))} (<a href="/admin" target="_blank" style="color:#38bdf8;">/admin</a>)</span>`;
  }

  const loginSec = document.getElementById("authLoginSection");
  const profSec = document.getElementById("authProfileSection");

  if (!a.is_logged_in) {
    loginSec.style.display = "flex";
    profSec.style.display = "none";
    switchAuthLoginTab(_activeAuthLoginTab || (isEn ? "email" : "wechat"));

    document.getElementById("authMpNameText").textContent = a.wechat_mp_name || "冲浪分片助手公众号";
    document.getElementById("authMpKeywordText").textContent = a.wechat_reply_keyword || "登录";
    document.getElementById("btnSimulateMpCode").style.display =
      a.backend_mode === "local_sandbox" ? "inline-flex" : "none";

    const qrBox = document.getElementById("authQrBox");
    if (a.wechat_qr_image_url) {
      qrBox.innerHTML = `<img src="${escapeHtml(a.wechat_qr_image_url)}" style="width:120px;height:120px;border-radius:6px;object-fit:cover;" alt="QR" />`;
    } else {
      qrBox.innerHTML = `
        <div style="font-size:28px; margin-bottom:4px;">💬</div>
        <div style="font-size:11px; color:var(--text-muted); line-height:1.4;">
          ${a.backend_mode === "local_sandbox" ? "沙盒模式可点右侧<br/><strong style='color:#ddd6fe;'>模拟公众号取码</strong>" : "Configure QR in /admin"}
        </div>
      `;
    }
  } else {
    loginSec.style.display = "none";
    profSec.style.display = "flex";
    document.getElementById("authUserNickname").textContent = a.nickname || "Surfer";
    const vipBadge = document.getElementById("authVipBadge");
    if (a.is_vip) {
      vipBadge.style.background = "rgba(16,185,129,0.22)";
      vipBadge.style.color = "#34d399";
      vipBadge.textContent = window.t("dyn_vip_active", { days: a.vip_days_left });
    } else {
      vipBadge.style.background = "rgba(245,158,11,0.2)";
      vipBadge.style.color = "#fcd34d";
      vipBadge.textContent = window.t("dyn_vip_free");
    }
    document.getElementById("authVipExpireText").textContent =
      a.vip_expire_str && a.vip_expire_str !== "未开通" ? a.vip_expire_str : window.t("dyn_not_activated");
    document.getElementById("authAiCreditsText").textContent = String(a.ai_credits || 0);
    document.getElementById("authTrialLeftText").textContent = String(a.trial_exports_left ?? 0);
    const tipDefault = isEn
      ? "Enter a 16-char license key (CDKey) to unlock unlimited original exports & Google Drive / Dropbox batch packaging."
      : a.purchase_tip || "输入 16 位会员兑换码即可解锁无限原片导出与网盘一键打包";
    document.getElementById("authPurchaseTipText").innerHTML =
      `💡 ${escapeHtml(tipDefault)}` +
      (a.backend_mode === "local_sandbox"
        ? ` · <a href="/admin" target="_blank" style="color:#38bdf8;">/admin ➔</a>`
        : "");

    const devs = a.bound_devices || [];
    document.getElementById("authDeviceCountText").textContent = `${devs.length} / ${a.max_devices || 2}`;
    document.getElementById("authDevicesList").innerHTML = devs
      .map(
        (d) => `
          <div style="display:flex; justify-content:space-between; align-items:center; font-size:12px; padding:6px 9px; border-radius:6px; background:rgba(15,23,42,0.55); border:1px solid var(--border);">
            <div>
              <strong>${escapeHtml(d.device_name || d.machine_id)}</strong>
              ${d.is_current ? `<span class="badge" style="background:rgba(14,165,233,0.2); color:#38bdf8; margin-left:6px;">${escapeHtml(window.t("dyn_this_pc"))}</span>` : ""}
              <div style="font-size:11px; color:var(--text-muted);">ID: <code>${escapeHtml(d.machine_id)}</code> · ${escapeHtml(d.last_active_str || "")}</div>
            </div>
            <button class="btn btn-sm" onclick="unbindDevice('${escapeHtml(d.machine_id)}', ${Boolean(d.is_current)})">
              ${escapeHtml(d.is_current ? window.t("dyn_unbind_exit") : window.t("dyn_unbind_dev"))}
            </button>
          </div>
        `
      )
      .join("");
  }
}

async function requestEmailLoginCode() {
  const email = document.getElementById("authEmailInput").value.trim();
  if (!email || !email.includes("@")) {
    return showToast(window.currentLang === "en" ? "Please enter a valid email address" : "请输入有效的邮箱地址");
  }
  const btn = document.getElementById("btnSendEmailCode");
  btn.disabled = true;
  try {
    const res = await api("/api/auth/email/send-code", "POST", { email });
    if (res.sandbox_code) {
      document.getElementById("authEmailCodeInput").value = res.sandbox_code;
    }
    showToast(res.message || "Code sent!", 5200);
    let left = 60;
    clearInterval(_emailCountdownTimer);
    _emailCountdownTimer = setInterval(() => {
      left -= 1;
      if (left <= 0) {
        clearInterval(_emailCountdownTimer);
        btn.disabled = false;
        btn.textContent = window.t("btn_send_email_code");
      } else {
        btn.textContent = `${left}s`;
      }
    }, 1000);
  } catch (err) {
    btn.disabled = false;
    showToast(err.message, 4800);
  }
}

async function submitEmailCodeLogin() {
  const email = document.getElementById("authEmailInput").value.trim();
  const code = document.getElementById("authEmailCodeInput").value.trim();
  if (!email) return showToast(window.currentLang === "en" ? "Please enter your email" : "请先填写邮箱地址");
  if (!code) return showToast(window.currentLang === "en" ? "Please enter the verification code" : "请填写邮件验证码");
  try {
    const status = await api("/api/auth/email/login", "POST", { email, code });
    state.auth = status;
    document.getElementById("authEmailCodeInput").value = "";
    renderAuthTopbarBadge();
    renderAuthModalContent();
    showToast(
      window.currentLang === "en"
        ? `🎉 Signed in as ${status.nickname}! This PC is now bound.`
        : `🎉 邮箱验证登录成功，欢迎 ${status.nickname}！已自动绑定当前电脑`,
      4500
    );
  } catch (err) {
    showToast(err.message, 4800);
  }
}

async function simulateWeChatMpCode() {
  try {
    const res = await api("/api/auth/simulate-mp-code", "POST", {
      wechat_user_tag: "surf_photographer_01",
    });
    document.getElementById("authLoginCodeInput").value = res.code;
    showToast(res.mock_reply, 4500);
  } catch (err) {
    showToast(err.message, 4000);
  }
}

async function submitWeChatCodeLogin() {
  const code = document.getElementById("authLoginCodeInput").value.trim();
  if (!code) return showToast("请输入 6 位公众号动态登录验证码");
  try {
    const status = await api("/api/auth/login", "POST", { code });
    state.auth = status;
    document.getElementById("authLoginCodeInput").value = "";
    renderAuthTopbarBadge();
    renderAuthModalContent();
    showToast(`🎉 登录成功，欢迎 ${status.nickname}！已自动绑定当前电脑`);
  } catch (err) {
    showToast(err.message, 4500);
  }
}

async function submitRedeemCdkey() {
  const cdkey = document.getElementById("authCdkeyInput").value.trim();
  if (!cdkey) return showToast("请输入兑换码（如 SURF-XXXX-XXXX-XXXX）");
  try {
    const res = await api("/api/auth/redeem", "POST", { cdkey });
    state.auth = res;
    document.getElementById("authCdkeyInput").value = "";
    document.getElementById("authInterceptBanner").style.display = "none";
    renderAuthTopbarBadge();
    renderAuthModalContent();
    showToast(res.redeem_summary || "🎉 兑换码激活成功！", 5000);
  } catch (err) {
    showToast(err.message, 4500);
  }
}

async function unbindDevice(machineId, isCurrent) {
  const msg = isCurrent
    ? "确定解绑当前这台电脑并退出登录吗？（解绑后可在新电脑上登录）"
    : "确定将该旧设备从您的账号解绑吗？";
  if (!confirm(msg)) return;
  try {
    const status = await api("/api/auth/unbind-device", "POST", { machine_id: machineId });
    state.auth = status;
    renderAuthTopbarBadge();
    renderAuthModalContent();
    showToast("设备已解绑");
  } catch (err) {
    showToast(err.message, 4200);
  }
}

async function submitLogout() {
  const status = await api("/api/auth/logout", "POST");
  state.auth = status;
  renderAuthTopbarBadge();
  renderAuthModalContent();
  showToast("已退出当前账号");
}


// ==================== 本地离线 AI 模型选型与硬件加速 ====================

let _selectedModelProfileId = "fast_light";

async function openModelModal() {
  try {
    const ov = await api("/api/models/config");
    _selectedModelProfileId = ov.active_profile || "fast_light";
    renderModelModalContent(ov);
    openModal("modelModal");
  } catch (err) {
    showToast("加载模型配置失败: " + err.message);
  }
}

function renderModelModalContent(ov) {
  const hwBanner = document.getElementById("modelHwStatusBanner");
  const listEl = document.getElementById("modelProfilesList");
  const hwChk = document.getElementById("chkModelHwAccel");
  if (hwChk) hwChk.checked = Boolean(ov.use_hw_accel);
  const osnetChk = document.getElementById("chkEnableOsnetReid");
  if (osnetChk) osnetChk.checked = Boolean(ov.enable_osnet_reid);
  const osnetBadge = document.getElementById("osnetReadyBadge");
  const osnetBtn = document.getElementById("btnDownloadOsnet");
  if (osnetBadge) {
    osnetBadge.textContent = ov.osnet_ready ? "✅ 已就绪" : "☁️ 未下载";
    osnetBadge.style.background = ov.osnet_ready ? "rgba(16,185,129,0.2)" : "rgba(245,158,11,0.2)";
    osnetBadge.style.color = ov.osnet_ready ? "#34d399" : "#fbbf24";
  }
  if (osnetBtn) osnetBtn.style.display = ov.osnet_ready ? "none" : "inline-flex";

  if (hwBanner) {
    const provs = (ov.available_providers || []).join(" / ") || "CPUExecutionProvider";
    hwBanner.innerHTML = `
      <div>当前激活引擎：<strong>${escapeHtml(ov.active_profile)}</strong> ｜ 当前硬件后端：<code style="color:#34d399;">${escapeHtml(ov.active_provider || "CPUExecutionProvider")}</code></div>
      <div style="margin-top:4px; color:#94a3b8;">本机可用 ONNX 加速后端：${escapeHtml(provs)}</div>
    `;
  }

  if (listEl) {
    listEl.innerHTML = (ov.profiles || [])
      .map((p) => {
        const isSel = p.id === _selectedModelProfileId;
        const badge = p.ready
          ? `<span class="badge" style="background:rgba(16,185,129,0.2); color:#34d399;">✅ 已下载离线就绪</span>`
          : `<span class="badge badge-warn">☁️ 需首次下载 (${escapeHtml(p.size_label)})</span>`;
        return `
          <div onclick="selectModelProfileCard('${escapeHtml(p.id)}')" style="cursor:pointer; padding:12px 14px; border-radius:9px; border:2px solid ${isSel ? "#10b981" : "var(--border)"}; background:${isSel ? "rgba(16,185,129,0.09)" : "var(--bg-app)"};">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
              <div style="font-weight:700; font-size:14px;">
                <input type="radio" name="modelProfileRadio" ${isSel ? "checked" : ""} style="margin-right:6px;" />
                ${escapeHtml(p.name)}
              </div>
              <div style="display:flex; align-items:center; gap:6px;">
                <span class="badge" style="background:rgba(56,189,248,0.16); color:#7dd3fc;">${escapeHtml(p.license)}</span>
                ${badge}
              </div>
            </div>
            <div style="font-size:12px; color:#94a3b8; margin-top:6px; line-height:1.5;">${escapeHtml(p.desc)}</div>
            ${
              !p.ready
                ? `<div style="margin-top:8px;"><button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); downloadModelProfileNow('${escapeHtml(p.id)}')">⬇️ 立即下载该档位离线权重 (${escapeHtml(p.size_label)})</button></div>`
                : ""
            }
          </div>
        `;
      })
      .join("");
  }
}

function selectModelProfileCard(pid) {
  _selectedModelProfileId = pid;
  api("/api/models/config").then((ov) => renderModelModalContent(ov)).catch(() => {});
}

async function downloadModelProfileNow(pid) {
  try {
    const { job_id } = await api("/api/models/download", "POST", { profile_id: pid });
    const ov = await waitJob(job_id, `⬇️ 正在下载 ${pid} 离线 ONNX 模型权重...`);
    _selectedModelProfileId = pid;
    renderModelModalContent(ov);
    showToast("模型权重下载完成！现在可以点击「应用所选模型档位」启用", 4000);
  } catch (err) {
    showToast("下载模型失败: " + err.message, 4500);
  }
}

async function saveSelectedModelProfile() {
  const useHw = document.getElementById("chkModelHwAccel")?.checked ?? true;
  const enableOsnet = document.getElementById("chkEnableOsnetReid")?.checked ?? false;
  try {
    const ov = await api("/api/models/config", "PUT", {
      profile_id: _selectedModelProfileId,
      use_hw_accel: useHw,
      enable_osnet_reid: enableOsnet,
      reset_session_cache: true,
      session_id: state.sessionId || null,
    });
    closeModal("modelModal");
    if (enableOsnet && !ov.osnet_ready) {
      showToast("已开启 OSNet 人体 Re-ID，正在下载 ~1.5MB 权重...", 3000);
      await downloadModelProfileNow("osnet_reid");
    }
    if (!ov.ready) {
      showToast("已切换档位，正在自动下载缺失的离线模型权重...", 3200);
      await downloadModelProfileNow(_selectedModelProfileId);
    } else {
      showToast(`已切换至 ${ov.active_profile} 离线模型档位！重新点击「🚀 本地分拣」即可按新模型生效`, 4200);
    }
  } catch (err) {
    showToast("切换模型失败: " + err.message);
  }
}

// ==================== 两段式角色精细化核对台 & 俱乐部常驻教练库 ====================

async function openRoleVerifyModal(canCancelCluster = false) {
  if (!state.sessionId) return;
  const cancelBtn = document.getElementById("btnCancelClusterRun");
  if (cancelBtn) cancelBtn.style.display = canCancelCluster ? "inline-flex" : "none";
  await renderClubCoachesStrip();
  renderRoleVerifyGrid();
  openModal("roleVerifyModal");
}

async function renderClubCoachesStrip() {
  const strip = document.getElementById("clubCoachesStrip");
  if (!strip) return;
  try {
    const res = await api("/api/club-coaches");
    const coaches = res.coaches || [];
    if (!coaches.length) {
      strip.style.display = "none";
      return;
    }
    strip.style.display = "block";
    strip.innerHTML = `
      <div style="display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:8px;">
        <div><strong>🧢 门店常驻教练库 (${coaches.length}人)：</strong><span style="color:#94a3b8;">每次导新卡会自动载入并隔离以下教练</span></div>
      </div>
      <div style="display:flex; flex-wrap:wrap; gap:8px; margin-top:6px;">
        ${coaches
          .map(
            (c) => `
          <span style="display:inline-flex; align-items:center; gap:5px; background:rgba(245,158,11,0.14); border:1px solid rgba(245,158,11,0.35); border-radius:20px; padding:3px 9px; font-size:12px;">
            ${c.avatar_url ? `<img src="${escapeHtml(c.avatar_url)}" style="width:20px; height:20px; border-radius:50%; object-fit:cover;" />` : "🧢"}
            <span>${escapeHtml(c.name)}</span>
            <button onclick="deleteClubCoachById(${c.id})" title="从常驻教练库移除" style="background:none; border:none; color:#fca5a5; cursor:pointer; font-size:12px;">×</button>
          </span>`
          )
          .join("")}
      </div>
    `;
  } catch (_) {
    strip.style.display = "none";
  }
}

async function deleteClubCoachById(coachId) {
  try {
    await api(`/api/club-coaches/${coachId}`, "DELETE");
    await renderClubCoachesStrip();
    showToast("已从常驻教练库移除");
  } catch (err) {
    showToast(err.message);
  }
}

async function importClubCoachesNow() {
  if (!state.sessionId) return;
  try {
    const res = await api(`/api/sessions/${state.sessionId}/import-club-coaches`, "POST");
    await loadSession(state.sessionId, true);
    renderRoleVerifyGrid();
    showToast(res.added > 0 ? `已载入 ${res.added} 位常驻教练！` : "常驻教练库中的教练已在当前批次中（或教练库为空）");
  } catch (err) {
    showToast(err.message);
  }
}

async function runAutoGroupClassesNow() {
  if (!state.sessionId) return;
  try {
    const res = await api(`/api/sessions/${state.sessionId}/auto-group-classes`, "POST");
    await loadSession(state.sessionId, true);
    renderRoleVerifyGrid();
    if (res.classes_created > 0) {
      showToast(
        `🪄 已自动初步分为 ${res.classes_created} 个课堂（共归班 ${res.students_assigned} 位学员，可点撤销回退）`,
        4000
      );
    } else {
      showToast("当前暂无可分班的人物记录", 3200);
    }
  } catch (err) {
    showToast("自动分班失败: " + err.message, 4000);
  }
}

function _renderSingleVerifyCardHtml(s, clsOpts, boardOpts) {
  const refs = (s.references || []).slice(0, 6);
  const refHtml = refs.length
    ? refs
        .map(
          (r) => `
        <div style="position:relative; width:42px; height:42px; border-radius:5px; overflow:hidden; border:1px solid var(--border); background:#0f172a; cursor:pointer;" onclick="openAvatarZoomModal(${s.id})" title="点击放大看全身原图">
          ${r.thumb_url ? `<img src="${escapeHtml(r.thumb_url)}" style="width:100%; height:100%; object-fit:cover;" />` : `<span style="font-size:10px; color:#64748b;">特征</span>`}
          <button onclick="event.stopPropagation(); deleteStudentRefAnchor(${s.id}, '${escapeHtml(r.id)}', false)" title="剔除此参考图" style="position:absolute; top:0; right:0; width:14px; height:14px; border:none; background:rgba(239,68,68,0.88); color:#fff; font-size:9px; cursor:pointer; line-height:1;">×</button>
        </div>`
        )
        .join("")
    : `<span style="font-size:11px; color:#64748b;">无参考图</span>`;

  const timeBadge = s.active_time_span
    ? `<span style="font-size:10.5px; color:#94a3b8; white-space:nowrap;" title="该人物在卡内的出镜时间段">🕒 ${escapeHtml(s.active_time_span)}</span>`
    : "";

  return `
    <div style="background:var(--bg-app); border:1px solid ${s.is_staff ? "rgba(245,158,11,0.55)" : "var(--border)"}; border-radius:9px; padding:10px; display:flex; flex-direction:column; gap:8px;">
      <div style="display:flex; gap:10px; align-items:center;">
        <img src="${escapeHtml(s.avatar_url || s.best_photo_url || "")}" onclick="openAvatarZoomModal(${s.id})" title="点击放大查看全身原图" style="width:52px; height:52px; border-radius:8px; object-fit:cover; background:#1e293b; cursor:pointer; flex-shrink:0;" />
        <div style="flex:1; min-width:0; display:flex; flex-direction:column; gap:5px;">
          <div style="display:flex; align-items:center; gap:6px;">
            <input class="input" style="padding:4px 7px; font-size:13px; font-weight:700; flex:1; min-width:0;" value="${escapeHtml(s.name)}" onchange="quickUpdateVerifyStudent(${s.id}, {name: this.value})" />
            ${timeBadge}
          </div>
          <div style="display:flex; gap:5px;">
            <select class="select" style="padding:3px 5px; font-size:11.5px; flex:1;" onchange="quickUpdateVerifyStudent(${s.id}, {class_id: this.value ? Number(this.value) : null})">
              ${clsOpts.replace(`value="${s.class_id || ""}"`, `value="${s.class_id || ""}" selected`)}
            </select>
            <select class="select" style="padding:3px 5px; font-size:11.5px; width:96px; flex-shrink:0;" onchange="quickUpdateVerifyStudent(${s.id}, {board_color: this.value})">
              ${boardOpts.replace(`value="${s.board_color || ""}"`, `value="${s.board_color || ""}" selected`)}
            </select>
          </div>
        </div>
      </div>

      <div style="display:flex; flex-wrap:wrap; gap:5px; align-items:center;">
        ${refHtml}
      </div>

      <div style="display:flex; justify-content:space-between; align-items:center; border-top:1px solid var(--border); padding-top:7px; gap:6px; flex-wrap:wrap;">
        <label style="display:inline-flex; align-items:center; gap:4px; font-size:12px; color:${s.is_staff ? "#fde68a" : "#cbd5e1"}; cursor:pointer;">
          <input type="checkbox" ${s.is_staff ? "checked" : ""} onchange="quickUpdateVerifyStudent(${s.id}, {is_staff: this.checked})" />
          🧢 教练
        </label>
        <div style="display:flex; gap:5px;">
          <button class="btn btn-sm" style="padding:2px 7px; font-size:11px; border-color:#f59e0b; color:#fde68a;" onclick="saveVerifyStudentAsClubCoach(${s.id})" title="存为常驻教练，以后导卡自动识别">存常驻</button>
          <button class="btn btn-sm" style="padding:2px 7px; font-size:11px; color:#fca5a5;" onclick="deleteVerifyNoiseStudent(${s.id}, '${escapeHtml(s.name)}')" title="删除该人物">删除</button>
        </div>
      </div>
    </div>
  `;
}

function renderRoleVerifyGrid() {
  const grid = document.getElementById("roleVerifyGrid");
  if (!grid) return;
  if (!state.students.length) {
    grid.innerHTML = `<div style="text-align:center; padding:30px; color:#94a3b8;">当前还没有角色，请先点击「✨ 认人」或在左侧添加学员。</div>`;
    return;
  }

  const clsOpts = buildClassSelectOptionsHtml("未分班");
  const boardOpts = buildBoardColorOptionsHtml("自动识板色");

  if (!state.classes.length) {
    const sortedAll = [...state.students].sort((a, b) => Number(Boolean(b.is_staff)) - Number(Boolean(a.is_staff)));
    grid.innerHTML = `<div class="rv-cards-grid">${sortedAll
      .map((s) => _renderSingleVerifyCardHtml(s, clsOpts, boardOpts))
      .join("")}</div>`;
    return;
  }

  const byClass = new Map();
  for (const c of state.classes) byClass.set(c.id, []);
  const unassigned = [];
  for (const s of state.students) {
    if (s.class_id && byClass.has(s.class_id)) {
      byClass.get(s.class_id).push(s);
    } else {
      unassigned.push(s);
    }
  }

  let sectionsHtml = "";
  for (const c of state.classes) {
    const members = (byClass.get(c.id) || []).sort(
      (a, b) => Number(Boolean(b.is_staff)) - Number(Boolean(a.is_staff))
    );
    const titleParts = [c.time_slot, c.coach_name ? `🧢 ${c.coach_name}` : "", c.name].filter(Boolean);
    const headerTitle = titleParts.join(" · ");
    sectionsHtml += `
      <div class="rv-class-section" style="border-left:3px solid ${escapeHtml(c.color || "#0ea5e9")};">
        <div class="rv-class-header">
          <div style="display:flex; align-items:center; gap:7px; min-width:0;">
            <span class="class-dot" style="background:${escapeHtml(c.color || "#0ea5e9")};"></span>
            <strong style="color:#f1f5f9;">${escapeHtml(headerTitle)}</strong>
            <span class="badge">${members.length}人</span>
          </div>
          <button class="btn btn-sm" style="padding:2px 8px; font-size:11px;" onclick="openClassModal(${c.id})" title="修改课堂名称、时间段或教练">✎ 编辑课堂</button>
        </div>
        ${
          members.length
            ? `<div class="rv-cards-grid">${members
                .map((s) => _renderSingleVerifyCardHtml(s, clsOpts, boardOpts))
                .join("")}</div>`
            : `<div style="font-size:11.5px; color:#64748b; padding:4px 6px;">该课堂暂无人物（可在下方卡片下拉框选入此课堂）</div>`
        }
      </div>
    `;
  }

  if (unassigned.length > 0) {
    const allStaff = unassigned.every((x) => Boolean(x.is_staff));
    const uTitle = allStaff ? "🧢 跨场次 / 未归班教练" : "未分班人物";
    const sortedU = [...unassigned].sort(
      (a, b) => Number(Boolean(b.is_staff)) - Number(Boolean(a.is_staff))
    );
    sectionsHtml += `
      <div class="rv-class-section" style="border-left:3px solid #64748b;">
        <div class="rv-class-header">
          <div style="display:flex; align-items:center; gap:7px;">
            <span class="class-dot" style="background:#64748b;"></span>
            <strong style="color:#cbd5e1;">${uTitle}</strong>
            <span class="badge">${sortedU.length}人</span>
          </div>
        </div>
        <div class="rv-cards-grid">
          ${sortedU.map((s) => _renderSingleVerifyCardHtml(s, clsOpts, boardOpts)).join("")}
        </div>
      </div>
    `;
  }

  grid.innerHTML = sectionsHtml;
}

async function quickUpdateVerifyStudent(studentId, patch) {
  try {
    await api(`/api/students/${studentId}`, "PUT", patch);
    await loadSession(state.sessionId, true);
    renderRoleVerifyGrid();
  } catch (err) {
    showToast("更新角色失败: " + err.message);
  }
}

async function saveVerifyStudentAsClubCoach(studentId) {
  try {
    const res = await api(`/api/club-coaches/from-student/${studentId}`, "POST");
    await loadSession(state.sessionId, true);
    await renderClubCoachesStrip();
    renderRoleVerifyGrid();
    showToast(`已将 [${res.coach.name}] 存入门店常驻教练库！`);
  } catch (err) {
    showToast(err.message);
  }
}

async function deleteVerifyNoiseStudent(studentId, name) {
  if (!confirm(`确定删除角色「${name}」（比如海面路人或误检）吗？`)) return;
  try {
    await api(`/api/students/${studentId}`, "DELETE");
    await loadSession(state.sessionId, true);
    renderRoleVerifyGrid();
    showToast(`已移除角色 [${name}]`);
  } catch (err) {
    showToast(err.message);
  }
}

async function confirmRolesAndClassify() {
  _pendingClusterCanCancel = false;
  closeModal("roleVerifyModal");
  await runAutoClassify();
}


// ==================== 摄影师端左侧 · 门店常驻教练库弹窗 ====================

async function openClubCoachesModal() {
  try {
    const res = await api("/api/club-coaches");
    const coaches = res.coaches || [];
    const badge = document.getElementById("cntClubCoaches");
    if (badge) badge.textContent = coaches.length ? `${coaches.length}人` : "管理";

    const addRow = document.getElementById("addCoachFromSessionRow");
    const syncBtn = document.getElementById("btnSyncCoachesToSession");
    const sel = document.getElementById("pickSessionCoachSelect");
    if (state.sessionId && state.students.length > 0 && addRow && sel) {
      addRow.style.display = "flex";
      if (syncBtn) syncBtn.style.display = coaches.length > 0 ? "inline-flex" : "none";
      sel.innerHTML = state.students
        .map((s) => `<option value="${s.id}">${escapeHtml(s.name)}${s.is_staff ? " (已标教练)" : ""}</option>`)
        .join("");
    } else {
      if (addRow) addRow.style.display = "none";
      if (syncBtn) syncBtn.style.display = "none";
    }

    const listEl = document.getElementById("clubCoachesModalList");
    if (listEl) {
      if (!coaches.length) {
        listEl.innerHTML = `<div style="text-align:center; padding:22px 12px; color:#94a3b8; font-size:12.5px;">暂未保存常驻教练。<br/>导入照片识别出人物后，可在此处或「角色核对台」一键将教练加入常驻库。</div>`;
      } else {
        listEl.innerHTML = coaches
          .map(
            (c) => `
            <div style="display:flex; justify-content:space-between; align-items:center; padding:8px 10px; background:var(--bg-app); border:1px solid var(--border); border-radius:8px;">
              <div style="display:flex; align-items:center; gap:10px;">
                ${c.avatar_url ? `<img src="${escapeHtml(c.avatar_url)}" style="width:40px; height:40px; border-radius:7px; object-fit:cover;" />` : `<div style="width:40px; height:40px; border-radius:7px; background:#1e293b; display:flex; align-items:center; justify-content:center;">🧢</div>`}
                <div>
                  <div style="font-weight:700; font-size:13px;">${escapeHtml(c.name)}</div>
                  <div style="font-size:11px; color:#94a3b8;">人脸特征 ×${c.face_count} · 导新卡自动识别</div>
                </div>
              </div>
              <button class="btn btn-sm" style="color:#fca5a5;" onclick="removeCoachInModal(${c.id})">移除</button>
            </div>`
          )
          .join("");
      }
    }
    openModal("clubCoachesModal");
  } catch (err) {
    showToast("读取常驻教练库失败: " + err.message);
  }
}

async function addSelectedSessionStudentToCoaches() {
  const sid = Number(document.getElementById("pickSessionCoachSelect")?.value || 0);
  if (!sid) return;
  try {
    const res = await api(`/api/club-coaches/from-student/${sid}`, "POST");
    await loadSession(state.sessionId, true);
    await openClubCoachesModal();
    showToast(`已将 [${res.coach.name}] 存入门店常驻教练库！`);
  } catch (err) {
    showToast(err.message);
  }
}

async function removeCoachInModal(coachId) {
  try {
    await api(`/api/club-coaches/${coachId}`, "DELETE");
    await openClubCoachesModal();
    showToast("已从常驻教练库移除");
  } catch (err) {
    showToast(err.message);
  }
}
