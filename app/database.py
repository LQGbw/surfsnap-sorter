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

            CREATE INDEX IF NOT EXISTS idx_photos_session_ts ON photos(session_id, capture_ts);
            CREATE INDEX IF NOT EXISTS idx_photos_session_burst ON photos(session_id, burst_id);
            CREATE INDEX IF NOT EXISTS idx_tags_session_student ON photo_tags(session_id, student_id);
            CREATE INDEX IF NOT EXISTS idx_tags_photo ON photo_tags(photo_id);
            """
        )
        # 兼容已有数据库的平滑列升级（新增冲浪板特征与物体框列）
        for alter_sql in (
            "ALTER TABLE students ADD COLUMN board_color TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE students ADD COLUMN board_embeddings_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE photos ADD COLUMN board_vec_json TEXT NOT NULL DEFAULT '[]'",
            "ALTER TABLE photos ADD COLUMN objects_json TEXT NOT NULL DEFAULT '[]'",
        ):
            try:
                conn.execute(alter_sql)
            except sqlite3.OperationalError:
                pass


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
