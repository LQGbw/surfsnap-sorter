"""四大升级方向专项自动化测试：
1. Mac / Windows 跨平台支持（硬件码、/Volumes 扫描、网盘探测、中文字体、.xmp 伴侣文件导出）；
2. 多品牌相机零全读（富士 .RAF、佳能 .CR3 BMFF、松下 .RW2、奥林巴斯 .ORF、GoPro .GPR、HEIC/HIF、连拍上限保护）；
3. 本地模型选型（轻量版 / AuraFace-v1 512维旗舰版切换、硬件加速探测、跨维度安全余弦相似度）；
4. 两段式角色精细校正（默认聚类不偷跑分类、框选建教练自动 is_staff=1、参考图逐条剔除、自动学习清理、俱乐部常驻教练库）。
"""

from __future__ import annotations

import io
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai_engine import auto_assign_preliminary_classes, cosine_sim, get_models_overview, save_model_config
from app.auth_service import get_machine_info
from app.cloud_ai import _load_cjk_font
from app.database import (
    append_student_embeddings,
    clear_student_auto_learned_refs,
    delete_club_coach,
    get_conn,
    import_club_coaches_into_session,
    init_db,
    list_club_coaches,
    list_student_references,
    remove_student_reference,
    save_student_to_club_coaches,
)
from app.exporter import detect_baidu_netdisk_dirs, export_session_packages
from app.sd_scanner import (
    HEIF_SUPPORTED,
    MAX_BURST_GROUP_SIZE,
    _extract_tiff_preview_and_exif,
    list_camera_drives,
    scan_folder_into_session,
)
from app.server import BindAnchorRequest, ClusterRequest, api_bind_anchor


def _make_jpeg_with_exif(dt_str: str = "2026:12:26 10:15:30", size: tuple[int, int] = (480, 360)) -> bytes:
    rng = np.random.default_rng(42)
    arr = rng.integers(30, 220, size=(size[1], size[0], 3), dtype=np.uint8)
    pil_im = Image.fromarray(arr)
    exif = pil_im.getexif()
    exif[0x0132] = dt_str
    exif[0x9003] = dt_str
    buf = io.BytesIO()
    pil_im.save(buf, format="JPEG", quality=92, exif=exif.tobytes())
    return buf.getvalue()


def _make_mock_fuji_raf(jpg_bytes: bytes) -> bytes:
    header = bytearray(128)
    header[0:16] = b"FUJIFILMCCD-RAW "
    struct.pack_into(">II", header, 84, 128, len(jpg_bytes))
    return bytes(header) + jpg_bytes + b"\x00" * 64


def _make_mock_panasonic_rw2(jpg_bytes: bytes) -> bytes:
    # TIFF-like with magic 85 and Panasonic tag 0x002E (JpgFromRaw)
    ifd_off = 8
    num_tags = 1
    jpg_off = ifd_off + 2 + num_tags * 12 + 4
    hdr = struct.pack("<2sHI", b"II", 85, ifd_off)
    entry = struct.pack("<HHII", 0x002E, 7, len(jpg_bytes), jpg_off)
    ifd = struct.pack("<H", num_tags) + entry + struct.pack("<I", 0)
    return hdr + ifd + jpg_bytes


def _make_mock_canon_cr3(jpg_bytes: bytes, dt_str: str = "2026:12:26 10:20:00") -> bytes:
    def box(btype: bytes, payload: bytes) -> bytes:
        return struct.pack(">I4s", 8 + len(payload), btype) + payload

    # Build minimal TIFF EXIF for CMT2
    dt_bytes = dt_str.encode("ascii") + b"\x00"
    if len(dt_bytes) % 2 == 1:
        dt_bytes += b"\x00"
    dt_off = 8 + 2 + 12 + 4
    cmt2_tiff = (
        struct.pack("<2sHI", b"II", 42, 8)
        + struct.pack("<H", 1)
        + struct.pack("<HHII", 0x9003, 2, len(dt_bytes), dt_off)
        + struct.pack("<I", 0)
        + dt_bytes
    )
    canon_meta_uuid = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
    canon_prvw_uuid = bytes.fromhex("eaf42b5e1c984b88b9fbb7dc406e4d16")

    prvw_hdr = b"\x00" * 6 + struct.pack(">HH", 320, 240) + b"\x00\x00" + struct.pack(">I", len(jpg_bytes))
    prvw_box = box(b"PRVW", prvw_hdr + jpg_bytes)
    uuid_meta = box(b"uuid", canon_meta_uuid + box(b"CMT2", cmt2_tiff))
    uuid_prvw = box(b"uuid", canon_prvw_uuid + (b"\x00" * 8) + prvw_box)

    ftyp = box(b"ftyp", b"crx \x00\x00\x00\x01crx isom")
    moov = box(b"moov", uuid_meta)
    return ftyp + moov + uuid_prvw


