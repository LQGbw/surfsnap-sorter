"""FastAPI 本地服务后端：提供存储卡探测、异步扫描/AI识别进度、多人合照框选建档、拖拽分拣与百度网盘导出接口。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.ai_engine import (
    BOARD_COLOR_PRESETS,
    analyze_single_photo,
    auto_assign_preliminary_classes,
    auto_classify_session,
    auto_cluster_unknown_faces,
    bind_anchor_photo_to_student,
    check_models_ready,
    ensure_profile_models,
    get_models_overview,
    learn_reference_image_bytes_for_student,
    save_model_config,
)
from app.auth_service import (
    admin_generate_cdkeys,
    admin_get_dashboard,
    check_and_consume_export_quota,
    get_client_auth_status,
    init_auth_sandbox_tables,
    login_with_email_code,
    login_with_wechat_code,
    logout_current_user,
    redeem_cdkey_for_current_user,
    save_auth_backend_config,
    send_email_login_code,
    simulate_wechat_mp_login_code,
    unbind_user_device,
)
from app.benchmark import (
    create_benchmark_from_folder,
    create_benchmark_from_session,
    init_benchmark_tables,
    list_benchmarks_and_runs,
    run_benchmark_round,
    run_parameter_sweep,
)
from app.cloud_ai import (
    get_public_cloud_config,
    run_cloud_vision_enhance,
    save_cloud_config,
    test_cloud_connection,
)
from app.database import (
    append_student_embeddings,
    clear_student_auto_learned_refs,
    delete_club_coach,
    get_conn,
    get_undo_info,
    import_club_coaches_into_session,
    init_db,
    list_club_coaches,
    list_student_references,
    remove_student_reference,
    restore_last_undo,
    save_student_to_club_coaches,
    save_undo_snapshot,
    upsert_photo_tag,
)
from app.exporter import detect_baidu_netdisk_dirs, export_session_packages
from app.paths import AVATARS_DIR, STATIC_DIR, THUMBS_DIR, ensure_runtime_dirs
from app.scenes import get_scene_profile, infer_is_staff_by_name, list_scene_profiles
from app.sd_scanner import HEIF_SUPPORTED, list_camera_drives, regroup_bursts, scan_folder_into_session

ensure_runtime_dirs()
init_db()
init_benchmark_tables()

app = FastAPI(title="冲浪课程智能人像分片助手", version="1.0.0")

# 挂载缩略图、头像与前端静态资源
app.mount("/thumbs", StaticFiles(directory=str(THUMBS_DIR)), name="thumbs")
app.mount("/avatars", StaticFiles(directory=str(AVATARS_DIR)), name="avatars")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_JOBS_LOCK = threading.RLock()
_JOBS: dict[str, dict[str, Any]] = {}


def create_bg_job(job_type: str, title: str, target_fn: Any) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "id": job_id,
            "type": job_type,
            "title": title,
            "status": "running",
            "current": 0,
            "total": 100,
            "percent": 0,
            "message": "准备开始...",
            "result": None,
            "error": None,
            "started_at": time.time(),
        }

    def update_progress(cur: int, tot: int, msg: str) -> None:
        pct = int(round((cur / max(1, tot)) * 100))
        with _JOBS_LOCK:
            if job_id in _JOBS:
                _JOBS[job_id].update(
                    {
                        "current": cur,
                        "total": tot,
                        "percent": min(99, max(0, pct)),
                        "message": msg,
                    }
                )

    def runner() -> None:
        try:
            res = target_fn(update_progress)
            with _JOBS_LOCK:
                _JOBS[job_id].update(
                    {
                        "status": "done",
                        "percent": 100,
                        "message": "处理完成",
                        "result": res,
                    }
                )
        except Exception as exc:
            with _JOBS_LOCK:
                _JOBS[job_id].update(
                    {
                        "status": "error",
                        "message": str(exc),
                        "error": str(exc),
                    }
                )

    t = threading.Thread(target=runner, daemon=True)
    t.start()
    return job_id


# ==================== Pydantic 请求模型 ====================


class ScanRequest(BaseModel):
    source_dir: str
    session_name: str = ""
    date_filter: str = ""
    burst_gap_sec: float = 2.5
    scene_type: str = "surf"
    min_target_photos: int = 15


class SessionSettingsUpdateRequest(BaseModel):
    scene_type: str | None = None
    min_target_photos: int | None = None


class BurstGapRequest(BaseModel):
    burst_gap_sec: float


class ClassCreateRequest(BaseModel):
    name: str
    coach_name: str = ""
    time_slot: str = ""
    color: str = "#0ea5e9"


class StudentCreateRequest(BaseModel):
    name: str
    class_id: int | None = None
    note: str = ""
    board_color: str = ""
    is_staff: bool | None = None


class StudentUpdateRequest(BaseModel):
    name: str | None = None
    class_id: int | None = -1  # -1 表示不修改，None 表示移出课堂
    note: str | None = None
    board_color: str | None = None
    is_staff: bool | None = None


class StudentMergeRequest(BaseModel):
    source_student_id: int
    target_student_id: int


class BatchStudentMergeRequest(BaseModel):
    target_student_id: int
    source_student_ids: list[int]
    new_name: str = ""
    class_id: int | None = -1


class SplitBurstRequest(BaseModel):
    photo_id: int


class MergeBurstsRequest(BaseModel):
    burst_ids: list[int]


class BindAnchorRequest(BaseModel):
    photo_id: int
    student_id: int | None = None
    new_student_name: str = ""
    class_id: int | None = None
    board_color: str = ""
    face_index: int = 0
    propagate_burst: bool = True


class ClassifyRequest(BaseModel):
    fast_burst_mode: bool = True
    enable_clothing_fallback: bool = True
    clear_previous_auto: bool = True


class ClusterRequest(BaseModel):
    default_class_id: int | None = None
    max_new_students: int = 25
    auto_classify_after: bool = False  # 默认仅建档并停下来供人工精细校验角色，确认后再分拣


class ModelConfigUpdateRequest(BaseModel):
    profile_id: str
    use_hw_accel: bool = True
    enable_osnet_reid: bool | None = None
    reset_session_cache: bool = True
    session_id: int | None = None


class ModelDownloadRequest(BaseModel):
    profile_id: str = "pro_accurate"


class BatchAssignRequest(BaseModel):
    photo_ids: list[int]
    student_id: int | None = None
    student_ids: list[int] = []
    mode: str = "replace"  # 'set_exact' | 'replace' | 'add' | 'remove' | 'clear' | 'confirm'
    apply_whole_burst: bool = False


class ExportRequest(BaseModel):
    target_root: str = ""
    format_mode: str = "both"
    create_zip: bool = False
    include_unassigned: bool = False
    include_unconfirmed: bool = True
    include_staff_folders: bool = False
    resize_max_px: int = 0
    lang: str = "zh"


class FolderActionRequest(BaseModel):
    path: str = ""
    title: str = "选择文件夹"


# ==================== 页面与系统接口 ====================


_NO_CACHE_HEADERS = {"Cache-Control": "no-cache, must-revalidate"}


@app.get("/")
def serve_index() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="前端页面未找到")
    return FileResponse(str(index_file), headers=_NO_CACHE_HEADERS)


@app.get("/benchmark")
def serve_benchmark_page() -> FileResponse:
    bench_file = STATIC_DIR / "benchmark.html"
    if not bench_file.exists():
        raise HTTPException(status_code=404, detail="评测看板页面未找到")
    return FileResponse(str(bench_file), headers=_NO_CACHE_HEADERS)


@app.get("/admin")
def serve_admin_page() -> FileResponse:
    admin_file = STATIC_DIR / "admin.html"
    if not admin_file.exists():
        raise HTTPException(status_code=404, detail="发卡管理台页面未找到")
    return FileResponse(str(admin_file), headers=_NO_CACHE_HEADERS)


@app.get("/console")
def serve_console_page() -> FileResponse:
    console_file = STATIC_DIR / "console.html"
    if not console_file.exists():
        raise HTTPException(status_code=404, detail="统一总后台页面未找到")
    return FileResponse(str(console_file), headers=_NO_CACHE_HEADERS)


@app.get("/api/system/info")
def api_system_info() -> dict[str, Any]:
    init_auth_sandbox_tables()
    with get_conn() as conn:
        sessions = [
            dict(r)
            for r in conn.execute("SELECT * FROM sessions ORDER BY id DESC LIMIT 30").fetchall()
        ]
    return {
        "platform": sys.platform,
        "heif_supported": HEIF_SUPPORTED,
        "camera_drives": list_camera_drives(),
        "baidu_dirs": detect_baidu_netdisk_dirs(),
        "models": check_models_ready(),
        "models_overview": get_models_overview(),
        "club_coaches": list_club_coaches(),
        "cloud_configured": bool(get_public_cloud_config().get("has_key")),
        "auth": get_client_auth_status(force_online=False),
        "scenes": list_scene_profiles(),
        "board_presets": [
            {"key": k, "label": v["label"]} for k, v in BOARD_COLOR_PRESETS.items()
        ],
        "sessions": sessions,
    }


@app.get("/api/models/config")
def api_get_model_config() -> dict[str, Any]:
    return get_models_overview()


@app.put("/api/models/config")
def api_update_model_config(req: ModelConfigUpdateRequest) -> dict[str, Any]:
    try:
        overview = save_model_config(
            req.profile_id,
            use_hw_accel=req.use_hw_accel,
            enable_osnet_reid=req.enable_osnet_reid,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if req.reset_session_cache:
        with get_conn() as conn:
            if req.session_id:
                conn.execute("UPDATE photos SET ai_processed = 0 WHERE session_id = ?", (req.session_id,))
            else:
                conn.execute("UPDATE photos SET ai_processed = 0")
    return overview


@app.post("/api/models/download")
def api_download_profile_models(req: ModelDownloadRequest) -> dict[str, str]:
    def task(progress_cb: Any) -> dict[str, Any]:
        ensure_profile_models(req.profile_id, progress_cb=progress_cb)
        return get_models_overview()

    jid = create_bg_job("model_download", f"下载离线 AI 模型 ({req.profile_id})", task)
    return {"job_id": jid}


@app.post("/api/system/pick-folder")
def api_pick_folder(req: FolderActionRequest) -> dict[str, str]:
    """跨平台调用系统原生目录选择对话框（macOS 用 Finder AppleScript，Windows 用 tkinter/PowerShell）。"""
    chosen = ""
    if sys.platform == "darwin":
        safe_title = (req.title or "选择文件夹").replace('"', '\\"')
        script = f'POSIX path of (choose folder with prompt "{safe_title}")'
        try:
            out = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if out.returncode == 0:
                chosen = (out.stdout or "").strip()
        except Exception:
            chosen = ""
        return {"path": str(Path(chosen).resolve()) if chosen else ""}

    initial = req.path if (req.path and os.path.exists(req.path)) else ""
    title_str = req.title or "选择文件夹"
    try:
        # 必须在独立子进程主线程中运行 tkinter，严禁在 FastAPI 工作线程内直接创建 tk.Tk()，
        # 否则 Windows Python 3.13 GC 跨线程回收 Tcl 句柄会触发 Tcl_AsyncDelete 直接终止整个服务进程！
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--pick-folder", title_str, initial]
        else:
            tk_script = (
                "import sys, tkinter as tk\n"
                "from tkinter import filedialog\n"
                "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
                "p = filedialog.askdirectory(title=sys.argv[1], initialdir=sys.argv[2] or None)\n"
                "r.destroy()\n"
                "sys.stdout.buffer.write((p or '').encode('utf-8'))\n"
            )
            cmd = [sys.executable, "-c", tk_script, title_str, initial]
        out_bytes = subprocess.run(cmd, capture_output=True, timeout=180)
        if out_bytes.returncode == 0:
            chosen = (out_bytes.stdout or b"").decode("utf-8", errors="replace").strip()
        else:
            raise RuntimeError("tk subprocess returned non-zero")
    except Exception:
        # PowerShell FolderBrowserDialog 兜底
        if os.name == "nt":
            safe_ps_title = title_str.replace("'", "''")
            ps_cmd = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                f"$f.Description = '{safe_ps_title}'; "
                "if ($f.ShowDialog() -eq 'OK') { Write-Output $f.SelectedPath }"
            )
            out_ps = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_cmd],
                capture_output=True,
                timeout=180,
            )
            chosen = (out_ps.stdout or b"").decode("utf-8", errors="replace").strip()

    return {"path": str(Path(chosen).resolve()) if chosen else ""}


@app.post("/api/system/open-folder")
def api_open_folder(req: FolderActionRequest) -> dict[str, bool]:
    if not req.path or not os.path.exists(req.path):
        raise HTTPException(status_code=404, detail="目录不存在")
    if os.name == "nt":
        os.startfile(req.path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", req.path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", req.path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"ok": True}


@app.get("/api/jobs/{job_id}")
def api_job_status(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在")
        return dict(job)


# ==================== 扫描批次与照片列表 ====================


@app.post("/api/sessions/scan")
def api_start_scan(req: ScanRequest) -> dict[str, str]:
    src = req.source_dir.strip()
    if not src or not os.path.exists(src):
        raise HTTPException(status_code=400, detail=f"找不到指定目录：{src}")

    def task(progress_cb: Any) -> dict[str, Any]:
        res = scan_folder_into_session(
            source_dir=src,
            session_name=req.session_name.strip(),
            date_filter=req.date_filter.strip(),
            burst_gap_sec=req.burst_gap_sec,
            scene_type=req.scene_type.strip() or "surf",
            min_target_photos=req.min_target_photos,
            progress_cb=progress_cb,
        )
        # 新批次建好后，自动载入俱乐部常驻教练档案 (is_staff=1)，防止教练被聚类误认为新学员
        coaches_added = import_club_coaches_into_session(int(res["session_id"]))
        res["club_coaches_imported"] = coaches_added
        return res

    jid = create_bg_job("scan", "扫描相机卡与生成连拍预览", task)
    return {"job_id": jid}


@app.get("/api/sessions/{session_id}")
def api_get_session_detail(session_id: int) -> dict[str, Any]:
    with get_conn() as conn:
        sess = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not sess:
            raise HTTPException(status_code=404, detail="批次不存在")

        classes = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM classes WHERE session_id = ? ORDER BY id ASC", (session_id,)
            ).fetchall()
        ]
        students_raw = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM students WHERE session_id = ? ORDER BY class_id ASC, id ASC", (session_id,)
            ).fetchall()
        ]
        photos_raw = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, session_id, stem, folder_rel, jpg_path, raw_path, thumb_path,
                       capture_ts, capture_str, has_exif_ts, burst_id, burst_index, burst_size, width, height, ai_processed
                FROM photos
                WHERE session_id = ?
                ORDER BY capture_ts ASC, stem ASC
                """,
                (session_id,),
            ).fetchall()
        ]
        tags_raw = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM photo_tags WHERE session_id = ?", (session_id,)
            ).fetchall()
        ]

    photo_thumb_map = {int(p["id"]): (p["thumb_path"], p["stem"]) for p in photos_raw}
    photo_exif_time_map = {
        int(p["id"]): float(p["capture_ts"] or 0.0)
        for p in photos_raw
        if int(p.get("has_exif_ts", 1)) == 1 and float(p.get("capture_ts") or 0.0) > 0
    }
    tags_by_photo: dict[int, list[dict[str, Any]]] = {}
    count_by_student: dict[int, int] = {}
    review_by_student: dict[int, int] = {}
    student_tag_candidates: dict[int, list[tuple[int, float, int, str, str]]] = {}
    student_ts_map: dict[int, list[float]] = {}

    source_priority = {
        "manual": 5,
        "face": 4,
        "burst_manual": 3,
        "burst_face": 2,
        "face_low": 2,
    }

    for t in tags_raw:
        pid = int(t["photo_id"])
        sid = int(t["student_id"])
        tags_by_photo.setdefault(pid, []).append(
            {
                "student_id": sid,
                "confidence": t["confidence"],
                "source": t["source"],
                "needs_review": bool(t["needs_review"]),
            }
        )
        count_by_student[sid] = count_by_student.get(sid, 0) + 1
        if t["needs_review"]:
            review_by_student[sid] = review_by_student.get(sid, 0) + 1
        if pid in photo_thumb_map:
            t_path, p_stem = photo_thumb_map[pid]
            prio = source_priority.get(t["source"], 1)
            student_tag_candidates.setdefault(sid, []).append(
                (prio, float(t["confidence"]), pid, f"/thumbs/{t_path}", p_stem)
            )
        if pid in photo_exif_time_map:
            student_ts_map.setdefault(sid, []).append(photo_exif_time_map[pid])

    sess_dict = dict(sess)
    scene_prof = get_scene_profile(sess_dict.get("scene_type"))
    min_target = max(1, int(sess_dict.get("min_target_photos") or scene_prof["default_target_photos"]))
    sess_dict["scene_type"] = scene_prof["id"]
    sess_dict["min_target_photos"] = min_target

    low_photo_students_cnt = 0
    students = []
    for s in students_raw:
        sid = int(s["id"])
        f_cnt = len(json.loads(s.get("face_embeddings_json") or "[]"))
        c_cnt = len(json.loads(s.get("cloth_embeddings_json") or "[]"))
        b_cnt = len(json.loads(s.get("board_embeddings_json") or "[]"))
        b_col = s.get("board_color") or ""
        b_label = BOARD_COLOR_PRESETS[b_col]["label"] if b_col in BOARD_COLOR_PRESETS else ""

        cands = student_tag_candidates.get(sid, [])
        cands.sort(key=lambda x: (x[0], x[1]), reverse=True)
        best_photo_id = cands[0][2] if cands else None
        best_photo_url = cands[0][3] if cands else ""
        sample_photos = [
            {"id": c[2], "thumb_url": c[3], "stem": c[4]}
            for c in cands[:6]
        ]

        p_cnt = count_by_student.get(sid, 0)
        is_staff_flag = bool(s.get("is_staff")) or bool(infer_is_staff_by_name(s["name"]))
        is_low = (not is_staff_flag) and (p_cnt < min_target)
        if is_low:
            low_photo_students_cnt += 1

        refs_for_stu = list_student_references(sid)
        stu_ts_vals = list(student_ts_map.get(sid, []))
        for r_item in refs_for_stu:
            r_pid = r_item.get("photo_id")
            if r_pid is not None and int(r_pid) in photo_exif_time_map:
                stu_ts_vals.append(photo_exif_time_map[int(r_pid)])
        active_time_span = ""
        if stu_ts_vals:
            from datetime import datetime as _dt

            stu_ts_vals.sort()
            t0_s = _dt.fromtimestamp(stu_ts_vals[0]).strftime("%H:%M")
            t1_s = _dt.fromtimestamp(stu_ts_vals[-1]).strftime("%H:%M")
            active_time_span = t0_s if t0_s == t1_s else f"{t0_s}-{t1_s}"

        students.append(
            {
                "id": sid,
                "class_id": s["class_id"],
                "name": s["name"],
                "note": s["note"],
                "active_time_span": active_time_span,
                "board_color": b_col,
                "board_color_label": b_label,
                "is_staff": is_staff_flag,
                "is_low_photo": is_low,
                "shortfall": max(0, min_target - p_cnt) if not is_staff_flag else 0,
                "avatar_url": f"/avatars/{s['avatar_path']}" if s["avatar_path"] else "",
                "best_photo_id": best_photo_id,
                "best_photo_url": best_photo_url,
                "sample_photos": sample_photos,
                "face_proto_count": f_cnt,
                "cloth_proto_count": c_cnt,
                "board_proto_count": b_cnt + (1 if b_col in BOARD_COLOR_PRESETS else 0),
                "references": refs_for_stu,
                "photo_count": p_cnt,
                "review_count": review_by_student.get(sid, 0),
            }
        )

    unassigned_cnt = 0
    review_total_cnt = 0
    photos_out = []
    for p in photos_raw:
        pid = int(p["id"])
        ptags = tags_by_photo.get(pid, [])
        if not ptags:
            unassigned_cnt += 1
        if any(t["needs_review"] for t in ptags):
            review_total_cnt += 1
        has_jpg = bool(p["jpg_path"])
        has_raw = bool(p["raw_path"])
        fmt_badge = "RAW+JPG" if (has_jpg and has_raw) else ("RAW" if has_raw else "JPG")
        photos_out.append(
            {
                "id": pid,
                "stem": p["stem"],
                "thumb_url": f"/thumbs/{p['thumb_path']}",
                "capture_ts": p["capture_ts"],
                "capture_str": p["capture_str"],
                "time_short": p["capture_str"][11:19] if len(p["capture_str"]) >= 19 else p["capture_str"],
                "burst_id": p["burst_id"],
                "burst_index": p["burst_index"],
                "burst_size": p["burst_size"],
                "format": fmt_badge,
                "tags": ptags,
            }
        )

    return {
        "session": sess_dict,
        "scene_profile": scene_prof,
        "classes": classes,
        "students": students,
        "photos": photos_out,
        "undo": get_undo_info(session_id),
        "stats": {
            "total_photos": len(photos_out),
            "assigned_photos": len(photos_out) - unassigned_cnt,
            "unassigned_photos": unassigned_cnt,
            "needs_review_photos": review_total_cnt,
            "low_photo_students": low_photo_students_cnt,
            "min_target_photos": min_target,
        },
    }


