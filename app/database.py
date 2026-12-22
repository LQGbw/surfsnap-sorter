"""SQLite 本地数据库：管理扫描批次、照片资产(ARW+JPG绑定)、连拍序列、课堂、学员与识别结果。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

from app.paths import DB_PATH, ensure_runtime_dirs

_DB_LOCK = threading.RLock()


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    ensure_runtime_dirs()
    with _DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    """初始化所有核心数据表。"""
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_dir TEXT NOT NULL,
                session_date TEXT NOT NULL,
                scene_type TEXT NOT NULL DEFAULT 'surf',
                min_target_photos INTEGER NOT NULL DEFAULT 15,
                burst_gap_sec REAL NOT NULL DEFAULT 2.5,
                photo_count INTEGER NOT NULL DEFAULT 0,
                burst_count INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS classes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                coach_name TEXT NOT NULL DEFAULT '',
                time_slot TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '#0ea5e9',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                class_id INTEGER REFERENCES classes(id) ON DELETE SET NULL,
                name TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                board_color TEXT NOT NULL DEFAULT '',
                is_staff INTEGER NOT NULL DEFAULT 0,
                avatar_path TEXT NOT NULL DEFAULT '',
                face_embeddings_json TEXT NOT NULL DEFAULT '[]',
                cloth_embeddings_json TEXT NOT NULL DEFAULT '[]',
                board_embeddings_json TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                stem TEXT NOT NULL,
                folder_rel TEXT NOT NULL DEFAULT '',
                jpg_path TEXT NOT NULL DEFAULT '',
                raw_path TEXT NOT NULL DEFAULT '',
                thumb_path TEXT NOT NULL DEFAULT '',
                capture_ts REAL NOT NULL DEFAULT 0,
                capture_str TEXT NOT NULL DEFAULT '',
                burst_id INTEGER NOT NULL DEFAULT 0,
                burst_index INTEGER NOT NULL DEFAULT 0,
                burst_size INTEGER NOT NULL DEFAULT 1,
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                ai_processed INTEGER NOT NULL DEFAULT 0,
                faces_json TEXT NOT NULL DEFAULT '[]',
                cloth_vec_json TEXT NOT NULL DEFAULT '[]',
                board_vec_json TEXT NOT NULL DEFAULT '[]',
                objects_json TEXT NOT NULL DEFAULT '[]',
                UNIQUE(session_id, folder_rel, stem)
            );

            CREATE TABLE IF NOT EXISTS photo_tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
                student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
                confidence REAL NOT NULL DEFAULT 1.0,
                source TEXT NOT NULL DEFAULT 'manual',
                needs_review INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                UNIQUE(photo_id, student_id)
            );

            CREATE TABLE IF NOT EXISTS undo_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                action_label TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_photos_session_ts ON photos(session_id, capture_ts);
            CREATE INDEX IF NOT EXISTS idx_photos_session_burst ON photos(session_id, burst_id);
            CREATE INDEX IF NOT EXISTS idx_tags_session_student ON photo_tags(session_id, student_id);
            CREATE INDEX IF NOT EXISTS idx_tags_photo ON photo_tags(photo_id);
            CREATE INDEX IF NOT EXISTS idx_undo_session ON undo_history(session_id, id);
            """
        )
        # 兼容已有数据库的平滑列升级（新增冲浪板特征、多场景模式、防漏拍达标线与教练免预警列）
        for alter_sql in (
            "ALTER TABLE sessions ADD COLUMN scene_type TEXT NOT NULL DEFAULT 'surf'",
            "ALTER TABLE sessions ADD COLUMN min_target_photos INTEGER NOT NULL DEFAULT 15",
            "ALTER TABLE students ADD COLUMN board_color TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE students ADD COLUMN is_staff INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE students ADD COLUMN board_embeddings_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE photos ADD COLUMN board_vec_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE photos ADD COLUMN objects_json TEXT NOT NULL DEFAULT '[]'",
        ):
            try:
                conn.execute(alter_sql)
            except sqlite3.OperationalError:
                pass
        # 自动把名字里含“教练/老师/领队”的存量角色标记为免漏拍预警的工作人员
        conn.execute(
            "UPDATE students SET is_staff = 1 WHERE is_staff = 0 AND (name LIKE '%教练%' OR name LIKE '%老师%' OR name LIKE '%领队%' OR name LIKE '%助教%')"
        )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def append_student_embeddings(
    student_id: int,
    face_vec: list[float] | None = None,
    cloth_vec: list[float] | None = None,
    board_vec: list[float] | None = None,
    avatar_rel: str | None = None,
    max_prototypes: int = 8,
) -> None:
    """为学员追加人脸原型向量、防晒服衣着向量与冲浪板/滑板外观向量（支持多角度多张样本融合）。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT face_embeddings_json, cloth_embeddings_json, board_embeddings_json, avatar_path FROM students WHERE id = ?",
            (student_id,),
        ).fetchone()
        if not row:
            return
        faces: list[list[float]] = json.loads(row["face_embeddings_json"] or "[]")
        cloths: list[list[float]] = json.loads(row["cloth_embeddings_json"] or "[]")
        boards: list[list[float]] = json.loads(row["board_embeddings_json"] or "[]")
        avatar = row["avatar_path"] or ""

        if face_vec:
            faces.append(face_vec)
            if len(faces) > max_prototypes:
                faces = faces[-max_prototypes:]
        if cloth_vec:
            cloths.append(cloth_vec)
            if len(cloths) > max_prototypes:
                cloths = cloths[-max_prototypes:]
        if board_vec:
            boards.append(board_vec)
            if len(boards) > max_prototypes:
                boards = boards[-max_prototypes:]
        if avatar_rel and not avatar:
            avatar = avatar_rel
        elif avatar_rel and face_vec:
            # 有清晰人脸头像时优先更新头像
            avatar = avatar_rel

        conn.execute(
            """
            UPDATE students
            SET face_embeddings_json = ?, cloth_embeddings_json = ?, board_embeddings_json = ?, avatar_path = ?
            WHERE id = ?
            """,
            (json.dumps(faces), json.dumps(cloths), json.dumps(boards), avatar, student_id),
        )


def upsert_photo_tag(
    session_id: int,
    photo_id: int,
    student_id: int,
    confidence: float,
    source: str,
    needs_review: int = 0,
    replace_existing_auto: bool = False,
) -> None:
    """给照片打上学籍/人物标签；支持多人合照同时绑定多个学员。"""
    now = time.time()
    with get_conn() as conn:
        if replace_existing_auto:
            conn.execute(
                "DELETE FROM photo_tags WHERE photo_id = ? AND source != 'manual'",
                (photo_id,),
            )
        existing = conn.execute(
            "SELECT id, source, confidence FROM photo_tags WHERE photo_id = ? AND student_id = ?",
            (photo_id, student_id),
        ).fetchone()
        if existing:
            if existing["source"] == "manual" and source != "manual":
                return
            conn.execute(
                """
                UPDATE photo_tags
                SET confidence = ?, source = ?, needs_review = ?, created_at = ?
                WHERE id = ?
                """,
                (confidence, source, needs_review, now, existing["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO photo_tags (session_id, photo_id, student_id, confidence, source, needs_review, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, photo_id, student_id, confidence, source, needs_review, now),
            )


def save_undo_snapshot(session_id: int, action_label: str, max_steps: int = 25) -> None:
    """在执行任何修改/拖拽/合并/删除/分拣动作前保存完整快照，支持 Ctrl+Z 多步无损撤销。"""
    with get_conn() as conn:
        sess = conn.execute(
            "SELECT burst_gap_sec, burst_count FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if not sess:
            return

        classes = [
            dict(r) for r in conn.execute("SELECT * FROM classes WHERE session_id = ?", (session_id,)).fetchall()
        ]
        students = [
            dict(r) for r in conn.execute("SELECT * FROM students WHERE session_id = ?", (session_id,)).fetchall()
        ]
        tags = [
            dict(r) for r in conn.execute("SELECT * FROM photo_tags WHERE session_id = ?", (session_id,)).fetchall()
        ]
        bursts = [
            [int(r["id"]), int(r["burst_id"]), int(r["burst_index"]), int(r["burst_size"])]
            for r in conn.execute(
                "SELECT id, burst_id, burst_index, burst_size FROM photos WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        ]

        payload = json.dumps(
            {
                "burst_gap_sec": sess["burst_gap_sec"],
                "burst_count": sess["burst_count"],
                "classes": classes,
                "students": students,
                "tags": tags,
                "bursts": bursts,
            },
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO undo_history (session_id, action_label, snapshot_json, created_at) VALUES (?, ?, ?, ?)",
            (session_id, action_label, payload, time.time()),
        )
        # 保留最近 max_steps 步历史，自动清理更早的快照
        conn.execute(
            """
            DELETE FROM undo_history
            WHERE session_id = ? AND id NOT IN (
                SELECT id FROM undo_history WHERE session_id = ? ORDER BY id DESC LIMIT ?
            )
            """,
            (session_id, session_id, max_steps),
        )


def get_undo_info(session_id: int) -> dict[str, Any]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, action_label FROM undo_history WHERE session_id = ? ORDER BY id DESC",
            (session_id,),
        ).fetchall()
    return {
        "count": len(rows),
        "last_action": rows[0]["action_label"] if rows else "",
    }


def restore_last_undo(session_id: int) -> dict[str, Any]:
    """弹出最近一步快照并恢复整个批次的课堂、学员、照片标签与连拍分组状态。"""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, action_label, snapshot_json FROM undo_history WHERE session_id = ? ORDER BY id DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if not row:
            return {"undone": False, "message": "当前没有可撤销的操作"}

        snap = json.loads(row["snapshot_json"])
        action_label = row["action_label"]

        # 恢复连拍分组字段
        if snap.get("bursts"):
            conn.executemany(
                "UPDATE photos SET burst_id = ?, burst_index = ?, burst_size = ? WHERE id = ?",
                [(b[1], b[2], b[3], b[0]) for b in snap["bursts"]],
            )
        conn.execute(
            "UPDATE sessions SET burst_gap_sec = ?, burst_count = ? WHERE id = ?",
            (snap.get("burst_gap_sec", 2.5), snap.get("burst_count", 0), session_id),
        )

        # 清空当前标签、学员与课堂后按原主键完整还原
        conn.execute("DELETE FROM photo_tags WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM students WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM classes WHERE session_id = ?", (session_id,))

        for c in snap.get("classes", []):
            conn.execute(
                """
                INSERT INTO classes (id, session_id, name, coach_name, time_slot, color, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (c["id"], c["session_id"], c["name"], c["coach_name"], c["time_slot"], c["color"], c["created_at"]),
            )

        for s in snap.get("students", []):
            conn.execute(
                """
                INSERT INTO students
                (id, session_id, class_id, name, note, board_color, is_staff, avatar_path, face_embeddings_json, cloth_embeddings_json, board_embeddings_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s["id"],
                    s["session_id"],
                    s["class_id"],
                    s["name"],
                    s.get("note", ""),
                    s.get("board_color", ""),
                    int(s.get("is_staff", 0)),
                    s.get("avatar_path", ""),
                    s.get("face_embeddings_json", "[]"),
                    s.get("cloth_embeddings_json", "[]"),
                    s.get("board_embeddings_json", "[]"),
                    s["created_at"],
                ),
            )

        for t in snap.get("tags", []):
            conn.execute(
                """
                INSERT INTO photo_tags (id, session_id, photo_id, student_id, confidence, source, needs_review, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    t["id"],
                    t["session_id"],
                    t["photo_id"],
                    t["student_id"],
                    t["confidence"],
                    t["source"],
                    t["needs_review"],
                    t["created_at"],
                ),
            )

        conn.execute("DELETE FROM undo_history WHERE id = ?", (row["id"],))
        rem = conn.execute(
            "SELECT COUNT(*) AS cnt FROM undo_history WHERE session_id = ?", (session_id,)
        ).fetchone()["cnt"]

    return {"undone": True, "action_label": action_label, "remaining": int(rem)}