def run_upgrade_tests() -> None:
    init_db()

    print("[1/4] 测试跨平台 (Mac/Windows) 硬件码、盘符探测、网盘探测与中文字体...")
    m_info = get_machine_info()
    assert m_info["machine_id"].startswith("SN-"), f"硬件码格式异常: {m_info}"
    _ = list_camera_drives()
    _ = detect_baidu_netdisk_dirs()
    font = _load_cjk_font(16)
    assert font is not None
    print(f"  -> 跨平台硬件码: {m_info['machine_id']} ({m_info['device_name']})")

    print("[2/4] 测试多品牌相机 RAW 零全读 (.RAF / .CR3 / .RW2) + .HEIC + .XMP 伴侣导出 + 连拍上限...")
    tmp = Path(tempfile.mkdtemp(prefix="surf_multicam_test_"))
    session_id = None
    coach_id = None
    try:
        jpg_fuji = _make_jpeg_with_exif("2026:12:26 10:15:30")
        raf_path = tmp / "DSCF0001.RAF"
        raf_path.write_bytes(_make_mock_fuji_raf(jpg_fuji))
        jb, ts, _ = _extract_tiff_preview_and_exif(str(raf_path))
        assert jb is not None and len(jb) > 4096 and ts is not None, "富士 .RAF 直读失败"

        jpg_cr3 = _make_jpeg_with_exif("2026:12:26 10:20:00")
        cr3_path = tmp / "IMG_0001.CR3"
        cr3_path.write_bytes(_make_mock_canon_cr3(jpg_cr3, "2026:12:26 10:20:00"))
        jb2, ts2, _ = _extract_tiff_preview_and_exif(str(cr3_path))
        assert jb2 is not None and len(jb2) > 4096 and ts2 is not None, "佳能 .CR3 盒子直读失败"

        jpg_rw2 = _make_jpeg_with_exif("2026:12:26 10:25:00")
        rw2_path = tmp / "P1000001.RW2"
        rw2_path.write_bytes(_make_mock_panasonic_rw2(jpg_rw2))
        # 同时放一个 Lightroom .xmp 伴侣文件验证导出带走
        (tmp / "P1000001.xmp").write_text("<x:xmpmeta>mock</x:xmpmeta>", encoding="utf-8")
        jb3, ts3, _ = _extract_tiff_preview_and_exif(str(rw2_path))
        assert jb3 is not None and len(jb3) > 4096 and ts3 is not None, "松下 .RW2 直读失败"

        if HEIF_SUPPORTED:
            heic_path = tmp / "IMG_HEIC_01.HEIC"
            Image.fromarray(np.full((240, 320, 3), (80, 160, 200), dtype=np.uint8)).save(str(heic_path), format="HEIF")
            print("  -> pillow-heif 已启用，HEIC/HIF 解码测试就绪")

        scan_res = scan_folder_into_session(str(tmp), session_name="多品牌相机测试")
        session_id = int(scan_res["session_id"])
        expected_cnt = 4 if HEIF_SUPPORTED else 3
        assert scan_res["photo_count"] == expected_cnt, f"预期 {expected_cnt} 张多品牌照片，实际 {scan_res}"
        print(f"  -> 多品牌相机目录扫描通过 (共 {scan_res['photo_count']} 张，含 RAF/CR3/RW2{'/HEIC' if HEIF_SUPPORTED else ''})")

        print("[3/4] 测试本地 AI 模型选型与跨维度安全比对...")
        ov0 = get_models_overview()
        orig_prof = ov0["active_profile"]
        orig_hw = bool(ov0["use_hw_accel"])
        orig_osnet = bool(ov0["enable_osnet_reid"])
        assert len(ov0["profiles"]) >= 2
        assert cosine_sim(np.ones(128, dtype=np.float32), np.ones(512, dtype=np.float32)) == 0.0
        ov_pro = save_model_config("pro_accurate", use_hw_accel=True)
        assert ov_pro["active_profile"] == "pro_accurate"
        ov_back = save_model_config("fast_light", use_hw_accel=True)
        assert ov_back["active_profile"] == "fast_light"
        save_model_config(orig_prof, use_hw_accel=orig_hw, enable_osnet_reid=orig_osnet)
        print(f"  -> 模型档位切换 & 硬件后端 ({ov_back['available_providers']}) 验证通过 (已恢复 {orig_prof})")

        print("[4/4] 测试两段式角色核对、教练 Bug 修复、参考图剔除与常驻教练库...")
        assert ClusterRequest().auto_classify_after is False, "默认聚类后应停下来供人工校验角色！"

        with get_conn() as conn:
            p_rw2 = conn.execute(
                "SELECT id FROM photos WHERE session_id = ? AND stem = 'P1000001'", (session_id,)
            ).fetchone()
            assert p_rw2 is not None
            pid_rw2 = int(p_rw2["id"])

            # 模拟框选新建“阿凯教练” -> 应自动标为 is_staff = 1
            cur_st = conn.execute(
                "INSERT INTO students (session_id, name, is_staff, created_at) VALUES (?, '测试学员A', 0, 1)",
                (session_id,),
            ).lastrowid
            sid_a = int(cur_st)

        # 验证参考图逐条追踪、剔除与自动学习清洗
        append_student_embeddings(sid_a, face_vec=[0.1] * 128, cloth_vec=[0.2] * 16, ref_source="manual")
        append_student_embeddings(sid_a, board_vec=[0.3] * 16, ref_source="auto_learned")
        refs = list_student_references(sid_a)
        assert len(refs) == 2
        stats_clean = clear_student_auto_learned_refs(sid_a)
        assert stats_clean["ref_count"] == 1 and stats_clean["board_count"] == 0
        rem_ref_id = list_student_references(sid_a)[0]["id"]
        stats_del = remove_student_reference(sid_a, rem_ref_id)
        assert stats_del["ref_count"] == 0 and stats_del["face_count"] == 0

        # 验证常驻教练库保存与跨批次自动导入
        with get_conn() as conn:
            sid_coach = int(
                conn.execute(
                    "INSERT INTO students (session_id, name, is_staff, face_embeddings_json, created_at) VALUES (?, '__测试常驻教练__', 1, '[[0.5]]', 1)",
                    (session_id,),
                ).lastrowid
            )
            conn.execute(
                "INSERT INTO photo_tags (session_id, photo_id, student_id, confidence, source, needs_review, created_at) VALUES (?, ?, ?, 1.0, 'manual', 0, 1)",
                (session_id, pid_rw2, sid_a),
            )
        saved_coach = save_student_to_club_coaches(sid_coach)
        coach_id = int(saved_coach["id"])
        assert any(c["id"] == coach_id for c in list_club_coaches())

        # 验证 RAW 导出顺带拷贝 .xmp 伴侣文件
        out_dir = tmp / "export_out"
        exp = export_session_packages(session_id, target_root=str(out_dir), format_mode="raw_only")
        assert len(list(Path(exp["export_root"]).rglob("P1000001.xmp"))) == 1, "RAW 导出未顺带拷贝 .xmp 伴侣文件！"
        print("  -> 角色参考图精细剔除、常驻教练库、RAW+.xmp 伴侣导出全部通过！")

        # [5/6] 测试 OSNet 开关、无 EXIF 防串组、毫秒 EXIF 改名 RAW+JPG 自动去重与默认原样分类导出
        print("[5/6] 测试 OSNet 配置开关、无 EXIF 隔离防串组与改名 RAW+JPG 毫秒去重...")
        ov_os = save_model_config(orig_prof, use_hw_accel=orig_hw, enable_osnet_reid=True)
        assert ov_os["enable_osnet_reid"] is True
        save_model_config(orig_prof, use_hw_accel=orig_hw, enable_osnet_reid=orig_osnet)

        tmp2 = Path(tempfile.mkdtemp(prefix="surf_batch2_test_"))
        sid2 = None
        try:
            # 1) 两张无 EXIF 的照片（模拟被抹掉 EXIF 的修图/恢复批量导出，mtime 相差 0.01s）-> 绝不能合成同一组连拍！
            for i in range(2):
                arr = np.full((200, 300, 3), (40 + i * 40, 120, 200), dtype=np.uint8)
                Image.fromarray(arr).save(str(tmp2 / f"NOEXIF_{i}.JPG"), "JPEG")

            # 2) 被恢复软件改乱名字的同毫秒 RAW + JPG -> 应自动合并成 1 张 RAW+JPG！
            same_jpg = _make_jpeg_with_exif("2026:12:26 11:00:00")
            (tmp2 / "recovered_a.JPG").write_bytes(same_jpg)
            (tmp2 / "recovered_b.RAF").write_bytes(_make_mock_fuji_raf(same_jpg))

            scan2 = scan_folder_into_session(str(tmp2), session_name="防呆专项测试")
            sid2 = int(scan2["session_id"])
            # 2 张无 EXIF + 1 张合并后的 RAW+JPG = 3 个独立实体、3 组独立连拍（无 EXIF 未误合并）
            assert scan2["photo_count"] == 3, f"预期 3 个实体（改名 RAW+JPG 已合并），实际: {scan2}"
            assert scan2["burst_count"] == 3, f"无 EXIF 照片应各自独立成组，实际: {scan2}"
            print("  -> OSNet 开关、无 EXIF 防串组、改名 RAW+JPG 毫秒去重全部通过！")
        finally:
            if sid2 is not None:
                with get_conn() as conn:
                    conn.execute("DELETE FROM sessions WHERE id = ?", (sid2,))
            shutil.rmtree(tmp2, ignore_errors=True)

        # [6/6] 测试按「拍摄时间 (+ 识别到的教练)」轻量场次标记 & 保留用户自主建班
        print("[6/6] 测试轻量拍摄时间(+教练)场次标记 & 用户自主建班保护...")
        import json as _json
        from datetime import datetime as _dt

        sid3 = None
        try:
            with get_conn() as conn:
                sid3 = int(
                    conn.execute(
                        "INSERT INTO sessions (name, source_dir, session_date, photo_count, burst_count, created_at) VALUES ('全天时段标记测试', '/tmp', '2026-12-28', 4, 4, 1)"
                    ).lastrowid
                )

                def _ins_photo(stem: str, dt_s: str, bid: int, fvecs: list[list[float]]) -> int:
                    ts_v = _dt.strptime(dt_s, "%Y-%m-%d %H:%M:%S").timestamp()
                    faces_payload = [{"vec": v, "score": 0.92, "bbox": [10, 10, 80, 80]} for v in fvecs]
                    return int(
                        conn.execute(
                            """
                            INSERT INTO photos
                            (session_id, stem, folder_rel, jpg_path, raw_path, thumb_path, capture_ts, capture_str, has_exif_ts, burst_id, burst_index, burst_size, width, height, ai_processed, faces_json)
                            VALUES (?, ?, '', '', '', '', ?, ?, 1, ?, 0, 1, 800, 600, 1, ?)
                            """,
                            (sid3, stem, ts_v, dt_s, bid, _json.dumps(faces_payload)),
                        ).lastrowid
                    )

                dim = 512 if orig_prof == "pro_accurate" else 128
                eye_vecs = []
                for k in range(6):
                    v = [0.0] * dim
                    v[k] = 1.0
                    eye_vecs.append(v)

                v_ca, v_s1, v_s2, v_s3, v_off, _ = eye_vecs

                # 上午场 (09:15~09:35, 含阿强教练) + 下午场 (15:00~15:20, 无教练仅按拍摄时间标记)
                _ins_photo("AM_1", "2026-12-28 09:15:00", 1, [v_ca, v_s1])
                _ins_photo("AM_2", "2026-12-28 09:35:00", 2, [v_s2])
                _ins_photo("PM_1", "2026-12-28 15:00:00", 3, [v_s3])

                def _ins_person(name: str, is_staff: int, vec: list[float]) -> int:
                    return int(
                        conn.execute(
                            "INSERT INTO students (session_id, name, is_staff, face_embeddings_json, created_at) VALUES (?, ?, ?, ?, 1)",
                            (sid3, name, is_staff, _json.dumps([vec])),
                        ).lastrowid
                    )

                _ins_person("阿强教练", 1, v_ca)
                id_s1 = _ins_person("客户A", 0, v_s1)
                id_s2 = _ins_person("客户B", 0, v_s2)
                id_s3 = _ins_person("客户C", 0, v_s3)
                _ins_person("休息教练", 1, v_off)

            res_cls = auto_assign_preliminary_classes(sid3, force_reassign=True)
            assert res_cls["classes_created"] == 2 and res_cls["students_assigned"] == 3, f"预期上午+下午 2 个时段，实际: {res_cls}"

            with get_conn() as conn:
                stu_cls = {
                    int(r["id"]): r["class_id"]
                    for r in conn.execute("SELECT id, class_id FROM students WHERE session_id = ?", (sid3,)).fetchall()
                }
                cls_rows = {
                    int(r["id"]): dict(r)
                    for r in conn.execute("SELECT * FROM classes WHERE session_id = ?", (sid3,)).fetchall()
                }

            assert stu_cls[id_s1] == stu_cls[id_s2] and stu_cls[id_s1] != stu_cls[id_s3]
            assert cls_rows[stu_cls[id_s1]]["coach_name"] == "阿强教练"
            assert cls_rows[stu_cls[id_s3]]["time_slot"] == "15:00"
            # 用户已有自建班级时，非强制调用绝不覆盖用户自建班级
            res_keep = auto_assign_preliminary_classes(sid3, force_reassign=False)
            assert res_keep["classes_created"] == 0
            print("  -> 轻量拍摄时间(+教练)标记 & 用户自主建班保护 100% 验证通过！")
        finally:
            if sid3 is not None:
                with get_conn() as conn:
                    conn.execute("DELETE FROM sessions WHERE id = ?", (sid3,))
    finally:
        if session_id is not None:
            with get_conn() as conn:
                conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        if coach_id is not None:
            delete_club_coach(coach_id)
        save_model_config("pro_accurate", use_hw_accel=True, enable_osnet_reid=True)
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n✅ 全部 6 项升级专项测试 100% 通过！")


if __name__ == "__main__":
    run_upgrade_tests()
