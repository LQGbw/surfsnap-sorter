"""多品牌相机 SD 卡扫描、跨品牌 RAW(ARW/CR3/CR2/NEF/RAF/RW2/ORF/DNG/GPR) 零全读内嵌预览抽取、HIF/HEIC 解码与冲浪连拍分组引擎。"""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

try:
    import pillow_heif  # type: ignore

    pillow_heif.register_heif_opener()
    HEIF_SUPPORTED = True
except Exception:
    HEIF_SUPPORTED = False

from app.database import get_conn
from app.paths import THUMBS_DIR, ensure_runtime_dirs
from app.scenes import get_scene_profile

JPG_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".hif", ".heif", ".heic"}
RAW_EXTS = {
    ".arw",  # Sony
    ".cr2",  # Canon DSLR
    ".cr3",  # Canon EOS R (ISO BMFF)
    ".nef",  # Nikon
    ".nrw",  # Nikon Coolpix
    ".raf",  # Fujifilm
    ".dng",  # Adobe / DJI / Leica / Smartphone
    ".gpr",  # GoPro RAW (DNG-based)
    ".rw2",  # Panasonic Lumix
    ".orf",  # Olympus / OM System
    ".pef",  # Pentax
    ".srw",  # Samsung
    ".sr2",  # Sony legacy
}

CAMERA_BRAND_KEYWORDS = ("MSDCF", "CANON", "NCZ", "ND", "FUJI", "PANA", "GOPRO", "MEDIA", "DJI", "OLYMP", "LEICA", "APPLE")
THUMB_MAX_SIDE = 960
MAX_BURST_GROUP_SIZE = 45


@dataclass
class AssetCandidate:
    stem: str
    folder_rel: str
    jpg_path: str = ""
    raw_path: str = ""
    mtime: float = 0.0


def _find_dcim_camera_folders(dcim_dir: Path) -> list[str]:
    folders: list[str] = []
    try:
        if dcim_dir.exists() and dcim_dir.is_dir():
            for sub in sorted(dcim_dir.iterdir(), key=lambda p: p.name):
                if not sub.is_dir() or sub.name.startswith("."):
                    continue
                upper_name = sub.name.upper()
                if sub.name[:3].isdigit() or any(kw in upper_name for kw in CAMERA_BRAND_KEYWORDS):
                    folders.append(str(sub))
    except Exception:
        pass
    return folders


def list_camera_drives() -> list[dict[str, Any]]:
    """跨平台自动检测相机 SD 卡 / 读卡器（Windows 扫盘符，macOS 扫 /Volumes/*，识别各品牌 DCIM 目录）。"""
    drives: list[dict[str, Any]] = []

    if sys.platform == "darwin":
        vol_root = Path("/Volumes")
        if vol_root.exists() and vol_root.is_dir():
            try:
                for entry in sorted(vol_root.iterdir(), key=lambda p: p.name):
                    if entry.name.startswith(".") or not entry.is_dir():
                        continue
                    try:
                        if entry.is_symlink() and str(entry.resolve()) == "/":
                            continue
                    except Exception:
                        continue
                    if entry.name in ("Macintosh HD", "Macintosh HD - Data", "Recovery", "Preboot", "VM"):
                        continue
                    dcim = entry / "DCIM"
                    has_dcim = dcim.exists() and dcim.is_dir()
                    cam_folders = _find_dcim_camera_folders(dcim) if has_dcim else []
                    recommended_path = cam_folders[-1] if len(cam_folders) == 1 else (str(dcim) if has_dcim else str(entry))
                    drives.append(
                        {
                            "drive": str(entry),
                            "label": entry.name or ("相机存储卡" if has_dcim else "外接存储"),
                            "is_removable": True,
                            "has_dcim": has_dcim,
                            "sony_folders": cam_folders,
                            "recommended_path": recommended_path,
                        }
                    )
            except Exception:
                pass
        try:
            dl_dir = Path.home() / "Downloads"
            if dl_dir.exists() and dl_dir.is_dir():
                drives.append(
                    {
                        "drive": str(dl_dir),
                        "label": "📥 下载文件夹 (Downloads)",
                        "is_removable": False,
                        "has_dcim": False,
                        "sony_folders": [],
                        "recommended_path": str(dl_dir),
                    }
                )
        except Exception:
            pass
        drives.sort(key=lambda d: (not d["has_dcim"], not d["is_removable"], d["drive"]))
        return drives

    if os.name != "nt":
        return drives

    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        return drives

    for i in range(26):
        if not (bitmask & (1 << i)):
            continue
        letter = chr(ord("A") + i)
        root = f"{letter}:\\"
        try:
            dtype = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
        except Exception:
            dtype = 0

        # 2 = Removable (SD卡槽), 3 = Fixed (部分高速 USB3.2 读卡器会识别为本地盘)
        if dtype not in (2, 3):
            continue

        dcim = Path(root) / "DCIM"
        has_dcim = dcim.exists() and dcim.is_dir()
        sony_folders = _find_dcim_camera_folders(dcim) if has_dcim else []

        is_removable = dtype == 2
        if is_removable or has_dcim:
            vol_name = _get_volume_label(root)
            recommended_path = sony_folders[-1] if len(sony_folders) == 1 else (str(dcim) if has_dcim else root)
            drives.append(
                {
                    "drive": root,
                    "label": vol_name or ("相机存储卡" if has_dcim else "移动磁盘"),
                    "is_removable": is_removable,
                    "has_dcim": has_dcim,
                    "sony_folders": sony_folders,
                    "recommended_path": recommended_path,
                }
            )

    # 优先把含 DCIM 的卡排在最前面
    drives.sort(key=lambda d: (not d["has_dcim"], not d["is_removable"], d["drive"]))
    return drives


