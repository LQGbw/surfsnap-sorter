"""多轮检测与识别效果持续评测 Pipeline (Benchmark & Continuous Evaluation Engine)。

核心能力：
1. 一键将任意人工核对完毕的真实冲浪批次冻结为《金标准测试集 (Ground Truth Benchmark)》；
2. 独立沙盒重跑评测（绝不污染或覆盖用户正在分拣的正式批次数据）：
   - 支持自定义评测参数：连拍间隔 `burst_gap_sec`、人脸高/低阈值、板色+防晒服开关、纯本地 vs 本地+云端API混合模式；
   - 支持锚点模拟：自动为每位人物抽取 N 张标准定妆/初始代表照作为已知档案，评测其余全部海里照片的真实识别率；
3. 精细化多维指标计算：
   - Micro Precision (精确率/防发错率)、Recall (召回率/防漏发率)、F1-Score、Exact Match (整图完全一致率)、耗时；
   - 按识别信号渠道拆解准确率：人脸直认 / 连拍关联 / 板色+防晒服 / 云端大模型；
   - 自动生成《错题本》(False Positives 误分、False Negatives 漏认、多人漏判/多判明细，附带缩略图)；
4. 多轮评测历史持久化与参数网格自动寻优 (Auto Parameter Sweep)，持续追踪每一轮算法/模型迭代是变好了还是退步了。
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import app.ai_engine as ai_mod
from app.cloud_ai import run_cloud_vision_enhance
from app.database import append_student_embeddings, get_conn
from app.paths import DATA_DIR, ensure_runtime_dirs
from app.sd_scanner import regroup_bursts

BENCHMARKS_DIR = DATA_DIR / "benchmarks"
REPORTS_DIR = BENCHMARKS_DIR / "reports"


def ensure_benchmark_dirs() -> None:
    ensure_runtime_dirs()
    os.makedirs(BENCHMARKS_DIR, exist_ok=True)
    os.makedirs(REPORTS_DIR, exist_ok=True)


def init_benchmark_tables() -> None:
    ensure_benchmark_dirs()
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS benchmark_suites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_session_id INTEGER NOT NULL,
                photo_count INTEGER NOT NULL DEFAULT 0,
                labeled_photo_count INTEGER NOT NULL DEFAULT 0,
                student_count INTEGER NOT NULL DEFAULT 0,
                spec_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS benchmark_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                suite_id INTEGER NOT NULL REFERENCES benchmark_suites(id) ON DELETE CASCADE,
                round_label TEXT NOT NULL,
                engine_mode TEXT NOT NULL DEFAULT 'local',
                params_json TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                errors_json TEXT NOT NULL,
                duration_sec REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );
            """
        )


# ==================== 1. 冻结真实核对批次为“金标准基准测试集” ====================