@app.put("/api/sessions/{session_id}/settings")
def api_update_session_settings(session_id: int, req: SessionSettingsUpdateRequest) -> dict[str, Any]:
    """动态切换当前批次的拍摄场景模式（如冲浪/滑雪/舞蹈/运动/夏令营）或调整单人防漏拍达标张数线。"""
    with get_conn() as conn:
        sess = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not sess:
            raise HTTPException(status_code=404, detail="批次不存在")

        old_scene = sess["scene_type"] if "scene_type" in sess.keys() else "surf"
        new_scene = get_scene_profile(req.scene_type)["id"] if req.scene_type else old_scene
        new_target = (
            max(1, min(500, int(req.min_target_photos)))
            if req.min_target_photos is not None
            else int(sess["min_target_photos"] or 15)
        )

        conn.execute(
            "UPDATE sessions SET scene_type = ?, min_target_photos = ? WHERE id = ?",
            (new_scene, new_target, session_id),
        )
        # 若切换了拍摄场景模式，重置单图物体缓存以便下次分拣按新场景器械与镜面过滤规则重算
        if new_scene != old_scene:
            conn.execute("UPDATE photos SET ai_processed = 0 WHERE session_id = ?", (session_id,))

    return {"scene_type": new_scene, "min_target_photos": new_target, "scene_changed": new_scene != old_scene}