def _get_volume_label(root: str) -> str:
    if os.name != "nt":
        return ""
    buf = ctypes.create_unicode_buffer(261)
    try:
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root),
            buf,
            len(buf),
            None,
            None,
            None,
            None,
            0,
        )
        return buf.value.strip() if ok else ""
    except Exception:
        return ""


def parse_exif_datetime(dt_str: str, subsec_str: str = "") -> float | None:
    """将 EXIF 'YYYY:MM:DD HH:MM:SS' + 亚秒转换为 Unix 时间戳（精确到毫秒）。"""
    dt_str = (dt_str or "").strip().strip("\x00")
    if not dt_str:
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(dt_str[:19], fmt)
            ts = dt.timestamp()
            sub = "".join(ch for ch in (subsec_str or "").strip() if ch.isdigit())
            if sub:
                ts += float(f"0.{sub}")
            return ts
        except ValueError:
            continue
    return None


def _extract_exif_from_jpeg_bytes(jpg_bytes: bytes) -> tuple[float | None, int]:
    """从内嵌 JPEG 字节流中快速提取毫秒级 EXIF 拍摄时间与方向。"""
    try:
        with Image.open(io.BytesIO(jpg_bytes)) as im:
            exif = im.getexif()
            if not exif:
                return None, 1
            orientation = int(exif.get(0x0112) or 1)
            dt_str = str(exif.get(0x9003) or exif.get(0x0132) or "")
            subsec = ""
            try:
                exif_ifd = exif.get_ifd(0x8769)
                if exif_ifd:
                    dt_str = str(exif_ifd.get(0x9003) or dt_str)
                    subsec = str(exif_ifd.get(0x9291) or "")
            except Exception:
                pass
            return parse_exif_datetime(dt_str, subsec), orientation
    except Exception:
        return None, 1


