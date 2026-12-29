"""无显卡本地 AI 识别引擎：
1. 人脸检测(YuNet) + 128维人脸特征(SFace)
2. 冲浪者人体与冲浪板/滑板联合检测(YOLOv8n ONNX，COCO class 0=person, 36=skateboard, 37=surfboard)
3. 冲浪板颜色/条纹特征 (去海水与白浪泡沫干扰) + 防晒服外观特征 双重联合 Re-ID
4. 连拍抽帧传播 + 跨帧自动学板色（只要海里露过一次脸或手动拖过一张图，自动学会该学员脚下的板子颜色！）
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import threading
import urllib.request
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps

from app.database import append_student_embeddings, get_conn, upsert_photo_tag
from app.paths import AVATARS_DIR, DATA_DIR, MODELS_DIR, THUMBS_DIR, ensure_runtime_dirs, resolve_model_path
from app.scenes import get_scene_profile, infer_is_staff_by_name

YUNET_FILENAME = "face_detection_yunet_2023mar.onnx"
SFACE_FILENAME = "face_recognition_sface_2021dec.onnx"
YOLO_FILENAME = "yolov8n.onnx"
SCRFD_FILENAME = "scrfd_10g_bnkps.onnx"
AURAFACE_FILENAME = "glintr100.onnx"
OSNET_FILENAME = "osnet_x0_25_msmt17.onnx"

MODEL_CONFIG_PATH = DATA_DIR / "model_config.json"

MODEL_PROFILES: dict[str, dict[str, Any]] = {
    "fast_light": {
        "id": "fast_light",
        "name": "⚡ 极速轻量版 (YuNet + SFace 128维)",
        "name_en": "Fast & Light (YuNet + SFace 128D)",
        "license": "MIT / Apache-2.0 可商用",
        "size_label": "~50 MB",
        "face_dim": 128,
        "face_high_thresh": 0.42,
        "face_low_thresh": 0.355,
        "cluster_thresh": 0.40,
        "weak_face_thresh": 0.295,
        "desc": "体积小、老旧轻薄本纯 CPU 秒开；适合日常顺光/正脸冲浪课。",
        "files": [YUNET_FILENAME, SFACE_FILENAME, YOLO_FILENAME],
    },
    "pro_accurate": {
        "id": "pro_accurate",
        "name": "🏆 旗舰高精版 (SCRFD-10G + AuraFace-v1 512维)",
        "name_en": "Pro Accurate (SCRFD-10G + AuraFace-v1 512D)",
        "license": "Apache-2.0 免费可商用",
        "size_label": "~290 MB",
        "face_dim": 512,
        "face_high_thresh": 0.36,
        "face_low_thresh": 0.28,
        "cluster_thresh": 0.35,
        "weak_face_thresh": 0.22,
        "desc": "ResNet100 512维人脸 + SCRFD 远景小脸检测，强抗大侧脸、湿发遮挡与逆光，支持 Mac CoreML 加速。",
        "files": [SCRFD_FILENAME, AURAFACE_FILENAME, YOLO_FILENAME],
    },
}

MODEL_MIRRORS: dict[str, list[str]] = {
    YUNET_FILENAME: [
        "https://hf-mirror.com/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
        "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    ],
    SFACE_FILENAME: [
        "https://hf-mirror.com/opencv/face_recognition_sface/resolve/main/face_recognition_sface_2021dec.onnx",
        "https://huggingface.co/opencv/face_recognition_sface/resolve/main/face_recognition_sface_2021dec.onnx",
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
    ],
    YOLO_FILENAME: [
        "https://hf-mirror.com/Kalray/yolov8/resolve/main/yolov8n.onnx",
        "https://hf-mirror.com/SpotLab/YOLOv8Detection/resolve/3005c6751fb19cdeb6b10c066185908faf66a097/yolov8n.onnx",
        "https://huggingface.co/Kalray/yolov8/resolve/main/yolov8n.onnx",
    ],
    SCRFD_FILENAME: [
        "https://hf-mirror.com/fal/AuraFace-v1/resolve/main/scrfd_10g_bnkps.onnx",
        "https://huggingface.co/fal/AuraFace-v1/resolve/main/scrfd_10g_bnkps.onnx",
    ],
    AURAFACE_FILENAME: [
        "https://hf-mirror.com/fal/AuraFace-v1/resolve/main/glintr100.onnx",
        "https://huggingface.co/fal/AuraFace-v1/resolve/main/glintr100.onnx",
    ],
    OSNET_FILENAME: [
        "https://hf-mirror.com/kornia/osnet/resolve/main/osnet_x0_25_msmt17.onnx",
        "https://huggingface.co/kornia/osnet/resolve/main/osnet_x0_25_msmt17.onnx",
        "https://hf-mirror.com/anriha/osnet_x0_25_msmt17/resolve/main/osnet_x0_25_msmt17.onnx",
    ],
}

MODEL_MIN_BYTES: dict[str, int] = {
    YUNET_FILENAME: 100_000,
    SFACE_FILENAME: 10_000_000,
    YOLO_FILENAME: 5_000_000,
    SCRFD_FILENAME: 10_000_000,
    AURAFACE_FILENAME: 150_000_000,
    OSNET_FILENAME: 500_000,
}

# ArcFace / AuraFace 标准 112x112 5 点对齐参考坐标
_ARCFACE_REF_PTS = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)

# 常用冲浪教学板预设色卡 (BGR) —— 供摄影师一键标记学员板色（即使岸边定妆照没拿板也能直接匹配海里背影！）
BOARD_COLOR_PRESETS: dict[str, dict[str, Any]] = {
    "yellow": {"label": "🟡 黄色板", "bgr": [(15, 225, 250), (30, 200, 235)]},
    "orange": {"label": "🟠 橙色板", "bgr": [(15, 130, 248), (25, 110, 230)]},
    "pink": {"label": "🩷 粉色板", "bgr": [(165, 95, 245), (140, 65, 235)]},
    "red": {"label": "🔴 红色板", "bgr": [(35, 35, 225), (25, 25, 195)]},
    "blue": {"label": "🔵 蓝色板", "bgr": [(230, 115, 20), (205, 90, 15)]},
    "cyan": {"label": "🩵 青绿/薄荷板", "bgr": [(205, 220, 55), (185, 205, 85)]},
    "green": {"label": "🟢 绿色板", "bgr": [(55, 195, 45), (45, 165, 35)]},
    "purple": {"label": "🟣 紫色板", "bgr": [(205, 70, 145), (180, 55, 125)]},
    "white": {"label": "⚪ 白色板", "bgr": [(242, 242, 240), (222, 225, 225)]},
    "black": {"label": "⚫ 深色/黑板", "bgr": [(42, 42, 45), (28, 28, 30)]},
}

# SFace 128维余弦相似度阈值
FACE_HIGH_THRESH = 0.42
FACE_LOW_THRESH = 0.355

# 冲浪板颜色 + 防晒服 + 时序分段动态融合阈值（兼容中途换板！）
JOINT_BOARD_CLOTH_THRESH = 0.72
BOARD_TIME_THRESH = 0.76
CLOTH_SWAP_EXEMPT_THRESH = 0.80  # 衣着/泳裤特征高度吻合且全场唯一时，即便中途换了新板子也不一票否决
CLOTH_SWAP_UNIQUE_MARGIN = 0.055  # 换板豁免要求衣着与第二名拉开明显差距（防止同款俱乐部黑湿衣误豁免）
APPEARANCE_MARGIN_THRESH = 0.032
SNAPSHOT_TIME_TAU_SEC = 1500.0  # 时序装备快照衰减常数 (25分钟)：优先匹配该时间点前后正在踩的板子

_ENGINE_LOCK = threading.RLock()
_DETECTOR: Any = None
_RECOGNIZER: Any = None
_YOLO_SESSION: ort.InferenceSession | None = None
_SCRFD_SESSION: ort.InferenceSession | None = None
_AURAFACE_SESSION: ort.InferenceSession | None = None
_OSNET_SESSION: ort.InferenceSession | None = None
_ACTIVE_ORT_PROVIDER: str = "CPUExecutionProvider"
_PRESET_BOARD_VECS: dict[str, np.ndarray] = {}


def load_model_config() -> dict[str, Any]:
    """读取本地离线模型配置（默认直接启用最强可商用旗舰组合 SCRFD-10G + AuraFace-v1 + OSNet + 硬件加速，无需用户手工选型）。"""
    ensure_runtime_dirs()
    cfg = {"profile_id": "pro_accurate", "use_hw_accel": True, "enable_osnet_reid": True}
    if MODEL_CONFIG_PATH.exists():
        try:
            loaded = json.loads(MODEL_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                if loaded.get("profile_id") in MODEL_PROFILES:
                    cfg["profile_id"] = loaded["profile_id"]
                if "use_hw_accel" in loaded:
                    cfg["use_hw_accel"] = bool(loaded["use_hw_accel"])
                if "enable_osnet_reid" in loaded:
                    cfg["enable_osnet_reid"] = bool(loaded["enable_osnet_reid"])
        except Exception:
            pass
    return cfg


def save_model_config(
    profile_id: str,
    use_hw_accel: bool = True,
    enable_osnet_reid: bool | None = None,
) -> dict[str, Any]:
    """切换本地离线模型档位并重置已加载的会话句柄（下一次推理自动切换）。"""
    global _DETECTOR, _RECOGNIZER, _YOLO_SESSION, _SCRFD_SESSION, _AURAFACE_SESSION, _OSNET_SESSION
    if profile_id not in MODEL_PROFILES:
        raise ValueError(f"不支持的模型档位: {profile_id}")
    ensure_runtime_dirs()
    prev = load_model_config()
    cfg = {
        "profile_id": profile_id,
        "use_hw_accel": bool(use_hw_accel),
        "enable_osnet_reid": prev["enable_osnet_reid"] if enable_osnet_reid is None else bool(enable_osnet_reid),
    }
    MODEL_CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    with _ENGINE_LOCK:
        _DETECTOR = None
        _RECOGNIZER = None
        _YOLO_SESSION = None
        _SCRFD_SESSION = None
        _AURAFACE_SESSION = None
        _OSNET_SESSION = None
    return get_models_overview()


def get_active_model_profile() -> dict[str, Any]:
    cfg = load_model_config()
    return MODEL_PROFILES[cfg["profile_id"]]


def _get_ort_providers(use_hw_accel: bool = True) -> list[str]:
    available = ort.get_available_providers()
    providers: list[str] = []
    if use_hw_accel:
        for pref in ("CoreMLExecutionProvider", "CUDAExecutionProvider", "DmlExecutionProvider"):
            if pref in available:
                providers.append(pref)
    if "CPUExecutionProvider" not in providers:
        providers.append("CPUExecutionProvider")
    return providers


def _create_ort_session(model_path: Path, use_hw_accel: bool = True) -> ort.InferenceSession:
    global _ACTIVE_ORT_PROVIDER
    sess_opts = ort.SessionOptions()
    sess_opts.intra_op_num_threads = max(2, min(6, (os.cpu_count() or 4)))
    sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    providers = _get_ort_providers(use_hw_accel=use_hw_accel)
    try:
        sess = ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=providers)
        used = sess.get_providers()
        if used:
            _ACTIVE_ORT_PROVIDER = used[0]
        return sess
    except Exception:
        _ACTIVE_ORT_PROVIDER = "CPUExecutionProvider"
        return ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=["CPUExecutionProvider"])


def _is_model_file_ready(filename: str) -> bool:
    p = resolve_model_path(filename)
    return p.exists() and p.stat().st_size >= MODEL_MIN_BYTES.get(filename, 100_000)


def get_models_overview() -> dict[str, Any]:
    """返回所有可选模型档位、当前激活档位、硬件加速可用性与各模型本地下载状态。"""
    cfg = load_model_config()
    active_id = cfg["profile_id"]
    profiles_out: list[dict[str, Any]] = []
    for pid, prof in MODEL_PROFILES.items():
        ready = all(_is_model_file_ready(fn) for fn in prof["files"])
        profiles_out.append(
            {
                "id": pid,
                "name": prof["name"],
                "name_en": prof["name_en"],
                "license": prof["license"],
                "size_label": prof["size_label"],
                "face_dim": prof["face_dim"],
                "desc": prof["desc"],
                "ready": ready,
                "active": pid == active_id,
            }
        )
    return {
        "active_profile": active_id,
        "use_hw_accel": cfg["use_hw_accel"],
        "enable_osnet_reid": cfg["enable_osnet_reid"],
        "osnet_ready": _is_model_file_ready(OSNET_FILENAME),
        "available_providers": ort.get_available_providers(),
        "active_provider": _ACTIVE_ORT_PROVIDER,
        "profiles": profiles_out,
        "ready": all(_is_model_file_ready(fn) for fn in MODEL_PROFILES[active_id]["files"]),
        "models_dir": str(MODELS_DIR),
    }


def check_models_ready() -> dict[str, Any]:
    overview = get_models_overview()
    yunet_p = resolve_model_path(YUNET_FILENAME)
    sface_p = resolve_model_path(SFACE_FILENAME)
    yolo_p = resolve_model_path(YOLO_FILENAME)
    return {
        "ready": overview["ready"],
        "active_profile": overview["active_profile"],
        "face_ready": _is_model_file_ready(YUNET_FILENAME) and _is_model_file_ready(SFACE_FILENAME),
        "pro_ready": _is_model_file_ready(SCRFD_FILENAME) and _is_model_file_ready(AURAFACE_FILENAME),
        "yolo_ready": _is_model_file_ready(YOLO_FILENAME),
        "yunet_path": str(yunet_p),
        "sface_path": str(sface_p),
        "yolo_path": str(yolo_p),
        "models_dir": str(MODELS_DIR),
        "available_providers": overview["available_providers"],
    }


def _build_model_download_openers() -> list[urllib.request.OpenerDirector]:
    """兼容 Windows 注册表本地 HTTP 代理被 urllib 误识为 https://127.0.0.1 导致 SSL EOF 的问题，并提供直连兜底。"""
    openers: list[urllib.request.OpenerDirector] = [urllib.request.build_opener(urllib.request.ProxyHandler({}))]
    sys_proxies = urllib.request.getproxies()
    if sys_proxies:
        fixed: dict[str, str] = {}
        for k, v in sys_proxies.items():
            val = str(v or "").strip()
            if val.startswith("https://127.0.0.1") or val.startswith("https://localhost"):
                val = "http://" + val[len("https://") :]
            fixed[k] = val
        # 国内 hf-mirror 直连最快排第一，代理排第二（访问 huggingface.co 源时自动生效）
        openers.append(urllib.request.build_opener(urllib.request.ProxyHandler(fixed)))
    return openers