@app.post("/api/sessions/{session_id}/undo")
def api_undo_last_action(session_id: int) -> dict[str, Any]:
    res = restore_last_undo(session_id)
    if not res.get("undone"):
        raise HTTPException(status_code=400, detail=res.get("message", "没有可撤销的操作"))
    return res


@app.delete("/api/sessions/{session_id}")
def api_delete_session(session_id: int) -> dict[str, bool]:
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    return {"ok": True}


@app.post("/api/sessions/{session_id}/regroup-bursts")
def api_regroup_bursts(session_id: int, req: BurstGapRequest) -> dict[str, Any]:
    save_undo_snapshot(session_id, f"按 {req.burst_gap_sec}s 重新切分连拍")
    gap = max(0.3, min(30.0, req.burst_gap_sec))
    cnt = regroup_bursts(session_id, burst_gap_sec=gap)
    return {"burst_count": cnt, "burst_gap_sec": gap}


def _renumber_session_bursts(conn: Any, session_id: int) -> int:
    """按时间顺序重新整理连拍编号、组内序号与组大小，确保手动拆分/合并连拍后序号连续整洁。"""
    rows = conn.execute(
        "SELECT id, burst_id FROM photos WHERE session_id = ? ORDER BY capture_ts ASC, stem ASC",
        (session_id,),
    ).fetchall()
    if not rows:
        return 0
    groups: list[list[int]] = []
    cur_bid = rows[0]["burst_id"]
    cur_grp: list[int] = []
    for r in rows:
        if r["burst_id"] != cur_bid:
            groups.append(cur_grp)
            cur_bid = r["burst_id"]
            cur_grp = [int(r["id"])]
        else:
            cur_grp.append(int(r["id"]))
    if cur_grp:
        groups.append(cur_grp)

    updates = []
    for new_bid, pids in enumerate(groups, start=1):
        bsize = len(pids)
        for idx_in, pid in enumerate(pids):
            updates.append((new_bid, idx_in, bsize, pid))
    conn.executemany(
        "UPDATE photos SET burst_id = ?, burst_index = ?, burst_size = ? WHERE id = ?",
        updates,
    )
    conn.execute("UPDATE sessions SET burst_count = ? WHERE id = ?", (len(groups), session_id))
    return len(groups)