def _parse_tiff_stream_preview_and_exif(f: Any, base_offset: int = 0) -> tuple[bytes | None, float | None, int]:
    """解析标准 TIFF 及其变种（Sony ARW / Nikon NEF / Canon CR2 / DNG / GoPro GPR / Panasonic RW2 / Olympus ORF）。"""
    best_jpeg: tuple[int, int] = (0, 0)  # (offset_from_base, length)
    dt_orig = ""
    subsec_orig = ""
    orientation = 1

    try:
        f.seek(base_offset)
        head = f.read(16)
        if len(head) < 8:
            return None, None, 1
        endian_mark = head[:2]
        if endian_mark == b"II":
            endian = "<"
        elif endian_mark == b"MM":
            endian = ">"
        else:
            return None, None, 1

        magic, first_ifd = struct.unpack(f"{endian}HI", head[2:8])
        # 42=标准TIFF(ARW/NEF/CR2/DNG/GPR/PEF), 85=松下RW2, 0x4F52/0x5352=奥林巴斯ORF
        if magic not in (42, 85, 0x4F52, 0x5352):
            return None, None, 1

        # 松下 RW2 的主 IFD 通常紧跟在 24 字节头后，first_ifd 有时为 24
        visited: set[int] = set()
        queue: list[int] = [first_ifd]

        def read_tag_bytes(val_type: int, count: int, raw_val: bytes) -> bytes:
            type_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}
            total = type_sizes.get(val_type, 1) * count
            if total <= 4:
                return raw_val[:total]
            (ptr,) = struct.unpack(f"{endian}I", raw_val)
            cur = f.tell()
            f.seek(base_offset + ptr)
            data = f.read(min(total, 4096))
            f.seek(cur)
            return data

        def read_tag_ints(val_type: int, count: int, raw_val: bytes) -> list[int]:
            if val_type == 3:  # SHORT
                if count == 1:
                    return [struct.unpack(f"{endian}H", raw_val[:2])[0]]
                if count == 2:
                    return list(struct.unpack(f"{endian}2H", raw_val[:4]))
                data = read_tag_bytes(val_type, count, raw_val)
                return list(struct.unpack(f"{endian}{len(data)//2}H", data))
            if val_type == 4:  # LONG
                if count == 1:
                    return [struct.unpack(f"{endian}I", raw_val)[0]]
                data = read_tag_bytes(val_type, count, raw_val)
                return list(struct.unpack(f"{endian}{len(data)//4}I", data))
            return []

        while queue and len(visited) < 28:
            ifd_off = queue.pop(0)
            if ifd_off == 0 or ifd_off in visited:
                continue
            visited.add(ifd_off)

            f.seek(base_offset + ifd_off)
            cnt_buf = f.read(2)
            if len(cnt_buf) < 2:
                continue
            (num_entries,) = struct.unpack(f"{endian}H", cnt_buf)
            if num_entries > 512:
                continue

            entries_buf = f.read(num_entries * 12)
            if len(entries_buf) < num_entries * 12:
                continue

            jpeg_off = 0
            jpeg_len = 0
            strip_off = 0
            strip_len = 0
            compression = 0

            for idx in range(num_entries):
                eb = entries_buf[idx * 12 : (idx + 1) * 12]
                tag, val_type, count = struct.unpack(f"{endian}HHI", eb[:8])
                raw_val = eb[8:12]

                if tag == 0x0112:  # Orientation
                    vals = read_tag_ints(val_type, count, raw_val)
                    if vals and 1 <= vals[0] <= 8:
                        orientation = vals[0]
                elif tag == 0x0103:  # Compression (6 or 7 = JPEG)
                    vals = read_tag_ints(val_type, count, raw_val)
                    if vals:
                        compression = vals[0]
                elif tag == 0x0201:  # JPEGInterchangeFormat (Preview offset)
                    vals = read_tag_ints(val_type, count, raw_val)
                    if vals:
                        jpeg_off = vals[0]
                elif tag == 0x0202:  # JPEGInterchangeFormatLength
                    vals = read_tag_ints(val_type, count, raw_val)
                    if vals:
                        jpeg_len = vals[0]
                elif tag == 0x002E and val_type in (1, 7) and count > 4096:
                    # 松下 .RW2 专属内嵌高清 JPG 标签 (JpgFromRaw)
                    (ptr,) = struct.unpack(f"{endian}I", raw_val)
                    if ptr > 0 and count > best_jpeg[1]:
                        best_jpeg = (ptr, count)
                elif tag == 0x0111:  # StripOffsets (部分 ARW 预览图存于此)
                    vals = read_tag_ints(val_type, count, raw_val)
                    if len(vals) == 1:
                        strip_off = vals[0]
                elif tag == 0x0117:  # StripByteCounts
                    vals = read_tag_ints(val_type, count, raw_val)
                    if len(vals) == 1:
                        strip_len = vals[0]
                elif tag in (0x014A, 0x8769):  # SubIFDs / ExifIFD
                    for sub_ptr in read_tag_ints(val_type, count, raw_val):
                        if sub_ptr > 0 and sub_ptr not in visited:
                            queue.append(sub_ptr)
                elif tag in (0x9003, 0x0132):  # DateTimeOriginal / DateTime
                    s = read_tag_bytes(val_type, count, raw_val).decode("ascii", errors="ignore").strip("\x00 ")
                    if tag == 0x9003 or not dt_orig:
                        dt_orig = s
                elif tag == 0x9291:  # SubSecTimeOriginal
                    subsec_orig = (
                        read_tag_bytes(val_type, count, raw_val).decode("ascii", errors="ignore").strip("\x00 ")
                    )

            if jpeg_off > 0 and jpeg_len > best_jpeg[1]:
                best_jpeg = (jpeg_off, jpeg_len)
            if compression in (6, 7) and strip_off > 0 and strip_len > best_jpeg[1]:
                best_jpeg = (strip_off, strip_len)

            next_buf = f.read(4)
            if len(next_buf) == 4:
                (next_ifd,) = struct.unpack(f"{endian}I", next_buf)
                if next_ifd > 0 and next_ifd not in visited:
                    queue.append(next_ifd)

        ts = parse_exif_datetime(dt_orig, subsec_orig)
        if best_jpeg[0] > 0 and 4096 < best_jpeg[1] < 35 * 1024 * 1024:
            f.seek(base_offset + best_jpeg[0])
            jpg_data = f.read(best_jpeg[1])
            soi = jpg_data.find(b"\xff\xd8\xff")
            if 0 <= soi <= 64:
                clean_jpg = jpg_data[soi:]
                if ts is None:
                    ts_j, ori_j = _extract_exif_from_jpeg_bytes(clean_jpg)
                    if ts_j is not None:
                        ts = ts_j
                    if orientation == 1 and ori_j != 1:
                        orientation = ori_j
                return clean_jpg, ts, orientation
        return None, ts, orientation
    except Exception:
        return None, None, 1


