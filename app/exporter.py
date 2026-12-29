"""智能导出与百度网盘对接引擎：按“日期/教练_课堂/学员”整理拷贝原片、纯 ARW 自动转 JPG、打 ZIP 包及生成分发核对清单。"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

from app.database import get_conn
from app.paths import DEFAULT_EXPORT_DIR, THUMBS_DIR, ensure_runtime_dirs
from app.scenes import get_scene_profile, infer_is_staff_by_name
from app.sd_scanner import _apply_tiff_orientation, _extract_tiff_preview_and_exif


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    return cleaned.strip(". ") or "未命名"


def detect_baidu_netdisk_dirs() -> list[dict[str, str]]:
    """
    自动探测海内外主流网盘本地同步目录（百度网盘 / Google Drive / Dropbox / OneDrive / iCloud Drive），
    实现国内一键同步百度网盘、海外一键同步 Google Drive / Dropbox 并生成 WhatsApp 交付链接模板。
    """
    found: list[dict[str, str]] = []
    seen: set[str] = set()

    def add_candidate(p: str | Path, label_zh: str, label_en: str, region: str = "common") -> None:
        try:
            path_obj = Path(p)
            if path_obj.exists() and path_obj.is_dir():
                norm = str(path_obj.resolve())
                if norm.lower() not in seen:
                    seen.add(norm.lower())
                    found.append(
                        {
                            "path": norm,
                            "label": label_zh,
                            "label_en": label_en,
                            "region": region,  # 'cn' | 'global' | 'common'
                        }
                    )
        except Exception:
            pass

    user_home = Path(os.path.expanduser("~"))

    # 1. 国内常用：百度网盘同步空间与下载目录
    for sync_name in ("BaiduNetdiskWorkspace", "百度网盘同步空间", "BaiduNetdiskDownload"):
        add_candidate(user_home / sync_name, f"百度网盘 ({sync_name})", f"Baidu Netdisk ({sync_name})", "cn")

    for letter in ("C", "D", "E", "F", "G"):
        for folder in ("BaiduNetdiskWorkspace", "百度网盘同步空间", "BaiduNetdiskDownload"):
            add_candidate(f"{letter}:\\{folder}", f"百度网盘 ({letter}:\\{folder})", f"Baidu Netdisk ({letter}:)", "cn")

    if os.name == "nt":
        try:
            import winreg

            for key_path in (
                r"Software\Baidu\BaiduNetdisk",
                r"Software\Baidu\BaiduYunGuanjia",
            ):
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as k:
                        for val_name in ("SavePath", "DownloadDir", "SyncWorkspace"):
                            try:
                                val, _ = winreg.QueryValueEx(k, val_name)
                                if val:
                                    add_candidate(str(val), f"百度网盘 ({val_name})", f"Baidu Netdisk ({val_name})", "cn")
                            except OSError:
                                pass
                except OSError:
                    pass
        except Exception:
            pass

    # 2. 海外主流 1：Google Drive for Desktop (My Drive / 云端硬盘虚拟盘或用户目录)
    for gd_folder in ("Google Drive", "My Drive", "GoogleDrive"):
        add_candidate(user_home / gd_folder, f"Google Drive ({gd_folder})", f"Google Drive ({gd_folder})", "global")
    for letter in ("G", "H", "I", "J", "K", "D", "E"):
        for sub_gd in ("My Drive", "我的云端硬盘", "Shared drives"):
            add_candidate(f"{letter}:\\{sub_gd}", f"Google Drive ({letter}:\\{sub_gd})", f"Google Drive ({letter}:\\{sub_gd})", "global")

    # 3. 海外主流 2：Dropbox（优先读取官方 info.json 精确同步路径）
    for dbx_cfg in (
        Path(os.environ.get("LOCALAPPDATA", "")) / "Dropbox" / "info.json",
        Path(os.environ.get("APPDATA", "")) / "Dropbox" / "info.json",
    ):
        if dbx_cfg.exists():
            try:
                info_j = json.loads(dbx_cfg.read_text(encoding="utf-8"))
                for acc_type in ("personal", "business"):
                    dbx_p = (info_j.get(acc_type) or {}).get("path")
                    if dbx_p:
                        add_candidate(dbx_p, "Dropbox 同步空间", "Dropbox Sync Folder", "global")
            except Exception:
                pass
    add_candidate(user_home / "Dropbox", "Dropbox 同步空间", "Dropbox Sync Folder", "global")
    for letter in ("C", "D", "E"):
        add_candidate(f"{letter}:\\Dropbox", f"Dropbox ({letter}:)", f"Dropbox ({letter}:)", "global")

    # 4. 海外/通用主流 3：OneDrive & iCloud Drive (兼容 macOS CloudStorage 挂载路径)
    for env_od in ("OneDriveConsumer", "OneDrive", "OneDriveCommercial"):
        od_val = os.environ.get(env_od)
        if od_val:
            add_candidate(od_val, "OneDrive 云盘目录", "OneDrive Sync Folder", "global")
    add_candidate(user_home / "OneDrive", "OneDrive 云盘目录", "OneDrive Sync Folder", "global")
    add_candidate(user_home / "iCloudDrive", "iCloud Drive 目录", "iCloud Drive Folder", "global")

    # macOS 专属云盘同步目录 (~/Library/CloudStorage/* 与 iCloud Mobile Documents)
    cloud_storage_dir = user_home / "Library" / "CloudStorage"
    if cloud_storage_dir.exists() and cloud_storage_dir.is_dir():
        try:
            for child in sorted(cloud_storage_dir.iterdir()):
                if not child.is_dir():
                    continue
                cname = child.name
                if cname.startswith("GoogleDrive"):
                    my_drive = child / "My Drive"
                    add_candidate(my_drive if my_drive.exists() else child, f"Google Drive ({cname})", f"Google Drive ({cname})", "global")
                elif cname.startswith("OneDrive"):
                    add_candidate(child, f"OneDrive ({cname})", f"OneDrive ({cname})", "global")
                elif "Dropbox" in cname:
                    add_candidate(child, "Dropbox 同步空间", "Dropbox Sync Folder", "global")
                elif "Baidu" in cname or "百度" in cname:
                    add_candidate(child, f"百度网盘 ({cname})", f"Baidu Netdisk ({cname})", "cn")
        except Exception:
            pass
    icloud_mac = user_home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    add_candidate(icloud_mac, "iCloud Drive (macOS)", "iCloud Drive (macOS)", "global")

    # 5. 默认程序自带 exports 目录兜底
    ensure_runtime_dirs()
    add_candidate(DEFAULT_EXPORT_DIR, "本工具默认导出目录 (exports)", "Default Local Exports (exports)", "common")
    return found


def _export_single_photo_to_folder(
    photo: dict[str, Any],
    dest_dir: Path,
    format_mode: str = "both",
    resize_max_px: int = 0,
) -> list[Path]:
    """
    将单张照片分类拷贝到目标学员目录。
    format_mode:
      - 'both' (默认推荐): 原样拷贝分类——卡里是什么文件就导出什么（JPG 拷 JPG，RAW 拷 RAW，RAW+JPG 一起拷并顺带 .xmp）
      - 'jpg_preferred': 仅导出 JPG（若仅拍了纯 RAW 则按需转成高清 JPG 供手机直看）
      - 'raw_only': 仅拷贝 RAW 原片（及同名 .xmp，无 RAW 时回退拷贝 JPG）
    """
    os.makedirs(dest_dir, exist_ok=True)
    written: list[Path] = []
    stem = sanitize_filename(photo["stem"])
    jpg_src = photo.get("jpg_path") or ""
    raw_src = photo.get("raw_path") or ""
    has_jpg = bool(jpg_src and os.path.exists(jpg_src))
    has_raw = bool(raw_src and os.path.exists(raw_src))

    def copy_or_resize_jpg(src_jpg: str, dst_jpg: Path) -> None:
        if resize_max_px and resize_max_px >= 800:
            with Image.open(src_jpg) as im:
                im_t = ImageOps.exif_transpose(im)
                if im_t.mode != "RGB":
                    im_t = im_t.convert("RGB")
                im_t.thumbnail((resize_max_px, resize_max_px), Image.Resampling.LANCZOS)
                im_t.save(str(dst_jpg), "JPEG", quality=90)
        else:
            shutil.copy2(src_jpg, dst_jpg)
        written.append(dst_jpg)

    def convert_raw_to_jpg(src_raw: str, dst_jpg: Path) -> None:
        # 优先零解码抽取 RAW 内嵌高清 JPEG 预览
        jpg_bytes, _, orientation = _extract_tiff_preview_and_exif(src_raw)
        if jpg_bytes:
            with Image.open(io.BytesIO(jpg_bytes)) as im:
                im_t = _apply_tiff_orientation(im, orientation)
                if im_t.mode != "RGB":
                    im_t = im_t.convert("RGB")
                if resize_max_px and resize_max_px >= 800:
                    im_t.thumbnail((resize_max_px, resize_max_px), Image.Resampling.LANCZOS)
                im_t.save(str(dst_jpg), "JPEG", quality=92)
                written.append(dst_jpg)
                return
        # 回退 rawpy
        try:
            import rawpy  # type: ignore

            with rawpy.imread(src_raw) as raw:
                rgb = raw.postprocess(half_size=False, use_camera_wb=True)
                im_t = Image.fromarray(rgb)
                if resize_max_px and resize_max_px >= 800:
                    im_t.thumbnail((resize_max_px, resize_max_px), Image.Resampling.LANCZOS)
                im_t.save(str(dst_jpg), "JPEG", quality=92)
                written.append(dst_jpg)
                return
        except Exception:
            pass
        # 终极回退：使用缓存缩略图
        thumb_p = THUMBS_DIR / photo["thumb_path"]
        if thumb_p.exists():
            shutil.copy2(thumb_p, dst_jpg)
            written.append(dst_jpg)

    def copy_xmp_sidecar_if_exists(src_file: str, dst_file: Path) -> None:
        """若 Lightroom / Camera Raw 在原片旁生成了同名 .xmp 调色伴侣文件，导出 RAW 时自动一并带走。"""
        base_no_ext = os.path.splitext(src_file)[0]
        for xmp_ext in (".xmp", ".XMP"):
            xmp_src = base_no_ext + xmp_ext
            if os.path.exists(xmp_src):
                xmp_dst = dst_file.with_suffix(".xmp")
                if not xmp_dst.exists():
                    try:
                        shutil.copy2(xmp_src, xmp_dst)
                    except Exception:
                        pass
                break

    if format_mode == "jpg_preferred":
        if has_jpg:
            ext = os.path.splitext(jpg_src)[1] or ".JPG"
            dst = _unique_dest(dest_dir, stem, ext)
            copy_or_resize_jpg(jpg_src, dst)
        elif has_raw:
            dst = _unique_dest(dest_dir, stem, ".JPG")
            convert_raw_to_jpg(raw_src, dst)

    elif format_mode == "both":
        if has_jpg:
            ext = os.path.splitext(jpg_src)[1] or ".JPG"
            dst = _unique_dest(dest_dir, stem, ext)
            copy_or_resize_jpg(jpg_src, dst)
        if has_raw:
            ext = os.path.splitext(raw_src)[1] or ".ARW"
            dst = _unique_dest(dest_dir, stem, ext)
            shutil.copy2(raw_src, dst)
            copy_xmp_sidecar_if_exists(raw_src, dst)
            written.append(dst)

    elif format_mode == "raw_only":
        if has_raw:
            ext = os.path.splitext(raw_src)[1] or ".ARW"
            dst = _unique_dest(dest_dir, stem, ext)
            shutil.copy2(raw_src, dst)
            copy_xmp_sidecar_if_exists(raw_src, dst)
            written.append(dst)
        elif has_jpg:
            ext = os.path.splitext(jpg_src)[1] or ".JPG"
            dst = _unique_dest(dest_dir, stem, ext)
            shutil.copy2(jpg_src, dst)
            written.append(dst)

    return written


def _unique_dest(dest_dir: Path, stem: str, ext: str) -> Path:
    candidate = dest_dir / f"{stem}{ext}"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        candidate = dest_dir / f"{stem}_{idx}{ext}"
        if not candidate.exists():
            return candidate
        idx += 1


def export_session_packages(
    session_id: int,
    target_root: str = "",
    format_mode: str = "both",
    create_zip: bool = False,
    include_unassigned: bool = False,
    include_unconfirmed: bool = True,
    include_staff_folders: bool = False,
    resize_max_px: int = 0,
    lang: str = "zh",
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """
    一键按“日期_冲浪课程分片 / 教练_课堂 / 学员姓名”打包导出，
    支持生成个人独立 .zip 压缩包、百度网盘同步目录直出、CSV 核对清单与微信群发通知话术。
    """
    ensure_runtime_dirs()
    base_dir = Path(target_root).resolve() if target_root else DEFAULT_EXPORT_DIR

    with get_conn() as conn:
        sess = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not sess:
            raise ValueError("未找到该拍摄批次")
        classes = {
            int(r["id"]): dict(r)
            for r in conn.execute("SELECT * FROM classes WHERE session_id = ? ORDER BY id ASC", (session_id,)).fetchall()
        }
        students = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM students WHERE session_id = ? ORDER BY class_id ASC, id ASC",
                (session_id,),
            ).fetchall()
        ]
        photos = {
            int(r["id"]): dict(r)
            for r in conn.execute(
                "SELECT * FROM photos WHERE session_id = ? ORDER BY capture_ts ASC, stem ASC",
                (session_id,),
            ).fetchall()
        }
        review_clause = "" if include_unconfirmed else "AND needs_review = 0"
        tag_rows = conn.execute(
            f"SELECT * FROM photo_tags WHERE session_id = ? {review_clause}",
            (session_id,),
        ).fetchall()

    is_en = str(lang or "zh").lower().startswith("en")
    scene_prof = get_scene_profile(sess["scene_type"] if "scene_type" in sess.keys() else "surf")
    scene_title = scene_prof.get("short_title_en", "Surf_Session") if is_en else scene_prof["short_title"]
    date_prefix = sanitize_filename(sess["session_date"] or datetime.now().strftime("%Y-%m-%d"))
    batch_folder_name = f"{date_prefix}_{scene_title}_Delivery" if is_en else f"{date_prefix}_{scene_title}照片分发"
    export_root = base_dir / batch_folder_name
    if export_root.exists():
        ts_suffix = datetime.now().strftime("%H%M%S")
        export_root = base_dir / f"{batch_folder_name}_{ts_suffix}"
    os.makedirs(export_root, exist_ok=True)

    # 组建每位学员关联的照片列表（默认跳过“教练/工作人员”独立导出包，教练与学员的同框照仍 100% 保留在学员包内！）
    export_students = [
        s
        for s in students
        if include_staff_folders or not (bool(s.get("is_staff")) or bool(infer_is_staff_by_name(s["name"])))
    ]
    all_student_ids = {int(s["id"]) for s in students}
    student_photos: dict[int, list[dict[str, Any]]] = {int(s["id"]): [] for s in export_students}
    tagged_photo_ids: set[int] = set()
    for tr in tag_rows:
        sid = int(tr["student_id"])
        pid = int(tr["photo_id"])
        if sid in all_student_ids and pid in photos:
            tagged_photo_ids.add(pid)
        if sid in student_photos and pid in photos:
            student_photos[sid].append(photos[pid])

    # 统计总拷贝任务数用于精确进度条
    total_ops = sum(len(plist) for plist in student_photos.values())
    unassigned_list = [p for pid, p in photos.items() if pid not in tagged_photo_ids] if include_unassigned else []
    total_ops += len(unassigned_list)
    done_ops = 0

    manifest_rows: list[dict[str, Any]] = []
    files_copied = 0
    zips_created = 0

    for st in export_students:
        sid = int(st["id"])
        plist = student_photos.get(sid, [])
        if not plist:
            continue
        plist.sort(key=lambda x: (x["capture_ts"], x["stem"]))

        cls_info = classes.get(st["class_id"]) if st.get("class_id") else None
        if cls_info:
            parts = [p for p in (cls_info.get("time_slot"), cls_info.get("coach_name"), cls_info.get("name")) if p]
            cls_folder_title = sanitize_filename("_".join(parts) if parts else cls_info["name"])
            coach_display = cls_info.get("coach_name") or "-"
            class_display = cls_info["name"]
        else:
            # 未手动分班时：直接按该客户照片的实际拍摄时间段归档（方便看时间发对应微信群，不再生成生硬的“未分配课堂”）
            exif_ts = [float(p["capture_ts"]) for p in plist if int(p.get("has_exif_ts", 1)) == 1 and float(p.get("capture_ts") or 0) > 0]
            if exif_ts:
                t0_dt = datetime.fromtimestamp(min(exif_ts))
                t1_dt = datetime.fromtimestamp(max(exif_ts))
                span = t0_dt.strftime("%H.%M") if t0_dt.strftime("%H:%M") == t1_dt.strftime("%H:%M") else f"{t0_dt.strftime('%H.%M')}-{t1_dt.strftime('%H.%M')}"
                cls_folder_title = sanitize_filename(f"{span}_TimeSlot" if is_en else f"{span}_时段")
                class_display = span
            else:
                cls_folder_title = ""
                class_display = "-"
            coach_display = "-"

        st_folder_title = sanitize_filename(st["name"])
        student_dir = (export_root / cls_folder_title / st_folder_title) if cls_folder_title else (export_root / st_folder_title)
        os.makedirs(student_dir, exist_ok=True)

        for p in plist:
            done_ops += 1
            if progress_cb and (done_ops % 4 == 0 or done_ops == total_ops):
                progress_cb(done_ops, max(1, total_ops), f"正在导出 [{cls_folder_title} / {st_folder_title}] ({done_ops}/{total_ops})...")
            written = _export_single_photo_to_folder(
                photo=p,
                dest_dir=student_dir,
                format_mode=format_mode,
                resize_max_px=resize_max_px,
            )
            files_copied += len(written)

        zip_path_str = ""
        if create_zip:
            zip_file = export_root / cls_folder_title / f"{cls_folder_title}_{st_folder_title}.zip"
            with zipfile.ZipFile(zip_file, "w", compression=zipfile.ZIP_STORED) as zf:
                for f_item in sorted(student_dir.iterdir()):
                    if f_item.is_file():
                        zf.write(f_item, arcname=f"{st_folder_title}/{f_item.name}")
            zip_path_str = str(zip_file)
            zips_created += 1

        manifest_rows.append(
            {
                "课堂": class_display,
                "教练": coach_display,
                "学员姓名": st["name"],
                "备注": st.get("note") or "",
                "照片张数": len(plist),
                "导出文件夹": str(student_dir),
                "独立压缩包": zip_path_str,
            }
        )

    if include_unassigned and unassigned_list:
        un_dir = export_root / ("00_Unassigned_Photos" if is_en else "00_未归类照片与空浪")
        os.makedirs(un_dir, exist_ok=True)
        for p in unassigned_list:
            done_ops += 1
            if progress_cb and (done_ops % 5 == 0 or done_ops == total_ops):
                progress_cb(
                    done_ops,
                    max(1, total_ops),
                    f"Exporting unassigned ({done_ops}/{total_ops})..."
                    if is_en
                    else f"正在导出未归类照片 ({done_ops}/{total_ops})...",
                )
            written = _export_single_photo_to_folder(
                photo=p,
                dest_dir=un_dir,
                format_mode=format_mode,
                resize_max_px=resize_max_px,
            )
            files_copied += len(written)

    if is_en:
        # 1. Overseas English CSV Manifest
        csv_path = export_root / "Delivery_Manifest.csv"
        en_rows = [
            {
                "Class_Group": r["课堂"],
                "Coach": r["教练"],
                "Surfer_Name": r["学员姓名"],
                "Notes": r["备注"],
                "Photo_Count": r["照片张数"],
                "Folder_Path": r["导出文件夹"],
                "Zip_Archive": r["独立压缩包"],
            }
            for r in manifest_rows
        ]
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as cf:
            fieldnames = ["Class_Group", "Coach", "Surfer_Name", "Notes", "Photo_Count", "Folder_Path", "Zip_Archive"]
            writer = csv.DictWriter(cf, fieldnames=fieldnames)
            writer.writeheader()
            for er in en_rows:
                writer.writerow(er)

        # 2. Overseas Google Drive / Dropbox & WhatsApp / Email Delivery Template
        txt_path = export_root / "WhatsApp_and_Drive_Delivery_Template.txt"
        lines = [
            f"🏄 {date_prefix} Surf Session Photo Delivery Summary (SurfSnap Sorter)",
            f"Exported At: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"Export Folder: {export_root}",
            "=" * 60,
            "Tip: If exported to your Google Drive / Dropbox / OneDrive sync folder, files will upload automatically.",
            "Right-click each surfer's folder -> Copy Share Link, and send via WhatsApp / Instagram / Email:",
            "",
        ]
        for r in manifest_rows:
            lines.append(
                f"🤙 Hi {r['学员姓名']}! ([{r['课堂']}] · {r['照片张数']} surf photos)\n"
                f"📸 Google Drive / Download Link: <paste share link here>\n"
                f"Tip: Download original files for full HD quality. Stoked to surf with you!\n"
                + ("-" * 46)
            )
        with open(txt_path, "w", encoding="utf-8") as tf:
            tf.write("\n".join(lines))
    else:
        # 1. 生成 Excel 兼容 (UTF-8-SIG BOM) 的《分发清单与核对表.csv》
        csv_path = export_root / "分发清单与核对表.csv"
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as cf:
            fieldnames = ["课堂", "教练", "学员姓名", "备注", "照片张数", "导出文件夹", "独立压缩包"]
            writer = csv.DictWriter(cf, fieldnames=fieldnames)
            writer.writeheader()
            for r in manifest_rows:
                writer.writerow(r)

        # 2. 生成《百度网盘分享与微信群发话术清单.txt》
        txt_path = export_root / "百度网盘分享与微信群发模板.txt"
        lines = [
            f"🏄 {date_prefix} 冲浪课程跟拍照片分发明细",
            f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"导出目录：{export_root}",
            "=" * 56,
            "操作提示：若已将本目录导出至【百度网盘 / Google Drive 同步空间】，网盘客户端会自动上传；",
            "右键对应学员文件夹 ->【分享】生成链接后，可直接复制下方模板发给学员或教练群：",
            "",
        ]
        for r in manifest_rows:
            lines.append(
                f"【{r['课堂']}】{r['学员姓名']}（共 {r['照片张数']} 张精彩冲浪照）\n"
                f"网盘下载链接：<在此粘贴分享链接> \n"
                f"温馨提示：建议保存或下载原图查看高清画质~\n"
                + ("-" * 42)
            )
        with open(txt_path, "w", encoding="utf-8") as tf:
            tf.write("\n".join(lines))

    return {
        "export_root": str(export_root),
        "students_exported": len(manifest_rows),
        "files_copied": files_copied,
        "zips_created": zips_created,
        "unassigned_exported": len(unassigned_list),
        "manifest_csv": str(csv_path),
        "wechat_template_txt": str(txt_path),
        "summary": manifest_rows,
    }
