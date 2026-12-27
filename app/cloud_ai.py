"""通用国内外第三方多模态视觉大模型增强识别引擎 (零额外 SDK 依赖，完美兼容 PyInstaller .exe 打包)。

支持协议与平台：
1. 国内直连预设：阿里云百炼(通义千问 Qwen-VL)、火山引擎(豆包视觉 Doubao-Vision)、智谱(GLM-4V)、硅基流动(SiliconFlow)、DeepSeek/兼容中转站
2. 国际主流预设：OpenAI (GPT-4o / GPT-4o-mini)、Google Gemini (原生 REST & OpenAI兼容)、Anthropic Claude (原生 Messages API)、OpenRouter
3. 自定义接口：任意 OpenAI 兼容 Base URL + 自定义模型名 + 可选本地 HTTP/HTTPS 代理 (如 http://127.0.0.1:7890)

核心省流提速设计：
- 自动将本场已建档人物的【高清头像 + 全身冲浪代表照】合成为 1 张《人物特征对照卡》；
- 将待识别连拍代表帧按最多 4 张一组拼成《2x2 编号待测拼图》；
- 每次请求仅传输约 250KB 缩略拼图即可同时推理 4 组冲浪连拍（综合识别五官、发型辫子、帽子、防晒服款式、冲浪板颜色/字母图案及多人同框）。
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageDraw, ImageFont

from app.database import get_conn, upsert_photo_tag
from app.paths import AVATARS_DIR, DATA_DIR, THUMBS_DIR, ensure_runtime_dirs
from app.scenes import get_scene_profile

CLOUD_CONFIG_PATH = DATA_DIR / "cloud_config.json"

PROVIDER_PRESETS: list[dict[str, Any]] = [
    {
        "id": "qwen",
        "name": "🇨🇳 阿里云百炼 · 通义千问视觉 (Qwen-VL)",
        "protocol": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-vl-max",
        "models_hint": ["qwen-vl-max", "qwen-vl-plus", "qwen2.5-vl-72b-instruct"],
        "placeholder_key": "sk-...",
    },
    {
        "id": "doubao",
        "name": "🇨🇳 火山引擎方舟 · 豆包视觉 (Doubao-Vision)",
        "protocol": "openai_compat",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "default_model": "doubao-1-5-vision-pro-32k-250115",
        "models_hint": ["doubao-1-5-vision-pro-32k-250115", "doubao-seed-1-6-250615", "ep-你的推理接入点ID"],
        "placeholder_key": "ARK_API_KEY...",
    },
    {
        "id": "zhipu",
        "name": "🇨🇳 智谱开放平台 · GLM-4V",
        "protocol": "openai_compat",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4v-plus",
        "models_hint": ["glm-4v-plus", "glm-4v-flash"],
        "placeholder_key": "智谱 API Key...",
    },
    {
        "id": "siliconflow",
        "name": "🇨🇳 硅基流动 SiliconFlow (Qwen2.5-VL)",
        "protocol": "openai_compat",
        "base_url": "https://api.siliconflow.cn/v1",
        "default_model": "Qwen/Qwen2.5-VL-72B-Instruct",
        "models_hint": ["Qwen/Qwen2.5-VL-72B-Instruct", "Pro/Qwen/Qwen2.5-VL-7B-Instruct"],
        "placeholder_key": "sk-...",
    },
    {
        "id": "gemini",
        "name": "🌍 Google Gemini 官方 (AI Studio)",
        "protocol": "gemini_native",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-2.5-flash",
        "models_hint": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "placeholder_key": "AIzaSy...",
    },
    {
        "id": "openai",
        "name": "🌍 OpenAI 官方 (GPT-4o / GPT-4o-mini)",
        "protocol": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models_hint": ["gpt-4o-mini", "gpt-4o"],
        "placeholder_key": "sk-proj-...",
    },
    {
        "id": "anthropic",
        "name": "🌍 Anthropic Claude 官方",
        "protocol": "anthropic_native",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-3-5-haiku-latest",
        "models_hint": ["claude-3-5-haiku-latest", "claude-3-7-sonnet-latest"],
        "placeholder_key": "sk-ant-...",
    },
    {
        "id": "openrouter",
        "name": "🌍 OpenRouter 全球模型聚合",
        "protocol": "openai_compat",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "google/gemini-2.5-flash",
        "models_hint": ["google/gemini-2.5-flash", "openai/gpt-4o-mini", "qwen/qwen2.5-vl-72b-instruct"],
        "placeholder_key": "sk-or-v1-...",
    },
    {
        "id": "custom",
        "name": "🔧 自定义接口 (任意国内外中转站 / 本地 Ollama / vLLM)",
        "protocol": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models_hint": [],
        "placeholder_key": "输入 API Key (本地 Ollama 可随便填 ollama)",
    },
]


def load_cloud_config() -> dict[str, Any]:
    """读取本地保存的云端 API 配置（存于 data/ 目录，已由 .gitignore 隔离不上传 GitHub）。"""
    ensure_runtime_dirs()
    default_cfg = {
        "provider": "qwen",
        "protocol": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "api_key": "",
        "model": "qwen-vl-max",
        "proxy": "",
        "concurrency": 2,
        "batch_size": 4,
    }
    if not CLOUD_CONFIG_PATH.exists():
        return default_cfg
    try:
        saved = json.loads(CLOUD_CONFIG_PATH.read_text(encoding="utf-8"))
        default_cfg.update({k: v for k, v in saved.items() if k in default_cfg})
    except Exception:
        pass
    return default_cfg


def save_cloud_config(cfg: dict[str, Any]) -> dict[str, Any]:
    cur = load_cloud_config()
    for key in ("provider", "protocol", "base_url", "model", "proxy"):
        if key in cfg and cfg[key] is not None:
            cur[key] = str(cfg[key]).strip()
    if "api_key" in cfg and cfg["api_key"] is not None:
        raw_key = str(cfg["api_key"]).strip()
        # 若前端传回的是未改动的掩码占位符，则保持原存储的真实 Key 不变
        if "****" not in raw_key:
            cur["api_key"] = raw_key
    if "concurrency" in cfg and cfg["concurrency"] is not None:
        cur["concurrency"] = max(1, min(6, int(cfg["concurrency"])))
    if "batch_size" in cfg and cfg["batch_size"] is not None:
        cur["batch_size"] = max(1, min(4, int(cfg["batch_size"])))

    # 根据预设或 URL 自动修正协议类型
    if cur["provider"] == "gemini" and "openai" not in cur["base_url"].lower():
        cur["protocol"] = "gemini_native"
    elif cur["provider"] == "anthropic":
        cur["protocol"] = "anthropic_native"
    elif not cur.get("protocol"):
        cur["protocol"] = "openai_compat"

    ensure_runtime_dirs()
    CLOUD_CONFIG_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return cur


def mask_api_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return f"{key[:4]}****{key[-4:]}"


def get_public_cloud_config() -> dict[str, Any]:
    cfg = load_cloud_config()
    return {
        **cfg,
        "has_key": bool(cfg.get("api_key")),
        "api_key_masked": mask_api_key(cfg.get("api_key", "")),
        "api_key": mask_api_key(cfg.get("api_key", "")),
        "presets": PROVIDER_PRESETS,
    }


# ==================== 底层通用 HTTP + 代理多协议视觉请求器 ====================


def _build_opener(proxy_url: str = "") -> urllib.request.OpenerDirector:
    if proxy_url:
        proxy_handler = urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        return urllib.request.build_opener(proxy_handler)
    return urllib.request.build_opener()


def _pil_to_jpeg_bytes(img: Image.Image, quality: int = 84) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def call_vision_llm(
    cfg: dict[str, Any],
    prompt_text: str,
    jpeg_images: list[bytes],
    timeout: int = 75,
) -> str:
    """
    统一调用国内外任意多模态视觉 API：
    - openai_compat: 通义千问 / 豆包 / 智谱 / SiliconFlow / OpenAI / OpenRouter / 中转站 / Ollama
    - gemini_native: Google Gemini AI Studio 原生 generateContent 接口
    - anthropic_native: Anthropic Claude 原生 Messages 接口
    """
    api_key = (cfg.get("api_key") or "").strip()
    if not api_key:
        raise ValueError("请先在【⚙️ 云端AI】设置中填写 API Key")

    protocol = (cfg.get("protocol") or "openai_compat").strip()
    base_url = (cfg.get("base_url") or "").strip().rstrip("/")
    model = (cfg.get("model") or "").strip()
    proxy = (cfg.get("proxy") or "").strip()

    if not model:
        raise ValueError("模型名称不能为空")

    opener = _build_opener(proxy)

    if protocol == "gemini_native":
        base = base_url or "https://generativelanguage.googleapis.com/v1beta"
        url = f"{base}/models/{model}:generateContent?key={api_key}"
        parts: list[dict[str, Any]] = [{"text": prompt_text}]
        for jb in jpeg_images:
            parts.append(
                {
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": base64.b64encode(jb).decode("ascii"),
                    }
                }
            )
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1500},
        }
        headers = {"Content-Type": "application/json", "User-Agent": "SurfSnapSorter/1.2"}
        data_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method="POST")
        raw_resp = _send_http(opener, req, timeout)
        candidates = raw_resp.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Gemini 未返回有效内容: {raw_resp}")
        text_parts = candidates[0].get("content", {}).get("parts", [])
        return "\n".join(p.get("text", "") for p in text_parts)

    if protocol == "anthropic_native":
        base = base_url or "https://api.anthropic.com/v1"
        url = base if base.endswith("/messages") else f"{base}/messages"
        content_blocks: list[dict[str, Any]] = []
        for jb in jpeg_images:
            content_blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": base64.b64encode(jb).decode("ascii"),
                    },
                }
            )
        content_blocks.append({"type": "text", "text": prompt_text})
        payload = {
            "model": model,
            "max_tokens": 1500,
            "temperature": 0.1,
            "messages": [{"role": "user", "content": content_blocks}],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "User-Agent": "SurfSnapSorter/1.2",
        }
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        raw_resp = _send_http(opener, req, timeout)
        blocks = raw_resp.get("content") or []
        return "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")

    # 默认通用协议：OpenAI 兼容 /chat/completions
    if not base_url:
        raise ValueError("Base URL 不能为空")
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"

    content_list: list[dict[str, Any]] = [{"type": "text", "text": prompt_text}]
    for jb in jpeg_images:
        b64 = base64.b64encode(jb).decode("ascii")
        content_list.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
            }
        )

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content_list}],
        "temperature": 0.1,
        "max_tokens": 1500,
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "SurfSnapSorter/1.2",
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    raw_resp = _send_http(opener, req, timeout)
    choices = raw_resp.get("choices") or []
    if not choices:
        raise RuntimeError(f"API 未返回 choices: {raw_resp}")
    msg_content = choices[0].get("message", {}).get("content", "")
    if isinstance(msg_content, list):
        return "\n".join(item.get("text", "") for item in msg_content if isinstance(item, dict))
    return str(msg_content)


def _send_http(opener: urllib.request.OpenerDirector, req: urllib.request.Request, timeout: int) -> dict[str, Any]:
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body)
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} 调用错误: {err_body or e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络连接失败（若调用国外官方接口请检查代理配置）: {e.reason}") from e


def test_cloud_connection(override_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """用一张极小的 64x64 纯色测试图实际探测第三方视觉模型连通性。"""
    cfg = load_cloud_config()
    if override_cfg:
        for k, v in override_cfg.items():
            if v is not None and k != "api_key":
                cfg[k] = v
            elif k == "api_key" and v and "****" not in str(v):
                cfg["api_key"] = str(v).strip()

    test_im = Image.new("RGB", (64, 64), (14, 165, 233))
    jb = _pil_to_jpeg_bytes(test_im, quality=75)
    reply = call_vision_llm(
        cfg=cfg,
        prompt_text='连接测试：看到这张蓝色方块图请简短回复 {"ok": true}',
        jpeg_images=[jb],
        timeout=30,
    )
    return {"ok": True, "model": cfg.get("model"), "reply_preview": reply.strip()[:120]}


# ==================== 冲浪人物档案对照拼图 & 待测 2x2 连拍拼图生成 ====================


def _load_cjk_font(size: int = 16) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    font_candidates: tuple[str, ...] = ()
    if os.name == "nt":
        font_candidates = (
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
        )
    elif os.uname().sysname == "Darwin" if hasattr(os, "uname") else False:
        font_candidates = (
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
        )
    else:
        font_candidates = (
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        )
    for font_path in font_candidates:
        if os.path.exists(font_path):
            try:
                return ImageFont.truetype(font_path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _fit_crop(im: Image.Image, target_w: int, target_h: int) -> Image.Image:
    if im.mode != "RGB":
        im = im.convert("RGB")
    src_ratio = im.width / max(1, im.height)
    dst_ratio = target_w / max(1, target_h)
    if src_ratio > dst_ratio:
        new_h = target_h
        new_w = max(target_w, int(round(new_h * src_ratio)))
    else:
        new_w = target_w
        new_h = max(target_h, int(round(new_w / max(0.01, src_ratio))))
    resized = im.resize((new_w, new_h), Image.Resampling.BILINEAR)
    left = (new_w - target_w) // 2
    top = (new_h - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def _fit_contain(im: Image.Image, target_w: int, target_h: int, bg: tuple[int, int, int] = (15, 23, 42)) -> Image.Image:
    if im.mode != "RGB":
        im = im.convert("RGB")
    copy_im = im.copy()
    copy_im.thumbnail((target_w, target_h), Image.Resampling.BILINEAR)
    canvas = Image.new("RGB", (target_w, target_h), bg)
    ox = (target_w - copy_im.width) // 2
    oy = (target_h - copy_im.height) // 2
    canvas.paste(copy_im, (ox, oy))
    return canvas


def build_roster_reference_sheet(students_info: list[dict[str, Any]]) -> bytes:
    """
    将本场所有已知学员/教练合成为 1 张高清《人物特征对照卡》：
    每格同时展示【高清脸部特写】+【全身冲浪/衣着板色代表照】+ 醒目编号 [ID: X] 姓名。
    """
    cols = 2 if len(students_info) <= 8 else 3
    rows = (len(students_info) + cols - 1) // cols
    cell_w, cell_h = 460, 230
    sheet = Image.new("RGB", (cols * cell_w, max(1, rows) * cell_h), (11, 17, 32))
    draw = ImageDraw.Draw(sheet)
    font_title = _load_cjk_font(18)
    font_sub = _load_cjk_font(13)

    for idx, st in enumerate(students_info):
        r, c = divmod(idx, cols)
        x0, y0 = c * cell_w, r * cell_h
        draw.rectangle([x0 + 4, y0 + 4, x0 + cell_w - 5, y0 + cell_h - 5], fill=(30, 41, 59), outline=(56, 189, 248), width=2)
        draw.rectangle([x0 + 5, y0 + 5, x0 + cell_w - 6, y0 + 36], fill=(14, 116, 144))

        header_txt = f"[ID: {st['id']}] {st['name']}"
        if st.get("board_color"):
            header_txt += f" ({st['board_color']})"
        draw.text((x0 + 12, y0 + 8), header_txt, fill=(255, 255, 255), font=font_title)

        # 左侧贴大头贴 (155x180)
        av_p = st.get("avatar_abs")
        if av_p and Path(av_p).exists():
            try:
                with Image.open(av_p) as av_im:
                    sheet.paste(_fit_crop(av_im, 155, 180), (x0 + 10, y0 + 42))
            except Exception:
                pass
        else:
            draw.text((x0 + 35, y0 + 120), "无头像特写", fill=(148, 163, 184), font=font_sub)

        # 右侧贴全身/冲浪板代表照 (275x180)
        ref_p = st.get("best_thumb_abs")
        if ref_p and Path(ref_p).exists():
            try:
                with Image.open(ref_p) as ref_im:
                    sheet.paste(_fit_contain(ref_im, 275, 180), (x0 + 174, y0 + 42))
            except Exception:
                pass

    return _pil_to_jpeg_bytes(sheet, quality=85)


def build_query_batch_grid(batch_items: list[dict[str, Any]]) -> bytes:
    """将 1~4 张待识别的连拍代表图拼成带醒目编号 [PHOTO_ID: xxx] 的高清网格图。"""
    n = len(batch_items)
    if n == 1:
        cols, rows = 1, 1
        cell_w, cell_h = 760, 540
    elif n == 2:
        cols, rows = 2, 1
        cell_w, cell_h = 540, 420
    else:
        cols, rows = 2, 2
        cell_w, cell_h = 540, 390

    grid = Image.new("RGB", (cols * cell_w, rows * cell_h), (9, 13, 22))
    draw = ImageDraw.Draw(grid)
    font_label = _load_cjk_font(18)

    for idx, item in enumerate(batch_items):
        r, c = divmod(idx, cols)
        x0, y0 = c * cell_w, r * cell_h
        draw.rectangle([x0 + 3, y0 + 3, x0 + cell_w - 4, y0 + cell_h - 4], outline=(245, 158, 11), width=2)

        thumb_p = THUMBS_DIR / item["thumb_path"]
        if thumb_p.exists():
            try:
                with Image.open(thumb_p) as im:
                    grid.paste(_fit_contain(im, cell_w - 10, cell_h - 42), (x0 + 5, y0 + 36))
            except Exception:
                pass

        draw.rectangle([x0 + 4, y0 + 4, x0 + cell_w - 5, y0 + 34], fill=(15, 23, 42))
        time_part = item["capture_str"][11:19] if len(item.get("capture_str", "")) >= 19 else ""
        draw.text(
            (x0 + 10, y0 + 6),
            f"待测图 [PHOTO_ID: {item['id']}] (时间 {time_part})",
            fill=(253, 224, 71),
            font=font_label,
        )

    return _pil_to_jpeg_bytes(grid, quality=85)


def _extract_json_from_llm_text(text: str) -> dict[str, Any]:
    """容错解析大模型返回的 JSON（自动剥离 ```json 代码块与前后解释文字）。"""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", cleaned, re.IGNORECASE)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


# ==================== 混合双引擎：云端多模态视觉增强识别主流程 ====================


def run_cloud_vision_enhance(
    session_id: int,
    scope: str = "uncertain_only",  # 'uncertain_only' (仅未归类+待核对) | 'all_auto' (全卡非人工锁定连拍)
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """
    调用配置的第三方多模态视觉大模型增强识别：
    1. 组装《本场人物特征对照卡》（含脸部、发型、帽子、防晒服、冲浪板参照）；
    2. 筛选待精修的冲浪连拍组代表帧（每组挑最清晰的中间帧）；
    3. 4 图一拼并发请求视觉大模型，精确识别单人背影/侧脸/换板及多人同框，并传播至同组连拍！
    """
    cfg = load_cloud_config()
    if not (cfg.get("api_key") or "").strip():
        raise ValueError("尚未配置云端 API Key，请先点击顶部【⚙️ 云端AI】填写并保存 API Key！")

    with get_conn() as conn:
        sess_row = conn.execute("SELECT scene_type FROM sessions WHERE id = ?", (session_id,)).fetchone()
        scene_prof = get_scene_profile(sess_row["scene_type"] if sess_row else "surf")
        students_raw = [
            dict(r) for r in conn.execute("SELECT * FROM students WHERE session_id = ? ORDER BY id ASC", (session_id,)).fetchall()
        ]
        if not students_raw:
            raise ValueError("当前批次还没有人物档案，请先点选定妆照建档或运行一次【✨ 自动发现人物】后再用云端精修！")

        photos_raw = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM photos WHERE session_id = ? ORDER BY burst_id ASC, burst_index ASC",
                (session_id,),
            ).fetchall()
        ]
        tags_raw = [
            dict(r) for r in conn.execute("SELECT * FROM photo_tags WHERE session_id = ?", (session_id,)).fetchall()
        ]

    tags_by_photo: dict[int, list[dict[str, Any]]] = {}
    best_photo_for_student: dict[int, tuple[int, float, str]] = {}
    prio_map = {"manual": 5, "face": 4, "cloud_ai": 4, "burst_manual": 3, "burst_face": 2}

    photos_by_id = {int(p["id"]): p for p in photos_raw}
    for t in tags_raw:
        pid = int(t["photo_id"])
        sid = int(t["student_id"])
        tags_by_photo.setdefault(pid, []).append(t)
        if pid in photos_by_id:
            pr = prio_map.get(t["source"], 1)
            conf = float(t["confidence"])
            prev = best_photo_for_student.get(sid)
            if prev is None or (pr, conf) > (prev[0], prev[1]):
                best_photo_for_student[sid] = (pr, conf, photos_by_id[pid]["thumb_path"])

    valid_student_ids: set[int] = set()
    roster_items: list[dict[str, Any]] = []
    roster_text_lines: list[str] = []

    for s in students_raw:
        sid = int(s["id"])
        valid_student_ids.add(sid)
        av_abs = str(AVATARS_DIR / s["avatar_path"]) if s.get("avatar_path") else ""
        best_th = best_photo_for_student.get(sid)
        best_th_abs = str(THUMBS_DIR / best_th[2]) if best_th else ""
        roster_items.append(
            {
                "id": sid,
                "name": s["name"],
                "board_color": s.get("board_color") or "",
                "note": s.get("note") or "",
                "avatar_abs": av_abs,
                "best_thumb_abs": best_th_abs,
            }
        )
        desc_extra = " ".join(filter(None, [s.get("board_color"), s.get("note")]))
        roster_text_lines.append(f"- ID={sid}: 姓名「{s['name']}」" + (f" (备注: {desc_extra})" if desc_extra else ""))

    if progress_cb:
        progress_cb(1, 100, "正在生成本场人物特征对照拼图卡...")
    roster_jpeg = build_roster_reference_sheet(roster_items)

    # 按连拍组筛选需要发往云端增强识别的代表帧
    bursts: dict[int, list[dict[str, Any]]] = {}
    for p in photos_raw:
        bursts.setdefault(int(p["burst_id"]), []).append(p)

    query_representatives: list[dict[str, Any]] = []
    burst_siblings_map: dict[int, list[dict[str, Any]]] = {}

    for bid, b_photos in bursts.items():
        # 检查该组是否已经全部被人工手动确认锁定
        all_manual = all(
            any(t["source"] in ("manual", "burst_manual") for t in tags_by_photo.get(int(p["id"]), []))
            for p in b_photos
        )
        if all_manual:
            continue

        if scope == "uncertain_only":
            # 仅挑选存在“未归类”或“待核对 (needs_review=1)”照片的疑难连拍组！
            needs_cloud = any(
                (not tags_by_photo.get(int(p["id"])))
                or any(int(t["needs_review"]) == 1 for t in tags_by_photo.get(int(p["id"]), []))
                for p in b_photos
            )
            if not needs_cloud:
                continue

        # 挑本组连拍中段最稳定的 1 张代表帧送测
        rep = b_photos[len(b_photos) // 2]
        query_representatives.append(rep)
        burst_siblings_map[int(rep["id"])] = b_photos

    if not query_representatives:
        return {
            "batches_called": 0,
            "queries_sent": 0,
            "photos_updated": 0,
            "message": "当前没有需要精修的疑难/未归类照片（如需全盘重算可切换为“全卡深度识别”模式）",
        }

    batch_size = max(1, min(4, int(cfg.get("batch_size", 4))))
    batches = [
        query_representatives[i : i + batch_size]
        for i in range(0, len(query_representatives), batch_size)
    ]

    roster_str = "\n".join(roster_text_lines)

    def process_one_batch(batch: list[dict[str, Any]]) -> list[dict[str, Any]]:
        query_jpeg = build_query_batch_grid(batch)
        expected_ids = [int(x["id"]) for x in batch]
        prompt = (
            f"你是一位专业的【{scene_prof['short_title']}】动态抓拍摄影分拣专家。\n"
            f"【图1】是本场活动的已建档人物档案对照卡，每位人物都有唯一的数字 ID、脸部特写及全身穿搭/装备参照照：\n"
            f"{roster_str}\n\n"
            f"【图2】是待识别的 {len(batch)} 张实拍抓拍拼图，每张图顶部标有 [PHOTO_ID: 数字]，包含：{expected_ids}。\n"
            f"请重点结合本场景视觉线索仔细比对图1每位人物：{scene_prof['cloud_cue_hint']}。\n"
            "【重要规则】：\n"
            "1. 仔细看清每张待测图里实际出现了几位主摄人物：若画面只有 1 位主摄人物（忽略远处无关背景虚影或空置器械），student_ids 最多只能填 1 个 ID！只有画面中真实同框互动出现多位档案人物时，才填入多个 ID。\n"
            "2. 若某张图完全无法辨认（如纯空景或极度模糊无法匹配任何人），student_ids 填空数组 []。\n"
            "3. 请严格只输出如下 JSON 格式（不要输出任何其他多余文字）：\n"
            '{"results": [{"photo_id": 123, "student_ids": [8], "confidence": 0.90}]}'
        )
        reply_txt = call_vision_llm(cfg=cfg, prompt_text=prompt, jpeg_images=[roster_jpeg, query_jpeg])
        parsed = _extract_json_from_llm_text(reply_txt)
        return parsed.get("results") or []

    total_batches = len(batches)
    concurrency = max(1, min(4, int(cfg.get("concurrency", 2))))
    all_llm_results: dict[int, dict[str, Any]] = {}
    done_batches = 0
    errors_log: list[str] = []

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        fut_map = {pool.submit(process_one_batch, b): b for b in batches}
        for fut in as_completed(fut_map):
            done_batches += 1
            if progress_cb:
                progress_cb(
                    done_batches,
                    total_batches,
                    f"☁️ 云端视觉大模型 ({cfg.get('model')}) 正在精修冲浪照片 ({done_batches}/{total_batches} 批)...",
                )
            try:
                items = fut.result()
                for it in items:
                    pid = int(it.get("photo_id", 0))
                    if pid in burst_siblings_map:
                        all_llm_results[pid] = it
            except Exception as exc:
                errors_log.append(str(exc))

    if not all_llm_results and errors_log:
        raise RuntimeError(f"云端 API 调用失败：{errors_log[0]}")

    # 将识别结果写回数据库并智能同步至同组连拍（严格遵守人工锁定保护与单图人数上限）
    photos_updated = 0
    for rep_pid, item in all_llm_results.items():
        raw_sids = item.get("student_ids") or []
        matched_sids = [int(x) for x in raw_sids if int(x) in valid_student_ids]
        if not matched_sids:
            continue
        conf = float(item.get("confidence", 0.85))
        needs_rev = 0 if conf >= 0.85 else 1
        src_tag = "cloud_ai" if conf >= 0.85 else "cloud_ai_low"

        b_photos = burst_siblings_map.get(rep_pid, [])
        for p in b_photos:
            pid = int(p["id"])
            existing_tags = tags_by_photo.get(pid, [])
            # 绝不覆盖用户手动确认过的照片
            if any(t["source"] in ("manual", "burst_manual") for t in existing_tags):
                continue
            if scope == "uncertain_only" and existing_tags and all(int(t["needs_review"]) == 0 for t in existing_tags):
                continue

            # 若该帧之前跑过本地 YOLO 已知只有 1 个人，则最多写入置信度第 1 的人物，杜绝单人挂双标
            objs = json.loads(p.get("objects_json") or "[]")
            faces = json.loads(p.get("faces_json") or "[]")
            if p.get("ai_processed"):
                person_cap = max(1, sum(1 for o in objs if o.get("type") == "person"), len(faces))
            else:
                person_cap = len(matched_sids)

            sids_for_this_frame = matched_sids[:person_cap]
            with get_conn() as conn:
                conn.execute("DELETE FROM photo_tags WHERE photo_id = ? AND source NOT IN ('manual', 'burst_manual')", (pid,))
            for sid in sids_for_this_frame:
                upsert_photo_tag(
                    session_id=session_id,
                    photo_id=pid,
                    student_id=sid,
                    confidence=round(min(0.99, max(0.5, conf)), 3),
                    source=src_tag,
                    needs_review=needs_rev,
                )
            photos_updated += 1

    return {
        "batches_called": total_batches,
        "queries_sent": len(query_representatives),
        "photos_updated": photos_updated,
        "errors_count": len(errors_log),
        "first_error": errors_log[0] if errors_log else "",
    }