def _extract_fuji_raf_preview_and_exif(f: Any) -> tuple[bytes | None, float | None, int]:
    """富士 .RAF 极速零解码直读：文件头 84~92 字节明文记录内嵌胶片色彩 JPEG 的偏移量与长度。"""
    try:
        f.seek(0)
        head = f.read(96)
        if len(head) < 92 or not head.startswith(b"FUJIFILMCCD-RAW"):
            return None, None, 1
        jpg_off, jpg_len = struct.unpack(">II", head[84:92])
        if jpg_off <= 0 or not (4096 < jpg_len < 35 * 1024 * 1024):
            return None, None, 1
        f.seek(jpg_off)
        jpg_data = f.read(jpg_len)
        soi = jpg_data.find(b"\xff\xd8\xff")
        if 0 <= soi <= 64:
            clean_jpg = jpg_data[soi:]
            ts, orientation = _extract_exif_from_jpeg_bytes(clean_jpg)
            return clean_jpg, ts, orientation
    except Exception:
        pass
    return None, None, 1


def _extract_canon_cr3_preview_and_exif(f: Any) -> tuple[bytes | None, float | None, int]:
    """佳能新款微单 .CR3 (ISO BMFF 盒子结构) 零全读直抽高清预览 JPEG + 毫秒级 EXIF 拍摄时间。"""
    CANON_META_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
    CANON_PRVW_UUID = bytes.fromhex("eaf42b5e1c984b88b9fbb7dc406e4d16")

    best_jpg: bytes | None = None
    best_ts: float | None = None
    best_ori: int = 1

    try:
        f.seek(0, os.SEEK_END)
        file_size = f.tell()

        def walk_boxes(start: int, end: int, depth: int = 0) -> None:
            nonlocal best_jpg, best_ts, best_ori
            if depth > 6:
                return
            pos = start
            while pos + 8 <= end:
                f.seek(pos)
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                box_size, box_type = struct.unpack(">I4s", hdr)
                hdr_len = 8
                if box_size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    (box_size,) = struct.unpack(">Q", ext)
                    hdr_len = 16
                elif box_size == 0:
                    box_size = end - pos
                if box_size < hdr_len or pos + box_size > end:
                    break

                payload_start = pos + hdr_len
                payload_end = pos + box_size

                if box_type in (b"moov", b"trak", b"mdia"):
                    walk_boxes(payload_start, payload_end, depth + 1)
                elif box_type == b"uuid" and payload_end - payload_start >= 16:
                    f.seek(payload_start)
                    u_bytes = f.read(16)
                    if u_bytes == CANON_META_UUID:
                        walk_boxes(payload_start + 16, payload_end, depth + 1)
                    elif u_bytes == CANON_PRVW_UUID:
                        # PRVW 盒子嵌套在 uuid payload_start + 24 (跳过 16字节uuid + 8字节未知头)
                        walk_boxes(payload_start + 24, payload_end, depth + 1)
                elif box_type in (b"CMT1", b"CMT2"):
                    # Canon Metadata TIFF: CMT1 含 Orientation/DateTime, CMT2 含 DateTimeOriginal + SubSecTimeOriginal
                    _, ts_c, ori_c = _parse_tiff_stream_preview_and_exif(f, base_offset=payload_start)
                    if ts_c is not None and (best_ts is None or box_type == b"CMT2"):
                        best_ts = ts_c
                    if ori_c != 1 and best_ori == 1:
                        best_ori = ori_c
                elif box_type == b"PRVW" and payload_end - payload_start > 16:
                    # PRVW payload: 6 bytes unk + 2 bytes w + 2 bytes h + 2 bytes unk + 4 bytes jpeg_len + jpeg_bytes
                    f.seek(payload_start)
                    prvw_hdr = f.read(16)
                    if len(prvw_hdr) == 16:
                        jpeg_len = struct.unpack(">I", prvw_hdr[12:16])[0]
                        if 4096 < jpeg_len <= (payload_end - payload_start - 16):
                            cand = f.read(jpeg_len)
                            if cand.startswith(b"\xff\xd8\xff") and (best_jpg is None or len(cand) > len(best_jpg)):
                                best_jpg = cand
                elif box_type == b"THMB" and best_jpg is None and payload_end - payload_start > 16:
                    f.seek(payload_start)
                    th_hdr = f.read(16)
                    if len(th_hdr) == 16:
                        jpeg_len = struct.unpack(">I", th_hdr[8:12])[0]
                        if 4096 < jpeg_len <= (payload_end - payload_start - 16):
                            cand = f.read(jpeg_len)
                            if cand.startswith(b"\xff\xd8\xff"):
                                best_jpg = cand

                pos += box_size

        walk_boxes(0, file_size, 0)
        if best_jpg and best_ts is None:
            ts_j, ori_j = _extract_exif_from_jpeg_bytes(best_jpg)
            if ts_j is not None:
                best_ts = ts_j
            if best_ori == 1 and ori_j != 1:
                best_ori = ori_j
        return best_jpg, best_ts, best_ori
    except Exception:
        return None, None, 1


