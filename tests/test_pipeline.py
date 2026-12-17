"""端到端自动化验证脚本：
重点验证：
1. 索尼 DCIM 扫描、ARW+JPG 成对绑定、纯 ARW 内嵌图零全读提取、毫秒级连拍切分；
2. 中文路径下 YuNet + SFace + YOLOv8n 三个本地 ONNX 模型离线加载；
3. 【场景A：同款俱乐部黑防晒服 + 不同冲浪板】靠脚下板色精准区分；
4. 【场景B：两人穿同款黑防晒服且中途互换冲浪板！】靠时序最近邻装备快照精准区分前半场与后半场归属；
5. 【场景C：特色个人防晒服 + 中途换新板且未露脸！】不因板色变化一票否决，自动走换板豁免通道 (burst_cloth_swap) 找回；
6. 百度网盘目录结构导出、纯 ARW 自动转高清 JPG、独立 ZIP 与核对清单生成。
"""

from __future__ import annotations

import io
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.ai_engine import (
    _get_models,
    auto_classify_session,
    bind_anchor_photo_to_student,
    check_models_ready,
)
from app.database import get_conn, init_db
from app.exporter import detect_baidu_netdisk_dirs, export_session_packages
from app.sd_scanner import list_camera_drives, scan_folder_into_session
from app.server import api_get_session_detail, api_system_info


