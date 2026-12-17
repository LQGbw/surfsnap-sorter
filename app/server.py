"""FastAPI 本地服务后端：提供存储卡探测、异步扫描/AI识别进度、多人合照框选建档、拖拽分拣与百度网盘导出接口。"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.ai_engine import (
    BOARD_COLOR_PRESETS,
    analyze_single_photo,
    auto_classify_session,
    auto_cluster_unknown_faces,
    bind_anchor_photo_to_student,
    check_models_ready,
)
from app.database import append_student_embeddings, get_conn, init_db, upsert_photo_tag
from app.exporter import detect_baidu_netdisk_dirs, export_session_packages
from app.paths import AVATARS_DIR, STATIC_DIR, THUMBS_DIR, ensure_runtime_dirs
from app.sd_scanner import list_camera_drives, regroup_bursts, scan_folder_into_session

ensure_runtime_dirs()
init_db()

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


class StudentUpdateRequest(BaseModel):
    name: str | None = None
    class_id: int | None = -1  # -1 表示不修改，None 表示移出课堂
    note: str | None = None
    board_color: str | None = None


class StudentMergeRequest(BaseModel):
    source_student_id: int
    target_student_id: int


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


class BatchAssignRequest(BaseModel):
    photo_ids: list[int]
    student_id: int | None = None
    mode: str = "replace"  # 'replace' (移至该学员) | 'add' (合照追加该学员) | 'remove' (从该学员移除) | 'clear' (清空归未识别) | 'confirm' (确认待核对)
    apply_whole_burst: bool = False


class ExportRequest(BaseModel):
    target_root: str = ""
    format_mode: str = "jpg_preferred"
    create_zip: bool = False
    include_unassigned: bool = False
    include_unconfirmed: bool = True
    resize_max_px: int = 0


class FolderActionRequest(BaseModel):
    path: str = ""
    title: str = "选择文件夹"


# ==================== 页面与系统接口 ====================


@app.get("/")
def serve_index() -> FileResponse:
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="前端页面未找到")
    return FileResponse(str(index_file))


@app.get("/api/system/info")
def api_system_info() -> dict[str, Any]:
    with get_conn() as conn:
        sessions = [
            dict(r)
            for r in conn.execute("SELECT * FROM sessions ORDER BY id DESC LIMIT 30").fetchall()
        ]
    return {
        "camera_drives": list_camera_drives(),
        "baidu_dirs": detect_baidu_netdisk_dirs(),
        "models": check_models_ready(),
        "board_presets": [
            {"key": k, "label": v["label"]} for k, v in BOARD_COLOR_PRESETS.items()
        ],
        "sessions": sessions,
    }


@app.post("/api/system/pick-folder")
def api_pick_folder(req: FolderActionRequest) -> dict[str, str]:
    """调用 Windows 原生目录选择对话框，方便摄影师直接点选 SD 卡或百度网盘文件夹。"""
    chosen = ""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        initial = req.path if (req.path and os.path.exists(req.path)) else ""
        chosen = filedialog.askdirectory(title=req.title or "选择文件夹", initialdir=initial or None)
        root.destroy()
    except Exception:
        # PowerShell FolderBrowserDialog 兜底
        if os.name == "nt":
            ps_cmd = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                f"$f.Description = '{req.title}'; "
                "if ($f.ShowDialog() -eq 'OK') { Write-Output $f.SelectedPath }"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=120,
            )
            chosen = (out.stdout or "").strip()

    return {"path": str(Path(chosen).resolve()) if chosen else ""}


@app.post("/api/system/open-folder")
def api_open_folder(req: FolderActionRequest) -> dict[str, bool]:
    if not req.path or not os.path.exists(req.path):
        raise HTTPException(status_code=404, detail="目录不存在")
    if os.name == "nt":
        os.startfile(req.path)  # type: ignore[attr-defined]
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
        return scan_folder_into_session(
            source_dir=src,
            session_name=req.session_name.strip(),
            date_filter=req.date_filter.strip(),
            burst_gap_sec=req.burst_gap_sec,
            progress_cb=progress_cb,
        )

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
                       capture_ts, capture_str, burst_id, burst_index, burst_size, width, height, ai_processed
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

    tags_by_photo: dict[int, list[dict[str, Any]]] = {}
    count_by_student: dict[int, int] = {}
    review_by_student: dict[int, int] = {}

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

    students = []
    for s in students_raw:
        sid = int(s["id"])
        f_cnt = len(json.loads(s.get("face_embeddings_json") or "[]"))
        c_cnt = len(json.loads(s.get("cloth_embeddings_json") or "[]"))
        b_cnt = len(json.loads(s.get("board_embeddings_json") or "[]"))
        b_col = s.get("board_color") or ""
        b_label = BOARD_COLOR_PRESETS[b_col]["label"] if b_col in BOARD_COLOR_PRESETS else ""
        students.append(
            {
                "id": sid,
                "class_id": s["class_id"],
                "name": s["name"],
                "note": s["note"],
                "board_color": b_col,
                "board_color_label": b_label,
                "avatar_url": f"/avatars/{s['avatar_path']}" if s["avatar_path"] else "",
                "face_proto_count": f_cnt,
                "cloth_proto_count": c_cnt,
                "board_proto_count": b_cnt + (1 if b_col in BOARD_COLOR_PRESETS else 0),
                "photo_count": count_by_student.get(sid, 0),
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
        fmt_badge = "RAW+JPG" if (has_jpg and has_raw) else ("ARW/RAW" if has_raw else "JPG")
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
        "session": dict(sess),
        "classes": classes,
        "students": students,
        "photos": photos_out,
        "stats": {
            "total_photos": len(photos_out),
            "assigned_photos": len(photos_out) - unassigned_cnt,
            "unassigned_photos": unassigned_cnt,
            "needs_review_photos": review_total_cnt,
        },
    }


@app.delete("/api/sessions/{session_id}")
def api_delete_session(session_id: int) -> dict[str, bool]:
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    return {"ok": True}


@app.post("/api/sessions/{session_id}/regroup-bursts")
def api_regroup_bursts(session_id: int, req: BurstGapRequest) -> dict[str, Any]:
    gap = max(0.3, min(30.0, req.burst_gap_sec))
    cnt = regroup_bursts(session_id, burst_gap_sec=gap)
    return {"burst_count": cnt, "burst_gap_sec": gap}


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
        conn.execute("DELETE FROM classes WHERE id = ?", (class_id,))
    return {"ok": True}


@app.post("/api/sessions/{session_id}/students")
def api_create_student(session_id: int, req: StudentCreateRequest) -> dict[str, Any]:
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请输入学员姓名")
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO students (session_id, class_id, name, note, board_color, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                req.class_id,
                req.name.strip(),
                req.note.strip(),
                req.board_color.strip(),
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
            raise HTTPException(status_code=404, detail="学员不存在")
        new_name = req.name.strip() if (req.name is not None and req.name.strip()) else row["name"]
        new_cls = row["class_id"] if req.class_id == -1 else req.class_id
        new_note = req.note.strip() if req.note is not None else row["note"]
        new_bcol = req.board_color.strip() if req.board_color is not None else (row["board_color"] or "")
        conn.execute(
            "UPDATE students SET name = ?, class_id = ?, note = ?, board_color = ? WHERE id = ?",
            (new_name, new_cls, new_note, new_bcol, student_id),
        )
        updated = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    return dict(updated)


@app.delete("/api/students/{student_id}")
def api_delete_student(student_id: int) -> dict[str, bool]:
    with get_conn() as conn:
        conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
    return {"ok": True}


@app.post("/api/sessions/{session_id}/merge-students")
def api_merge_students(session_id: int, req: StudentMergeRequest) -> dict[str, bool]:
    """将自动聚类拆散的两个同人簇一键合并（合并全部特征向量与已归类照片）。"""
    if req.source_student_id == req.target_student_id:
        return {"ok": True}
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
    student_id = req.student_id
    if not student_id:
        if not req.new_student_name.strip():
            raise HTTPException(status_code=400, detail="请选择现有学员或输入新学员姓名")
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO students (session_id, class_id, name, note, board_color, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    req.class_id,
                    req.new_student_name.strip(),
                    "",
                    req.board_color.strip(),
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


@app.post("/api/sessions/{session_id}/auto-cluster")
def api_auto_cluster(session_id: int, req: ClusterRequest) -> dict[str, str]:
    def task(progress_cb: Any) -> dict[str, Any]:
        cluster_res = auto_cluster_unknown_faces(
            session_id=session_id,
            default_class_id=req.default_class_id,
            max_new_students=req.max_new_students,
            progress_cb=progress_cb,
        )
        if cluster_res.get("created_students", 0) > 0:
            classify_res = auto_classify_session(
                session_id=session_id,
                fast_burst_mode=True,
                enable_clothing_fallback=True,
                clear_previous_auto=False,
                progress_cb=progress_cb,
            )
            cluster_res["classify"] = classify_res
        return cluster_res

    jid = create_bg_job("cluster", "自动发现全部人物并按连拍归类", task)
    return {"job_id": jid}


@app.post("/api/sessions/{session_id}/assign-tags")
def api_batch_assign_tags(session_id: int, req: BatchAssignRequest) -> dict[str, Any]:
    """支持拖拽改分、批量归类、多人合照追加标签、整组连拍同步移动与一键确认核对。"""
    if not req.photo_ids:
        return {"updated": 0}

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
def api_export_session(session_id: int, req: ExportRequest) -> dict[str, str]:
    def task(progress_cb: Any) -> dict[str, Any]:
        return export_session_packages(
            session_id=session_id,
            target_root=req.target_root.strip(),
            format_mode=req.format_mode,
            create_zip=req.create_zip,
            include_unassigned=req.include_unassigned,
            include_unconfirmed=req.include_unconfirmed,
            resize_max_px=req.resize_max_px,
            progress_cb=progress_cb,
        )

    jid = create_bg_job("export", "按教练课堂与学员打包导出照片", task)
    return {"job_id": jid}