def _extract_tiff_preview_and_exif(raw_path: str) -> tuple[bytes | None, float | None, int]:
    """
    统一多品牌 RAW 零全读内嵌预览图与毫秒 EXIF 提取引擎：
    - Sony .ARW / Nikon .NEF / Canon .CR2 / DNG / GoPro .GPR / Panasonic .RW2 / Olympus .ORF -> TIFF/变种跳读
    - Canon EOS R .CR3 -> ISO BMFF 盒子跳读
    - Fujifilm .RAF -> 富士定长头跳读（保留富士胶片模拟色彩）
    返回: (jpeg_bytes, capture_timestamp, orientation)
    """
    try:
        with open(raw_path, "rb") as f:
            head = f.read(16)
            if len(head) < 12:
                return None, None, 1
            if head.startswith(b"FUJIFILMCCD-RAW"):
                return _extract_fuji_raf_preview_and_exif(f)
            if head[4:8] == b"ftyp" and head[8:12] in (b"crx ", b"CRX "):
                return _extract_canon_cr3_preview_and_exif(f)
            return _parse_tiff_stream_preview_and_exif(f, base_offset=0)
    except Exception:
        return None, None, 1


def _apply_tiff_orientation(img: Image.Image, orientation: int) -> Image.Image:
    if orientation == 3:
        return img.rotate(180, expand=True)
    if orientation == 6:
        return img.rotate(270, expand=True)
    if orientation == 8:
        return img.rotate(90, expand=True)
    return img


