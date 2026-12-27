/* SurfSnap Sorter - 中英双语国际化引擎 (Domestic China & Global Overseas Dual-Market Support) */

const SURFSNAP_I18N = {
  zh: {
    page_title: "冲浪课程智能人像分片助手 - SurfSnap Sorter",
    brand_title: "冲浪课程智能分片助手",
    brand_sub: "SurfSnap Sorter",
    btn_import: "📂 导入照片",
    btn_cluster: "✨ 重新发现人物",
    btn_classify: "🚀 本地分拣",
    btn_cloud_ai: "☁️ 云端AI",
    btn_export: "📦 导出照片",
    btn_lang_toggle: "🌐 EN",
    nav_all: "📷 全部照片",
    nav_review: "⚠️ 待核对",
    nav_unassigned: "❓ 未归类",
    nav_quota: "📉 少片预警",
    badge_all_met: "全部达标",
    sidebar_roster_title: "课堂与学员",
    btn_merge_dup: "🔀 合并同人",
    btn_add_class: "+ 课堂",
    btn_add_student: "+ 学员",
    chk_group_burst: "按连拍组显示",
    btn_undo: "↩️ 撤销",
    lbl_burst_gap: "连拍间隔(秒):",
    btn_regroup: "重新分组",
    btn_confirm_review: "✅ 一键确认当前待核对照片",
    batch_drag_hint: "拖到左侧人物即可归类",
    btn_pick_student: "👤 选择归属学员 ▾",
    btn_select_all: "全选",
    btn_clear_sel: "取消选择",
    empty_welcome: "3 步完成整卡照片自动分人",
    empty_sub: "支持索尼、佳能、尼康、富士等主流相机存储卡与本地照片文件夹，离线快速分类",
    empty_s1_t: "① 选择照片并自动认人",
    empty_s1_p: "选择相机卡或文件夹后自动发现本场人物，并在核对台标好教练与学员。",
    empty_s2_t: "② 一键自动分类",
    empty_s2_p: "确认人物后自动归类整卡照片，少数待核对照片直接拖拽微调。",
    empty_s3_t: "③ 按文件夹导出",
    empty_s3_p: "按“教练课堂 / 学员姓名”原样整理好，直接同步网盘发给学员。",
    empty_cta: "📂 选择相机卡或照片文件夹开始",

    // 导入弹窗
    scan_modal_title: "📂 导入照片",
    scan_detected_drives: "检测到的存储卡 / 快捷目录：",
    scan_source_lbl: "照片源目录",
    scan_source_ph: "选择相机 DCIM 目录或本地照片文件夹",
    btn_browse: "浏览...",
    scan_scene_lbl: "拍摄场景模式：",
    scan_target_lbl: "单人达标线(张)：",
    scan_date_lbl: "按拍摄日期筛选",
    scan_gap_lbl: "连拍间隔 (秒)：",
    scan_name_lbl: "批次备注名称：",
    scan_name_ph: "可选，例如：上午场跟拍",
    btn_cancel: "取消",
    btn_start_scan: "开始导入",

    // 导出弹窗
    export_modal_title: "📦 导出照片",
    export_cloud_dirs_lbl: "本机网盘同步目录：",
    export_root_lbl: "导出目标目录：",
    export_root_ph: "选择网盘同步目录或本地文件夹",
    export_fmt_lbl: "导出文件格式：",
    export_fmt_both: "原样拷贝（默认：卡里是什么文件就导出什么）",
    export_fmt_jpg: "按需转 JPG（纯 RAW 自动转高清 JPG）",
    export_fmt_raw: "仅导出 RAW 原片",
    export_resize_lbl: "图片尺寸限制：",
    export_resize_0: "保持原图完整分辨率",
    export_resize_3000: "长边限制 3000px 高清（上传更快）",
    export_resize_2048: "长边限制 2048px 轻享版",
    export_chk_review: "包含待核对照片",
    export_chk_staff: "单独生成教练文件夹",
    export_chk_zip: "同时生成个人 .zip 压缩包",
    export_chk_unassigned: "导出未归类照片",
    btn_close: "关闭",
    btn_start_export: "开始打包导出",

    // 少片预警弹窗
    quota_modal_title: "📊 学员出片均衡度 & 中场少片补拍预警",
    quota_target_lbl: "🎯 单人出片达标线：",
    quota_unit_photos: "张",
    btn_save_quota: "更新达标线",
    btn_copy_shortfall: "📋 复制补拍名单发微信/群聊",

    // 登录与兑换码激活弹窗
    auth_modal_title: "💎 摄影师账号登录 & 会员兑换码激活",
    auth_machine_lbl: "本机硬件码：",
    auth_tab_wechat: "💬 微信公众号登录（国内推荐）",
    auth_tab_email: "✉️ 邮箱验证码登录（海外 / 通用）",
    auth_email_title: "✉️ 免微信 · 全球通用邮箱验证码登录",
    auth_email_desc: "输入您的常用邮箱获取动态验证码（若收到的是确认链接邮件，也可直接把邮件里的链接粘贴到验证码框完成登录）。",
    auth_email_ph: "输入邮箱地址，例如 surfer@club.com",
    btn_send_email_code: "发送验证码",
    auth_email_code_ph: "输入邮件验证码（或粘贴确认链接）",
    btn_verify_login: "立即验证登录",
    auth_vip_exp_lbl: "会员有效期至：",
    auth_ai_credits_lbl: "云端 AI 额度：",
    auth_trial_left_lbl: "免费试用导出剩：",
    btn_refresh_online: "🔄 联网刷新",
    btn_logout: "退出账号",
    auth_cdkey_title: "🎟️ 输入兑换码 (CDKey) 激活会员时长 / 充值 AI 点数",
    auth_cdkey_ph: "例如：SURF-8K3M-9P2X-Q7W4",
    btn_redeem_now: "✨ 立即兑换激活",
    auth_devices_title: "💻 已绑定设备",

    // 动态 JS 文案
    dyn_no_session_opt: "-- 请先导入相机卡或照片目录 --",
    dyn_no_sd_card: "暂未检测到插入的相机 SD 卡，可直接点击下方“浏览...”选择电脑上的照片目录",
    dyn_login_btn_vip: "👑 会员 ({days}天)",
    dyn_login_btn_logged: "👤 已登录 · 激活会员 (试用剩{left}张)",
    dyn_login_btn_guest: "👤 登录 / 激活 (试用剩{left}张)",
    dyn_intercept_prefix: "🔒 导出需要激活会员：",
    dyn_cloud_connected: "☁️ 云端正式认证已连接",
    dyn_sandbox_mode: "🧪 本地沙盒仿真模式",
    dyn_vip_active: "👑 专业版会员 (剩余 {days} 天)",
    dyn_vip_free: "免费体验版",
    dyn_not_activated: "未开通",
    dyn_this_pc: "本机",
    dyn_unbind_exit: "解绑并退出",
    dyn_unbind_dev: "解绑该设备",
    dyn_unassigned_class: "未分班学员",
    dyn_burst_title: "🌊 连拍 #{id}",
    dyn_photos_unit: "{n}张",
    dyn_selected_cnt: "已选 {n} 张",
    dyn_whole_burst_assign: "整组改归属 ▾",
    dyn_export_done_title: "✅ 导出完成！共整理 {students} 位学员，输出 {files} 个文件",
    dyn_export_dir_lbl: "📁 输出位置：",
    dyn_export_tpl_zh: "📋 已自动生成：《分发清单与核对表.csv》与《百度网盘分享与微信群发模板.txt》",
    dyn_export_open_btn: "📂 立即打开导出文件夹",
    dyn_low_badge: "⚠️ {n}人少片",
    dyn_all_met_badge: "✓ 全员满{n}张",
  },

  en: {
    page_title: "SurfSnap Sorter - AI Surf Lesson Photo Sorter",
    brand_title: "SurfSnap Sorter",
    brand_sub: "Offline CPU Fast · Multi-Coach Surf Photo Sorter",
    btn_import: "📂 Import SD / Folder",
    btn_cluster: "✨ Auto Discover Surfers",
    btn_classify: "🚀 Local AI Sort",
    btn_cloud_ai: "☁️ Cloud AI",
    btn_export: "📦 Export & Share",
    btn_lang_toggle: "🌐 中文",
    nav_all: "📷 All Photos",
    nav_review: "⚠️ Needs Review (Board/Wetsuit/Side)",
    nav_unassigned: "❓ Unassigned (Drop here to clear)",
    nav_quota: "📉 Low-Photo Reshoot Alert",
    badge_all_met: "All Met",
    sidebar_roster_title: "Classes & Surfers",
    btn_merge_dup: "🔀 Merge Same",
    btn_add_class: "+ Class",
    btn_add_student: "+ Surfer",
    chk_group_burst: "Group by Wave Burst",
    btn_undo: "↩️ Undo",
    lbl_burst_gap: "Burst Gap (s):",
    btn_regroup: "Regroup",
    btn_confirm_review: "✅ Confirm All Review Photos",
    batch_drag_hint: "Drag selected photos onto a surfer on the left (Hold Alt while dragging for multi-surfer group shot)",
    btn_pick_student: "👤 Assign Surfers ▾",
    btn_select_all: "Select All",
    btn_clear_sel: "Clear",
    empty_welcome: "Sort a Full Camera Card in 3 Simple Steps",
    empty_sub: "Works offline with Sony, Canon, Nikon, Fujifilm SD cards and local photo folders",
    empty_s1_t: "① Import & Auto-Discover",
    empty_s1_p: "Choose a camera card or folder to automatically discover people and mark coaches.",
    empty_s2_t: "② 1-Click Auto-Sort",
    empty_s2_p: "Confirm your roster to sort the whole card, then drag to fine-tune if needed.",
    empty_s3_t: "③ Export by Folder",
    empty_s3_p: "Export original files organized by Coach / Surfer straight to Drive or disk.",
    empty_cta: "📂 Select Camera Card or Photo Folder",

    // Import Modal
    scan_modal_title: "📂 Import Camera SD Card / Photo Folder",
    scan_detected_drives: "Detected Camera SD Cards / DCIM Drives (click to select):",
    scan_source_lbl: "Source Photo Directory (Sony / Canon / Nikon / Fuji SD card or local folder):",
    scan_source_ph: "e.g. E:\\DCIM\\100MSDCF or D:\\Today_Surf_Shoot",
    btn_browse: "Browse...",
    scan_scene_lbl: "Shooting Scene Profile (adapts equipment & background filtering):",
    scan_target_lbl: "Target Photos / Surfer:",
    scan_date_lbl: "Filter by Shoot Date (leave empty to import all):",
    scan_gap_lbl: "Wave Burst Gap (sec):",
    scan_name_lbl: "Session Label (optional):",
    scan_name_ph: "e.g. Morning Reef Session",
    btn_cancel: "Cancel",
    btn_start_scan: "Start Fast Scan",

    // Export Modal
    export_modal_title: "📦 Export Packages by Coach & Surfer (Google Drive / Dropbox / Baidu)",
    export_cloud_dirs_lbl: "Detected Cloud Drive Sync Folders (Google Drive / Dropbox / OneDrive / Local):",
    export_root_lbl: "Export Destination Root Folder:",
    export_root_ph: "Choose Google Drive / Dropbox sync folder or local disk",
    export_fmt_lbl: "RAW / JPEG Output Format:",
    export_fmt_both: "Keep Original Files (Default: copy exact JPG / RAW + .xmp as-is)",
    export_fmt_jpg: "Convert to JPEG (auto-convert RAW-only shots to HD JPEG for mobile)",
    export_fmt_raw: "RAW Only (for Lightroom / Capture One editing, includes .xmp)",
    export_resize_lbl: "Fast Cloud Upload Optimization (optional):",
    export_resize_0: "Original Full Resolution (no resize)",
    export_resize_3000: "Max 3000px HD (~70% smaller size, crisp on phones & fast Google Drive upload)",
    export_resize_2048: "Max 2048px Web/Social (ultra-fast WhatsApp / mobile sharing)",
    export_chk_review: "Include 'Needs Review (Back/Board/Wetsuit)' photos (recommended so great wave shots aren't missed)",
    export_chk_staff: "Also export separate folders for Coaches / Staff (off by default: coach+surfer co-shots already go to the surfer)",
    export_chk_zip: "Also create an individual .zip archive per surfer",
    export_chk_unassigned: "Export unassigned photos into 00_Unassigned_Photos for manual check",
    btn_close: "Close",
    btn_start_export: "Start Export",

    // Quota Modal
    quota_modal_title: "📊 Surfer Photo Quota & Mid-Session Reshoot Alert",
    quota_target_lbl: "🎯 Min Target / Surfer:",
    quota_unit_photos: "photos",
    btn_save_quota: "Update Target",
    btn_copy_shortfall: "📋 Copy Reshoot List for WhatsApp",

    // Auth & CDKey Modal
    auth_modal_title: "💎 Photographer Sign In & License Key Activation",
    auth_machine_lbl: "Device Hardware ID:",
    auth_tab_wechat: "💬 WeChat Official Account (CN)",
    auth_tab_email: "✉️ Email Verification Code (Global)",
    auth_email_title: "✉️ Passwordless Email Verification Sign In",
    auth_email_desc: "Enter your email to receive a login code (if your email arrives as a confirmation link, you can also paste that link directly into the code box).",
    auth_email_ph: "Enter your email, e.g. photographer@surfclub.com",
    btn_send_email_code: "Send Code",
    auth_email_code_ph: "Enter code from email (or paste magic link)",
    btn_verify_login: "Verify & Sign In",
    auth_vip_exp_lbl: "VIP Valid Until:",
    auth_ai_credits_lbl: "Cloud AI Credits:",
    auth_trial_left_lbl: "Free Trial Exports Left:",
    btn_refresh_online: "🔄 Sync Status",
    btn_logout: "Sign Out",
    auth_cdkey_title: "🎟️ Redeem License Key (CDKey) for VIP Membership / AI Credits",
    auth_cdkey_ph: "e.g. SURF-8K3M-9P2X-Q7W4",
    btn_redeem_now: "✨ Activate Key",
    auth_devices_title: "💻 Bound Computers (Supports 7-Day Beach Offline Export)",

    // Dynamic JS strings
    dyn_no_session_opt: "-- Import an SD card or photo folder first --",
    dyn_no_sd_card: "No removable camera SD card detected yet. Click 'Browse...' below to select any photo folder.",
    dyn_login_btn_vip: "👑 VIP ({days}d)",
    dyn_login_btn_logged: "👤 Signed In · Activate ({left} free left)",
    dyn_login_btn_guest: "👤 Sign In / Activate ({left} free left)",
    dyn_intercept_prefix: "🔒 VIP License Required to Export: ",
    dyn_cloud_connected: "☁️ Cloud License Server Connected",
    dyn_sandbox_mode: "🧪 Local Sandbox Mode",
    dyn_vip_active: "👑 Pro VIP ({days} days left)",
    dyn_vip_free: "Free Trial",
    dyn_not_activated: "Inactive",
    dyn_this_pc: "This PC",
    dyn_unbind_exit: "Unbind & Sign Out",
    dyn_unbind_dev: "Unbind PC",
    dyn_unassigned_class: "Unassigned Surfers",
    dyn_burst_title: "🌊 Burst #{id}",
    dyn_photos_unit: "{n} photos",
    dyn_selected_cnt: "{n} selected",
    dyn_whole_burst_assign: "Assign Burst ▾",
    dyn_export_done_title: "✅ Export Complete! {students} surfers packaged ({files} files written)",
    dyn_export_dir_lbl: "📁 Output Folder: ",
    dyn_export_tpl_zh: "📋 Generated: Delivery_Manifest.csv & WhatsApp_and_Drive_Delivery_Template.txt",
    dyn_export_open_btn: "📂 Open Export Folder",
    dyn_low_badge: "⚠️ {n} low",
    dyn_all_met_badge: "✓ All ≥{n}",
  },
};

function detectInitialLang() {
  const saved = localStorage.getItem("surfsnap_lang");
  if (saved === "zh" || saved === "en") return saved;
  const nav = (navigator.language || navigator.userLanguage || "zh").toLowerCase();
  return nav.startsWith("zh") ? "zh" : "en";
}

window.currentLang = detectInitialLang();

window.t = function (key, vars = null) {
  const dict = SURFSNAP_I18N[window.currentLang] || SURFSNAP_I18N.zh;
  let str = dict[key] !== undefined ? dict[key] : (SURFSNAP_I18N.zh[key] || key);
  if (vars) {
    for (const [k, v] of Object.entries(vars)) {
      str = str.replace(new RegExp(`\\{${k}\\}`, "g"), String(v));
    }
  }
  return str;
};

window.applyStaticI18n = function () {
  document.documentElement.lang = window.currentLang === "en" ? "en" : "zh-CN";
  document.title = window.t("page_title");
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const k = el.getAttribute("data-i18n");
    if (k) el.textContent = window.t(k);
  });
  document.querySelectorAll("[data-i18n-ph]").forEach((el) => {
    const k = el.getAttribute("data-i18n-ph");
    if (k) el.setAttribute("placeholder", window.t(k));
  });
};