def create_benchmark_from_session(
    session_id: int,
    suite_name: str = "",
    anchors_per_student: int = 1,
) -> dict[str, Any]:
    """
    将用户当前已核对好的批次快照保存为标准答案测试集：
    - 记录所有人物档案及每人最清晰的 `anchors_per_student` 张锚点照片（评测时仅把这几张喂给 AI 当已知定妆照，考 AI 认其余所有照片！）；
    - 记录每张照片当前的真实人物归属列表作为 Ground Truth。
    """
    init_benchmark_tables()
    with get_conn() as conn:
        sess = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not sess:
            raise ValueError("源批次不存在")

        students = [
            dict(r)
            for r in conn.execute("SELECT * FROM students WHERE session_id = ? ORDER BY id ASC", (session_id,)).fetchall()
        ]
        if not students:
            raise ValueError("该批次暂无学员数据，请先完成人物分拣核对后再保存为评测基准集")

        photos = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM photos WHERE session_id = ? ORDER BY capture_ts ASC, stem ASC",
                (session_id,),
            ).fetchall()
        ]
        tags = [
            dict(r)
            for r in conn.execute("SELECT * FROM photo_tags WHERE session_id = ?", (session_id,)).fetchall()
        ]

    if not tags:
        raise ValueError("该批次还没有已归类的照片，请先整理好标准答案后再创建基准集")

    # 按 stem 索引标准答案
    pid_to_stem = {int(p["id"]): p["stem"] for p in photos}
    sid_to_key = {int(s["id"]): f"stu_{idx+1}" for idx, s in enumerate(students)}

    gt_by_stem: dict[str, list[str]] = {p["stem"]: [] for p in photos}
    student_candidate_anchors: dict[str, list[tuple[int, float, str]]] = {k: [] for k in sid_to_key.values()}
    prio = {"manual": 5, "face": 4, "cloud_ai": 3, "burst_manual": 2, "burst_face": 2}

    # 单人照片优先作为干净的定妆锚点（避免拿多人合照当单人锚点引起歧义）
    tag_count_per_pid: dict[int, int] = {}
    for t in tags:
        pid = int(t["photo_id"])
        tag_count_per_pid[pid] = tag_count_per_pid.get(pid, 0) + 1

    for t in tags:
        pid = int(t["photo_id"])
        sid = int(t["student_id"])
        if pid not in pid_to_stem or sid not in sid_to_key:
            continue
        stem = pid_to_stem[pid]
        skey = sid_to_key[sid]
        if skey not in gt_by_stem[stem]:
            gt_by_stem[stem].append(skey)
        solo_bonus = 10 if tag_count_per_pid.get(pid, 1) == 1 else 0
        sc = solo_bonus + prio.get(t["source"], 1)
        student_candidate_anchors[skey].append((sc, float(t["confidence"]), stem))

    students_spec = []
    anchor_stems_set: set[str] = set()
    for idx, s in enumerate(students):
        skey = f"stu_{idx+1}"
        cands = sorted(student_candidate_anchors[skey], key=lambda x: (x[0], x[1]), reverse=True)
        chosen_anchors = [c[2] for c in cands[: max(1, anchors_per_student)]]
        anchor_stems_set.update(chosen_anchors)
        students_spec.append(
            {
                "key": skey,
                "name": s["name"],
                "board_color": s.get("board_color") or "",
                "note": s.get("note") or "",
                "avatar_path": s.get("avatar_path") or "",
                "anchor_stems": chosen_anchors,
                # 同时保留当前已校正的人脸原型以支持无锚点帧角色
                "fallback_face_vecs": json.loads(s.get("face_embeddings_json") or "[]")[:2],
                "fallback_cloth_vecs": json.loads(s.get("cloth_embeddings_json") or "[]")[:2],
                "fallback_board_vecs": json.loads(s.get("board_embeddings_json") or "[]")[:2],
            }
        )

    photos_spec = [
        {
            "stem": p["stem"],
            "folder_rel": p["folder_rel"],
            "jpg_path": p["jpg_path"],
            "raw_path": p["raw_path"],
            "thumb_path": p["thumb_path"],
            "capture_ts": p["capture_ts"],
            "capture_str": p["capture_str"],
            "width": p["width"],
            "height": p["height"],
            "faces_json": p["faces_json"],
            "cloth_vec_json": p["cloth_vec_json"],
            "board_vec_json": p["board_vec_json"],
            "objects_json": p["objects_json"],
            "ai_processed": p["ai_processed"],
            "gt_students": gt_by_stem.get(p["stem"], []),
            "is_anchor": p["stem"] in anchor_stems_set,
        }
        for p in photos
    ]

    labeled_cnt = sum(1 for ps in photos_spec if ps["gt_students"])
    if not suite_name.strip():
        suite_name = f"基准集_{sess['name']}_{datetime.now().strftime('%m%d_%H%M')}"

    spec_obj = {
        "source_session_name": sess["name"],
        "source_dir": sess["source_dir"],
        "default_burst_gap_sec": sess["burst_gap_sec"],
        "anchors_per_student": anchors_per_student,
        "students": students_spec,
        "photos": photos_spec,
    }

    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO benchmark_suites
            (name, source_session_id, photo_count, labeled_photo_count, student_count, spec_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                suite_name.strip(),
                session_id,
                len(photos_spec),
                labeled_cnt,
                len(students_spec),
                json.dumps(spec_obj, ensure_ascii=False),
                time.time(),
            ),
        )
        suite_id = int(cur.lastrowid)

    # 同步导出一份 JSON 到 data/benchmarks/ 便于命令行和跨机器持续回归评测
    json_file = BENCHMARKS_DIR / f"suite_{suite_id}.json"
    json_file.write_text(json.dumps({"suite_id": suite_id, "name": suite_name, **spec_obj}, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "suite_id": suite_id,
        "name": suite_name,
        "photo_count": len(photos_spec),
        "labeled_photo_count": labeled_cnt,
        "student_count": len(students_spec),
    }


# ==================== 2. 独立沙盒执行单轮评测并产出量化指标 + 错题本 ====================


def run_benchmark_round(
    suite_id: int,
    round_label: str = "",
    engine_mode: str = "local",  # 'local' | 'hybrid_cloud'
    burst_gap_sec: float = 2.5,
    face_high_thresh: float = 0.42,
    face_low_thresh: float = 0.355,
    joint_board_cloth_thresh: float = 0.72,
    enable_clothing_fallback: bool = True,
    fast_burst_mode: bool = True,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """
    在临时隔离沙盒 Session 中重跑完整识别流水线，与金标准答案逐张比对，计算精确率/召回率/F1/分渠道准确率并收集错题本，
    评测结束后自动销毁临时沙盒 Session，100% 不影响用户的正式数据。
    """
    init_benchmark_tables()
    with get_conn() as conn:
        suite_row = conn.execute("SELECT * FROM benchmark_suites WHERE id = ?", (suite_id,)).fetchone()
        if not suite_row:
            raise ValueError(f"未找到评测基准集 #{suite_id}")
        prev_cnt = conn.execute("SELECT COUNT(*) FROM benchmark_runs WHERE suite_id = ?", (suite_id,)).fetchone()[0]

    spec = json.loads(suite_row["spec_json"])
    students_spec: list[dict[str, Any]] = spec["students"]
    photos_spec: list[dict[str, Any]] = spec["photos"]

    if not round_label.strip():
        mode_str = "本地+云端混合" if engine_mode == "hybrid_cloud" else "纯本地引擎"
        round_label = f"第 {int(prev_cnt) + 1} 轮 ({mode_str} · 连拍{burst_gap_sec}s · 阈值{face_high_thresh})"

    params_record = {
        "engine_mode": engine_mode,
        "burst_gap_sec": burst_gap_sec,
        "face_high_thresh": face_high_thresh,
        "face_low_thresh": face_low_thresh,
        "joint_board_cloth_thresh": joint_board_cloth_thresh,
        "enable_clothing_fallback": enable_clothing_fallback,
        "fast_burst_mode": fast_burst_mode,
    }

    t_start = time.perf_counter()
    sandbox_sid: int | None = None

    # 临时覆盖引擎阈值并在 finally 中恢复
    orig_fh = ai_mod.FACE_HIGH_THRESH
    orig_fl = ai_mod.FACE_LOW_THRESH
    orig_jbc = ai_mod.JOINT_BOARD_CLOTH_THRESH

    try:
        ai_mod.FACE_HIGH_THRESH = float(face_high_thresh)
        ai_mod.FACE_LOW_THRESH = float(face_low_thresh)
        ai_mod.JOINT_BOARD_CLOTH_THRESH = float(joint_board_cloth_thresh)

        if progress_cb:
            progress_cb(5, 100, "正在构建隔离评测沙盒并注入初始人物锚点...")

        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO sessions (name, source_dir, session_date, burst_gap_sec, created_at)
                VALUES (?, ?, 'benchmark', ?, ?)
                """,
                (f"__BENCHMARK_SANDBOX_{suite_id}__", spec.get("source_dir", "."), burst_gap_sec, time.time()),
            )
            sandbox_sid = int(cur.lastrowid)

            # 写入照片记录（复用已缓存的特征或缩略图，评测速度极快）
            for ps in photos_spec:
                conn.execute(
                    """
                    INSERT INTO photos
                    (session_id, stem, folder_rel, jpg_path, raw_path, thumb_path, capture_ts, capture_str,
                     width, height, ai_processed, faces_json, cloth_vec_json, board_vec_json, objects_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sandbox_sid,
                        ps["stem"],
                        ps.get("folder_rel", ""),
                        ps.get("jpg_path", ""),
                        ps.get("raw_path", ""),
                        ps["thumb_path"],
                        ps["capture_ts"],
                        ps["capture_str"],
                        ps.get("width", 0),
                        ps.get("height", 0),
                        ps.get("ai_processed", 0),
                        ps.get("faces_json", "[]"),
                        ps.get("cloth_vec_json", "[]"),
                        ps.get("board_vec_json", "[]"),
                        ps.get("objects_json", "[]"),
                    ),
                )

        # 按本次实验指定的连拍间隔切分连拍组
        regroup_bursts(sandbox_sid, burst_gap_sec=burst_gap_sec)

        # 建立沙盒学员并仅绑定每人的初始定妆锚点照
        skey_to_sandbox_id: dict[str, int] = {}
        sandbox_id_to_skey: dict[int, str] = {}
        skey_to_name: dict[str, str] = {}

        with get_conn() as conn:
            stem_to_pid = {
                r["stem"]: int(r["id"])
                for r in conn.execute("SELECT id, stem FROM photos WHERE session_id = ?", (sandbox_sid,)).fetchall()
            }
            for st_sp in students_spec:
                scur = conn.execute(
                    """
                    INSERT INTO students (session_id, name, note, board_color, avatar_path, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sandbox_sid,
                        st_sp["name"],
                        st_sp.get("note", ""),
                        st_sp.get("board_color", ""),
                        st_sp.get("avatar_path", ""),
                        time.time(),
                    ),
                )
                new_stid = int(scur.lastrowid)
                skey_to_sandbox_id[st_sp["key"]] = new_stid
                sandbox_id_to_skey[new_stid] = st_sp["key"]
                skey_to_name[st_sp["key"]] = st_sp["name"]

        for st_sp in students_spec:
            stid = skey_to_sandbox_id[st_sp["key"]]
            bound_any = False
            for a_stem in st_sp.get("anchor_stems", []):
                if a_stem in stem_to_pid:
                    # 评测模式下锚点绑定不自动扩散整组连拍，严格考察算法自身的连拍传播与识别能力！
                    ai_mod.bind_anchor_photo_to_student(
                        session_id=sandbox_sid,
                        photo_id=stem_to_pid[a_stem],
                        student_id=stid,
                        propagate_burst=False,
                    )
                    bound_any = True
            if not bound_any:
                for fv in st_sp.get("fallback_face_vecs", []):
                    append_student_embeddings(stid, face_vec=fv)
                for cv in st_sp.get("fallback_cloth_vecs", []):
                    append_student_embeddings(stid, cloth_vec=cv)
                for bv in st_sp.get("fallback_board_vecs", []):
                    append_student_embeddings(stid, board_vec=bv)

        # 执行第一阶段：本地四重信号分拣
        ai_mod.auto_classify_session(
            session_id=sandbox_sid,
            fast_burst_mode=fast_burst_mode,
            enable_clothing_fallback=enable_clothing_fallback,
            clear_previous_auto=True,
            progress_cb=progress_cb,
        )

        # 若开启“本地 + 云端视觉大模型混合模式”，继续对未归类/待核对照片执行云端精修！
        if engine_mode == "hybrid_cloud":
            run_cloud_vision_enhance(
                session_id=sandbox_sid,
                scope="uncertain_only",
                progress_cb=progress_cb,
            )

        duration_sec = round(time.perf_counter() - t_start, 3)

        # 读取沙盒预测结果并与 Ground Truth 逐张对比（排除锚点自身，做到 100% 公平盲测！）
        with get_conn() as conn:
            pred_rows = conn.execute(
                """
                SELECT p.stem, p.thumb_path, p.burst_id, pt.student_id, pt.source, pt.confidence, pt.needs_review
                FROM photos p
                LEFT JOIN photo_tags pt ON pt.photo_id = p.id
                WHERE p.session_id = ?
                """,
                (sandbox_sid,),
            ).fetchall()

        preds_by_stem: dict[str, list[dict[str, Any]]] = {}
        burst_by_stem: dict[str, int] = {}
        for r in pred_rows:
            stem = r["stem"]
            burst_by_stem[stem] = int(r["burst_id"])
            preds_by_stem.setdefault(stem, [])
            if r["student_id"] is not None and int(r["student_id"]) in sandbox_id_to_skey:
                preds_by_stem[stem].append(
                    {
                        "skey": sandbox_id_to_skey[int(r["student_id"])],
                        "source": r["source"],
                        "confidence": float(r["confidence"]),
                        "needs_review": bool(r["needs_review"]),
                    }
                )

        metrics, error_cases = _evaluate_predictions(
            photos_spec=photos_spec,
            preds_by_stem=preds_by_stem,
            burst_by_stem=burst_by_stem,
            skey_to_name=skey_to_name,
        )
        metrics["duration_sec"] = duration_sec

    finally:
        ai_mod.FACE_HIGH_THRESH = orig_fh
        ai_mod.FACE_LOW_THRESH = orig_fl
        ai_mod.JOINT_BOARD_CLOTH_THRESH = orig_jbc
        if sandbox_sid is not None:
            with get_conn() as conn:
                conn.execute("DELETE FROM sessions WHERE id = ?", (sandbox_sid,))

    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO benchmark_runs
            (suite_id, round_label, engine_mode, params_json, metrics_json, errors_json, duration_sec, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                suite_id,
                round_label,
                engine_mode,
                json.dumps(params_record, ensure_ascii=False),
                json.dumps(metrics, ensure_ascii=False),
                json.dumps(error_cases[:80], ensure_ascii=False),
                duration_sec,
                time.time(),
            ),
        )
        run_id = int(cur.lastrowid)

    export_markdown_report(suite_id)

    return {
        "run_id": run_id,
        "suite_id": suite_id,
        "round_label": round_label,
        "params": params_record,
        "metrics": metrics,
        "errors": error_cases[:80],
    }


def _evaluate_predictions(
    photos_spec: list[dict[str, Any]],
    preds_by_stem: dict[str, list[dict[str, Any]]],
    burst_by_stem: dict[str, int],
    skey_to_name: dict[str, str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """计算精确率、召回率、F1、完全一致率、各识别信号渠道准确率，以及详细错题本。"""
    tp = 0
    fp = 0
    fn = 0
    exact_match_cnt = 0
    eval_photo_cnt = 0
    covered_photo_cnt = 0

    # 按信号来源统计精确度
    channel_stats: dict[str, dict[str, int]] = {
        "face": {"correct": 0, "total": 0, "label": "人脸直接识别"},
        "burst": {"correct": 0, "total": 0, "label": "连拍序列传播"},
        "board_cloth": {"correct": 0, "total": 0, "label": "板色+防晒服/换板推测"},
        "cloud": {"correct": 0, "total": 0, "label": "云端视觉大模型"},
    }

    errors: list[dict[str, Any]] = []

    for ps in photos_spec:
        # 跳过作为输入已知条件的定妆锚点照，只统计需要 AI 去预测的盲测照片！
        if ps.get("is_anchor"):
            continue
        eval_photo_cnt += 1
        stem = ps["stem"]
        gt_set = set(ps.get("gt_students") or [])
        pred_items = preds_by_stem.get(stem, [])
        pred_set = {it["skey"] for it in pred_items}

        if pred_set:
            covered_photo_cnt += 1

        tp += len(gt_set & pred_set)
        fp += len(pred_set - gt_set)
        fn += len(gt_set - pred_set)

        if gt_set == pred_set:
            exact_match_cnt += 1
        else:
            # 记录错题本
            if not pred_set and gt_set:
                err_type = "漏认 (未归类)"
            elif pred_set and not gt_set:
                err_type = "误把废片/路人归给学员"
            elif len(pred_set) > len(gt_set) and gt_set.issubset(pred_set):
                err_type = "多塞了其他人 (单人判多人)"
            elif pred_set.issubset(gt_set):
                err_type = "合照漏认其中一人"
            else:
                err_type = "认错人 (张冠李戴)"

            errors.append(
                {
                    "stem": stem,
                    "thumb_url": f"/thumbs/{ps['thumb_path']}",
                    "burst_id": burst_by_stem.get(stem, 0),
                    "error_type": err_type,
                    "gt_names": [skey_to_name.get(k, k) for k in sorted(gt_set)],
                    "pred_names": [
                        f"{skey_to_name.get(it['skey'], it['skey'])} ({it['source']}, {round(it['confidence']*100)}%)"
                        for it in pred_items
                    ],
                }
            )

        # 分渠道准确率拆解
        for it in pred_items:
            src = it["source"]
            is_hit = it["skey"] in gt_set
            if src.startswith("cloud"):
                ch = "cloud"
            elif src in ("face", "face_low"):
                ch = "face"
            elif "board" in src or "cloth" in src:
                ch = "board_cloth"
            else:
                ch = "burst"
            channel_stats[ch]["total"] += 1
            if is_hit:
                channel_stats[ch]["correct"] += 1

    precision = (tp / (tp + fp)) if (tp + fp) > 0 else 0.0
    recall = (tp / (tp + fn)) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    exact_acc = (exact_match_cnt / eval_photo_cnt) if eval_photo_cnt > 0 else 0.0
    coverage = (covered_photo_cnt / eval_photo_cnt) if eval_photo_cnt > 0 else 0.0

    channels_summary = {}
    for k, v in channel_stats.items():
        acc = round((v["correct"] / v["total"]) * 100, 1) if v["total"] > 0 else None
        channels_summary[k] = {
            "label": v["label"],
            "correct": v["correct"],
            "total": v["total"],
            "precision_pct": acc,
        }

    metrics = {
        "eval_photos": eval_photo_cnt,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision_pct": round(precision * 100, 1),
        "recall_pct": round(recall * 100, 1),
        "f1_pct": round(f1 * 100, 1),
        "exact_match_pct": round(exact_acc * 100, 1),
        "coverage_pct": round(coverage * 100, 1),
        "error_count": len(errors),
        "channels": channels_summary,
    }
    return metrics, errors


# ==================== 3. 多组参数网格自动寻优 (Auto Parameter Sweep) ====================


def run_parameter_sweep(
    suite_id: int,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """
    一键自动跑 4 轮典型参数组合对比实验，直接找出最适合你当前拍摄习惯（如索尼连拍节奏、长焦距离）的最优参数！
    """
    grid = [
        {"label": "自动对比 A: 标准均衡 (连拍2.5s · 阈值0.42 · 含板色衣着)", "burst_gap_sec": 2.5, "face_high_thresh": 0.42, "enable_clothing_fallback": True},
        {"label": "自动对比 B: 紧凑连拍防串人 (连拍1.5s · 阈值0.42 · 含板色衣着)", "burst_gap_sec": 1.5, "face_high_thresh": 0.42, "enable_clothing_fallback": True},
        {"label": "自动对比 C: 严格防误分模式 (连拍2.0s · 高阈值0.46 · 含板色衣着)", "burst_gap_sec": 2.0, "face_high_thresh": 0.46, "enable_clothing_fallback": True},
        {"label": "自动对比 D: 纯人脸+连拍基线 (关闭板色衣着背影推测)", "burst_gap_sec": 2.5, "face_high_thresh": 0.42, "enable_clothing_fallback": False},
    ]

    results = []
    total = len(grid)
    for idx, cfg in enumerate(grid, start=1):
        if progress_cb:
            progress_cb(idx - 1, total, f"正在运行多轮对比实验 ({idx}/{total})：{cfg['label']} ...")
        r = run_benchmark_round(
            suite_id=suite_id,
            round_label=cfg["label"],
            engine_mode="local",
            burst_gap_sec=cfg["burst_gap_sec"],
            face_high_thresh=cfg["face_high_thresh"],
            enable_clothing_fallback=cfg["enable_clothing_fallback"],
        )
        results.append(r)

    if progress_cb:
        progress_cb(total, total, "多轮参数自动对比评测已完成！")

    best = max(results, key=lambda x: (x["metrics"]["f1_pct"], x["metrics"]["precision_pct"]))
    return {
        "rounds_executed": total,
        "best_round": best["round_label"],
        "best_f1_pct": best["metrics"]["f1_pct"],
        "best_params": best["params"],
    }


# ==================== 4. 查询历史轮次与自动导出 Markdown 持续追踪报告 ====================


def list_benchmarks_and_runs(suite_id: int | None = None) -> dict[str, Any]:
    init_benchmark_tables()
    with get_conn() as conn:
        suites = [
            {
                "id": int(r["id"]),
                "name": r["name"],
                "source_session_id": r["source_session_id"],
                "photo_count": r["photo_count"],
                "labeled_photo_count": r["labeled_photo_count"],
                "student_count": r["student_count"],
                "created_str": datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d %H:%M"),
            }
            for r in conn.execute("SELECT * FROM benchmark_suites ORDER BY id DESC").fetchall()
        ]

        active_suite_id = suite_id or (suites[0]["id"] if suites else None)
        runs = []
        if active_suite_id:
            run_rows = conn.execute(
                "SELECT * FROM benchmark_runs WHERE suite_id = ? ORDER BY id DESC LIMIT 40",
                (active_suite_id,),
            ).fetchall()
            for rr in run_rows:
                runs.append(
                    {
                        "id": int(rr["id"]),
                        "suite_id": int(rr["suite_id"]),
                        "round_label": rr["round_label"],
                        "engine_mode": rr["engine_mode"],
                        "params": json.loads(rr["params_json"]),
                        "metrics": json.loads(rr["metrics_json"]),
                        "errors": json.loads(rr["errors_json"]),
                        "duration_sec": rr["duration_sec"],
                        "created_str": datetime.fromtimestamp(rr["created_at"]).strftime("%m-%d %H:%M:%S"),
                    }
                )

    return {
        "suites": suites,
        "active_suite_id": active_suite_id,
        "runs": runs,
    }


def export_markdown_report(suite_id: int) -> str:
    """每次评测完自动在 data/benchmarks/reports/ 下更新持续对比 Markdown 报告。"""
    ensure_benchmark_dirs()
    data = list_benchmarks_and_runs(suite_id)
    suite = next((s for s in data["suites"] if s["id"] == suite_id), None)
    if not suite:
        return ""

    lines = [
        f"# 🧪 冲浪人像识别多轮评测报告：{suite['name']}",
        "",
        f"- **总照片数**：{suite['photo_count']} 张（已标注 {suite['labeled_photo_count']} 张 · 人物 {suite['student_count']} 位）",
        f"- **报告更新时间**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "## 一、 历轮识别指标演进对比表",
        "",
        "| 轮次名称 | 模式 | 精确率 (防发错) | 召回率 (防漏片) | F1 综合分 | 完全一致率 | 错题数 | 耗时 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in data["runs"]:
        m = r["metrics"]
        lines.append(
            f"| {r['round_label']} | `{r['engine_mode']}` | **{m['precision_pct']}%** | **{m['recall_pct']}%** | **{m['f1_pct']}%** | {m['exact_match_pct']}% | {m['error_count']} 张 | {r['duration_sec']}s |"
        )

    if data["runs"]:
        latest = data["runs"][0]
        lines.extend(
            [
                "",
                f"## 二、 最新一轮（{latest['round_label']}）分渠道准确率拆解",
                "",
            ]
        )
        for ch in latest["metrics"].get("channels", {}).values():
            pct_str = f"{ch['precision_pct']}%" if ch["precision_pct"] is not None else "未触发"
            lines.append(f"- **{ch['label']}**：命中 {ch['correct']} / 共预测 {ch['total']} 次（准确率 **{pct_str}**）")

        if latest["errors"]:
            lines.extend(["", "## 三、 最新一轮典型错题明细（前 20 条）", ""])
            for err in latest["errors"][:20]:
                gt_s = "、".join(err["gt_names"]) or "无(路人/空浪)"
                pr_s = "、".join(err["pred_names"]) or "未归类"
                lines.append(f"- `{err['stem']}` (连拍#{err['burst_id']}) — **{err['error_type']}** | 标准答案：`{gt_s}` | 本轮预测：`{pr_s}`")

    report_path = REPORTS_DIR / f"benchmark_report_suite_{suite_id}.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return str(report_path)