def extract_thumb_and_meta(
    candidate: AssetCandidate,
    session_id: int,
) -> dict[str, Any] | None:
    """为单张资产(JPG / ARW / RAW+JPG)快速抽取 960px 预览缩略图与精确毫秒时间戳。"""
    ensure_runtime_dirs()
    src_key = f"{session_id}:{candidate.folder_rel}:{candidate.stem}:{candidate.mtime:.2f}"
    thumb_name = hashlib.md5(src_key.encode("utf-8")).hexdigest()[:16] + ".jpg"
    thumb_abs = THUMBS_DIR / thumb_name

    capture_ts: float | None = None
    orig_w, orig_h = 0, 0

    try:
        if candidate.jpg_path and os.path.exists(candidate.jpg_path):
            with Image.open(candidate.jpg_path) as im:
                orig_w, orig_h = im.size
                exif = im.getexif()
                if exif:
                    dt_str = exif.get(0x9003) or exif.get(0x0132) or ""
                    # ExifIFD 获取更精准的 DateTimeOriginal & SubSecTimeOriginal
                    try:
                        exif_ifd = exif.get_ifd(0x8769)
                        if exif_ifd:
                            dt_str = exif_ifd.get(0x9003) or dt_str
                            subsec = str(exif_ifd.get(0x9291) or "")
                        else:
                            subsec = ""
                    except Exception:
                        subsec = ""
                    capture_ts = parse_exif_datetime(str(dt_str), subsec)

                if not thumb_abs.exists():
                    # 利用 libjpeg DCT 分块降采样直读，CPU 解码速度提升 5~8 倍
                    im.draft("RGB", (THUMB_MAX_SIDE, THUMB_MAX_SIDE))
                    im_t = ImageOps.exif_transpose(im)
                    if im_t.mode != "RGB":
                        im_t = im_t.convert("RGB")
                    im_t.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE), Image.Resampling.BILINEAR)
                    im_t.save(str(thumb_abs), "JPEG", quality=84)

        elif candidate.raw_path and os.path.exists(candidate.raw_path):
            jpg_bytes, raw_ts, orientation = _extract_tiff_preview_and_exif(candidate.raw_path)
            if raw_ts:
                capture_ts = raw_ts

            if jpg_bytes:
                with Image.open(io.BytesIO(jpg_bytes)) as im:
                    im_t = _apply_tiff_orientation(im, orientation)
                    orig_w, orig_h = im_t.size
                    if not thumb_abs.exists():
                        if im_t.mode != "RGB":
                            im_t = im_t.convert("RGB")
                        im_t.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE), Image.Resampling.BILINEAR)
                        im_t.save(str(thumb_abs), "JPEG", quality=84)
            else:
                # 回退使用 rawpy 抽取内嵌缩略图（如佳能 .CR3 等非 TIFF RAW）
                img_saved = False
                try:
                    import rawpy  # type: ignore

                    with rawpy.imread(candidate.raw_path) as raw:
                        try:
                            thumb = raw.extract_thumb()
                            if thumb.format == rawpy.ThumbFormat.JPEG:
                                if capture_ts is None:
                                    ts_t, _ = _extract_exif_from_jpeg_bytes(thumb.data)
                                    if ts_t is not None:
                                        capture_ts = ts_t
                                with Image.open(io.BytesIO(thumb.data)) as im:
                                    im_t = ImageOps.exif_transpose(im)
                                    orig_w, orig_h = im_t.size
                                    if im_t.mode != "RGB":
                                        im_t = im_t.convert("RGB")
                                    im_t.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE), Image.Resampling.BILINEAR)
                                    im_t.save(str(thumb_abs), "JPEG", quality=84)
                                    img_saved = True
                        except Exception:
                            pass
                        if not img_saved:
                            rgb = raw.postprocess(half_size=True, use_camera_wb=True)
                            im_t = Image.fromarray(rgb)
                            orig_w, orig_h = im_t.size
                            im_t.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE), Image.Resampling.BILINEAR)
                            im_t.save(str(thumb_abs), "JPEG", quality=84)
                            img_saved = True
                except Exception:
                    return None
        else:
            return None
    except Exception:
        return None

    has_exif_ts = 1 if capture_ts is not None else 0
    if capture_ts is None:
        capture_ts = candidate.mtime or time.time()

    dt_display = datetime.fromtimestamp(capture_ts).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "stem": candidate.stem,
        "folder_rel": candidate.folder_rel,
        "jpg_path": candidate.jpg_path,
        "raw_path": candidate.raw_path,
        "thumb_path": thumb_name,
        "capture_ts": capture_ts,
        "capture_str": dt_display,
        "width": orig_w,
        "height": orig_h,
        "has_exif_ts": has_exif_ts,
    }