@app.post("/api/sessions/{session_id}/split-burst")
def api_split_burst(session_id: int, req: SplitBurstRequest) -> dict[str, Any]:
    """当一组连拍里实际拍到了两个人（例如镜头平移连拍）时，从指定照片处手动拆成两个独立连拍组！"""
    with get_conn() as conn:
        target = conn.execute(
            "SELECT id, burst_id, burst_index FROM photos WHERE id = ? AND session_id = ?",
            (req.photo_id, session_id),
        ).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="照片不存在")
        if int(target["burst_index"]) == 0:
            return {"split": False, "message": "该照片已是本组连拍的第 1 张"}

    save_undo_snapshot(session_id, "拆分连拍组")
    with get_conn() as conn:
        old_bid = int(target["burst_id"])
        temp_bid = -int(req.photo_id)
        conn.execute(
            "UPDATE photos SET burst_id = ? WHERE session_id = ? AND burst_id = ? AND burst_index >= ?",
            (temp_bid, session_id, old_bid, int(target["burst_index"])),
        )
        total_bursts = _renumber_session_bursts(conn, session_id)
    return {"split": True, "burst_count": total_bursts}


@app.post("/api/sessions/{session_id}/merge-bursts")
def api_merge_bursts(session_id: int, req: MergeBurstsRequest) -> dict[str, Any]:
    """将两个或多个被拆散的连拍组合并为同一组。"""
    if len(req.burst_ids) < 2:
        return {"merged": False}
    save_undo_snapshot(session_id, "合并连拍组")
    keep_bid = min(req.burst_ids)
    ph = ",".join("?" for _ in req.burst_ids)
    with get_conn() as conn:
        conn.execute(
            f"UPDATE photos SET burst_id = ? WHERE session_id = ? AND burst_id IN ({ph})",
            [keep_bid, session_id, *req.burst_ids],
        )
        total_bursts = _renumber_session_bursts(conn, session_id)
    return {"merged": True, "burst_count": total_bursts}


# ==================== 课堂与学员管理 ====================


@app.post("/api/sessions/{session_id}/classes")
def api_create_class(session_id: int, req: ClassCreateRequest) -> dict[str, Any]:
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请输入课堂名称")
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO classes (session_id, name, coach_name, time_slot, color, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (session_id, req.name.strip(), req.coach_name.strip(), req.time_slot.strip(), req.color, time.time()),
        )
        cid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM classes WHERE id = ?", (cid,)).fetchone()
    return dict(row)


@app.put("/api/classes/{class_id}")
def api_update_class(class_id: int, req: ClassCreateRequest) -> dict[str, Any]:
    with get_conn() as conn:
        conn.execute(
            "UPDATE classes SET name = ?, coach_name = ?, time_slot = ?, color = ? WHERE id = ?",
            (req.name.strip(), req.coach_name.strip(), req.time_slot.strip(), req.color, class_id),
        )
        row = conn.execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="课堂不存在")
    return dict(row)


@app.delete("/api/classes/{class_id}")
def api_delete_class(class_id: int) -> dict[str, bool]:
    with get_conn() as conn:
        row = conn.execute("SELECT session_id, name FROM classes WHERE id = ?", (class_id,)).fetchone()
    if row:
        save_undo_snapshot(int(row["session_id"]), f"删除课堂 {row['name']}")
    with get_conn() as conn:
        conn.execute("DELETE FROM classes WHERE id = ?", (class_id,))
    return {"ok": True}


@app.post("/api/sessions/{session_id}/students")
def api_create_student(session_id: int, req: StudentCreateRequest) -> dict[str, Any]:
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请输入姓名")
    staff_val = int(req.is_staff) if req.is_staff is not None else infer_is_staff_by_name(req.name)
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO students (session_id, class_id, name, note, board_color, is_staff, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                req.class_id,
                req.name.strip(),
                req.note.strip(),
                req.board_color.strip(),
                staff_val,
                time.time(),
            ),
        )
        sid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM students WHERE id = ?", (sid,)).fetchone()
    return dict(row)