def download_model_file(
    fname: str,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> Path:
    """下载单个 ONNX 模型文件（优先国内 hf-mirror 直连，自动兼容系统代理与跨平台 SSL）。"""
    ensure_runtime_dirs()
    target = resolve_model_path(fname)
    min_bytes = MODEL_MIN_BYTES.get(fname, 100_000)
    if target.exists() and target.stat().st_size >= min_bytes:
        return target

    target = MODELS_DIR / fname
    tmp_target = MODELS_DIR / (fname + ".part")
    last_err: Exception | None = None
    openers = _build_model_download_openers()

    for url in MODEL_MIRRORS.get(fname, []):
        # hf-mirror 优先直连，huggingface.co / github 优先走系统代理
        ordered_openers = list(reversed(openers)) if ("huggingface.co" in url or "github.com" in url) else openers
        for opener in ordered_openers:
            try:
                if progress_cb:
                    progress_cb(0, 100, f"正在下载离线模型 {fname} ...")
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SurfPhotoSorter/1.3"})
                with opener.open(req, timeout=90) as resp, open(tmp_target, "wb") as out:
                    total_len = int(resp.headers.get("Content-Length") or 0)
                    downloaded = 0
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb and total_len > 0:
                            mb_done = downloaded / (1024 * 1024)
                            mb_tot = total_len / (1024 * 1024)
                            progress_cb(downloaded, total_len, f"正在下载 {fname} ({mb_done:.1f}/{mb_tot:.1f} MB)...")
                if tmp_target.exists() and tmp_target.stat().st_size >= min_bytes:
                    os.replace(tmp_target, target)
                    last_err = None
                    break
            except Exception as exc:
                last_err = exc
                if tmp_target.exists():
                    try:
                        tmp_target.unlink()
                    except OSError:
                        pass
        if last_err is None and target.exists() and target.stat().st_size >= min_bytes:
            break

    if last_err is not None or not target.exists():
        raise RuntimeError(f"无法下载模型 {fname}，请检查网络或手动将模型放入 {MODELS_DIR}: {last_err}")
    return target


def ensure_profile_models(
    profile_id: str | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Path]:
    """确保指定模型档位（或 osnet_reid 附加包）所需的全部 ONNX 权重文件就绪。"""
    if profile_id == "osnet_reid":
        return {OSNET_FILENAME: download_model_file(OSNET_FILENAME, progress_cb=progress_cb)}
    pid = profile_id or load_model_config()["profile_id"]
    prof = MODEL_PROFILES[pid]
    paths: dict[str, Path] = {}
    for fname in prof["files"]:
        paths[fname] = download_model_file(fname, progress_cb=progress_cb)
    return paths


def _get_osnet_session() -> ort.InferenceSession | None:
    """按需懒加载轻量级 OSNet 人体 Re-ID ONNX 模型（仅 ~1.5MB，MIT 协议免费可商用）。"""
    global _OSNET_SESSION
    cfg = load_model_config()
    if not cfg.get("enable_osnet_reid"):
        return None
    if not _is_model_file_ready(OSNET_FILENAME):
        return None
    with _ENGINE_LOCK:
        if _OSNET_SESSION is None:
            p = resolve_model_path(OSNET_FILENAME)
            _OSNET_SESSION = _create_ort_session(p, use_hw_accel=cfg.get("use_hw_accel", True))
        return _OSNET_SESSION


def extract_person_reid_descriptor(img_bgr: np.ndarray, person_bbox: list[int]) -> list[float] | None:
    """使用 OSNet 提取 512 维深度人体外观向量（编码身形、发型、防晒服款式、泳裤纹理，强抗同款黑湿衣与光照变化）。"""
    sess = _get_osnet_session()
    if sess is None or img_bgr is None or img_bgr.size == 0:
        return None
    h, w = img_bgr.shape[:2]
    px, py, pw, ph = person_bbox
    x1, y1 = max(0, int(px)), max(0, int(py))
    x2, y2 = min(w, int(px + pw)), min(h, int(py + ph))
    if (x2 - x1) < 16 or (y2 - y1) < 24:
        return None
    crop = img_bgr[y1:y2, x1:x2]
    resized = cv2.resize(crop, (128, 256), interpolation=cv2.INTER_LINEAR)
    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    normed = (rgb - mean) / std
    blob = np.expand_dims(normed.transpose(2, 0, 1), axis=0)
    try:
        inp_name = sess.get_inputs()[0].name
        emb = sess.run(None, {inp_name: blob})[0].ravel().astype(np.float32)
        emb_norm = l2_normalize(emb)
        return [round(float(x), 5) for x in emb_norm]
    except Exception:
        return None


def ensure_models(progress_cb: Callable[[str], None] | None = None) -> tuple[Path, Path, Path]:
    """兼容旧接口：确保轻量版 3 个 ONNX 模型就绪。"""
    def _wrap(cur: int, tot: int, msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    p_map = ensure_profile_models("fast_light", progress_cb=_wrap)
    return p_map[YUNET_FILENAME], p_map[SFACE_FILENAME], p_map[YOLO_FILENAME]


def _safe_cv_model_path(model_path: Path) -> str:
    """兼容 Windows 中文目录(如 d:\\人像识别)下 C++ 模型加载。"""
    p_str = str(model_path)
    try:
        p_str.encode("ascii")
        return p_str
    except UnicodeEncodeError:
        cache_dir = (
            Path(os.environ.get("LOCALAPPDATA") or os.environ.get("TEMP") or "/tmp") / "SurfPhotoSorterModels"
        )
        os.makedirs(cache_dir, exist_ok=True)
        dst = cache_dir / model_path.name
        if not dst.exists() or dst.stat().st_size != model_path.stat().st_size:
            shutil.copy2(model_path, dst)
        return str(dst)


def _get_models(progress_cb: Callable[[str], None] | None = None) -> tuple[Any, Any, ort.InferenceSession]:
    """按当前选择的模型档位懒加载检测/识别/YOLO 会话。"""
    global _DETECTOR, _RECOGNIZER, _YOLO_SESSION, _SCRFD_SESSION, _AURAFACE_SESSION
    cfg = load_model_config()
    pid = cfg["profile_id"]
    use_hw = cfg["use_hw_accel"]

    def _wrap(cur: int, tot: int, msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    with _ENGINE_LOCK:
        if _YOLO_SESSION is None:
            yolo_p = download_model_file(YOLO_FILENAME, progress_cb=_wrap)
            _YOLO_SESSION = _create_ort_session(yolo_p, use_hw_accel=use_hw)

        if pid == "pro_accurate":
            if _SCRFD_SESSION is None or _AURAFACE_SESSION is None:
                scrfd_p = download_model_file(SCRFD_FILENAME, progress_cb=_wrap)
                aura_p = download_model_file(AURAFACE_FILENAME, progress_cb=_wrap)
                _SCRFD_SESSION = _create_ort_session(scrfd_p, use_hw_accel=use_hw)
                _AURAFACE_SESSION = _create_ort_session(aura_p, use_hw_accel=use_hw)
            return _SCRFD_SESSION, _AURAFACE_SESSION, _YOLO_SESSION

        if _DETECTOR is None or _RECOGNIZER is None:
            yunet_p = download_model_file(YUNET_FILENAME, progress_cb=_wrap)
            sface_p = download_model_file(SFACE_FILENAME, progress_cb=_wrap)
            if _DETECTOR is None:
                _DETECTOR = cv2.FaceDetectorYN.create(
                    model=_safe_cv_model_path(yunet_p),
                    config="",
                    input_size=(640, 640),
                    score_threshold=0.56,
                    nms_threshold=0.3,
                    top_k=50,
                )
            if _RECOGNIZER is None:
                _RECOGNIZER = cv2.FaceRecognizerSF.create(model=_safe_cv_model_path(sface_p), config="")
        return _DETECTOR, _RECOGNIZER, _YOLO_SESSION


def _imread_unicode(path: str | Path) -> np.ndarray | None:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _imwrite_unicode(path: str | Path, img_bgr: np.ndarray, quality: int = 88) -> bool:
    try:
        ok, buf = cv2.imencode(".jpg", img_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            return False
        buf.tofile(str(path))
        return True
    except Exception:
        return False


def l2_normalize(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm < 1e-8:
        return vec
    return vec / norm


def cosine_sim(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape or a.size == 0:
        return 0.0
    return float(np.dot(a, b))


# ==================== 统一双档位人脸检测与特征提取 (YuNet+SFace / SCRFD-10G+AuraFace-v1) ====================


def _detect_faces_scrfd(
    img_bgr: np.ndarray,
    scrfd_sess: ort.InferenceSession,
    score_thresh: float = 0.50,
    nms_thresh: float = 0.40,
) -> list[dict[str, Any]]:
    """纯 ONNX 运行 SCRFD-10G 检测人脸框与 5 点关键点（强抗远景小脸与大侧脸）。"""
    h, w = img_bgr.shape[:2]
    input_size = 640
    scale = min(input_size / max(1, w), input_size / max(1, h))
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(img_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.zeros((input_size, input_size, 3), dtype=np.uint8)
    canvas[:nh, :nw] = resized

    blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32)
    blob = (blob - 127.5) / 128.0
    blob = np.expand_dims(blob.transpose(2, 0, 1), axis=0)

    input_name = scrfd_sess.get_inputs()[0].name
    outputs = scrfd_sess.run(None, {input_name: blob})

    # SCRFD 9 outputs: [scores_s8, scores_s16, scores_s32, bboxes_s8, bboxes_s16, bboxes_s32, kps_s8, kps_s16, kps_s32]
    strides = (8, 16, 32)
    fmc = 3
    all_boxes: list[list[int]] = []
    all_scores: list[float] = []
    all_kps: list[np.ndarray] = []

    for idx, stride in enumerate(strides):
        scores = outputs[idx].reshape(-1)
        bbox_preds = outputs[idx + fmc].reshape(-1, 4) * stride
        kps_preds = outputs[idx + fmc * 2].reshape(-1, 10) * stride

        fh, fw = input_size // stride, input_size // stride
        yv, xv = np.mgrid[:fh, :fw]
        centers = np.stack([xv, yv], axis=-1).reshape(-1, 2).astype(np.float32) * stride
        num_anchors = max(1, len(scores) // len(centers))
        if num_anchors > 1:
            centers = np.repeat(centers, num_anchors, axis=0)

        keep_idx = np.where(scores >= score_thresh)[0]
        if keep_idx.size == 0:
            continue

        c_sel = centers[keep_idx]
        b_sel = bbox_preds[keep_idx]
        k_sel = kps_preds[keep_idx]
        s_sel = scores[keep_idx]

        x1 = (c_sel[:, 0] - b_sel[:, 0]) / scale
        y1 = (c_sel[:, 1] - b_sel[:, 1]) / scale
        x2 = (c_sel[:, 0] + b_sel[:, 2]) / scale
        y2 = (c_sel[:, 1] + b_sel[:, 3]) / scale

        for i in range(len(keep_idx)):
            bx1 = int(max(0, min(w - 1, round(float(x1[i])))))
            by1 = int(max(0, min(h - 1, round(float(y1[i])))))
            bx2 = int(max(bx1 + 1, min(w, round(float(x2[i])))))
            by2 = int(max(by1 + 1, min(h, round(float(y2[i])))))
            bw_i, bh_i = bx2 - bx1, by2 - by1
            if bw_i < 16 or bh_i < 16:
                continue
            pts = np.zeros((5, 2), dtype=np.float32)
            for p_i in range(5):
                pts[p_i, 0] = (c_sel[i, 0] + k_sel[i, p_i * 2]) / scale
                pts[p_i, 1] = (c_sel[i, 1] + k_sel[i, p_i * 2 + 1]) / scale
            all_boxes.append([bx1, by1, bw_i, bh_i])
            all_scores.append(float(s_sel[i]))
            all_kps.append(pts)

    if not all_boxes:
        return []

    keep = cv2.dnn.NMSBoxes(all_boxes, all_scores, score_thresh, nms_thresh)
    results: list[dict[str, Any]] = []
    if len(keep) > 0:
        for k in np.array(keep).ravel():
            ki = int(k)
            results.append({"bbox": all_boxes[ki], "score": all_scores[ki], "kps": all_kps[ki]})
    results.sort(key=lambda d: d["bbox"][2] * d["bbox"][3] * d["score"], reverse=True)
    return results


def _embed_face_auraface(img_bgr: np.ndarray, kps: np.ndarray, aura_sess: ort.InferenceSession) -> np.ndarray:
    """使用 5 点仿射对齐裁剪 112x112 人脸并通过 AuraFace-v1 (Apache-2.0) 提取 512 维 L2 归一化特征向量。"""
    M, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), _ARCFACE_REF_PTS, method=cv2.LMEDS)
    if M is None:
        aligned = cv2.resize(img_bgr, (112, 112), interpolation=cv2.INTER_LINEAR)
    else:
        aligned = cv2.warpAffine(img_bgr, M, (112, 112), borderValue=0.0)
    rgb = cv2.cvtColor(aligned, cv2.COLOR_BGR2RGB).astype(np.float32)
    blob = np.expand_dims(((rgb - 127.5) / 127.5).transpose(2, 0, 1), axis=0)
    inp_name = aura_sess.get_inputs()[0].name
    emb = aura_sess.run(None, {inp_name: blob})[0].ravel().astype(np.float32)
    return l2_normalize(emb)


def _detect_and_embed_faces(img_bgr: np.ndarray, max_faces: int = 8) -> list[dict[str, Any]]:
    """根据当前激活的模型档位统一执行人脸检测与特征提取，返回 [{'bbox': [x,y,w,h], 'score': float, 'vec': np.ndarray}]。"""
    h, w = img_bgr.shape[:2]
    pid = load_model_config()["profile_id"]
    detector, recognizer, _ = _get_models()

    out: list[dict[str, Any]] = []
    with _ENGINE_LOCK:
        if pid == "pro_accurate":
            dets = _detect_faces_scrfd(img_bgr, detector, score_thresh=0.50)
            for d in dets[:max_faces]:
                vec = _embed_face_auraface(img_bgr, d["kps"], recognizer)
                out.append({"bbox": d["bbox"], "score": d["score"], "vec": vec})
        else:
            detector.setInputSize((w, h))
            _, raw_faces = detector.detect(img_bgr)
            if raw_faces is not None and len(raw_faces) > 0:
                order = sorted(
                    range(len(raw_faces)),
                    key=lambda i: float(raw_faces[i][2] * raw_faces[i][3]) * float(raw_faces[i][-1]),
                    reverse=True,
                )
                for idx in order[:max_faces]:
                    f_row = raw_faces[idx]
                    fx, fy, fw, fh = int(max(0, f_row[0])), int(max(0, f_row[1])), int(f_row[2]), int(f_row[3])
                    if fw < 18 or fh < 18:
                        continue
                    aligned = recognizer.alignCrop(img_bgr, f_row)
                    vec = l2_normalize(recognizer.feature(aligned).ravel().astype(np.float32))
                    out.append({"bbox": [fx, fy, fw, fh], "score": float(f_row[-1]), "vec": vec})
    return out


# ==================== YOLOv8n 人体 + 冲浪板/滑板联合检测 ====================


def detect_persons_and_boards(img_bgr: np.ndarray, scene_type: str = "surf") -> dict[str, list[dict[str, Any]]]:
    """
    使用本地 YOLOv8n ONNX 同时检测画面中的：
    - persons: COCO class 0 (运动/舞蹈人物主体)
    - boards: 按场景动态路由器械类别（冲浪板 / 单双板滑雪板 / 滑板 / 球拍球类 / 夏令营背包；室内舞蹈自动关闭防误检木地板！）
    """
    _, _, yolo_sess = _get_models()
    h, w = img_bgr.shape[:2]
    if h < 32 or w < 32:
        return {"persons": [], "boards": []}

    profile = get_scene_profile(scene_type)
    equip_classes: list[int] = profile["coco_equip_classes"]
    equip_th: float = float(profile["equip_conf_thresh"])

    scale = min(640.0 / w, 640.0 / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    dw, dh = (640 - nw) // 2, (640 - nh) // 2

    resized = cv2.resize(img_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((640, 640, 3), 114, dtype=np.uint8)
    canvas[dh : dh + nh, dw : dw + nw] = resized

    blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).transpose(2, 0, 1).astype(np.float32) / 255.0
    blob = np.expand_dims(blob, axis=0)

    input_name = yolo_sess.get_inputs()[0].name
    preds = yolo_sess.run(None, {input_name: blob})[0][0]  # shape: (84, 8400)

    boxes_xywh = preds[:4, :]  # cx, cy, bw, bh
    person_scores = preds[4 + 0, :]
    if equip_classes:
        board_scores = np.max(np.stack([preds[4 + cid, :] for cid in equip_classes], axis=0), axis=0)
    else:
        board_scores = np.zeros_like(person_scores)

    def decode_category(scores_arr: np.ndarray, conf_th: float) -> list[dict[str, Any]]:
        mask = scores_arr >= conf_th
        if not np.any(mask):
            return []
        sub_boxes = boxes_xywh[:, mask].T
        sub_scores = scores_arr[mask]

        raw_rects: list[list[int]] = []
        valid_scores: list[float] = []
        for (cx, cy, bw, bh), sc in zip(sub_boxes, sub_scores):
            x1 = int(round((cx - 0.5 * bw - dw) / scale))
            y1 = int(round((cy - 0.5 * bh - dh) / scale))
            rw = int(round(bw / scale))
            rh = int(round(bh / scale))
            x1 = max(0, min(w - 1, x1))
            y1 = max(0, min(h - 1, y1))
            rw = min(w - x1, max(1, rw))
            rh = min(h - y1, max(1, rh))
            if rw >= 14 and rh >= 10:
                raw_rects.append([x1, y1, rw, rh])
                valid_scores.append(float(sc))

        if not raw_rects:
            return []
        keep = cv2.dnn.NMSBoxes(raw_rects, valid_scores, conf_th, 0.45)
        prelim: list[dict[str, Any]] = []
        if len(keep) > 0:
            for k in np.array(keep).ravel():
                bx, by, bw_i, bh_i = raw_rects[int(k)]
                prelim.append(
                    {
                        "bbox": [bx, by, bw_i, bh_i],
                        "bbox_norm": [
                            round(bx / w, 4),
                            round(by / h, 4),
                            round(bw_i / w, 4),
                            round(bh_i / h, 4),
                        ],
                        "score": round(valid_scores[int(k)], 4),
                    }
                )
        prelim.sort(key=lambda d: d["score"], reverse=True)

        # 包含抑制 (IoMin)：防止同一块长冲浪板被浪花截断时框出“整板 + 半截板头”两个重叠框
        out: list[dict[str, Any]] = []
        for cand in prelim:
            cx1, cy1, cw1, ch1 = cand["bbox"]
            area1 = max(1, cw1 * ch1)
            nested = False
            for kept in out:
                kx1, ky1, kw1, kh1 = kept["bbox"]
                area2 = max(1, kw1 * kh1)
                ix1, iy1 = max(cx1, kx1), max(cy1, ky1)
                ix2, iy2 = min(cx1 + cw1, kx1 + kw1), min(cy1 + ch1, ky1 + kh1)
                if ix2 > ix1 and iy2 > iy1:
                    inter = (ix2 - ix1) * (iy2 - iy1)
                    if inter / min(area1, area2) >= 0.52:
                        nested = True
                        break
            if not nested:
                out.append(cand)

        out.sort(key=lambda d: d["score"] * ((d["bbox"][2] * d["bbox"][3]) ** 0.25), reverse=True)
        return out[:8]

    return {
        "persons": decode_category(person_scores, conf_th=0.32),
        "boards": decode_category(board_scores, conf_th=equip_th) if equip_classes else [],
    }


# ==================== 防晒服特征 + 冲浪板颜色/条纹特征提取 ====================


def _estimate_ocean_bg_lab(img_bgr: np.ndarray) -> np.ndarray:
    """从画面外围边框采样估计当前照片的海面/天空背景主色调 (CIE Lab)。"""
    h, w = img_bgr.shape[:2]
    small = cv2.resize(img_bgr, (min(w, 160), min(h, 120)), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
    sh, sw = lab.shape[:2]
    m_y, m_x = max(3, sh // 10), max(3, sw // 10)
    border = np.concatenate(
        [
            lab[:m_y, :, :].reshape(-1, 3),
            lab[-m_y:, :, :].reshape(-1, 3),
            lab[:, :m_x, :].reshape(-1, 3),
            lab[:, -m_x:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    return np.median(border, axis=0)


def extract_board_color_descriptor(
    board_patch_bgr: np.ndarray,
    ocean_bg_lab: np.ndarray | None = None,
    require_foreground_ratio: float = 0.0,
) -> list[float] | None:
    """
    专门针对冲浪板/滑板设计的 76 维去海水去泡沫颜色与双色条纹特征向量：
    1. 自动剔除与大海背景相近的海水像素；
    2. 自动抑制高亮度低饱和度的白色浪花泡沫伪影（同时保留真实白板的纯净色度仓）；
    3. 采用 18 色相高分辨分布 + CIE Lab (a*,b*) 2D 色度网格，精准区分黄板、橙板、粉板、红板、蓝板、薄荷青板、绿板、白板。
    """
    if board_patch_bgr is None or board_patch_bgr.size == 0:
        return None
    ph, pw = board_patch_bgr.shape[:2]
    if ph < 8 or pw < 10:
        return None

    patch = cv2.resize(board_patch_bgr, (72, 48), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV).astype(np.float32)
    lab = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB).astype(np.float32)

    # 中心椭圆高斯先验：冲浪板在检测框内部居中，四周角落多为海水和浪花
    xs = np.linspace(-1.0, 1.0, 72, dtype=np.float32)
    ys = np.linspace(-1.0, 1.0, 48, dtype=np.float32)
    spatial_w = np.outer(np.exp(-1.5 * (ys**2)), np.exp(-1.5 * (xs**2)))

    # 抑制大海背景像素
    if ocean_bg_lab is not None:
        # 重点比较色度 (a*, b*) 与明度偏离度
        da = lab[:, :, 1] - float(ocean_bg_lab[1])
        db = lab[:, :, 2] - float(ocean_bg_lab[2])
        dl = (lab[:, :, 0] - float(ocean_bg_lab[0])) * 0.45
        dist_bg = np.sqrt(da * da + db * db + dl * dl)
        fg_mask = dist_bg >= 14.0
        if require_foreground_ratio > 0:
            if float(np.mean(fg_mask)) < require_foreground_ratio:
                return None
        bg_suppress = np.where(fg_mask, 1.0, 0.04).astype(np.float32)
    else:
        bg_suppress = np.ones((48, 72), dtype=np.float32)

    h_ch = hsv[:, :, 0].ravel()  # 0..179
    s_ch = hsv[:, :, 1].ravel()  # 0..255
    v_ch = hsv[:, :, 2].ravel()  # 0..255
    a_ch = lab[:, :, 1].ravel()
    b_ch = lab[:, :, 2].ravel()

    # 抑制细碎飞溅水花（极亮且无饱和度的边缘水沫），保留板面高饱和度色彩
    foam_like = (v_ch > 225) & (s_ch < 24)
    pixel_w = (spatial_w * bg_suppress).ravel()
    pixel_w = np.where(foam_like, pixel_w * 0.22, pixel_w)

    if float(pixel_w.sum()) < 1e-3:
        return None

    # 1) 18 色相 × 2 饱和度档位 = 36 维（高纯度彩色板的核心区分特征）
    colored = s_ch >= 36
    if np.any(colored):
        hs_hist, _, _ = np.histogram2d(
            h_ch[colored],
            s_ch[colored],
            bins=[18, 2],
            range=[[0, 180], [36, 256]],
            weights=pixel_w[colored] * (1.0 + s_ch[colored] / 255.0),
        )
        hs_vec = hs_hist.ravel().astype(np.float32)
    else:
        hs_vec = np.zeros(36, dtype=np.float32)

    # 2) CIE Lab (a*, b*) 4x4 联合色度网格 (16维) + 8+8 边缘分布 (16维) = 32 维（抗逆光与阴影）
    ab_2d, _, _ = np.histogram2d(
        a_ch,
        b_ch,
        bins=[4, 4],
        range=[[56, 200], [56, 200]],
        weights=pixel_w,
    )
    a_1d, _ = np.histogram(a_ch, bins=8, range=[56, 200], weights=pixel_w)
    b_1d, _ = np.histogram(b_ch, bins=8, range=[56, 200], weights=pixel_w)

    # 3) 白板 / 浅粉浅蓝马卡龙板 / 黑板 明度-低饱和分布 = 8 维
    low_sat_w = pixel_w * np.where(s_ch < 48, 1.0, 0.15)
    v_hist, _ = np.histogram(v_ch, bins=8, range=[0, 256], weights=low_sat_w)

    # 各子块均衡加权拼接 (共 36 + 16 + 16 + 8 = 76 维)
    p_hs = hs_vec / (float(hs_vec.sum()) + float(v_hist.sum()) + 1e-6)
    p_v = v_hist.astype(np.float32) / (float(hs_vec.sum()) + float(v_hist.sum()) + 1e-6)
    ab_all = np.concatenate([ab_2d.ravel(), a_1d, b_1d]).astype(np.float32)
    p_ab = ab_all / (float(ab_all.sum()) + 1e-6)

    vec = np.concatenate([p_hs * 0.60, p_v * 0.60, p_ab * 0.40])
    # Hellinger 核归一化
    vec = np.sqrt(np.maximum(vec, 0.0))
    vec = l2_normalize(vec)
    return [round(float(x), 5) for x in vec]


def get_preset_board_vector(color_key: str) -> np.ndarray | None:
    """将摄影师手动选择的板色标签（如 'yellow' 黄板 / 'pink' 粉板）映射至同一 76 维特征空间。"""
    key = (color_key or "").strip().lower()
    if not key or key not in BOARD_COLOR_PRESETS:
        return None
    if key in _PRESET_BOARD_VECS:
        return _PRESET_BOARD_VECS[key]

    bgr_pair = BOARD_COLOR_PRESETS[key]["bgr"]
    swatch = np.zeros((48, 72, 3), dtype=np.uint8)
    swatch[:24, :] = bgr_pair[0]
    swatch[24:, :] = bgr_pair[1]
    desc = extract_board_color_descriptor(swatch, ocean_bg_lab=None)
    if not desc:
        return None
    arr = np.array(desc, dtype=np.float32)
    _PRESET_BOARD_VECS[key] = arr
    return arr


def extract_clothing_patch_descriptor(patch_bgr: np.ndarray) -> list[float] | None:
    """提取冲浪者躯干防晒服/湿衣 180 维空间颜色特征。"""
    if patch_bgr is None or patch_bgr.size == 0:
        return None
    h, w = patch_bgr.shape[:2]
    if h < 16 or w < 12:
        return None

    patch = cv2.resize(patch_bgr, (64, 96), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    lab = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB)

    xs = np.linspace(-1.0, 1.0, 64, dtype=np.float32)
    ys = np.linspace(-1.0, 1.0, 32, dtype=np.float32)
    zone_weight = np.outer(np.exp(-0.6 * (ys**2)), np.exp(-2.2 * (xs**2)))

    feats: list[np.ndarray] = []
    for z in range(3):
        r0, r1 = z * 32, (z + 1) * 32
        z_hsv = hsv[r0:r1]
        z_lab = lab[r0:r1]
        w_flat = zone_weight.ravel()

        h_ch = z_hsv[:, :, 0].ravel()
        s_ch = z_hsv[:, :, 1].ravel()
        v_ch = z_hsv[:, :, 2].ravel()
        a_ch = z_lab[:, :, 1].ravel()
        b_ch = z_lab[:, :, 2].ravel()

        chroma_mask = s_ch >= 38
        if np.any(chroma_mask):
            hs_hist, _, _ = np.histogram2d(
                h_ch[chroma_mask],
                s_ch[chroma_mask],
                bins=[12, 3],
                range=[[0, 180], [38, 256]],
                weights=w_flat[chroma_mask],
            )
            hs_vec = hs_hist.ravel().astype(np.float32)
        else:
            hs_vec = np.zeros(36, dtype=np.float32)

        achroma_w = w_flat * np.where(s_ch < 55, 1.2, 0.35)
        v_hist, _ = np.histogram(v_ch, bins=8, range=(0, 256), weights=achroma_w)
        a_hist, _ = np.histogram(a_ch, bins=8, range=(64, 192), weights=w_flat)
        b_hist, _ = np.histogram(b_ch, bins=8, range=(64, 192), weights=w_flat)

        zone_vec = np.concatenate(
            [hs_vec, v_hist.astype(np.float32), a_hist.astype(np.float32), b_hist.astype(np.float32)]
        )
        zone_vec = zone_vec / (float(zone_vec.sum()) + 1e-6)
        feats.append(zone_vec)

    full = np.sqrt(np.maximum(np.concatenate(feats), 0.0))
    full = l2_normalize(full)
    return [round(float(v), 5) for v in full]


def _torso_patch_from_person_box(img_bgr: np.ndarray, pbox: list[int]) -> np.ndarray | None:
    """从 YOLOv8 人体框中精准截取上半身防晒服核心区域（避开头部与小腿海水）。"""
    h, w = img_bgr.shape[:2]
    px, py, pw, ph = pbox
    x1 = max(0, int(px + 0.16 * pw))
    x2 = min(w, int(px + 0.84 * pw))
    y1 = max(0, int(py + 0.18 * ph))
    y2 = min(h, int(py + 0.65 * ph))
    if (x2 - x1) < 12 or (y2 - y1) < 16:
        return None
    return img_bgr[y1:y2, x1:x2]


def _torso_patch_below_face(img_bgr: np.ndarray, bbox: list[int]) -> np.ndarray | None:
    img_h, img_w = img_bgr.shape[:2]
    fx, fy, fw, fh = bbox
    x1 = max(0, int(fx - 0.65 * fw))
    x2 = min(img_w, int(fx + 1.65 * fw))
    y1 = max(0, int(fy + 1.05 * fh))
    y2 = min(img_h, int(fy + 3.8 * fh))
    if (x2 - x1) < 14 or (y2 - y1) < 18:
        return None
    return img_bgr[y1:y2, x1:x2]


def _pair_board_to_person(
    person_bbox: list[int],
    boards: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """在多人画面中，为特定冲浪者匹配其脚下踩着或手边抱着的冲浪板框。"""
    if not boards:
        return None
    px, py, pw, ph = person_bbox
    pcx = px + 0.5 * pw
    p_bottom = py + ph

    best_board = None
    best_dist = 1e9
    for b in boards:
        bx, by, bw, bh = b["bbox"]
        bcx = bx + 0.5 * bw
        bcy = by + 0.5 * bh
        # 水平方向靠近人体（脚下冲浪板较宽，放宽至 1.4 倍最大宽度）
        dx = abs(bcx - pcx)
        if dx > 1.45 * max(pw, bw):
            continue
        # 垂直方向：在脚下 (bcy 靠近 p_bottom) 或岸上竖抱在身侧 (与人体高度重叠)
        if not (py - 0.25 * ph <= bcy <= p_bottom + 0.65 * ph):
            continue
        dist = dx + 0.6 * abs(bcy - p_bottom)
        if dist < best_dist:
            best_dist = dist
            best_board = b
    return best_board


def _extract_foot_zone_board_vec(
    img_bgr: np.ndarray,
    person_bbox: list[int],
    ocean_bg_lab: np.ndarray,
) -> tuple[list[float] | None, list[int] | None]:
    """
    当冲浪板被白浪遮挡一半导致 YOLO 未单独框出板子时：
    检测冲浪者脚底正下方区域；仅当脚底存在明显异于海水/白沫的冲浪板色块时才提取板色特征。
    """
    h, w = img_bgr.shape[:2]
    px, py, pw, ph = person_bbox
    y1 = max(0, int(py + 0.84 * ph))
    y2 = min(h, int(py + 1.30 * ph))
    x1 = max(0, int(px - 0.45 * pw))
    x2 = min(w, int(px + 1.45 * pw))
    if (y2 - y1) < 12 or (x2 - x1) < 20:
        return None, None

    foot_patch = img_bgr[y1:y2, x1:x2]
    # 要求脚下至少 16% 的像素显著区别于大海背景色，才会认定存在外露板面
    vec = extract_board_color_descriptor(foot_patch, ocean_bg_lab=ocean_bg_lab, require_foreground_ratio=0.16)
    if vec is None:
        return None, None
    return vec, [x1, y1, x2 - x1, y2 - y1]


def _locate_salient_surfer_box(img_bgr: np.ndarray, ocean_bg_lab: np.ndarray) -> list[int] | None:
    """长焦俯趴/水花重度遮挡导致 YOLO 漏检人体时的显著性兜底定位框。"""
    h, w = img_bgr.shape[:2]
    scale = min(1.0, 480.0 / max(h, w))
    small = cv2.resize(img_bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
    sh, sw = lab.shape[:2]

    color_dist = np.linalg.norm(lab - ocean_bg_lab, axis=2)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    grad = cv2.magnitude(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))

    sal = (color_dist / (np.percentile(color_dist, 95) + 1e-4)) * 0.65 + (
        grad / (np.percentile(grad, 95) + 1e-4)
    ) * 0.35
    yy, xx = np.mgrid[0:sh, 0:sw]
    center_prior = np.exp(-2.0 * (((xx / sw) - 0.5) ** 2 + ((yy / sh) - 0.5) ** 2))
    sal = cv2.GaussianBlur(sal * center_prior, (15, 15), 0)

    mask = (sal >= float(np.percentile(sal, 88))).astype(np.uint8) * 255
    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if num_labels <= 1:
        return None

    best_comp = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    bx, by, bw, bh = (
        stats[best_comp, cv2.CC_STAT_LEFT],
        stats[best_comp, cv2.CC_STAT_TOP],
        stats[best_comp, cv2.CC_STAT_WIDTH],
        stats[best_comp, cv2.CC_STAT_HEIGHT],
    )
    if bw * bh < 0.006 * (sw * sh):
        return None
    return [int(bx / scale), int(by / scale), int(bw / scale), int(bh / scale)]


def save_face_avatar(img_bgr: np.ndarray, bbox: list[int], prefix: str = "face") -> str:
    ensure_runtime_dirs()
    h, w = img_bgr.shape[:2]
    fx, fy, fw, fh = bbox
    cx, cy = fx + 0.5 * fw, fy + 0.52 * fh
    side = max(fw, fh) * 2.15
    x1, y1 = max(0, int(cx - 0.5 * side)), max(0, int(cy - 0.5 * side))
    x2, y2 = min(w, int(cx + 0.5 * side)), min(h, int(cy + 0.5 * side))
    crop = img_bgr[y1:y2, x1:x2]
    if crop.size == 0:
        return ""
    crop_resized = cv2.resize(crop, (320, 320), interpolation=cv2.INTER_AREA)
    digest = hashlib.md5(crop_resized.tobytes()[:2048]).hexdigest()[:12]
    fname = f"{prefix}_{digest}.jpg"
    _imwrite_unicode(AVATARS_DIR / fname, crop_resized, quality=92)
    return fname


# ==================== 单图全要素解析（人脸 + 人体防晒服 + 冲浪板颜色） ====================


def analyze_single_photo(
    photo_row: dict[str, Any],
    force: bool = False,
    scene_type: str | None = None,
) -> dict[str, Any]:
    """
    按拍摄场景自适应提取单张照片中的：
    1. faces: 所有人脸 128维特征（舞蹈/球场模式下自动过滤镜面远处倒影与看台背景极小脸）；
    2. objects: YOLOv8 检测出的人物框与对应场景器械框；
    3. cloth_vec & board_vec: 主摄人物的穿搭特征与器械/冲浪板/雪板颜色特征。
    """
    if not force and photo_row.get("ai_processed"):
        return {
            "faces": json.loads(photo_row.get("faces_json") or "[]"),
            "cloth_vec": json.loads(photo_row.get("cloth_vec_json") or "[]"),
            "board_vec": json.loads(photo_row.get("board_vec_json") or "[]"),
            "reid_vec": json.loads(photo_row.get("reid_vec_json") or "[]"),
            "objects": json.loads(photo_row.get("objects_json") or "[]"),
        }

    if not scene_type and photo_row.get("session_id"):
        with get_conn() as conn:
            sr = conn.execute("SELECT scene_type FROM sessions WHERE id = ?", (photo_row["session_id"],)).fetchone()
            scene_type = (sr["scene_type"] if sr else "surf") or "surf"
    profile = get_scene_profile(scene_type)

    thumb_abs = THUMBS_DIR / photo_row["thumb_path"]
    img_bgr = _imread_unicode(thumb_abs)
    if img_bgr is None:
        return {"faces": [], "cloth_vec": [], "board_vec": [], "objects": []}

    detector, recognizer, _ = _get_models()
    h, w = img_bgr.shape[:2]
    ocean_bg_lab = _estimate_ocean_bg_lab(img_bgr)

    # 1. YOLOv8n 检测人体与当前场景器械
    det_objs = detect_persons_and_boards(img_bgr, scene_type=profile["id"])
    persons = det_objs["persons"]
    boards = det_objs["boards"]

    for b in boards:
        bx, by, bw, bh = b["bbox"]
        b_patch = img_bgr[by : by + bh, bx : bx + bw]
        b["board_vec"] = extract_board_color_descriptor(b_patch, ocean_bg_lab=ocean_bg_lab) or []

    for p_obj in persons:
        t_patch = _torso_patch_from_person_box(img_bgr, p_obj["bbox"])
        p_obj["cloth_vec"] = extract_clothing_patch_descriptor(t_patch) if t_patch is not None else []
        p_obj["reid_vec"] = extract_person_reid_descriptor(img_bgr, p_obj["bbox"]) or []
        paired_b = _pair_board_to_person(p_obj["bbox"], boards)
        if paired_b and paired_b.get("board_vec"):
            p_obj["board_vec"] = paired_b["board_vec"]
            p_obj["paired_board_bbox"] = paired_b["bbox"]
        elif profile["use_foot_board_fallback"]:
            fb_vec, fb_box = _extract_foot_zone_board_vec(img_bgr, p_obj["bbox"], ocean_bg_lab)
            p_obj["board_vec"] = fb_vec or []
            if fb_box:
                p_obj["paired_board_bbox"] = fb_box
        else:
            p_obj["board_vec"] = []

    # 2. 统一双档位人脸检测与特征提取 (YuNet+SFace / SCRFD-10G+AuraFace-v1，含镜面/远景过滤)
    faces_out: list[dict[str, Any]] = []
    min_fg_ratio = float(profile.get("foreground_min_face_area_ratio") or 0.0)
    raw_detected = _detect_and_embed_faces(img_bgr, max_faces=8)
    if raw_detected:
        max_face_area = max(float(rf["bbox"][2] * rf["bbox"][3]) for rf in raw_detected)
        used_person_indices: set[int] = set()
        for rf in raw_detected:
            fx, fy, fw, fh = rf["bbox"]
            det_score = float(rf["score"])
            if fw < 20 or fh < 20:
                continue
            if min_fg_ratio > 0 and max_face_area > 0 and (fw * fh) < (min_fg_ratio * max_face_area) and det_score < 0.91:
                continue

            bbox = [fx, fy, fw, fh]
            fcx, fcy = fx + 0.5 * fw, fy + 0.5 * fh

            matched_person = None
            matched_p_idx = -1
            for p_idx, p_obj in enumerate(persons):
                px, py, pw, ph = p_obj["bbox"]
                if (px - 0.2 * pw <= fcx <= px + 1.2 * pw) and (py - 0.2 * ph <= fcy <= py + 0.55 * ph):
                    matched_person = p_obj
                    matched_p_idx = p_idx
                    break

            if matched_p_idx != -1:
                if matched_p_idx in used_person_indices and det_score < 0.85:
                    continue
                used_person_indices.add(matched_p_idx)
            elif persons and det_score < 0.78:
                continue

            feat = rf["vec"]
            torso_patch = _torso_patch_below_face(img_bgr, bbox)
            torso_vec = extract_clothing_patch_descriptor(torso_patch) if torso_patch is not None else None
            if not torso_vec and matched_person and matched_person.get("cloth_vec"):
                torso_vec = matched_person["cloth_vec"]

            face_board_vec = matched_person.get("board_vec", []) if matched_person else []
            avatar_name = save_face_avatar(img_bgr, bbox, prefix=f"p{photo_row['id']}")

            faces_out.append(
                {
                    "bbox": bbox,
                    "bbox_norm": [round(fx / w, 4), round(fy / h, 4), round(fw / w, 4), round(fh / h, 4)],
                    "score": round(det_score, 4),
                    "vec": [round(float(x), 5) for x in feat],
                    "cloth_vec": torso_vec or [],
                    "board_vec": face_board_vec or [],
                    "avatar": avatar_name,
                }
            )

    # 3. 汇总本张照片主摄目标的防晒服特征 (whole_cloth_vec)、OSNet深度人体特征 (whole_reid_vec) 与冲浪板颜色特征 (whole_board_vec)
    whole_cloth_vec: list[float] = []
    whole_board_vec: list[float] = []
    whole_reid_vec: list[float] = []

    if persons:
        whole_cloth_vec = persons[0].get("cloth_vec") or []
        whole_board_vec = persons[0].get("board_vec") or []
        whole_reid_vec = persons[0].get("reid_vec") or []

    if not whole_cloth_vec and faces_out and faces_out[0].get("cloth_vec"):
        whole_cloth_vec = faces_out[0]["cloth_vec"]

    if not whole_board_vec and boards and boards[0].get("board_vec"):
        whole_board_vec = boards[0]["board_vec"]

    # 若 YOLO 未检出直立人体（例如俯趴划水/重度水花），启动显著性兜底提取躯干与脚下冲浪板
    if not whole_cloth_vec and not faces_out:
        sal_box = _locate_salient_surfer_box(img_bgr, ocean_bg_lab)
        if sal_box is not None:
            sx, sy, sw_b, sh_b = sal_box
            # 上半部作为防晒服，下半延伸区检测冲浪板
            upper = img_bgr[sy : min(h, sy + int(0.68 * sh_b)), sx : min(w, sx + sw_b)]
            whole_cloth_vec = extract_clothing_patch_descriptor(upper) or []
            if not whole_board_vec:
                lower = img_bgr[max(0, sy + int(0.62 * sh_b)) : min(h, sy + int(1.22 * sh_b)), sx : min(w, sx + sw_b)]
                whole_board_vec = (
                    extract_board_color_descriptor(lower, ocean_bg_lab=ocean_bg_lab, require_foreground_ratio=0.14)
                    or []
                )

    objects_summary = [
        {"type": "person", "bbox_norm": p["bbox_norm"], "score": p["score"]} for p in persons[:6]
    ] + [
        {"type": "surfboard", "bbox_norm": b["bbox_norm"], "score": b["score"]} for b in boards[:6]
    ]

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE photos
            SET ai_processed = 1, faces_json = ?, cloth_vec_json = ?, board_vec_json = ?, reid_vec_json = ?, objects_json = ?
            WHERE id = ?
            """,
            (
                json.dumps(faces_out),
                json.dumps(whole_cloth_vec),
                json.dumps(whole_board_vec),
                json.dumps(whole_reid_vec),
                json.dumps(objects_summary),
                photo_row["id"],
            ),
        )

    return {
        "faces": faces_out,
        "cloth_vec": whole_cloth_vec,
        "board_vec": whole_board_vec,
        "reid_vec": whole_reid_vec,
        "objects": objects_summary,
    }


def bind_anchor_photo_to_student(
    session_id: int,
    photo_id: int,
    student_id: int,
    face_index: int = 0,
    propagate_burst: bool = True,
) -> dict[str, Any]:
    """
    绑定代表照到指定学员：
    - 若是岸边定妆照（带人脸，或同时抱着板）：采集人脸 + 防晒服 + 冲浪板特征；
    - 若是海里冲浪照（哪怕是纯背影站在彩色冲浪板上！）：可直接采集该学员的【冲浪板颜色 + 湿防晒服】双特征！
    """
    with get_conn() as conn:
        p_row = conn.execute("SELECT * FROM photos WHERE id = ? AND session_id = ?", (photo_id, session_id)).fetchone()
        if not p_row:
            raise ValueError("照片不存在")
        photo = dict(p_row)

    analysis = analyze_single_photo(photo)
    faces = analysis["faces"]
    cloth_vec = analysis["cloth_vec"]
    board_vec = analysis["board_vec"]

    chosen_face_vec: list[float] | None = None
    chosen_cloth_vec: list[float] | None = cloth_vec or None
    chosen_board_vec: list[float] | None = board_vec or None
    avatar_name: str | None = None

    if faces:
        idx = min(max(0, face_index), len(faces) - 1)
        f_obj = faces[idx]
        chosen_face_vec = f_obj["vec"]
        if f_obj.get("cloth_vec"):
            chosen_cloth_vec = f_obj["cloth_vec"]
        if f_obj.get("board_vec"):
            chosen_board_vec = f_obj["board_vec"]
        elif len(faces) == 1 and board_vec:
            chosen_board_vec = board_vec
        avatar_name = f_obj.get("avatar") or None
    else:
        thumb_abs = THUMBS_DIR / photo["thumb_path"]
        img_bgr = _imread_unicode(thumb_abs)
        if img_bgr is not None:
            h, w = img_bgr.shape[:2]
            avatar_name = save_face_avatar(
                img_bgr,
                [int(w * 0.25), int(h * 0.2), int(w * 0.5), int(h * 0.5)],
                prefix=f"board_{photo_id}",
            )

    append_student_embeddings(
        student_id=student_id,
        face_vec=chosen_face_vec,
        cloth_vec=chosen_cloth_vec,
        board_vec=chosen_board_vec,
        reid_vec=analysis.get("reid_vec") or None,
        avatar_rel=avatar_name,
        ref_source="manual",
        ref_photo_id=photo_id,
        ref_thumb_url=f"/avatars/{avatar_name}" if avatar_name else f"/thumbs/{photo['thumb_path']}",
    )

    person_cnt = sum(1 for o in (analysis.get("objects") or []) if o.get("type") == "person")
    is_single_person_photo = len(faces) <= 1 and person_cnt <= 1
    if is_single_person_photo:
        # 单人照片绑定代表照时，清空此前残留的旧识别标签，绝不叠出“1个人挂2个名字”
        with get_conn() as conn:
            conn.execute("DELETE FROM photo_tags WHERE photo_id = ?", (photo_id,))

    upsert_photo_tag(
        session_id=session_id,
        photo_id=photo_id,
        student_id=student_id,
        confidence=1.0,
        source="manual",
        needs_review=0,
        replace_existing_auto=True,
    )

    propagated = 0
    if propagate_burst and is_single_person_photo and photo.get("burst_id"):
        with get_conn() as conn:
            siblings = conn.execute(
                "SELECT id, faces_json, objects_json FROM photos WHERE session_id = ? AND burst_id = ? AND id != ?",
                (session_id, photo["burst_id"], photo_id),
            ).fetchall()
        for sib in siblings:
            sib_id = int(sib["id"])
            sib_faces = json.loads(sib["faces_json"] or "[]")
            sib_objs = json.loads(sib["objects_json"] or "[]")
            sib_persons = sum(1 for o in sib_objs if o.get("type") == "person")
            if len(sib_faces) <= 1 and sib_persons <= 1:
                with get_conn() as conn:
                    conn.execute("DELETE FROM photo_tags WHERE photo_id = ? AND source != 'manual'", (sib_id,))
            upsert_photo_tag(
                session_id=session_id,
                photo_id=sib_id,
                student_id=student_id,
                confidence=0.98,
                source="burst_manual",
                needs_review=0,
                replace_existing_auto=True,
            )
            propagated += 1

    return {
        "has_face": bool(chosen_face_vec),
        "has_cloth": bool(chosen_cloth_vec),
        "has_board": bool(chosen_board_vec),
        "faces_detected": len(faces),
        "avatar": avatar_name or "",
        "burst_propagated": propagated,
    }


def learn_reference_image_bytes_for_student(student_id: int, img_bytes: bytes) -> dict[str, Any]:
    """
    支持使用者直接上传外部参考定妆图（例如学员报名微信自拍照、岸边手机合照裁剪图、全身穿搭照），
    提取 128维人脸特征 + 防晒服/衣着特征 + 冲浪板颜色特征并写入该角色档案。
    """
    if not img_bytes:
        raise ValueError("上传的图片内容为空")

    with get_conn() as conn:
        st_row = conn.execute(
            """
            SELECT st.*, s.scene_type
            FROM students st
            JOIN sessions s ON s.id = st.session_id
            WHERE st.id = ?
            """,
            (student_id,),
        ).fetchone()
    if not st_row:
        raise ValueError("未找到该学员角色")

    scene_type = st_row["scene_type"] or "surf"
    profile = get_scene_profile(scene_type)

    try:
        with Image.open(io.BytesIO(img_bytes)) as pil_im:
            im_fixed = ImageOps.exif_transpose(pil_im)
            if im_fixed.mode != "RGB":
                im_fixed = im_fixed.convert("RGB")
            im_fixed.thumbnail((1080, 1080), Image.Resampling.BILINEAR)
            rgb_arr = np.array(im_fixed, dtype=np.uint8)
            img_bgr = cv2.cvtColor(rgb_arr, cv2.COLOR_RGB2BGR)
    except Exception as exc:
        raise ValueError(f"无法解码上传的参考图片: {exc}")

    detector, recognizer, _ = _get_models()
    h, w = img_bgr.shape[:2]
    ocean_bg_lab = _estimate_ocean_bg_lab(img_bgr)

    det_objs = detect_persons_and_boards(img_bgr, scene_type=profile["id"])
    persons = det_objs["persons"]
    boards = det_objs["boards"]

    chosen_cloth_vec: list[float] | None = None
    chosen_board_vec: list[float] | None = None

    for b in boards:
        bx, by, bw, bh = b["bbox"]
        b["board_vec"] = extract_board_color_descriptor(img_bgr[by : by + bh, bx : bx + bw], ocean_bg_lab=ocean_bg_lab) or []

    if persons:
        t_patch = _torso_patch_from_person_box(img_bgr, persons[0]["bbox"])
        if t_patch is not None:
            chosen_cloth_vec = extract_clothing_patch_descriptor(t_patch)
        paired_b = _pair_board_to_person(persons[0]["bbox"], boards)
        if paired_b and paired_b.get("board_vec"):
            chosen_board_vec = paired_b["board_vec"]
    elif boards and boards[0].get("board_vec"):
        chosen_board_vec = boards[0]["board_vec"]

    chosen_face_vec: list[float] | None = None
    avatar_name: str | None = None

    raw_ref_faces = _detect_and_embed_faces(img_bgr, max_faces=4)
    if raw_ref_faces:
        best_rf = raw_ref_faces[0]
        fx, fy, fw, fh = best_rf["bbox"]
        if fw >= 18 and fh >= 18:
            chosen_face_vec = [round(float(x), 5) for x in best_rf["vec"]]
            bbox = [fx, fy, fw, fh]
            avatar_name = save_face_avatar(img_bgr, bbox, prefix=f"ref_s{student_id}")
            if not chosen_cloth_vec:
                t_below = _torso_patch_below_face(img_bgr, bbox)
                if t_below is not None:
                    chosen_cloth_vec = extract_clothing_patch_descriptor(t_below)

    if not avatar_name:
        if persons:
            avatar_name = save_face_avatar(img_bgr, persons[0]["bbox"], prefix=f"refbody_s{student_id}")
        else:
            avatar_name = save_face_avatar(
                img_bgr,
                [int(w * 0.2), int(h * 0.15), int(w * 0.6), int(h * 0.6)],
                prefix=f"refcrop_s{student_id}",
            )

    if not chosen_cloth_vec:
        center_crop = img_bgr[int(h * 0.25) : int(h * 0.8), int(w * 0.25) : int(w * 0.75)]
        chosen_cloth_vec = extract_clothing_patch_descriptor(center_crop)

    append_student_embeddings(
        student_id=student_id,
        face_vec=chosen_face_vec,
        cloth_vec=chosen_cloth_vec,
        board_vec=chosen_board_vec,
        avatar_rel=avatar_name,
        ref_source="upload",
        ref_thumb_url=f"/avatars/{avatar_name}" if avatar_name else "",
    )

    return {
        "student_id": student_id,
        "has_face": chosen_face_vec is not None,
        "has_cloth": chosen_cloth_vec is not None,
        "has_board": chosen_board_vec is not None,
        "avatar_url": f"/avatars/{avatar_name}" if avatar_name else "",
    }


def _select_keyframe_indices(n: int, limit: int = 3) -> list[int]:
    if n <= limit:
        return list(range(n))
    candidates = [n // 2, n // 4, (3 * n) // 4, 0, n - 1, n // 3, (2 * n) // 3]
    seen: list[int] = []
    for c in candidates:
        if 0 <= c < n and c not in seen:
            seen.append(c)
        if len(seen) >= limit:
            break
    return seen


def auto_cluster_unknown_faces(
    session_id: int,
    default_class_id: int | None = None,
    max_new_students: int = 25,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """无岸边点名照时：自动抽帧聚类全卡面孔，并同步采集每人脚下关联的冲浪板颜色与防晒服特征！"""
    ensure_profile_models(progress_cb=progress_cb)
    _get_models()

    with get_conn() as conn:
        photos = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM photos WHERE session_id = ? ORDER BY burst_id ASC, burst_index ASC",
                (session_id,),
            ).fetchall()
        ]
        existing_students = [
            dict(r)
            for r in conn.execute("SELECT * FROM students WHERE session_id = ?", (session_id,)).fetchall()
        ]

    if not photos:
        return {"created_students": 0}

    burst_map: dict[int, list[dict[str, Any]]] = {}
    for p in photos:
        burst_map.setdefault(int(p["burst_id"]), []).append(p)

    sampled_photos: list[dict[str, Any]] = []
    for b_photos in burst_map.values():
        for idx in _select_keyframe_indices(len(b_photos), limit=2):
            sampled_photos.append(b_photos[idx])

    face_samples: list[dict[str, Any]] = []
    total = len(sampled_photos)
    for i, p in enumerate(sampled_photos, start=1):
        if progress_cb and (i % 4 == 0 or i == total):
            progress_cb(i, total, f"正在抽帧扫描面孔与冲浪板特征 ({i}/{total})...")
        res = analyze_single_photo(p)
        for f_idx, f in enumerate(res["faces"]):
            fw, fh = f["bbox"][2], f["bbox"][3]
            if f["score"] >= 0.68 and fw >= 30 and fh >= 30:
                face_samples.append(
                    {
                        "photo_id": p["id"],
                        "burst_id": p["burst_id"],
                        "capture_ts": float(p.get("capture_ts") or 0.0),
                        "has_exif_ts": int(p.get("has_exif_ts", 1)),
                        "face_index": f_idx,
                        "vec": np.array(f["vec"], dtype=np.float32),
                        "cloth_vec": f.get("cloth_vec") or [],
                        "board_vec": f.get("board_vec") or (res["board_vec"] if len(res["faces"]) == 1 else []),
                        "avatar": f.get("avatar") or "",
                        "face_side": max(int(fw), int(fh)),
                        "det_score": float(f["score"]),
                        "quality": float(f["score"]) * ((fw * fh) ** 0.35),
                    }
                )

    if not face_samples:
        return {"created_students": 0}

    known_vecs: list[np.ndarray] = []
    for st in existing_students:
        for fv in json.loads(st.get("face_embeddings_json") or "[]"):
            known_vecs.append(np.array(fv, dtype=np.float32))

    active_mprof = get_active_model_profile()
    face_low_th = float(active_mprof["face_low_thresh"])
    cluster_th = float(active_mprof["cluster_thresh"])

    unassigned_samples = [
        s for s in face_samples if not (known_vecs and max(cosine_sim(s["vec"], kv) for kv in known_vecs) >= face_low_th)
    ]

    unassigned_samples.sort(key=lambda x: x["quality"], reverse=True)
    clusters: list[dict[str, Any]] = []

    for s in unassigned_samples:
        best_c = None
        best_sim = -1.0
        for c in clusters:
            sim_center = cosine_sim(s["vec"], c["centroid"])
            sim_top = max(cosine_sim(s["vec"], m["vec"]) for m in c["members"][:4])
            sim = 0.5 * sim_center + 0.5 * sim_top
            if sim > best_sim:
                best_sim = sim
                best_c = c

        if best_c is not None and best_sim >= cluster_th:
            best_c["members"].append(s)
            best_c["bursts"].add(s["burst_id"])
            mat = np.stack([m["vec"] for m in best_c["members"][:8]], axis=0)
            best_c["centroid"] = l2_normalize(mat.mean(axis=0))
        else:
            clusters.append({"centroid": s["vec"].copy(), "members": [s], "bursts": {s["burst_id"]}})

    # 二阶段层次凝聚合并 (Agglomerative Bridge Merge)：
    # 解决同一冲浪者“正脸簇”与“湿发侧脸簇”在单遍贪心扫描时先被拆成两簇、后出现 45° 过渡帧桥接的问题
    bridge_pair_th = float(active_mprof["face_high_thresh"]) + 0.05
    bridge_mean_th = cluster_th - 0.025
    merged_any = True
    while merged_any and len(clusters) > 1:
        merged_any = False
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                ci, cj = clusters[i], clusters[j]
                c_sim = cosine_sim(ci["centroid"], cj["centroid"])
                top_pair_sim = max(
                    cosine_sim(mi["vec"], mj["vec"])
                    for mi in ci["members"][:6]
                    for mj in cj["members"][:6]
                )
                if c_sim >= bridge_mean_th or (top_pair_sim >= bridge_pair_th and c_sim >= (cluster_th - 0.08)):
                    ci["members"].extend(cj["members"])
                    ci["members"].sort(key=lambda x: x["quality"], reverse=True)
                    ci["bursts"].update(cj["bursts"])
                    mat = np.stack([m["vec"] for m in ci["members"][:8]], axis=0)
                    ci["centroid"] = l2_normalize(mat.mean(axis=0))
                    clusters.pop(j)
                    merged_any = True
                    break
            if merged_any:
                break

    clusters.sort(key=lambda c: (len(c["bursts"]), len(c["members"])), reverse=True)
    # 过滤“仅在单组连拍里闪现一次的远景小脸/低头水花噪点/路人”：
    # 重点修复：已有已建档角色 (existing_students 非空) 时，绝不启用 `or clusters` 兜底把残余单帧废脸强行建为新角色！
    if len(burst_map) > 5:
        multi_or_portrait = [
            c
            for c in clusters
            if len(c["bursts"]) >= 2
            or (c["members"][0].get("face_side", 0) >= 76 and c["members"][0].get("det_score", 0.0) >= 0.84)
        ]
        if existing_students:
            valid_clusters = multi_or_portrait[:max_new_students]
        else:
            valid_clusters = (multi_or_portrait or [c for c in clusters if len(c["members"]) >= 2] or clusters)[:max_new_students]
    else:
        multi_two = [c for c in clusters if len(c["members"]) >= 2]
        valid_clusters = (multi_two if existing_students else (multi_two or clusters))[:max_new_students]

    if not valid_clusters:
        prelim_res = (
            auto_assign_preliminary_classes(session_id=session_id, force_reassign=False)
            if default_class_id is None
            else {"classes_created": 0, "students_assigned": 0}
        )
        return {"created_students": 0, "faces_scanned": len(face_samples), "preliminary_classes": prelim_res}

    created = 0
    existing_names = {str(st.get("name") or "").strip() for st in existing_students}
    next_num = len(existing_students) + 1
    from datetime import datetime
    import time
    import uuid

    with get_conn() as conn:
        for c in valid_clusters:
            while f"人物 {next_num:02d}" in existing_names:
                next_num += 1
            st_name = f"人物 {next_num:02d}"
            existing_names.add(st_name)
            next_num += 1
            rep = c["members"][0]
            face_protos = [m["vec"].tolist() for m in c["members"][:6]]
            cloth_protos = [m["cloth_vec"] for m in c["members"][:6] if m["cloth_vec"]]
            board_protos = [m["board_vec"] for m in c["members"][:6] if m["board_vec"]]
            exif_ts_vals = sorted(
                float(m["capture_ts"])
                for m in c["members"]
                if m.get("has_exif_ts", 1) == 1 and float(m.get("capture_ts") or 0) > 0
            )
            if exif_ts_vals:
                t0_str = datetime.fromtimestamp(exif_ts_vals[0]).strftime("%H:%M")
                t1_str = datetime.fromtimestamp(exif_ts_vals[-1]).strftime("%H:%M")
                span_lbl = t0_str if t0_str == t1_str else f"{t0_str}-{t1_str}"
                st_note = f"{span_lbl} · {len(c['bursts'])}组连拍"
            else:
                st_note = f"出现于 {len(c['bursts'])} 组连拍"
            ref_items = [
                {
                    "id": uuid.uuid4().hex[:10],
                    "source": "cluster",
                    "photo_id": m["photo_id"],
                    "thumb_url": f"/avatars/{m['avatar']}" if m.get("avatar") else "",
                    "avatar_rel": m.get("avatar") or "",
                    "has_face": True,
                    "has_cloth": bool(m.get("cloth_vec")),
                    "has_board": bool(m.get("board_vec")),
                    "face_vec": m["vec"].tolist(),
                    "cloth_vec": m.get("cloth_vec") or [],
                    "board_vec": m.get("board_vec") or [],
                    "created_at": time.time(),
                }
                for m in c["members"][:6]
            ]
            conn.execute(
                """
                INSERT INTO students
                (session_id, class_id, name, note, avatar_path, face_embeddings_json, cloth_embeddings_json, board_embeddings_json, ref_items_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    default_class_id,
                    st_name,
                    st_note,
                    rep["avatar"],
                    json.dumps(face_protos),
                    json.dumps(cloth_protos),
                    json.dumps(board_protos),
                    json.dumps(ref_items),
                    time.time(),
                ),
            )
            created += 1

    prelim_res = (
        auto_assign_preliminary_classes(session_id=session_id, force_reassign=False)
        if default_class_id is None
        else {"classes_created": 0, "students_assigned": 0}
    )
    return {
        "created_students": created,
        "faces_scanned": len(face_samples),
        "preliminary_classes": prelim_res,
    }


# ==================== 轻量按「拍摄时间 (+ 已识别教练)」自动标记场次 ====================

PRELIM_CLASS_COLORS: list[str] = [
    "#0ea5e9",
    "#10b981",
    "#f59e0b",
    "#a855f7",
    "#ec4899",
    "#06b6d4",
]


def _period_label_for_hour(hour: int) -> str:
    if hour < 9:
        return "早场"
    if hour < 12:
        return "上午场"
    if hour < 14:
        return "中午场"
    if hour < 18:
        return "下午场"
    return "傍晚场"


def _format_slot_range(start_ts: float, end_ts: float) -> str:
    from datetime import datetime

    t0 = datetime.fromtimestamp(start_ts).strftime("%H:%M")
    t1 = datetime.fromtimestamp(end_ts).strftime("%H:%M")
    return t0 if t0 == t1 else f"{t0}-{t1}"


def auto_assign_preliminary_classes(
    session_id: int,
    force_reassign: bool = False,
) -> dict[str, Any]:
    """
    轻量场次标记（不折腾复杂分班推算）：
    - 最终交付按客户个人发片，「班级/场次」仅用于辅助摄影师区分该发到哪个群；
    - 若用户已自主创建了班级（且非强制重算），完全尊重用户自建班级；
    - 否则直接按照片的【拍摄时间段】（停拍间隔 >= 40 分钟切分早/上午/下午场）自动归组；
      若该时段或同框识别到了已标记的教练，顺带标上【时间 + 教练】。
    """
    from datetime import datetime
    import time

    with get_conn() as conn:
        photos = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, capture_ts, has_exif_ts, burst_id, faces_json
                FROM photos
                WHERE session_id = ?
                ORDER BY capture_ts ASC, id ASC
                """,
                (session_id,),
            ).fetchall()
        ]
        students = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM students WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        ]
        existing_classes = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM classes WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        ]
        tag_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT photo_id, student_id FROM photo_tags WHERE session_id = ?",
                (session_id,),
            ).fetchall()
        ]

    if not photos or not students:
        return {"classes_created": 0, "students_assigned": 0}

    # 若用户已经自主建了班级，绝不覆盖用户的自建班级
    if not force_reassign and existing_classes:
        return {"classes_created": 0, "students_assigned": 0}

    photos_by_id = {int(p["id"]): p for p in photos}
    students_by_id = {int(s["id"]): s for s in students}
    is_staff_map = {
        int(s["id"]): bool(s.get("is_staff")) or bool(infer_is_staff_by_name(s["name"]))
        for s in students
    }

    face_low_th = float(get_active_model_profile()["face_low_thresh"])
    face_bank = {
        sid: [np.array(v, dtype=np.float32) for v in json.loads(st.get("face_embeddings_json") or "[]") if v]
        for sid, st in students_by_id.items()
    }

    # 收集每个人物出现过的照片与连拍（直接用已有参考帧 + 缓存人脸，零额外推理耗时）
    photo_people: dict[int, set[int]] = {}
    for sid, st in students_by_id.items():
        for ref in json.loads(st.get("ref_items_json") or "[]"):
            r_pid = ref.get("photo_id")
            if r_pid is not None and int(r_pid) in photos_by_id:
                photo_people.setdefault(int(r_pid), set()).add(sid)
    for tr in tag_rows:
        pid, sid = int(tr["photo_id"]), int(tr["student_id"])
        if pid in photos_by_id and sid in students_by_id:
            photo_people.setdefault(pid, set()).add(sid)
    for p in photos:
        fj = p.get("faces_json") or "[]"
        if fj == "[]":
            continue
        pid = int(p["id"])
        for f in json.loads(fj):
            fv = f.get("vec")
            if not fv:
                continue
            f_arr = np.array(fv, dtype=np.float32)
            best_sid, best_sim = None, -1.0
            for sid, pvecs in face_bank.items():
                if not pvecs:
                    continue
                sc = max(cosine_sim(f_arr, pv) for pv in pvecs)
                if sc > best_sim:
                    best_sim, best_sid = sc, sid
            if best_sid is not None and best_sim >= face_low_th:
                photo_people.setdefault(pid, set()).add(best_sid)

    person_pids: dict[int, list[int]] = {sid: [] for sid in students_by_id}
    burst_people: dict[int, set[int]] = {}
    for pid, sids in photo_people.items():
        bid = int(photos_by_id[pid]["burst_id"])
        burst_people.setdefault(bid, set()).update(sids)
        for sid in sids:
            person_pids[sid].append(pid)

    # 1) 直接按拍摄时间大间隔（>= 40 分钟）切分场次
    exif_photos = [
        p for p in photos if int(p.get("has_exif_ts", 1)) == 1 and float(p.get("capture_ts") or 0.0) > 0
    ]
    has_real_time = len(exif_photos) >= 1
    SLOT_GAP_SEC = 40 * 60.0

    slots: list[dict[str, Any]] = []
    if has_real_time:
        exif_photos.sort(key=lambda x: float(x["capture_ts"]))
        segs: list[list[dict[str, Any]]] = [[exif_photos[0]]]
        for p in exif_photos[1:]:
            if float(p["capture_ts"]) - float(segs[-1][-1]["capture_ts"]) >= SLOT_GAP_SEC:
                segs.append([p])
            else:
                segs[-1].append(p)
        for seg in segs:
            s_ts, e_ts = float(seg[0]["capture_ts"]), float(seg[-1]["capture_ts"])
            mid_dt = datetime.fromtimestamp(0.5 * (s_ts + e_ts))
            slots.append(
                {
                    "start_ts": s_ts,
                    "end_ts": e_ts,
                    "period": _period_label_for_hour(mid_dt.hour),
                    "time_slot": _format_slot_range(s_ts, e_ts),
                    "photo_ids": {int(x["id"]) for x in seg},
                }
            )
    else:
        slots.append({"start_ts": 0.0, "end_ts": 0.0, "period": "本批照片", "time_slot": "", "photo_ids": set(photos_by_id)})

    paying_sids = [sid for sid in students_by_id if not is_staff_map[sid]]
    staff_sids = [sid for sid in students_by_id if is_staff_map[sid]]

    # 2) 每位客户按出镜照片落入对应拍摄时段
    slot_students: dict[int, list[int]] = {i: [] for i in range(len(slots))}
    for sid in paying_sids:
        pids = person_pids.get(sid, [])
        best_i = max(range(len(slots)), key=lambda i: sum(1 for pid in pids if pid in slots[i]["photo_ids"]))
        slot_students[best_i].append(sid)

    # 3) 生成「时间 (+ 识别到的教练)」轻量分组
    planned: list[dict[str, Any]] = []
    for i, sl in enumerate(slots):
        stus = slot_students[i]
        active_coaches = [cid for cid in staff_sids if any(pid in sl["photo_ids"] for pid in person_pids.get(cid, []))]
        if not stus and (paying_sids or not active_coaches):
            continue

        if len(active_coaches) == 1:
            c_only = active_coaches[0]
            planned.append(
                {
                    "period": sl["period"],
                    "time_slot": sl["time_slot"],
                    "coach_ids": [c_only],
                    "coach_name": students_by_id[c_only]["name"],
                    "student_ids": stus,
                }
            )
        elif len(active_coaches) >= 2 and stus:
            # 同时间段若识别出多位教练：仅在学员与某教练直接同框/同连拍时归到该教练名下，其余直接留在时段组，不做强行猜测
            by_coach: dict[int | None, list[int]] = {c: [] for c in active_coaches}
            by_coach[None] = []
            for s in stus:
                best_c, best_hits = None, 0
                for c in active_coaches:
                    hits = sum(
                        2
                        for pid in person_pids.get(s, [])
                        if pid in sl["photo_ids"] and c in photo_people.get(pid, set())
                    ) + sum(
                        1
                        for b_sids in burst_people.values()
                        if s in b_sids and c in b_sids
                    )
                    if hits > best_hits:
                        best_hits, best_c = hits, c
                by_coach[best_c].append(s)

            for c in active_coaches:
                if by_coach[c]:
                    planned.append(
                        {
                            "period": sl["period"],
                            "time_slot": sl["time_slot"],
                            "coach_ids": [c],
                            "coach_name": students_by_id[c]["name"],
                            "student_ids": by_coach[c],
                        }
                    )
            if by_coach[None]:
                planned.append(
                    {
                        "period": sl["period"],
                        "time_slot": sl["time_slot"],
                        "coach_ids": [],
                        "coach_name": "",
                        "student_ids": by_coach[None],
                    }
                )
        else:
            planned.append(
                {
                    "period": sl["period"],
                    "time_slot": sl["time_slot"],
                    "coach_ids": [],
                    "coach_name": "",
                    "student_ids": stus,
                }
            )

    if not planned:
        return {"classes_created": 0, "students_assigned": 0}

    period_totals: dict[str, int] = {}
    for pc in planned:
        period_totals[pc["period"]] = period_totals.get(pc["period"], 0) + 1
    period_seq: dict[str, int] = {}
    coach_cls_map: dict[int, list[int]] = {}
    assigned_cnt = 0

    with get_conn() as conn:
        conn.execute("UPDATE students SET class_id = NULL WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM classes WHERE session_id = ?", (session_id,))
        for idx, pc in enumerate(planned):
            p_lbl = pc["period"]
            period_seq[p_lbl] = period_seq.get(p_lbl, 0) + 1
            cls_name = p_lbl if period_totals[p_lbl] == 1 else f"{p_lbl}{period_seq[p_lbl]}"
            color = PRELIM_CLASS_COLORS[idx % len(PRELIM_CLASS_COLORS)]
            cur = conn.execute(
                "INSERT INTO classes (session_id, name, coach_name, time_slot, color, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, cls_name, pc["coach_name"], pc["time_slot"], color, time.time()),
            )
            cid_new = int(cur.lastrowid)
            for sid in pc["student_ids"]:
                conn.execute("UPDATE students SET class_id = ? WHERE id = ?", (cid_new, sid))
                assigned_cnt += 1
            for c_sid in pc["coach_ids"]:
                coach_cls_map.setdefault(c_sid, []).append(cid_new)

        for c_sid, cids in coach_cls_map.items():
            if len(cids) == 1:
                conn.execute("UPDATE students SET class_id = ? WHERE id = ?", (cids[0], c_sid))

    return {"classes_created": len(planned), "students_assigned": assigned_cnt}


# ==================== 核心四重信号联合分类（人脸 + 连拍传播 + 冲浪板颜色 + 防晒服） ====================


def auto_classify_session(
    session_id: int,
    fast_burst_mode: bool = True,
    enable_clothing_fallback: bool = True,
    clear_previous_auto: bool = True,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """
    针对海边冲浪教学定制的联合识别流水线：
    - 阶段 1：连拍抽帧人脸识别 + 同组冲浪连拍极速传播；
      * 跨帧自学习：一旦某组海里连拍认出了某学员的脸（或摄影师之前手动拖过 1 张海里照片给该学员），
        系统立即自动提取该帧他脚下的【冲浪板颜色特征】与【湿防晒服特征】加入其档案库！
    - 阶段 2：【冲浪板颜色 (权重 58%) + 防晒服外观 (权重 42%) + 课堂时间窗】联合匹配纯背影/水花遮脸连拍！
      * 彻底解决“整个俱乐部学员都穿同款黑色防晒服，全靠脚下不同颜色冲浪板区分人”的实战痛点。
    """
    ensure_profile_models(progress_cb=progress_cb)
    _get_models()

    with get_conn() as conn:
        sess_row = conn.execute("SELECT scene_type FROM sessions WHERE id = ?", (session_id,)).fetchone()
        session_scene = (sess_row["scene_type"] if sess_row else "surf") or "surf"
        students_raw = [
            dict(r)
            for r in conn.execute("SELECT * FROM students WHERE session_id = ?", (session_id,)).fetchall()
        ]
        if not students_raw:
            raise ValueError("当前批次还没有建立学员，请先点选定妆照建档或点击“自动发现人物”！")

        if clear_previous_auto:
            conn.execute(
                "DELETE FROM photo_tags WHERE session_id = ? AND source NOT IN ('manual', 'burst_manual')",
                (session_id,),
            )

        photos = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM photos WHERE session_id = ? ORDER BY burst_id ASC, burst_index ASC",
                (session_id,),
            ).fetchall()
        ]
        manual_tags = conn.execute(
            """
            SELECT pt.photo_id, pt.student_id, pt.source, p.capture_ts
            FROM photo_tags pt
            JOIN photos p ON p.id = pt.photo_id
            WHERE pt.session_id = ? AND pt.source IN ('manual', 'burst_manual')
            """,
            (session_id,),
        ).fetchall()

    photos_by_id = {int(p["id"]): p for p in photos}
    manual_photo_ids = {int(r["photo_id"]) for r in manual_tags}

    # 构建每位学员的多模态特征库 + 带时间戳的装备轨迹快照 (snapshots: 解决中途换板问题！)
    # 每个 snapshot = {"ts": float | None, "board_vec": np.ndarray | None, "cloth_vec": np.ndarray | None, "weight": float}
    student_bank: dict[int, dict[str, Any]] = {}
    for st in students_raw:
        sid = int(st["id"])
        f_list = [np.array(v, dtype=np.float32) for v in json.loads(st.get("face_embeddings_json") or "[]") if v]
        c_list = [np.array(v, dtype=np.float32) for v in json.loads(st.get("cloth_embeddings_json") or "[]") if v]
        b_list = [np.array(v, dtype=np.float32) for v in json.loads(st.get("board_embeddings_json") or "[]") if v]
        r_list = [np.array(v, dtype=np.float32) for v in json.loads(st.get("reid_embeddings_json") or "[]") if v]

        snapshots: list[dict[str, Any]] = []
        # 初始档案中的静态原型作为无时间戳兜底先验 (weight 略低于海里带精确时间戳的实拍快照)
        max_init = max(len(c_list), len(b_list))
        for idx_init in range(max_init):
            snapshots.append(
                {
                    "ts": None,
                    "cloth_vec": c_list[idx_init] if idx_init < len(c_list) else (c_list[0] if c_list else None),
                    "board_vec": b_list[idx_init] if idx_init < len(b_list) else None,
                    "is_preset": False,
                }
            )

        preset_b = get_preset_board_vector(st.get("board_color") or "")
        if preset_b is not None:
            b_list.append(preset_b)
            snapshots.append(
                {
                    "ts": None,
                    "cloth_vec": c_list[0] if c_list else None,
                    "board_vec": preset_b,
                    "is_preset": True,
                }
            )

        student_bank[sid] = {
            "id": sid,
            "name": st["name"],
            "class_id": st["class_id"],
            "is_staff": bool(st.get("is_staff")) or bool(infer_is_staff_by_name(st["name"])),
            "board_color": st.get("board_color") or "",
            "face_vecs": f_list,
            "cloth_vecs": c_list,
            "board_vecs": b_list,
            "reid_vecs": r_list,
            "snapshots": snapshots,
            "learned_boards_to_persist": [],
            "timestamps": [],
        }

    # 从摄影师已手动标注的照片中提取【带精确拍摄时间戳】的装备快照（中途换板后只需确认1张，该时段新板色立即生效！）
    photo_manual_student_counts: dict[int, list[int]] = {}
    for r in manual_tags:
        pid = int(r["photo_id"])
        sid = int(r["student_id"])
        photo_manual_student_counts.setdefault(pid, []).append(sid)
        if sid in student_bank and r["capture_ts"]:
            student_bank[sid]["timestamps"].append(float(r["capture_ts"]))

    for pid, sids in photo_manual_student_counts.items():
        if len(sids) == 1 and pid in photos_by_id:
            sid = sids[0]
            p_obj = photos_by_id[pid]
            if sid in student_bank and len(student_bank[sid]["snapshots"]) < 24:
                res_m = analyze_single_photo(p_obj)
                b_arr = np.array(res_m["board_vec"], dtype=np.float32) if res_m["board_vec"] else None
                c_arr = np.array(res_m["cloth_vec"], dtype=np.float32) if res_m["cloth_vec"] else None
                if b_arr is not None:
                    student_bank[sid]["board_vecs"].append(b_arr)
                if c_arr is not None and len(student_bank[sid]["cloth_vecs"]) < 14:
                    student_bank[sid]["cloth_vecs"].append(c_arr)
                if b_arr is not None or c_arr is not None:
                    student_bank[sid]["snapshots"].append(
                        {
                            "ts": float(p_obj["capture_ts"]),
                            "cloth_vec": c_arr,
                            "board_vec": b_arr,
                            "is_preset": False,
                        }
                    )

    if not any(
        info["face_vecs"] or info["board_vecs"] or info["cloth_vecs"] for info in student_bank.values()
    ):
        raise ValueError("已创建的学员尚未绑定任何照片特征或冲浪板颜色，请先绑定代表照或设置板色！")

    # 按当前激活的模型档位自适应设置人脸相似度阈值（128维 SFace vs 512维 AuraFace）
    active_mprof = get_active_model_profile()
    face_high_th = float(active_mprof["face_high_thresh"])
    face_low_th = float(active_mprof["face_low_thresh"])
    weak_face_th = float(active_mprof["weak_face_thresh"])

    def match_face_vec(vec: np.ndarray) -> tuple[int | None, float]:
        best_sid: int | None = None
        best_score = -1.0
        for sid, info in student_bank.items():
            if not info["face_vecs"]:
                continue
            sc = max(cosine_sim(vec, pv) for pv in info["face_vecs"])
            if sc > best_score:
                best_score = sc
                best_sid = sid
        return best_sid, best_score

    bursts: dict[int, list[dict[str, Any]]] = {}
    for p in photos:
        bursts.setdefault(int(p["burst_id"]), []).append(p)

    total_bursts = len(bursts)
    unmatched_bursts: list[tuple[int, list[dict[str, Any]], list[dict[str, Any]]]] = []

    face_direct_cnt = 0
    burst_prop_cnt = 0
    board_cloth_match_cnt = 0
    ai_inferred_frames = 0
    has_paying_students_global = any(not inf["is_staff"] for inf in student_bank.values())

    # ============ 阶段一：连拍抽帧人脸识别 + 自动跨帧学习冲浪板颜色 ============
    for b_idx, (bid, b_photos) in enumerate(bursts.items(), start=1):
        if progress_cb and (b_idx % 3 == 0 or b_idx == total_bursts):
            progress_cb(
                b_idx,
                total_bursts,
                f"阶段 1/2：连拍抽帧人脸识别与自动学板色 ({b_idx}/{total_bursts} 组)...",
            )

        n = len(b_photos)
        if not fast_burst_mode or n <= 8:
            inspect_indices = list(range(n))
        else:
            key_set = set(_select_keyframe_indices(n, limit=max(8, (n + 1) // 2)))
            # 已提取过特征缓存的帧零耗时，全部纳入检查，绝不漏掉连拍中间露正脸的关键帧
            for i_cached, p_cached in enumerate(b_photos):
                if p_cached.get("ai_processed"):
                    key_set.add(i_cached)
            inspect_indices = sorted(key_set)

        burst_high_students: dict[int, float] = {}
        burst_low_students: dict[int, float] = {}
        frame_direct_matches: dict[int, dict[int, float]] = {}
        analyzed_cache: dict[int, dict[str, Any]] = {}

        def extract_foreground_view(res_obj: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            """
            长焦前景主摄过滤（防海面远处坐板路人抢标签）：
            当画面存在明显前景主冲浪者时，面积不足最大人物框 15% 的极小远景人物（及落在该极小人物框内的远景小脸）视为背景路人剔除。
            """
            all_persons = [o for o in (res_obj.get("objects") or []) if o.get("type") == "person" and o.get("bbox_norm")]
            all_faces = list(res_obj.get("faces") or [])
            if len(all_persons) <= 1:
                return all_persons, all_faces

            p_areas = [float(p["bbox_norm"][2]) * float(p["bbox_norm"][3]) for p in all_persons]
            max_pa = max(p_areas) if p_areas else 0.0
            if max_pa <= 0:
                return all_persons, all_faces

            fg_persons: list[dict[str, Any]] = []
            tiny_bg_persons: list[dict[str, Any]] = []
            for p_box, pa in zip(all_persons, p_areas):
                if pa >= 0.15 * max_pa:
                    fg_persons.append(p_box)
                else:
                    tiny_bg_persons.append(p_box)

            if not tiny_bg_persons or not all_faces:
                return fg_persons, all_faces

            def face_in_person(f_obj: dict[str, Any], p_obj: dict[str, Any]) -> bool:
                fn = f_obj.get("bbox_norm")
                pn = p_obj.get("bbox_norm")
                if not fn or not pn:
                    return False
                fcx = float(fn[0]) + 0.5 * float(fn[2])
                fcy = float(fn[1]) + 0.5 * float(fn[3])
                px, py, pw, ph = float(pn[0]), float(pn[1]), float(pn[2]), float(pn[3])
                return (px - 0.30 * pw <= fcx <= px + 1.30 * pw) and (py - 0.30 * ph <= fcy <= py + 1.05 * ph)

            fg_faces: list[dict[str, Any]] = []
            for f_obj in all_faces:
                in_fg = any(face_in_person(f_obj, fp) for fp in fg_persons)
                in_tiny_bg = any(face_in_person(f_obj, bp) for bp in tiny_bg_persons)
                if in_tiny_bg and not in_fg:
                    continue
                fg_faces.append(f_obj)
            return fg_persons, fg_faces

        def get_frame_person_cap(res_obj: dict[str, Any]) -> int:
            """严格按过滤远景路人后的【前景人数/前景人脸数】限制单张照片最多归属人数（绝不把多块冲浪板或远处小黑点当成合照主角！）。"""
            fg_p, fg_f = extract_foreground_view(res_obj)
            return max(1, len(fg_p), len(fg_f))

        def run_on_indices(indices: list[int]) -> None:
            nonlocal ai_inferred_frames, face_direct_cnt
            for idx in indices:
                if idx in analyzed_cache:
                    continue
                p = b_photos[idx]
                pid_cur = int(p["id"])
                was_cached = bool(p.get("ai_processed"))
                res = analyze_single_photo(p)
                if not was_cached:
                    ai_inferred_frames += 1
                analyzed_cache[idx] = res
                frame_direct_matches.setdefault(idx, {})

                # 已被人工确认/绑定的照片绝不再叠加新的 AI 识别标签（杜绝“人工1个 + AI又塞1个”变成2个人）！
                if pid_cur in manual_photo_ids:
                    for m_sid in photo_manual_student_counts.get(pid_cur, []):
                        if m_sid in student_bank:
                            burst_high_students[m_sid] = max(burst_high_students.get(m_sid, 0.0), 1.0)
                            frame_direct_matches[idx][m_sid] = 1.0
                    continue

                _, fg_faces_here = extract_foreground_view(res)
                person_cap_here = get_frame_person_cap(res)
                scored_faces_here: list[tuple[float, int, dict[str, Any], float]] = []
                for f in fg_faces_here:
                    f_vec = np.array(f["vec"], dtype=np.float32)
                    sid, sim = match_face_vec(f_vec)
                    fn = f.get("bbox_norm") or [0, 0, 0.05, 0.05]
                    f_area = float(fn[2]) * float(fn[3])
                    if sid is not None and sim >= face_low_th:
                        scored_faces_here.append((sim, sid, f, f_area))
                # 付费学员优先于教练/工作人员占用画面标签名额（防止教练推板同框时把唯一名额从学员头上抢走）
                scored_faces_here.sort(
                    key=lambda x: (0 if student_bank[x[1]]["is_staff"] else 1, x[0]),
                    reverse=True,
                )

                primary_high_face_area = max(
                    (fa for sim_v, _, _, fa in scored_faces_here if sim_v >= face_high_th),
                    default=0.0,
                )

                added_sids_here: set[int] = set()
                for sim, sid, f, f_area in scored_faces_here:
                    if sid in added_sids_here or len(added_sids_here) >= person_cap_here:
                        continue
                    # 若前景已有高置信度特写主角，抑制远处面积不足主角人脸 52% 的低置信度模糊小脸误入单人特写
                    if (
                        sim < face_high_th
                        and primary_high_face_area > 0
                        and f_area < 0.52 * primary_high_face_area
                    ):
                        continue
                    added_sids_here.add(sid)
                    if sim >= face_high_th:
                        upsert_photo_tag(
                            session_id=session_id,
                            photo_id=pid_cur,
                            student_id=sid,
                            confidence=round(sim, 3),
                            source="face",
                            needs_review=0,
                        )
                        face_direct_cnt += 1
                        burst_high_students[sid] = max(burst_high_students.get(sid, 0.0), sim)
                        frame_direct_matches[idx][sid] = max(frame_direct_matches[idx].get(sid, 0.0), sim)
                        student_bank[sid]["timestamps"].append(float(p["capture_ts"]))

                        c_arr_learned: np.ndarray | None = None
                        b_arr_learned: np.ndarray | None = None
                        if f.get("cloth_vec"):
                            c_arr_learned = np.array(f["cloth_vec"], dtype=np.float32)
                            if len(student_bank[sid]["cloth_vecs"]) < 14:
                                student_bank[sid]["cloth_vecs"].append(c_arr_learned)
                        b_vec_candidate = f.get("board_vec") or (res["board_vec"] if len(res["faces"]) == 1 else [])
                        if b_vec_candidate:
                            b_arr_learned = np.array(b_vec_candidate, dtype=np.float32)
                            if len(student_bank[sid]["board_vecs"]) < 14:
                                student_bank[sid]["board_vecs"].append(b_arr_learned)
                            if len(student_bank[sid]["learned_boards_to_persist"]) < 4:
                                student_bank[sid]["learned_boards_to_persist"].append(b_vec_candidate)
                        if (c_arr_learned is not None or b_arr_learned is not None) and len(
                            student_bank[sid]["snapshots"]
                        ) < 32:
                            student_bank[sid]["snapshots"].append(
                                {
                                    "ts": float(p["capture_ts"]),
                                    "cloth_vec": c_arr_learned,
                                    "board_vec": b_arr_learned,
                                    "is_preset": False,
                                }
                            )

                    elif sim >= face_low_th:
                        upsert_photo_tag(
                            session_id=session_id,
                            photo_id=pid_cur,
                            student_id=sid,
                            confidence=round(sim, 3),
                            source="face_low",
                            needs_review=1,
                        )
                        face_direct_cnt += 1
                        burst_low_students[sid] = max(burst_low_students.get(sid, 0.0), sim)
                        frame_direct_matches[idx][sid] = max(frame_direct_matches[idx].get(sid, 0.0), sim)

        run_on_indices(inspect_indices)

        if fast_burst_mode and n > 3 and not burst_high_students:
            more_indices = [i for i in _select_keyframe_indices(n, limit=6) if i not in analyzed_cache]
            if more_indices:
                run_on_indices(more_indices)

        # 若一组连拍内检出了 >=2 个不同学员（例如镜头快速平移换人，或部分帧有2人、部分帧只有1人），补测组内其余帧的人数上限，杜绝把单人照判成2个人！
        if len(burst_high_students) >= 2 and n <= 16:
            rem_indices = [i for i in range(n) if i not in analyzed_cache]
            if rem_indices:
                run_on_indices(rem_indices)

        if burst_high_students:
            if len(burst_high_students) == 1:
                only_sid = next(iter(burst_high_students.keys()))
                for c_idx, cached_res in analyzed_cache.items():
                    if cached_res.get("board_vec"):
                        b_arr_sib = np.array(cached_res["board_vec"], dtype=np.float32)
                        if len(student_bank[only_sid]["board_vecs"]) < 14:
                            student_bank[only_sid]["board_vecs"].append(b_arr_sib)
                        if len(student_bank[only_sid]["snapshots"]) < 32:
                            student_bank[only_sid]["snapshots"].append(
                                {
                                    "ts": float(b_photos[c_idx]["capture_ts"]),
                                    "cloth_vec": np.array(cached_res["cloth_vec"], dtype=np.float32)
                                    if cached_res.get("cloth_vec")
                                    else None,
                                    "board_vec": b_arr_sib,
                                    "is_preset": False,
                                }
                            )

            matched_frame_indices = [fi for fi, mp in frame_direct_matches.items() if mp]

            for idx, p in enumerate(b_photos):
                pid = int(p["id"])
                if pid in manual_photo_ids:
                    continue
                direct_on_frame = frame_direct_matches.get(idx, {})
                person_cap = get_frame_person_cap(analyzed_cache[idx]) if idx in analyzed_cache else 1
                # 若本张图已经直接认出的人数达到了画面真实人数上限（例如画面只有1个人，就算旁边飘着2块冲浪板！），绝不再从连拍里硬塞第2个人！
                if len(direct_on_frame) >= person_cap:
                    continue

                # 按真实毫秒级拍摄时间差（而非数组下标）挑出本组最靠近当前帧的已识别帧！
                cur_ts = float(p["capture_ts"])
                if matched_frame_indices:
                    nearest_fi = min(
                        matched_frame_indices,
                        key=lambda fi: (abs(float(b_photos[fi]["capture_ts"]) - cur_ts), abs(fi - idx)),
                    )
                    candidate_pairs = sorted(
                        frame_direct_matches[nearest_fi].items(),
                        key=lambda kv: (0 if student_bank[kv[0]]["is_staff"] else 1, kv[1]),
                        reverse=True,
                    )
                else:
                    candidate_pairs = sorted(
                        burst_high_students.items(),
                        key=lambda kv: (0 if student_bank[kv[0]]["is_staff"] else 1, kv[1]),
                        reverse=True,
                    )

                # 若当前帧为双人/多人同框 (person_cap >= 2) 且最近邻只提供了 1 人，允许本组同波连拍已确认的另一位同框学员补齐第 2 坑位（优先验证当前帧未达标弱人脸是否吻合）
                if person_cap >= 2 and len(burst_high_students) >= 2 and idx in analyzed_cache:
                    existing_cand_sids = {sid_c for sid_c, _ in candidate_pairs}
                    _, fg_faces_cur = extract_foreground_view(analyzed_cache[idx])
                    extra_cands: list[tuple[int, float]] = []
                    for b_sid, b_sc in burst_high_students.items():
                        if b_sid in direct_on_frame or b_sid in existing_cand_sids:
                            continue
                        # 检查当前帧未过阈值的第 2 张前景人脸是否指向该同组学员
                        weak_support = 0.0
                        if student_bank[b_sid]["face_vecs"]:
                            for uf in fg_faces_cur:
                                u_vec = np.array(uf["vec"], dtype=np.float32)
                                w_sim = max(cosine_sim(u_vec, pv) for pv in student_bank[b_sid]["face_vecs"])
                                weak_support = max(weak_support, w_sim)
                        if weak_support >= 0.20:
                            extra_cands.append((b_sid, b_sc * 0.94))
                    extra_cands.sort(key=lambda kv: kv[1], reverse=True)
                    candidate_pairs.extend(extra_cands)

                # 若当前帧为单人照 (person_cap == 1) 但最近邻是双人合照，利用当前帧自身的弱人脸倾向做二选一消歧
                if person_cap == 1 and len(candidate_pairs) >= 2 and idx in analyzed_cache:
                    _, fg_faces_cur = extract_foreground_view(analyzed_cache[idx])
                    if fg_faces_cur:
                        u_vec0 = np.array(fg_faces_cur[0]["vec"], dtype=np.float32)
                        reranked: list[tuple[float, int, float]] = []
                        for c_sid, c_sim in candidate_pairs:
                            w_sim = (
                                max(cosine_sim(u_vec0, pv) for pv in student_bank[c_sid]["face_vecs"])
                                if student_bank[c_sid]["face_vecs"]
                                else 0.0
                            )
                            reranked.append((w_sim, c_sid, c_sim))
                        reranked.sort(key=lambda x: (x[0], x[2]), reverse=True)
                        if reranked[0][0] - reranked[1][0] >= 0.06:
                            candidate_pairs = [(sid_r, sim_r) for _, sid_r, sim_r in reranked]

                slots_left = person_cap - len(direct_on_frame)
                for sid, best_sim in candidate_pairs:
                    if slots_left <= 0:
                        break
                    if sid in direct_on_frame:
                        continue
                    # 教练推板防误传：若本组仅拍到教练推板正脸，绝不把教练标签跨帧硬塞给后面教练已出画的学员单人滑行照
                    if has_paying_students_global and student_bank[sid]["is_staff"]:
                        continue
                    upsert_photo_tag(
                        session_id=session_id,
                        photo_id=pid,
                        student_id=sid,
                        confidence=round(best_sim * 0.96, 3),
                        source="burst_face",
                        needs_review=0,
                    )
                    burst_prop_cnt += 1
                    slots_left -= 1
        elif burst_low_students:
            matched_frame_indices = [fi for fi, mp in frame_direct_matches.items() if mp]
            for idx, p in enumerate(b_photos):
                pid = int(p["id"])
                if pid in manual_photo_ids:
                    continue
                direct_on_frame = frame_direct_matches.get(idx, {})
                person_cap = get_frame_person_cap(analyzed_cache[idx]) if idx in analyzed_cache else 1
                if len(direct_on_frame) >= person_cap:
                    continue
                if matched_frame_indices:
                    nearest_fi = min(matched_frame_indices, key=lambda fi: abs(fi - idx))
                    candidate_pairs = sorted(
                        frame_direct_matches[nearest_fi].items(), key=lambda kv: kv[1], reverse=True
                    )
                else:
                    candidate_pairs = sorted(burst_low_students.items(), key=lambda kv: kv[1], reverse=True)
                slots_left = person_cap - len(direct_on_frame)
                for sid, best_sim in candidate_pairs:
                    if slots_left <= 0:
                        break
                    if sid in direct_on_frame:
                        continue
                    if has_paying_students_global and student_bank[sid]["is_staff"]:
                        continue
                    upsert_photo_tag(
                        session_id=session_id,
                        photo_id=pid,
                        student_id=sid,
                        confidence=round(best_sim * 0.94, 3),
                        source="burst_face_low",
                        needs_review=1,
                    )
                    burst_prop_cnt += 1
                    slots_left -= 1

        # 教练推板起乘连拍捞回：若本组只认出了教练的脸、尚未认出任何付费学员的脸（如前2张教练推板露脸+学员趴板背影，后5张学员单人踩板滑走背影），
        # 将仍有空余名额的帧送入阶段二按【板色 + 防晒服】继续找回该道浪的归属学员！
        has_paying_face_in_burst = any(
            not student_bank[s]["is_staff"] for s in burst_high_students
        ) or any(
            not student_bank[s]["is_staff"] for s in burst_low_students
        )
        if not burst_high_students and not burst_low_students:
            rep_results = [analyzed_cache[i] for i in sorted(analyzed_cache.keys())]
            unmatched_bursts.append((bid, b_photos, rep_results))
        elif has_paying_students_global and not has_paying_face_in_burst:
            open_photos: list[dict[str, Any]] = []
            open_reps: list[dict[str, Any]] = []
            for idx, p in enumerate(b_photos):
                direct_on_frame = frame_direct_matches.get(idx, {})
                person_cap = get_frame_person_cap(analyzed_cache[idx]) if idx in analyzed_cache else 1
                if len(direct_on_frame) < person_cap:
                    open_photos.append(p)
                    if idx in analyzed_cache and not direct_on_frame:
                        open_reps.append(analyzed_cache[idx])
            if open_photos:
                if not open_reps:
                    open_reps = [analyzed_cache[i] for i in sorted(analyzed_cache.keys())]
                unmatched_bursts.append((bid, open_photos, open_reps))

    # 将阶段一自动学到的冲浪板特征写回学员档案，标记为 auto_learned 以便用户可一键清理
    for sid, info in student_bank.items():
        for bv in info["learned_boards_to_persist"]:
            append_student_embeddings(sid, board_vec=bv, ref_source="auto_learned")

    # ============ 阶段二：时序分段板色 + 防晒服/下装 + 中途换板自适应豁免 联合背影匹配 ============
    board_swap_rescued_cnt = 0
    if enable_clothing_fallback and unmatched_bursts:
        student_time_ranges: dict[int, tuple[float, float] | None] = {}
        for sid, info in student_bank.items():
            ts_list = info["timestamps"]
            student_time_ranges[sid] = (min(ts_list), max(ts_list)) if ts_list else None

        def calc_temporal_board_sim(info: dict[str, Any], b_queries: list[np.ndarray], q_ts: float) -> float:
            """
            计算在 q_ts 时刻该学员与当前冲浪板的【时序最近邻板色相似度】：
            - 若学员中途换了板（甚至两人互换了板），距离 q_ts 时间越近的实拍板色快照权重越高；
            - 静态预设板色作为初始温和先验 (系数 0.89)，遇到实拍新板自动让位。
            """
            best_val = 0.0
            for snap in info["snapshots"]:
                bp = snap.get("board_vec")
                if bp is None:
                    continue
                raw_sim = max(cosine_sim(bq, bp) for bq in b_queries)
                snap_ts = snap.get("ts")
                if snap_ts is not None:
                    dt = abs(q_ts - float(snap_ts))
                    # 3分钟内系数 ~0.99，45分钟前换板前旧快照衰减至 ~0.865
                    t_weight = 0.84 + 0.16 * float(np.exp(-dt / SNAPSHOT_TIME_TAU_SEC))
                else:
                    t_weight = 0.89
                best_val = max(best_val, raw_sim * t_weight)
            return best_val

        u_total = len(unmatched_bursts)
        for u_idx, (bid, b_photos, rep_results) in enumerate(unmatched_bursts, start=1):
            if progress_cb and (u_idx % 4 == 0 or u_idx == u_total):
                progress_cb(
                    u_idx,
                    u_total,
                    f"阶段 2/2：时序板色 + 防晒服 + 换板自适应联合识别 ({u_idx}/{u_total} 组)...",
                )

            if all(int(p["id"]) in manual_photo_ids for p in b_photos):
                continue

            board_queries = [np.array(r["board_vec"], dtype=np.float32) for r in rep_results if r.get("board_vec")]
            cloth_queries = [np.array(r["cloth_vec"], dtype=np.float32) for r in rep_results if r.get("cloth_vec")]
            reid_queries = [np.array(r["reid_vec"], dtype=np.float32) for r in rep_results if r.get("reid_vec")]

            # 收集本组未过人脸直认阈值的【多帧弱侧脸/湿发特征】（用于与板色+防晒服做跨模态联合投票捞回！）
            burst_weak_face_vecs: list[np.ndarray] = []
            for r in rep_results:
                for wf in (r.get("faces") or []):
                    if wf.get("vec"):
                        burst_weak_face_vecs.append(np.array(wf["vec"], dtype=np.float32))

            if not board_queries and not cloth_queries and not burst_weak_face_vecs:
                continue

            burst_ts = float(b_photos[len(b_photos) // 2]["capture_ts"])
            candidates_scored: list[tuple[float, int, str]] = []  # (score, student_id, match_mode)
            pure_cloth_ranking: list[tuple[float, int]] = []
            weak_face_ranking: list[tuple[float, int, int, float]] = []  # (eff_f_sim, sid, vote_frames, app_support)

            # 计算多帧平均池化人脸特征（当单组连拍连续多帧拍到同一人湿发侧脸时，均值向量可有效抑制单帧水花噪声）
            pooled_weak_fvec: np.ndarray | None = None
            if len(burst_weak_face_vecs) >= 2:
                pooled_weak_fvec = l2_normalize(np.mean(np.stack(burst_weak_face_vecs, axis=0), axis=0))

            # 逐帧统计哪位学员在弱人脸对比中排名第一，并记录单帧同图最大领先分差（避免跨帧拿噪音帧互减）
            frame_top1_votes: dict[int, int] = {}
            best_same_frame_lead: dict[int, tuple[float, float]] = {}  # sid -> (sim_on_frame, margin_on_frame)
            for wv in burst_weak_face_vecs:
                per_stu_on_frame: list[tuple[float, int]] = []
                for sid_w, info_w in student_bank.items():
                    if not info_w["face_vecs"]:
                        continue
                    sc_w = max(cosine_sim(wv, pv) for pv in info_w["face_vecs"])
                    per_stu_on_frame.append((sc_w, sid_w))
                if not per_stu_on_frame:
                    continue
                per_stu_on_frame.sort(key=lambda x: x[0], reverse=True)
                top1_sc, top1_sid = per_stu_on_frame[0]
                top2_sc = per_stu_on_frame[1][0] if len(per_stu_on_frame) > 1 else 0.0
                lead_here = top1_sc - top2_sc
                if top1_sc > 0.15:
                    frame_top1_votes[top1_sid] = frame_top1_votes.get(top1_sid, 0) + 1
                prev_best = best_same_frame_lead.get(top1_sid)
                if prev_best is None or (top1_sc, lead_here) > prev_best:
                    best_same_frame_lead[top1_sid] = (top1_sc, lead_here)

            has_paying_students = any(not inf["is_staff"] for inf in student_bank.values())
            for sid, info in student_bank.items():
                # 背影/板色/弱侧脸推测阶段仅向付费学员归类，绝不把无正脸冲浪照盲猜给教练
                if has_paying_students and info["is_staff"]:
                    continue
                has_board_proto = any(s.get("board_vec") is not None for s in info["snapshots"])
                has_board_match = bool(board_queries and has_board_proto)
                has_cloth_match = bool(cloth_queries and info["cloth_vecs"])
                has_reid_match = bool(reid_queries and info["reid_vecs"])

                b_sim = calc_temporal_board_sim(info, board_queries, burst_ts) if has_board_match else 0.0
                c_sim_hist = (
                    max(cosine_sim(cq, cp) for cq in cloth_queries for cp in info["cloth_vecs"])
                    if has_cloth_match
                    else 0.0
                )
                r_sim = (
                    max(cosine_sim(rq, rp) for rq in reid_queries for rp in info["reid_vecs"])
                    if has_reid_match
                    else 0.0
                )
                if has_reid_match and has_cloth_match:
                    # OSNet 深度人体特征 (身形/发型/湿衣款式) 与颜色直方图强强融合
                    c_sim = 0.62 * r_sim + 0.38 * c_sim_hist
                elif has_reid_match:
                    c_sim = r_sim
                    has_cloth_match = True
                else:
                    c_sim = c_sim_hist

                if burst_weak_face_vecs and info["face_vecs"]:
                    max_f_sim = max(cosine_sim(wv, pv) for wv in burst_weak_face_vecs for pv in info["face_vecs"])
                    pool_sim = (
                        max(cosine_sim(pooled_weak_fvec, pv) for pv in info["face_vecs"])
                        if pooled_weak_fvec is not None
                        else 0.0
                    )
                    eff_f_sim = max(max_f_sim, pool_sim)
                    weak_face_ranking.append(
                        (eff_f_sim, sid, frame_top1_votes.get(sid, 0), max(b_sim, c_sim))
                    )

                if not has_board_match and not has_cloth_match:
                    continue

                # 课堂活跃时间窗修正（全天多场次跟拍时防止上午黑衣/黄板误抢下午学员背影连拍）
                tr = student_time_ranges.get(sid)
                time_adj = 0.0
                if tr is not None:
                    if tr[0] - 1800 <= burst_ts <= tr[1] + 1800:
                        time_adj = 0.02
                    elif min(abs(burst_ts - tr[0]), abs(burst_ts - tr[1])) > 2.5 * 3600:
                        time_adj = -0.09
                    elif min(abs(burst_ts - tr[0]), abs(burst_ts - tr[1])) > 1.2 * 3600:
                        time_adj = -0.06

                if has_cloth_match:
                    pure_cloth_ranking.append((c_sim + time_adj, sid))

                scene_prof = get_scene_profile(session_scene)
                ew = float(scene_prof["equip_weight"])
                cw = float(scene_prof["cloth_weight"])

                if has_board_match and has_cloth_match and ew > 0:
                    # 通道 A：按场景自适应分配【器械/板色权重 + 服装穿搭权重】
                    fused = ew * b_sim + cw * c_sim + time_adj
                    mode = "burst_board_cloth"
                elif has_board_match and ew > 0:
                    fused = b_sim + time_adj
                    mode = "burst_board"
                else:
                    fused = c_sim * (0.98 if ew == 0 else 0.94) + time_adj
                    mode = "burst_cloth"

                candidates_scored.append((fused, sid, mode))

            chosen_sid: int | None = None
            chosen_sc: float = 0.0
            chosen_mode: str = ""

            if candidates_scored:
                candidates_scored.sort(key=lambda x: x[0], reverse=True)
                best_sc, best_sid, best_mode = candidates_scored[0]
                second_sc = candidates_scored[1][0] if len(candidates_scored) > 1 else 0.0
                margin = best_sc - second_sc

                if best_mode == "burst_board_cloth":
                    if best_sc >= JOINT_BOARD_CLOTH_THRESH and (
                        len(candidates_scored) == 1 or margin >= APPEARANCE_MARGIN_THRESH
                    ):
                        chosen_sid, chosen_sc, chosen_mode = best_sid, best_sc, best_mode
                elif best_mode == "burst_board":
                    if best_sc >= BOARD_TIME_THRESH and (
                        len(candidates_scored) == 1 or margin >= APPEARANCE_MARGIN_THRESH
                    ):
                        chosen_sid, chosen_sc, chosen_mode = best_sid, best_sc, best_mode
                else:
                    if best_sc >= (CLOTH_SWAP_EXEMPT_THRESH * 0.94) and (
                        len(candidates_scored) == 1 or margin >= CLOTH_SWAP_UNIQUE_MARGIN
                    ):
                        chosen_sid, chosen_sc, chosen_mode = best_sid, best_sc, best_mode

            # 通道 B：【中途换板自适应豁免】
            # 若学员中途换了一块新冲浪板（导致板色分拉低未过通道A，或旧板被别人接手），
            # 但他身上的防晒服/冲浪裤特征高度吻合且在全场学员中具有明显唯一性（非同款制服），则绝不因换板而漏判！
            if pure_cloth_ranking:
                pure_cloth_ranking.sort(key=lambda x: x[0], reverse=True)
                top_c_sc, top_c_sid = pure_cloth_ranking[0]
                sec_c_sc = pure_cloth_ranking[1][0] if len(pure_cloth_ranking) > 1 else 0.0
                cloth_margin = top_c_sc - sec_c_sc

                is_cloth_uniquely_dominant = top_c_sc >= CLOTH_SWAP_EXEMPT_THRESH and (
                    len(pure_cloth_ranking) == 1 or cloth_margin >= CLOTH_SWAP_UNIQUE_MARGIN
                )
                # 仅当没有其他学员在当前时段以高置信度(>=0.79)同时满足“板色+衣着”时，启用换板衣着豁免
                if is_cloth_uniquely_dominant and (chosen_sid is None or (chosen_sid != top_c_sid and chosen_sc < 0.79)):
                    chosen_sid = top_c_sid
                    chosen_sc = top_c_sc * 0.94
                    chosen_mode = "burst_cloth_swap"

            # 通道 C：【多帧弱侧脸/湿发 + 板色防晒服 跨模态联合投票捞回】
            # 当同款黑湿衣+绿板导致纯外观无法拉开分差，但大侧脸/湿发特征 (0.295~0.354) 同帧领先第二名 >=0.10 且板色/防晒服吻合或多帧一致投票时，精准联合召回！
            if chosen_sid is None and weak_face_ranking:
                weak_face_ranking.sort(key=lambda x: x[0], reverse=True)
                top_wf_sim, top_wf_sid, top_wf_votes, top_wf_app = weak_face_ranking[0]
                sec_wf_sim = weak_face_ranking[1][0] if len(weak_face_ranking) > 1 else 0.0
                wf_margin = top_wf_sim - sec_wf_sim
                _, same_frame_margin = best_same_frame_lead.get(top_wf_sid, (0.0, 0.0))
                effective_margin = max(wf_margin, same_frame_margin)
                if (
                    top_wf_sim >= weak_face_th
                    and (len(weak_face_ranking) == 1 or effective_margin >= 0.10)
                    and (top_wf_app >= 0.65 or top_wf_votes >= 3)
                ):
                    chosen_sid = top_wf_sid
                    chosen_sc = round(0.5 * top_wf_sim + 0.5 * max(0.70, top_wf_app), 3)
                    chosen_mode = "burst_board_cloth"

            if chosen_sid is not None:
                for p in b_photos:
                    pid = int(p["id"])
                    if pid in manual_photo_ids:
                        continue
                    upsert_photo_tag(
                        session_id=session_id,
                        photo_id=pid,
                        student_id=chosen_sid,
                        confidence=round(min(0.96, chosen_sc), 3),
                        source=chosen_mode,
                        needs_review=1,
                    )
                    board_cloth_match_cnt += 1
                    if chosen_mode == "burst_cloth_swap":
                        board_swap_rescued_cnt += 1

    return {
        "total_photos": len(photos),
        "total_bursts": total_bursts,
        "ai_inferred_frames": ai_inferred_frames,
        "face_direct_matched": face_direct_cnt,
        "burst_propagated": burst_prop_cnt,
        "clothing_fallback_matched": board_cloth_match_cnt,
        "board_cloth_matched": board_cloth_match_cnt,
        "board_swap_rescued": board_swap_rescued_cnt,
    }