def discover_assets(source_dir: str, date_filter: str = "") -> list[AssetCandidate]:
    """扫描目录（含 DCIM 子目录），将同名 ARW/CR3/NEF/RAF + JPG 自动配对为单一拍摄实体。"""
    root = Path(source_dir).resolve()
    if not root.exists():
        raise FileNotFoundError(f"未找到目录: {source_dir}")

    grouped: dict[tuple[str, str], AssetCandidate] = {}

    for dirpath, dirnames, filenames in os.walk(root):
        # 跳过隐藏目录、系统回收站与本工具自身的缓存/导出目录
        dirnames[:] = [
            d
            for d in dirnames
            if not d.startswith(".")
            and d.upper() not in ("$RECYCLE.BIN", "SYSTEM VOLUME INFORMATION", "THMBNL")
        ]
        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir == ".":
            rel_dir = ""

        for fname in filenames:
            if fname.startswith(".") or fname.startswith("._"):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in JPG_EXTS and ext not in RAW_EXTS:
                continue

            full_path = os.path.join(dirpath, fname)
            try:
                st = os.stat(full_path)
            except OSError:
                continue

            mtime = st.st_mtime
            stem_upper = os.path.splitext(fname)[0].upper()
            key = (rel_dir, stem_upper)

            cand = grouped.get(key)
            if cand is None:
                cand = AssetCandidate(stem=os.path.splitext(fname)[0], folder_rel=rel_dir, mtime=mtime)
                grouped[key] = cand

            if ext in JPG_EXTS:
                cand.jpg_path = full_path
            elif ext in RAW_EXTS:
                cand.raw_path = full_path
            if mtime > 0 and (cand.mtime == 0 or mtime < cand.mtime):
                cand.mtime = mtime

    results = list(grouped.values())
    if date_filter:
        # 先保留文件修改日期与目标日期相差在 ±1 天内的候选，之后由 EXIF 精确过滤
        try:
            target_dt = datetime.strptime(date_filter, "%Y-%m-%d")
            t_start = target_dt.timestamp() - 86400
            t_end = target_dt.timestamp() + 2 * 86400
            results = [c for c in results if t_start <= c.mtime <= t_end]
        except ValueError:
            pass

    results.sort(key=lambda c: (c.mtime, c.stem))
    return results


def regroup_bursts(session_id: int, burst_gap_sec: float = 2.5) -> int:
    """
    冲浪高速连拍序列切分算法：
    相邻两张拍摄间隔 <= burst_gap_sec 秒（例如索尼 10~20fps 连拍一次冲浪起乘）自动归为同一 Burst 组。
    返回总连拍组数。
    """
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, capture_ts, stem, has_exif_ts FROM photos WHERE session_id = ? ORDER BY capture_ts ASC, stem ASC",
            (session_id,),
        ).fetchall()

        if not rows:
            conn.execute(
                "UPDATE sessions SET photo_count = 0, burst_count = 0, burst_gap_sec = ? WHERE id = ?",
                (burst_gap_sec, session_id),
            )
            return 0

        bursts: list[list[int]] = []
        cur_burst: list[int] = [rows[0]["id"]]
        prev_ts = float(rows[0]["capture_ts"])
        prev_can_burst = bool(rows[0]["has_exif_ts"])

        for r in rows[1:]:
            ts = float(r["capture_ts"])
            cur_can_burst = bool(r["has_exif_ts"])
            if (
                prev_can_burst
                and cur_can_burst
                and 0 <= (ts - prev_ts) <= burst_gap_sec
                and len(cur_burst) < MAX_BURST_GROUP_SIZE
            ):
                cur_burst.append(r["id"])
            else:
                bursts.append(cur_burst)
                cur_burst = [r["id"]]
            prev_ts = ts
            prev_can_burst = cur_can_burst
        bursts.append(cur_burst)

        updates: list[tuple[int, int, int, int]] = []
        for b_idx, p_ids in enumerate(bursts, start=1):
            b_size = len(p_ids)
            for idx_in_burst, pid in enumerate(p_ids):
                updates.append((b_idx, idx_in_burst, b_size, pid))

        conn.executemany(
            "UPDATE photos SET burst_id = ?, burst_index = ?, burst_size = ? WHERE id = ?",
            updates,
        )
        conn.execute(
            "UPDATE sessions SET photo_count = ?, burst_count = ?, burst_gap_sec = ? WHERE id = ?",
            (len(rows), len(bursts), burst_gap_sec, session_id),
        )
        return len(bursts)