def make_synthetic_surfer_on_board_jpg(
    torso_bgr: tuple[int, int, int],
    board_bgr: tuple[int, int, int],
    exif_dt: str,
) -> bytes:
    """生成带蓝色海洋背景、冲浪者防晒服躯干及脚下鲜明彩色冲浪板的测试图像。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    # 蓝色海洋背景
    img[:, :] = (185, 125, 35)
    # 画面中央冲浪者头部 + 防晒服躯干 + 冲浪裤
    cv2.circle(img, (320, 140), 30, (145, 170, 210), -1)
    cv2.rectangle(img, (268, 175), (372, 305), torso_bgr, -1)
    cv2.rectangle(img, (278, 305), (362, 360), (42, 42, 46), -1)
    # 脚下踩着的彩色冲浪板甲板
    cv2.ellipse(img, (320, 392), (125, 28), 0, 0, 360, board_bgr, -1)

    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    pil_im = Image.fromarray(rgb)
    exif = pil_im.getexif()
    exif[0x0132] = exif_dt
    exif[0x9003] = exif_dt
    buf = io.BytesIO()
    pil_im.save(buf, format="JPEG", quality=90, exif=exif.tobytes())
    return buf.getvalue()


def wrap_jpeg_in_mock_sony_arw(jpg_bytes: bytes, dt_str: str) -> bytes:
    dt_bytes = dt_str.encode("ascii") + b"\x00"
    if len(dt_bytes) % 2 == 1:
        dt_bytes += b"\x00"
    num_tags = 4
    ifd_size = 2 + num_tags * 12 + 4
    dt_offset = 8 + ifd_size
    jpg_offset = dt_offset + len(dt_bytes)

    header = struct.pack("<2sHI", b"II", 42, 8)
    entries = [
        struct.pack("<HHII", 0x0112, 3, 1, 1),
        struct.pack("<HHII", 0x0201, 4, 1, jpg_offset),
        struct.pack("<HHII", 0x0202, 4, 1, len(jpg_bytes)),
        struct.pack("<HHII", 0x9003, 2, len(dt_bytes), dt_offset),
    ]
    ifd0 = struct.pack("<H", num_tags) + b"".join(entries) + struct.pack("<I", 0)
    return header + ifd0 + dt_bytes + jpg_bytes


def run_tests() -> None:
    init_db()
    print("[1/5] 检测 YuNet + SFace + YOLOv8n 三个离线 ONNX 模型加载...")
    status = check_models_ready()
    assert status["ready"], f"模型未全部就绪: {status}"
    det, rec, yolo = _get_models()
    assert det is not None and rec is not None and yolo is not None
    print("  -> 三个本地离线模型加载全部通过！")

    tmp_root = Path(tempfile.mkdtemp(prefix="surf_swap_test_"))
    session_id = None
    try:
        dcim = tmp_root / "DCIM" / "100MSDCF"
        os.makedirs(dcim, exist_ok=True)

        BLACK_WETSUIT = (32, 32, 36)       # 张三与李四穿一模一样的俱乐部黑防晒服！
        NEON_GREEN_SUIT = (35, 225, 45)    # 王五穿高辨识度个人荧光绿防晒服！

        YELLOW_BOARD = (15, 225, 250)      # 黄色冲浪板
        PINK_BOARD = (165, 85, 245)        # 粉色冲浪板
        RED_ORANGE_BOARD = (15, 70, 245)   # 红橙色新冲浪板 (与海蓝色强烈对比，供王五中途换板测试)

        # ---- 前半节课 (09:05 ~ 09:15) ----
        # 09:05 张三锚点：黑湿衣 + 黄板 (RAW+JPG 成对)
        a_early = make_synthetic_surfer_on_board_jpg(BLACK_WETSUIT, YELLOW_BOARD, "2026:12:16 09:05:00")
        (dcim / "DSC00001.JPG").write_bytes(a_early)
        (dcim / "DSC00001.ARW").write_bytes(wrap_jpeg_in_mock_sony_arw(a_early, "2026:12:16 09:05:00"))

        # 09:06 李四锚点：同款黑湿衣 + 粉板
        b_early = make_synthetic_surfer_on_board_jpg(BLACK_WETSUIT, PINK_BOARD, "2026:12:16 09:06:00")
        (dcim / "DSC00002.JPG").write_bytes(b_early)

        # 09:07 王五锚点：荧光绿防晒服 + 黄板
        c_early = make_synthetic_surfer_on_board_jpg(NEON_GREEN_SUIT, YELLOW_BOARD, "2026:12:16 09:07:00")
        (dcim / "DSC00003.JPG").write_bytes(c_early)

        # 09:12 待识别无脸连拍 #1 (2张)：黑湿衣 + 黄板 -> 距 09:05 最近，应归给【张三】！
        for idx, sec in enumerate(("10", "11"), start=10):
            jb = make_synthetic_surfer_on_board_jpg(BLACK_WETSUIT, YELLOW_BOARD, f"2026:12:16 09:12:{sec}")
            if idx == 11:
                (dcim / f"DSC000{idx}.ARW").write_bytes(wrap_jpeg_in_mock_sony_arw(jb, f"2026:12:16 09:12:{sec}"))
            else:
                (dcim / f"DSC000{idx}.JPG").write_bytes(jb)

        # ---- 后半节课 (09:50 ~ 09:58)：发生中途换板！！ ----
        # 09:50 张三与李四互换了冲浪板！张三改踩粉板，李四改踩黄板（各有一帧锚点）
        (dcim / "DSC00020.JPG").write_bytes(
            make_synthetic_surfer_on_board_jpg(BLACK_WETSUIT, PINK_BOARD, "2026:12:16 09:50:00")
        )
        (dcim / "DSC00021.JPG").write_bytes(
            make_synthetic_surfer_on_board_jpg(BLACK_WETSUIT, YELLOW_BOARD, "2026:12:16 09:50:30")
        )

        # 09:54 待识别无脸连拍 #2 (2张)：黑湿衣 + 黄板 -> 虽然前半节张三踩过黄板，但 09:50 已换给【李四】，应归给【李四】！
        for idx, sec in enumerate(("10", "11"), start=30):
            jb = make_synthetic_surfer_on_board_jpg(BLACK_WETSUIT, YELLOW_BOARD, f"2026:12:16 09:54:{sec}")
            (dcim / f"DSC000{idx}.JPG").write_bytes(jb)

        # 09:56 待识别无脸连拍 #3 (2张)：王五中途换了一块全新的【红橙色冲浪板】，且完全没露正脸无新锚点！
        # -> 靠荧光绿防晒服的全场高唯一性，触发换板豁免通道 (burst_cloth_swap)，自动找回归【王五】！
        for idx, sec in enumerate(("20", "21"), start=40):
            jb = make_synthetic_surfer_on_board_jpg(NEON_GREEN_SUIT, RED_ORANGE_BOARD, f"2026:12:16 09:56:{sec}")
            (dcim / f"DSC000{idx}.JPG").write_bytes(jb)

        print("[2/5] 测试索尼 DCIM 扫描、ARW+JPG 配对与连拍序列切分...")
        scan_res = scan_folder_into_session(str(dcim), session_name="中途换板压力测试", burst_gap_sec=2.5)
        session_id = scan_res["session_id"]
        assert scan_res["photo_count"] == 11, f"预期 11 张照片，实际: {scan_res}"

        with get_conn() as conn:
            c1 = conn.execute(
                "INSERT INTO classes (session_id, name, coach_name, time_slot, created_at) VALUES (?, '初级班', '阿强教练', '09点场', 1)",
                (session_id,),
            ).lastrowid
            s_zhang = conn.execute(
                "INSERT INTO students (session_id, class_id, name, created_at) VALUES (?, ?, '张三', 1)",
                (session_id, c1),
            ).lastrowid
            s_li = conn.execute(
                "INSERT INTO students (session_id, class_id, name, created_at) VALUES (?, ?, '李四', 1)",
                (session_id, c1),
            ).lastrowid
            s_wang = conn.execute(
                "INSERT INTO students (session_id, class_id, name, created_at) VALUES (?, ?, '王五', 1)",
                (session_id, c1),
            ).lastrowid
            stem_to_id = {
                r["stem"]: int(r["id"])
                for r in conn.execute("SELECT id, stem FROM photos WHERE session_id = ?", (session_id,)).fetchall()
            }

        # 绑定前半节定妆/海里首帧 + 后半节换板单帧
        bind_anchor_photo_to_student(session_id, stem_to_id["DSC00001"], int(s_zhang), propagate_burst=False)
        bind_anchor_photo_to_student(session_id, stem_to_id["DSC00002"], int(s_li), propagate_burst=False)
        bind_anchor_photo_to_student(session_id, stem_to_id["DSC00003"], int(s_wang), propagate_burst=False)
        bind_anchor_photo_to_student(session_id, stem_to_id["DSC00020"], int(s_zhang), propagate_burst=False)
        bind_anchor_photo_to_student(session_id, stem_to_id["DSC00021"], int(s_li), propagate_burst=False)

        print("[3/5] 运行时序分段板色 + 防晒服 + 换板豁免联合识别...")
        cls_res = auto_classify_session(session_id, fast_burst_mode=True, enable_clothing_fallback=True)
        detail = api_get_session_detail(session_id)
        photo_owner = {
            p["stem"]: [t["student_id"] for t in p["tags"]]
            for p in detail["photos"]
        }
        photo_sources = {
            p["stem"]: [t["source"] for t in p["tags"]]
            for p in detail["photos"]
        }

        assert photo_owner["DSC00010"] == [int(s_zhang)], f"09:12 黄板背影应归张三，实际: {photo_owner}"
        assert photo_owner["DSC00030"] == [int(s_li)], f"09:54 换板后黄板背影应归李四，实际: {photo_owner}"
        assert photo_owner["DSC00040"] == [int(s_wang)], f"09:56 王五换红橙新板未露脸应靠绿衣唯一性豁免找回，实际: {photo_owner}"
        assert "burst_cloth_swap" in photo_sources["DSC00040"], f"应标记为换板豁免 burst_cloth_swap，实际: {photo_sources['DSC00040']}"
        print(f"  -> 三大实战换板场景全部精准命中！统计: {cls_res}")

        print("[4/5] 测试导出百度网盘目录结构、纯 ARW 自动转 JPG 与清单...")
        out_dir = tmp_root / "baidu_export"
        exp_res = export_session_packages(
            session_id=session_id,
            target_root=str(out_dir),
            format_mode="jpg_preferred",
            create_zip=True,
            include_unconfirmed=True,
        )
        assert exp_res["students_exported"] == 3
        assert exp_res["files_copied"] == 11
        assert len(list(Path(exp_res["export_root"]).rglob("DSC00011.JPG"))) == 1
        print("  -> 导出打包与纯 ARW 自动转高清 JPG 验证通过！")

        print("[5/5] 测试系统接口返回冲浪板预设色卡与模型就绪状态...")
        _ = list_camera_drives()
        _ = detect_baidu_netdisk_dirs()
        sys_info = api_system_info()
        assert sys_info["models"]["ready"] is True
        assert len(sys_info["board_presets"]) >= 8
        print("  -> 系统接口全部通过！")

    finally:
        if session_id is not None:
            with get_conn() as conn:
                conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        shutil.rmtree(tmp_root, ignore_errors=True)

    print("\n✅ 全部 5 项测试（含同款黑湿衣中途互换板 + 个人防晒服换新板无露脸豁免）100% 通过！")


if __name__ == "__main__":
    run_tests()