@app.put("/api/students/{student_id}")
def api_update_student(student_id: int, req: StudentUpdateRequest) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="人物不存在")
    save_undo_snapshot(int(row["session_id"]), f"修改人物 {row['name']}")
    with get_conn() as conn:
        new_name = req.name.strip() if (req.name is not None and req.name.strip()) else row["name"]
        new_cls = row["class_id"] if req.class_id == -1 else req.class_id
        new_note = req.note.strip() if req.note is not None else row["note"]
        new_bcol = req.board_color.strip() if req.board_color is not None else (row["board_color"] or "")
        if req.is_staff is not None:
            new_staff = int(bool(req.is_staff))
        elif req.name is not None and infer_is_staff_by_name(new_name):
            new_staff = 1
        else:
            new_staff = int(row["is_staff"] if "is_staff" in row.keys() else 0)
        conn.execute(
            "UPDATE students SET name = ?, class_id = ?, note = ?, board_color = ?, is_staff = ? WHERE id = ?",
            (new_name, new_cls, new_note, new_bcol, new_staff, student_id),
        )
        old_name = str(row["name"] or "").strip()
        if old_name and new_name != old_name:
            conn.execute(
                "UPDATE classes SET coach_name = ? WHERE session_id = ? AND coach_name = ?",
                (new_name, int(row["session_id"]), old_name),
            )
        if new_staff == 1 and new_cls:
            conn.execute(
                "UPDATE classes SET coach_name = ? WHERE id = ? AND session_id = ? AND (coach_name IS NULL OR coach_name = '')",
                (new_name, int(new_cls), int(row["session_id"])),
            )
        updated = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    return dict(updated)


@app.post("/api/students/{student_id}/upload-reference")
async def api_upload_student_reference(student_id: int, file: UploadFile = File(...)) -> dict[str, Any]:
    """上传外部参考定妆图（手机报名照/正脸自拍/全身防晒服穿搭照）到指定角色档案。"""
    img_bytes = await file.read()
    if len(img_bytes) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="单张参考图请勿超过 25MB")
    try:
        return learn_reference_image_bytes_for_student(student_id=student_id, img_bytes=img_bytes)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/students/{student_id}/references")
def api_list_student_references(student_id: int) -> dict[str, Any]:
    return {"student_id": student_id, "references": list_student_references(student_id)}