def scan_folder_into_session(
    source_dir: str,
    session_name: str = "",
    date_filter: str = "",
    burst_gap_sec: float = 2.5,
    scene_type: str = "surf",
    min_target_photos: int = 15,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """
    完整导入扫描流程：
    1. 扫描目录并配对多品牌 RAW+JPG
    2. 多核并发抽取轻量预览缩略图 + 毫秒级 EXIF 时间（自动按毫秒时间合并被恢复软件改名的 RAW+JPG 双份重影）
    3. 按时间轴自动聚合高速连拍组 (Burst Grouping，无 EXIF 照片自动独立成组防串人)
    """
    if progress_cb:
        progress_cb(0, 100, "正在检索相机存储卡目录与配对 RAW/JPG...")

    profile = get_scene_profile(scene_type)
    candidates = discover_assets(source_dir, date_filter=date_filter)
    total = len(candidates)

    today_str = date_filter or datetime.now().strftime("%Y-%m-%d")
    if not session_name:
        folder_title = Path(source_dir).name or "SD卡"
        session_name = f"{today_str} {profile['short_title']} ({folder_title})"

    target_cnt = max(1, int(min_target_photos or profile["default_target_photos"]))

    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO sessions (name, source_dir, session_date, scene_type, min_target_photos, burst_gap_sec, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (session_name, str(Path(source_dir).resolve()), today_str, profile["id"], target_cnt, burst_gap_sec, time.time()),
        )
        session_id = int(cur.lastrowid)

    if total == 0:
        return {"session_id": session_id, "photo_count": 0, "burst_count": 0}

    max_workers = min(8, max(2, (os.cpu_count() or 4)))
    extracted: list[dict[str, Any]] = []
    done_cnt = 0

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(extract_thumb_and_meta, c, session_id) for c in candidates]
        for fut in as_completed(futures):
            done_cnt += 1
            meta = fut.result()
            if meta is not None:
                if date_filter and not meta["capture_str"].startswith(date_filter):
                    pass
                else:
                    extracted.append(meta)
            if progress_cb and (done_cnt % 5 == 0 or done_cnt == total):
                progress_cb(done_cnt, total, f"正在高速提取预览图与拍摄时间 ({done_cnt}/{total})...")

    # 毫秒级 EXIF 自动去重配对：若恢复软件改乱了文件名，将同一文件夹下毫秒时间完全一致的一张纯 RAW 与一张纯 JPG 合并为单一实体
    merged_extracted: list[dict[str, Any]] = []
    by_exact_ts: dict[tuple[str, float], dict[str, Any]] = {}
    for m in extracted:
        if m["has_exif_ts"]:
            ts_key = (m["folder_rel"], round(float(m["capture_ts"]), 3))
            prev = by_exact_ts.get(ts_key)
            if prev is not None:
                if prev["jpg_path"] and not prev["raw_path"] and m["raw_path"] and not m["jpg_path"]:
                    prev["raw_path"] = m["raw_path"]
                    continue
                if prev["raw_path"] and not prev["jpg_path"] and m["jpg_path"] and not m["raw_path"]:
                    prev["jpg_path"] = m["jpg_path"]
                    continue
            by_exact_ts[ts_key] = m
        merged_extracted.append(m)
    extracted = merged_extracted
    extracted.sort(key=lambda m: (m["capture_ts"], m["stem"]))

    with get_conn() as conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO photos
            (session_id, stem, folder_rel, jpg_path, raw_path, thumb_path, capture_ts, capture_str, width, height, has_exif_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    session_id,
                    m["stem"],
                    m["folder_rel"],
                    m["jpg_path"],
                    m["raw_path"],
                    m["thumb_path"],
                    m["capture_ts"],
                    m["capture_str"],
                    m["width"],
                    m["height"],
                    m["has_exif_ts"],
                )
                for m in extracted
            ],
        )

    if progress_cb:
        progress_cb(total, total, "正在按毫秒级时间轴聚合冲浪连拍序列...")

    burst_count = regroup_bursts(session_id, burst_gap_sec=burst_gap_sec)
    if extracted:
        first_date = extracted[0]["capture_str"][:10]
        with get_conn() as conn:
            conn.execute("UPDATE sessions SET session_date = ? WHERE id = ?", (first_date, session_id))

    return {
        "session_id": session_id,
        "photo_count": len(extracted),
        "burst_count": burst_count,
    }