@app.delete("/api/students/{student_id}/references/{ref_id}")
def api_delete_student_reference(student_id: int, ref_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT session_id, name FROM students WHERE id = ?", (student_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="角色不存在")
    save_undo_snapshot(int(row["session_id"]), f"剔除 {row['name']} 的一条参考特征")
    try:
        stats = remove_student_reference(student_id, ref_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, **stats, "references": list_student_references(student_id)}


@app.post("/api/students/{student_id}/clear-auto-learned")
def api_clear_student_auto_learned(student_id: int) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute("SELECT session_id, name FROM students WHERE id = ?", (student_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="角色不存在")
    save_undo_snapshot(int(row["session_id"]), f"清理 {row['name']} 自动学习特征")
    stats = clear_student_auto_learned_refs(student_id)
    return {"ok": True, **stats, "references": list_student_references(student_id)}


@app.get("/api/club-coaches")
def api_list_club_coaches() -> dict[str, Any]:
    return {"coaches": list_club_coaches()}


@app.post("/api/club-coaches/from-student/{student_id}")
def api_save_student_as_club_coach(student_id: int) -> dict[str, Any]:
    try:
        coach = save_student_to_club_coaches(student_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"ok": True, "coach": coach}


@app.delete("/api/club-coaches/{coach_id}")
def api_delete_club_coach(coach_id: int) -> dict[str, bool]:
    delete_club_coach(coach_id)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/import-club-coaches")
def api_import_club_coaches(session_id: int) -> dict[str, Any]:
    save_undo_snapshot(session_id, "导入俱乐部常驻教练")
    added = import_club_coaches_into_session(session_id)
    return {"ok": True, "added": added}


@app.delete("/api/students/{student_id}")
def api_delete_student(student_id: int) -> dict[str, bool]:
    with get_conn() as conn:
        row = conn.execute("SELECT session_id, name FROM students WHERE id = ?", (student_id,)).fetchone()
    if row:
        save_undo_snapshot(int(row["session_id"]), f"删除学员 {row['name']}")
    with get_conn() as conn:
        conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
    return {"ok": True}


@app.post("/api/sessions/{session_id}/merge-students")
def api_merge_students(session_id: int, req: StudentMergeRequest) -> dict[str, bool]:
    """将自动聚类拆散的两个同人簇一键合并（合并全部特征向量与已归类照片）。"""
    if req.source_student_id == req.target_student_id:
        return {"ok": True}
    save_undo_snapshot(session_id, "合并重复角色")
    with get_conn() as conn:
        src = conn.execute(
            "SELECT * FROM students WHERE id = ? AND session_id = ?", (req.source_student_id, session_id)
        ).fetchone()
        dst = conn.execute(
            "SELECT * FROM students WHERE id = ? AND session_id = ?", (req.target_student_id, session_id)
        ).fetchone()
        if not src or not dst:
            raise HTTPException(status_code=404, detail="源或目标学员不存在")

        src_faces = json.loads(src["face_embeddings_json"] or "[]")
        src_cloths = json.loads(src["cloth_embeddings_json"] or "[]")
        src_boards = json.loads(src["board_embeddings_json"] or "[]")

        # 迁移照片标签
        src_tags = conn.execute(
            "SELECT * FROM photo_tags WHERE student_id = ?", (req.source_student_id,)
        ).fetchall()
        for t in src_tags:
            conn.execute(
                """
                INSERT OR IGNORE INTO photo_tags (session_id, photo_id, student_id, confidence, source, needs_review, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    t["photo_id"],
                    req.target_student_id,
                    t["confidence"],
                    t["source"],
                    t["needs_review"],
                    time.time(),
                ),
            )
        conn.execute("DELETE FROM students WHERE id = ?", (req.source_student_id,))

    for fv in src_faces[:4]:
        append_student_embeddings(req.target_student_id, face_vec=fv)
    for cv in src_cloths[:4]:
        append_student_embeddings(req.target_student_id, cloth_vec=cv)
    for bv in src_boards[:4]:
        append_student_embeddings(req.target_student_id, board_vec=bv)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/merge-students-batch")
def api_merge_students_batch(session_id: int, req: BatchStudentMergeRequest) -> dict[str, Any]:
    """可视化勾选 2 个或多个实为同一人的角色卡片，一键合并照片、人脸/防晒服/板色特征并设置姓名与课堂！"""
    src_ids = [int(x) for x in req.source_student_ids if int(x) != int(req.target_student_id)]
    if not src_ids:
        raise HTTPException(status_code=400, detail="请至少选择两个需要合并的角色")

    save_undo_snapshot(session_id, f"合并 {len(src_ids) + 1} 个重复角色")

    collected_faces: list[list[float]] = []
    collected_cloths: list[list[float]] = []
    collected_boards: list[list[float]] = []
    fallback_avatar = ""

    with get_conn() as conn:
        dst = conn.execute(
            "SELECT * FROM students WHERE id = ? AND session_id = ?",
            (req.target_student_id, session_id),
        ).fetchone()
        if not dst:
            raise HTTPException(status_code=404, detail="目标学员不存在")

        for sid in src_ids:
            src = conn.execute(
                "SELECT * FROM students WHERE id = ? AND session_id = ?",
                (sid, session_id),
            ).fetchone()
            if not src:
                continue
            if not fallback_avatar and src["avatar_path"]:
                fallback_avatar = src["avatar_path"]
            collected_faces.extend(json.loads(src["face_embeddings_json"] or "[]")[:3])
            collected_cloths.extend(json.loads(src["cloth_embeddings_json"] or "[]")[:3])
            collected_boards.extend(json.loads(src["board_embeddings_json"] or "[]")[:3])

            src_tags = conn.execute("SELECT * FROM photo_tags WHERE student_id = ?", (sid,)).fetchall()
            for t in src_tags:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO photo_tags (session_id, photo_id, student_id, confidence, source, needs_review, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        t["photo_id"],
                        req.target_student_id,
                        t["confidence"],
                        t["source"],
                        t["needs_review"],
                        time.time(),
                    ),
                )
            conn.execute("DELETE FROM students WHERE id = ?", (sid,))

        final_name = req.new_name.strip() if req.new_name.strip() else dst["name"]
        final_cls = dst["class_id"] if req.class_id == -1 else req.class_id
        final_avatar = dst["avatar_path"] or fallback_avatar
        conn.execute(
            "UPDATE students SET name = ?, class_id = ?, avatar_path = ? WHERE id = ?",
            (final_name, final_cls, final_avatar, req.target_student_id),
        )

    for fv in collected_faces[:6]:
        append_student_embeddings(req.target_student_id, face_vec=fv)
    for cv in collected_cloths[:6]:
        append_student_embeddings(req.target_student_id, cloth_vec=cv)
    for bv in collected_boards[:6]:
        append_student_embeddings(req.target_student_id, board_vec=bv)

    return {"ok": True, "merged_count": len(src_ids) + 1, "target_student_id": req.target_student_id}


# ==================== 定妆照人脸框选、AI 自动识别与分拣 ====================


@app.post("/api/photos/{photo_id}/inspect-faces")
def api_inspect_photo_faces(photo_id: int) -> dict[str, Any]:
    """检测单张岸边合照/点名照中的所有面孔，供摄影师在画面上直接点击人头快速建档分班！"""
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="照片不存在")
        photo = dict(row)

    res = analyze_single_photo(photo)
    faces_ui = []
    for idx, f in enumerate(res["faces"]):
        faces_ui.append(
            {
                "face_index": idx,
                "bbox_norm": f["bbox_norm"],
                "score": f["score"],
                "avatar_url": f"/avatars/{f['avatar']}" if f.get("avatar") else "",
                "has_cloth": bool(f.get("cloth_vec")),
                "has_board": bool(f.get("board_vec")),
            }
        )
    return {
        "photo_id": photo_id,
        "faces": faces_ui,
        "objects": res.get("objects") or [],
        "has_body_cloth": bool(res["cloth_vec"]),
        "has_board": bool(res.get("board_vec")),
    }


@app.post("/api/sessions/{session_id}/bind-anchor")
def api_bind_anchor(session_id: int, req: BindAnchorRequest) -> dict[str, Any]:
    """将照片中的某张脸（或冲浪板+防晒服）绑定给现有学员，或当场新建学员并绑定！"""
    save_undo_snapshot(session_id, "绑定定妆/代表照")
    student_id = req.student_id
    if not student_id:
        if not req.new_student_name.strip():
            raise HTTPException(status_code=400, detail="请选择现有学员或输入新学员姓名")
        new_name_clean = req.new_student_name.strip()
        is_staff_val = infer_is_staff_by_name(new_name_clean)
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO students (session_id, class_id, name, note, board_color, is_staff, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    req.class_id,
                    new_name_clean,
                    "",
                    req.board_color.strip(),
                    is_staff_val,
                    time.time(),
                ),
            )
            student_id = int(cur.lastrowid)
    elif req.board_color.strip():
        with get_conn() as conn:
            conn.execute(
                "UPDATE students SET board_color = ? WHERE id = ?",
                (req.board_color.strip(), student_id),
            )

    bind_res = bind_anchor_photo_to_student(
        session_id=session_id,
        photo_id=req.photo_id,
        student_id=student_id,
        face_index=req.face_index,
        propagate_burst=req.propagate_burst,
    )
    bind_res["student_id"] = student_id
    return bind_res


@app.post("/api/sessions/{session_id}/auto-classify")
def api_auto_classify(session_id: int, req: ClassifyRequest) -> dict[str, str]:
    save_undo_snapshot(session_id, "一键智能分拣")
    def task(progress_cb: Any) -> dict[str, Any]:
        return auto_classify_session(
            session_id=session_id,
            fast_burst_mode=req.fast_burst_mode,
            enable_clothing_fallback=req.enable_clothing_fallback,
            clear_previous_auto=req.clear_previous_auto,
            progress_cb=progress_cb,
        )

    jid = create_bg_job("classify", "三重信号智能识别与连拍分拣", task)
    return {"job_id": jid}


@app.post("/api/sessions/{session_id}/auto-group-classes")
def api_auto_group_classes(session_id: int) -> dict[str, Any]:
    """根据上课时段、教练同框与小组同框照，一键重新进行初步自动分班（支持一键撤销）。"""
    with get_conn() as conn:
        sess = conn.execute("SELECT id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not sess:
            raise HTTPException(status_code=404, detail="批次不存在")
    save_undo_snapshot(session_id, "自动初步分班")
    res = auto_assign_preliminary_classes(session_id=session_id, force_reassign=True)
    return {"ok": True, **res}


@app.post("/api/sessions/{session_id}/auto-cluster")
def api_auto_cluster(session_id: int, req: ClusterRequest) -> dict[str, str]:
    save_undo_snapshot(session_id, "自动发现人物")
    def task(progress_cb: Any) -> dict[str, Any]:
        cluster_res = auto_cluster_unknown_faces(
            session_id=session_id,
            default_class_id=req.default_class_id,
            max_new_students=req.max_new_students,
            progress_cb=progress_cb,
        )
        cluster_res["needs_role_review"] = bool(cluster_res.get("created_students", 0) > 0 and not req.auto_classify_after)
        if req.auto_classify_after and cluster_res.get("created_students", 0) > 0:
            classify_res = auto_classify_session(
                session_id=session_id,
                fast_burst_mode=True,
                enable_clothing_fallback=True,
                clear_previous_auto=False,
                progress_cb=progress_cb,
            )
            cluster_res["classify"] = classify_res
        return cluster_res

    title = "自动发现全部人物（完成后进入角色核对台）" if not req.auto_classify_after else "自动发现全部人物并按连拍归类"
    jid = create_bg_job("cluster", title, task)
    return {"job_id": jid}


@app.post("/api/sessions/{session_id}/assign-tags")
def api_batch_assign_tags(session_id: int, req: BatchAssignRequest) -> dict[str, Any]:
    """支持拖拽改分、批量归类、多人合照追加标签、整组连拍同步移动与一键确认核对。"""
    if not req.photo_ids:
        return {"updated": 0}

    save_undo_snapshot(session_id, f"调整照片归属 ({len(req.photo_ids)}张)")
    target_pids = set(req.photo_ids)
    with get_conn() as conn:
        if req.apply_whole_burst:
            placeholders = ",".join("?" for _ in target_pids)
            burst_rows = conn.execute(
                f"SELECT DISTINCT burst_id FROM photos WHERE session_id = ? AND id IN ({placeholders})",
                [session_id, *target_pids],
            ).fetchall()
            bids = [int(r["burst_id"]) for r in burst_rows if r["burst_id"]]
            if bids:
                b_ph = ",".join("?" for _ in bids)
                sibs = conn.execute(
                    f"SELECT id FROM photos WHERE session_id = ? AND burst_id IN ({b_ph})",
                    [session_id, *bids],
                ).fetchall()
                target_pids.update(int(r["id"]) for r in sibs)

        if req.mode == "set_exact":
            ph = ",".join("?" for _ in target_pids)
            conn.execute(
                f"DELETE FROM photo_tags WHERE session_id = ? AND photo_id IN ({ph})",
                [session_id, *target_pids],
            )
            now_ts = time.time()
            unique_sids = list(dict.fromkeys(int(x) for x in req.student_ids))
            for pid in target_pids:
                for sid in unique_sids:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO photo_tags
                        (session_id, photo_id, student_id, confidence, source, needs_review, created_at)
                        VALUES (?, ?, ?, 1.0, 'manual', 0, ?)
                        """,
                        (session_id, pid, sid, now_ts),
                    )
            return {"updated": len(target_pids)}

        if req.mode == "clear":
            ph = ",".join("?" for _ in target_pids)
            conn.execute(
                f"DELETE FROM photo_tags WHERE session_id = ? AND photo_id IN ({ph})",
                [session_id, *target_pids],
            )
            return {"updated": len(target_pids)}

        if req.mode == "confirm":
            ph = ",".join("?" for _ in target_pids)
            params: list[Any] = [session_id, *target_pids]
            extra_sql = ""
            if req.student_id:
                extra_sql = " AND student_id = ?"
                params.append(req.student_id)
            conn.execute(
                f"UPDATE photo_tags SET needs_review = 0, source = 'manual' WHERE session_id = ? AND photo_id IN ({ph}){extra_sql}",
                params,
            )
            return {"updated": len(target_pids)}

        if not req.student_id:
            raise HTTPException(status_code=400, detail="请指定目标学员")

        if req.mode == "remove":
            ph = ",".join("?" for _ in target_pids)
            conn.execute(
                f"DELETE FROM photo_tags WHERE session_id = ? AND student_id = ? AND photo_id IN ({ph})",
                [session_id, req.student_id, *target_pids],
            )
            return {"updated": len(target_pids)}

        if req.mode == "replace":
            ph = ",".join("?" for _ in target_pids)
            conn.execute(
                f"DELETE FROM photo_tags WHERE session_id = ? AND photo_id IN ({ph})",
                [session_id, *target_pids],
            )

    # 执行 replace 或 add 写入
    for pid in target_pids:
        upsert_photo_tag(
            session_id=session_id,
            photo_id=pid,
            student_id=int(req.student_id),
            confidence=1.0,
            source="manual",
            needs_review=0,
        )

    return {"updated": len(target_pids)}


@app.post("/api/sessions/{session_id}/confirm-all-review")
def api_confirm_all_review(session_id: int, student_id: int | None = None) -> dict[str, int]:
    save_undo_snapshot(session_id, "批量确认待核对照片")
    with get_conn() as conn:
        if student_id:
            cur = conn.execute(
                "UPDATE photo_tags SET needs_review = 0 WHERE session_id = ? AND student_id = ? AND needs_review = 1",
                (session_id, student_id),
            )
        else:
            cur = conn.execute(
                "UPDATE photo_tags SET needs_review = 0 WHERE session_id = ? AND needs_review = 1",
                (session_id,),
            )
    return {"confirmed": cur.rowcount}


# ==================== 导出与百度网盘打包 ====================


@app.post("/api/sessions/{session_id}/export")
def api_export_session(session_id: int, req: ExportRequest) -> dict[str, Any]:
    # 计算本次实际将要导出的去重照片张数（默认跳过纯教练个人照，同框照随学员正常导出）
    with get_conn() as conn:
        total_in_sess = int(
            conn.execute("SELECT COUNT(*) FROM photos WHERE session_id = ?", (session_id,)).fetchone()[0]
        )
        if req.include_unassigned:
            need_export_cnt = total_in_sess
        else:
            review_sql = "" if req.include_unconfirmed else " AND pt.needs_review = 0"
            staff_sql = "" if req.include_staff_folders else " AND st.is_staff = 0"
            need_export_cnt = int(
                conn.execute(
                    f"""
                    SELECT COUNT(DISTINCT pt.photo_id)
                    FROM photo_tags pt
                    JOIN students st ON st.id = pt.student_id
                    WHERE pt.session_id = ?{review_sql}{staff_sql}
                    """,
                    (session_id,),
                ).fetchone()[0]
            )

    if need_export_cnt <= 0:
        raise HTTPException(status_code=400, detail="当前没有符合条件的可导出学员照片（请先完成人物分拣）")

    try:
        quota_res = check_and_consume_export_quota(need_export_cnt)
    except PermissionError as pe:
        raise HTTPException(status_code=402, detail=str(pe))

    def task(progress_cb: Any) -> dict[str, Any]:
        return export_session_packages(
            session_id=session_id,
            target_root=req.target_root.strip(),
            format_mode=req.format_mode,
            create_zip=req.create_zip,
            include_unassigned=req.include_unassigned,
            include_unconfirmed=req.include_unconfirmed,
            include_staff_folders=req.include_staff_folders,
            resize_max_px=req.resize_max_px,
            lang=req.lang,
            progress_cb=progress_cb,
        )

    jid = create_bg_job("export", "按教练课堂与学员打包导出照片", task)
    return {"job_id": jid, "quota": quota_res}


# ==================== 第三方通用云端视觉大模型增强识别 ====================


class CloudConfigUpdateRequest(BaseModel):
    provider: str = "qwen"
    protocol: str = "openai_compat"
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    proxy: str = ""
    concurrency: int = 2
    batch_size: int = 4


class CloudEnhanceRequest(BaseModel):
    scope: str = "uncertain_only"  # 'uncertain_only' | 'all_auto'


@app.get("/api/cloud/config")
def api_get_cloud_config() -> dict[str, Any]:
    return get_public_cloud_config()


@app.post("/api/cloud/config")
def api_save_cloud_config(req: CloudConfigUpdateRequest) -> dict[str, Any]:
    save_cloud_config(req.model_dump())
    return get_public_cloud_config()


@app.post("/api/cloud/test")
def api_test_cloud_config(req: CloudConfigUpdateRequest) -> dict[str, Any]:
    try:
        return test_cloud_connection(req.model_dump())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/sessions/{session_id}/cloud-enhance")
def api_cloud_enhance_session(session_id: int, req: CloudEnhanceRequest) -> dict[str, str]:
    save_undo_snapshot(session_id, "云端AI增强识别")

    def task(progress_cb: Any) -> dict[str, Any]:
        return run_cloud_vision_enhance(
            session_id=session_id,
            scope=req.scope,
            progress_cb=progress_cb,
        )

    jid = create_bg_job("cloud_enhance", "云端多模态视觉大模型增强识别", task)
    return {"job_id": jid}


# ==================== 多轮检测效果持续评测实验室 (Benchmark Lab) ====================


class BenchmarkCreateRequest(BaseModel):
    session_id: int
    suite_name: str = ""
    anchors_per_student: int = 1


class BenchmarkImportFolderRequest(BaseModel):
    folder_dir: str
    suite_name: str = ""
    anchors_per_student: int = 1
    scene_type: str = "surf"


class BenchmarkRunRequest(BaseModel):
    round_label: str = ""
    engine_mode: str = "local"  # 'local' | 'hybrid_cloud'
    burst_gap_sec: float = 2.5
    face_high_thresh: float = 0.42
    enable_clothing_fallback: bool = True
    ignore_staff: bool = True


class BenchmarkSweepRequest(BaseModel):
    ignore_staff: bool = True


@app.get("/api/benchmarks")
def api_list_benchmarks(suite_id: int | None = None) -> dict[str, Any]:
    return list_benchmarks_and_runs(suite_id)


@app.post("/api/benchmarks/create")
def api_create_benchmark(req: BenchmarkCreateRequest) -> dict[str, Any]:
    try:
        return create_benchmark_from_session(
            session_id=req.session_id,
            suite_name=req.suite_name,
            anchors_per_student=req.anchors_per_student,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/benchmarks/import-folder")
def api_import_benchmark_folder(req: BenchmarkImportFolderRequest) -> dict[str, str]:
    folder_dir = (req.folder_dir or "").strip()
    if not folder_dir:
        raise HTTPException(status_code=400, detail="请先选择标准答案照片文件夹路径")

    def task(progress_cb: Any) -> dict[str, Any]:
        return create_benchmark_from_folder(
            folder_dir=folder_dir,
            suite_name=req.suite_name,
            anchors_per_student=req.anchors_per_student,
            scene_type=req.scene_type,
            progress_cb=progress_cb,
        )

    jid = create_bg_job("benchmark_import_folder", "正在导入已分类标准答案文件夹并提取全量特征", task)
    return {"job_id": jid}


@app.post("/api/benchmarks/{suite_id}/run")
def api_run_benchmark_round(suite_id: int, req: BenchmarkRunRequest) -> dict[str, str]:
    def task(progress_cb: Any) -> dict[str, Any]:
        return run_benchmark_round(
            suite_id=suite_id,
            round_label=req.round_label,
            engine_mode=req.engine_mode,
            burst_gap_sec=req.burst_gap_sec,
            face_high_thresh=req.face_high_thresh,
            enable_clothing_fallback=req.enable_clothing_fallback,
            ignore_staff=req.ignore_staff,
            progress_cb=progress_cb,
        )

    jid = create_bg_job("benchmark_run", "正在沙盒中运行单轮盲测与错题对比", task)
    return {"job_id": jid}


@app.post("/api/benchmarks/{suite_id}/sweep")
def api_run_benchmark_sweep(suite_id: int, req: BenchmarkSweepRequest | None = None) -> dict[str, str]:
    ignore_staff = True if req is None else bool(req.ignore_staff)

    def task(progress_cb: Any) -> dict[str, Any]:
        return run_parameter_sweep(suite_id=suite_id, ignore_staff=ignore_staff, progress_cb=progress_cb)

    jid = create_bg_job("benchmark_sweep", "正在自动执行 4 轮多参数对比寻优实验", task)
    return {"job_id": jid}


@app.delete("/api/benchmarks/{suite_id}")
def api_delete_benchmark(suite_id: int) -> dict[str, bool]:
    with get_conn() as conn:
        conn.execute("DELETE FROM benchmark_suites WHERE id = ?", (suite_id,))
    return {"ok": True}


# ==================== 微信公众号动态验证码登录 & 兑换码(CDKey)充值系统 ====================


class WeChatSimulateCodeRequest(BaseModel):
    wechat_user_tag: str = "surfer_photographer_01"


class WeChatCodeLoginRequest(BaseModel):
    code: str


class EmailSendCodeRequest(BaseModel):
    email: str


class EmailVerifyLoginRequest(BaseModel):
    email: str
    code: str


class RedeemCdkeyRequest(BaseModel):
    cdkey: str


class UnbindDeviceRequest(BaseModel):
    machine_id: str


class AdminDashboardRequest(BaseModel):
    supabase_service_key: str = ""


class AdminGenerateCdkeysRequest(BaseModel):
    count: int = 10
    add_days: int = 30
    add_credits: int = 0
    plan_name: str = "冲浪旺季月卡"
    batch_tag: str = ""
    supabase_service_key: str = ""


class AdminAuthConfigUpdateRequest(BaseModel):
    supabase_url: str = ""
    supabase_anon_key: str = ""
    wechat_mp_name: str = "冲浪分片助手公众号"
    wechat_qr_image_url: str = ""
    wechat_reply_keyword: str = "登录"
    free_trial_export_limit: int = 20
    purchase_tip: str = ""
    bundle_for_exe: bool = False


@app.get("/api/auth/status")
def api_get_auth_status(force_online: bool = False) -> dict[str, Any]:
    return get_client_auth_status(force_online=force_online)


@app.post("/api/auth/simulate-mp-code")
def api_simulate_mp_code(req: WeChatSimulateCodeRequest) -> dict[str, Any]:
    try:
        return simulate_wechat_mp_login_code(req.wechat_user_tag)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/login")
def api_auth_login(req: WeChatCodeLoginRequest) -> dict[str, Any]:
    try:
        return login_with_wechat_code(req.code)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/email/send-code")
def api_auth_email_send_code(req: EmailSendCodeRequest) -> dict[str, Any]:
    try:
        return send_email_login_code(req.email)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/email/login")
def api_auth_email_login(req: EmailVerifyLoginRequest) -> dict[str, Any]:
    try:
        return login_with_email_code(req.email, req.code)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/redeem")
def api_auth_redeem(req: RedeemCdkeyRequest) -> dict[str, Any]:
    try:
        return redeem_cdkey_for_current_user(req.cdkey)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/unbind-device")
def api_auth_unbind_device(req: UnbindDeviceRequest) -> dict[str, Any]:
    try:
        return unbind_user_device(req.machine_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/auth/logout")
def api_auth_logout() -> dict[str, Any]:
    return logout_current_user()


@app.post("/api/admin/dashboard")
def api_admin_dashboard(req: AdminDashboardRequest) -> dict[str, Any]:
    try:
        return admin_get_dashboard(supabase_service_key=req.supabase_service_key)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/admin/generate-cdkeys")
def api_admin_generate_cdkeys(req: AdminGenerateCdkeysRequest) -> dict[str, Any]:
    try:
        return admin_generate_cdkeys(
            count=req.count,
            add_days=req.add_days,
            add_credits=req.add_credits,
            plan_name=req.plan_name,
            batch_tag=req.batch_tag,
            supabase_service_key=req.supabase_service_key,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/admin/auth-config")
def api_admin_save_auth_config(req: AdminAuthConfigUpdateRequest) -> dict[str, Any]:
    try:
        payload = req.model_dump()
        bundle = bool(payload.pop("bundle_for_exe", False))
        return save_auth_backend_config(payload, bundle_for_exe=bundle)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
