"""商业化用户认证、微信公众号动态验证码登录、兑换码(CDKey)核销与海边离线授权缓存服务。

架构特性：
1. 双模无缝引擎：
   - 生产模式 (`supabase`)：零第三方臃肿 SDK 依赖，纯标准库 HTTPS 调用 Supabase PostgreSQL `SECURITY DEFINER` RPC，
     客户端仅需公开的 `SUPABASE_URL` + `SUPABASE_ANON_KEY`，核心核销逻辑在云端数据库行锁事务内完成，反编译亦无法伪造。
   - 本地沙盒模式 (`local_sandbox`)：尚未配置 Supabase 密钥时自动启用同构 SQLite 沙盒，作者可在本地 100% 模拟
     “公众号发『登录』拿6位码 -> 登录绑设备 -> /admin 批量产卡 -> 输入卡密充值 -> 导出放行/拦截”完整商业闭环。
2. 海边弱网/断网 7 天离线签名凭证：
   - 登录或兑卡成功后，在本地生成绑定当前电脑硬件指纹 (`machine_id`) 的 HMAC 签名凭证 + 单调时钟防回调校验；
   - 冲浪店/海滩无 Wi-Fi 时，7 天离线宽限期内依然可顺畅导出原片。
3. 先爽后付 (Freemium) 权限边界：
   - 导卡、本地 AI 聚类与四重信号分拣 100% 免费开放体验；
   - 未激活会员每台设备赠送 `FREE_TRIAL_EXPORT_PHOTOS` (默认 20 张) 免费原片导出试用额度，超出后拦截并引导兑卡激活。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from typing import Any

from app.database import get_conn
from app.paths import APP_ROOT, BUNDLE_DIR, DATA_DIR, ensure_runtime_dirs

FREE_TRIAL_EXPORT_PHOTOS = 20
OFFLINE_GRACE_SEC = 7 * 86400  # 海边断网最长 7 天离线宽限期
LOGIN_CODE_TTL_SEC = 300  # 公众号 6 位动态登录码 5 分钟有效
MAX_FAIL_ATTEMPTS = 5
LOCKOUT_SEC = 900  # 连续输错 5 次锁定 15 分钟

# 剔除易混淆字符 0/O/1/I/L 后的 32 进制卡密字符集
CDKEY_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"

AUTH_BACKEND_CFG_PATH = DATA_DIR / "auth_backend_config.json"
BUNDLED_PUBLIC_AUTH_CFG_PATH = BUNDLE_DIR / "static" / "public_auth_config.json"
LOCAL_LICENSE_CACHE_PATH = DATA_DIR / "auth_license_cache.json"

_LOCAL_SIGN_SALT = b"SurfSnapSorter_OfflineLicense_v1_2026_Salt"


# ==================== 1. 硬件机器指纹（免管理员权限、无黑框闪烁） ====================


def get_machine_info() -> dict[str, str]:
    """跨平台读取稳定设备硬件码：
    - Windows：读取注册表 MachineGuid（免管理员权限、无黑框闪烁）；
    - macOS：读取 IOPlatformUUID（避免切换 Wi-Fi/网口导致 MAC 地址变化）；
    - 其他系统：回退 uuid.getnode() + 主机名。
    """
    raw_guid = ""
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
            ) as key:
                val, _ = winreg.QueryValueEx(key, "MachineGuid")
                raw_guid = str(val or "").strip()
        except Exception:
            raw_guid = ""
    elif platform.system() == "Darwin":
        try:
            import re
            import subprocess

            out = subprocess.check_output(
                ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
            m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
            if m:
                raw_guid = m.group(1).strip()
        except Exception:
            raw_guid = ""

    if not raw_guid:
        raw_guid = f"{uuid.getnode()}-{platform.node()}-{platform.machine()}"

    digest = hashlib.sha256(f"SurfSnapMachine::{raw_guid}".encode("utf-8")).hexdigest().upper()[:14]
    machine_id = f"SN-{digest[:4]}-{digest[4:9]}-{digest[9:14]}"
    host = socket.gethostname() or platform.node() or ("Mac" if platform.system() == "Darwin" else "Windows-PC")
    os_label = "macOS" if platform.system() == "Darwin" else platform.system()
    device_name = f"{host} ({os_label} {platform.release()})"
    return {"machine_id": machine_id, "device_name": device_name}


# ==================== 2. 后端连接配置（Supabase 云端 vs 本地沙盒） ====================


def _clean_supabase_base_url(raw_url: str) -> str:
    u = str(raw_url or "").strip().rstrip("/")
    if u.endswith("/rest/v1"):
        u = u[: -len("/rest/v1")].rstrip("/")
    return u


def load_auth_backend_config() -> dict[str, Any]:
    """加载认证后端配置（优先级：环境变量 > data/auth_backend_config.json > 打包内置 public_auth_config.json）。"""
    ensure_runtime_dirs()
    cfg: dict[str, Any] = {
        "supabase_url": "",
        "supabase_anon_key": "",
        "wechat_mp_name": "冲浪分片助手公众号",
        "wechat_qr_image_url": "",
        "wechat_reply_keyword": "登录",
        "free_trial_export_limit": FREE_TRIAL_EXPORT_PHOTOS,
        "purchase_tip": "可前往淘宝 / 闲鱼 / 联系公众号客服获取会员兑换码",
    }

    for path in (BUNDLED_PUBLIC_AUTH_CFG_PATH, AUTH_BACKEND_CFG_PATH):
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg.update({k: v for k, v in loaded.items() if v is not None})
            except Exception:
                pass

    if os.environ.get("SURF_SUPABASE_URL"):
        cfg["supabase_url"] = os.environ["SURF_SUPABASE_URL"].strip()
    if os.environ.get("SURF_SUPABASE_ANON_KEY"):
        cfg["supabase_anon_key"] = os.environ["SURF_SUPABASE_ANON_KEY"].strip()

    cfg["supabase_url"] = _clean_supabase_base_url(cfg.get("supabase_url") or "")
    cfg["supabase_anon_key"] = str(cfg.get("supabase_anon_key") or "").strip()
    cfg["mode"] = "supabase" if (cfg["supabase_url"] and cfg["supabase_anon_key"]) else "local_sandbox"
    return cfg


def save_auth_backend_config(new_cfg: dict[str, Any], bundle_for_exe: bool = False) -> dict[str, Any]:
    """保存 Supabase 连接与公众号展示配置；可选同步写入 static/public_auth_config.json 以便随 PyInstaller 打包进 .exe。"""
    cur = load_auth_backend_config()
    allowed_keys = (
        "supabase_url",
        "supabase_anon_key",
        "wechat_mp_name",
        "wechat_qr_image_url",
        "wechat_reply_keyword",
        "free_trial_export_limit",
        "purchase_tip",
    )
    for k in allowed_keys:
        if k in new_cfg and new_cfg[k] is not None:
            cur[k] = new_cfg[k]

    cur["supabase_url"] = _clean_supabase_base_url(cur.get("supabase_url") or "")
    cur["supabase_anon_key"] = str(cur.get("supabase_anon_key") or "").strip()
    cur.pop("mode", None)

    ensure_runtime_dirs()
    AUTH_BACKEND_CFG_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")

    if bundle_for_exe:
        target_public = APP_ROOT / "static" / "public_auth_config.json"
        target_public.parent.mkdir(parents=True, exist_ok=True)
        target_public.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")

    return load_auth_backend_config()


# ==================== 3. 本地防篡改离线签名票据与试用额度缓存 ====================


def _sign_cache_payload(payload: dict[str, Any]) -> str:
    m_info = get_machine_info()
    canonical = json.dumps(
        {
            "m": m_info["machine_id"],
            "token": payload.get("session_token", ""),
            "uid": payload.get("user_id", ""),
            "nick": payload.get("nickname", ""),
            "vip_exp": float(payload.get("vip_expire_at") or 0.0),
            "credits": int(payload.get("ai_credits") or 0),
            "trial_used": int(payload.get("trial_exports_used") or 0),
            "synced_at": float(payload.get("last_online_sync_at") or 0.0),
            "max_wall": float(payload.get("max_seen_wall_ts") or 0.0),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hmac.new(_LOCAL_SIGN_SALT, canonical, hashlib.sha256).hexdigest()


def _load_local_cache() -> dict[str, Any]:
    ensure_runtime_dirs()
    default_cache: dict[str, Any] = {
        "session_token": "",
        "user_id": "",
        "nickname": "",
        "vip_expire_at": 0.0,
        "ai_credits": 0,
        "trial_exports_used": 0,
        "bound_devices": [],
        "max_devices": 2,
        "last_online_sync_at": 0.0,
        "max_seen_wall_ts": time.time(),
    }
    if not LOCAL_LICENSE_CACHE_PATH.exists():
        return default_cache

    try:
        raw = json.loads(LOCAL_LICENSE_CACHE_PATH.read_text(encoding="utf-8"))
        sig = str(raw.get("sig") or "")
        expected = _sign_cache_payload(raw)
        if not hmac.compare_digest(sig, expected):
            # 若本地文件被手动改数字篡改或从别的电脑复制过来（machine_id 不匹配），直接作废会员缓存并锁定试用已用额度
            default_cache["trial_exports_used"] = FREE_TRIAL_EXPORT_PHOTOS
            return default_cache
        default_cache.update(raw)
        return default_cache
    except Exception:
        return default_cache


def _save_local_cache(cache: dict[str, Any]) -> None:
    ensure_runtime_dirs()
    now = time.time()
    cache["max_seen_wall_ts"] = max(float(cache.get("max_seen_wall_ts") or 0.0), now)
    cache["sig"] = _sign_cache_payload(cache)
    LOCAL_LICENSE_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


# ==================== 4. 本地同构沙盒表（无 Supabase 时开箱即测，逻辑与云端 RPC 1:1 对齐） ====================


def init_auth_sandbox_tables() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS auth_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                wechat_openid TEXT NOT NULL UNIQUE,
                nickname TEXT NOT NULL,
                vip_expire_at REAL NOT NULL DEFAULT 0,
                ai_credits INTEGER NOT NULL DEFAULT 0,
                max_devices INTEGER NOT NULL DEFAULT 2,
                is_banned INTEGER NOT NULL DEFAULT 0,
                session_token TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
                machine_id TEXT NOT NULL,
                device_name TEXT NOT NULL DEFAULT '',
                last_active_at REAL NOT NULL,
                UNIQUE(user_id, machine_id)
            );

            CREATE TABLE IF NOT EXISTS auth_login_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                wechat_openid TEXT NOT NULL,
                expire_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_redeem_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                batch_tag TEXT NOT NULL DEFAULT '',
                plan_name TEXT NOT NULL DEFAULT '专业版月卡',
                add_days INTEGER NOT NULL DEFAULT 30,
                add_credits INTEGER NOT NULL DEFAULT 0,
                status INTEGER NOT NULL DEFAULT 0, -- 0=未兑换, 1=已核销, 2=已作废
                used_by_user_id INTEGER REFERENCES auth_users(id),
                used_at REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auth_rate_limits (
                machine_id TEXT PRIMARY KEY,
                fail_count INTEGER NOT NULL DEFAULT 0,
                locked_until REAL NOT NULL DEFAULT 0
            );
            """
        )


def _check_rate_limit_sandbox(conn: Any, machine_id: str) -> None:
    now = time.time()
    row = conn.execute("SELECT fail_count, locked_until FROM auth_rate_limits WHERE machine_id = ?", (machine_id,)).fetchone()
    if row and float(row["locked_until"]) > now:
        mins = max(1, int((float(row["locked_until"]) - now) // 60) + 1)
        raise ValueError(f"连续输入错误次数过多，已触发安全保护，请 {mins} 分钟后再试")


def _record_fail_sandbox(conn: Any, machine_id: str) -> None:
    now = time.time()
    row = conn.execute("SELECT fail_count FROM auth_rate_limits WHERE machine_id = ?", (machine_id,)).fetchone()
    cnt = (int(row["fail_count"]) + 1) if row else 1
    locked_until = (now + LOCKOUT_SEC) if cnt >= MAX_FAIL_ATTEMPTS else 0.0
    if cnt >= MAX_FAIL_ATTEMPTS:
        cnt = 0
    conn.execute(
        """
        INSERT INTO auth_rate_limits (machine_id, fail_count, locked_until)
        VALUES (?, ?, ?)
        ON CONFLICT(machine_id) DO UPDATE SET fail_count = excluded.fail_count, locked_until = excluded.locked_until
        """,
        (machine_id, cnt, locked_until),
    )


def _clear_fail_sandbox(conn: Any, machine_id: str) -> None:
    conn.execute("DELETE FROM auth_rate_limits WHERE machine_id = ?", (machine_id,))


def _format_cdkey_raw(raw_str: str) -> str:
    """统一清洗用户输入卡密（忽略空格、横杠与大小写，规范化为 SURF-XXXX-XXXX-XXXX）。"""
    cleaned = "".join(ch for ch in (raw_str or "").upper() if ch.isalnum())
    if cleaned.startswith("SURF") and len(cleaned) == 16:
        body = cleaned[4:]
        return f"SURF-{body[0:4]}-{body[4:8]}-{body[8:12]}"
    if len(cleaned) == 12:
        return f"SURF-{cleaned[0:4]}-{cleaned[4:8]}-{cleaned[8:12]}"
    return (raw_str or "").strip().upper()


def generate_random_cdkey() -> str:
    chars = [secrets.choice(CDKEY_ALPHABET) for _ in range(12)]
    body = "".join(chars)
    return f"SURF-{body[0:4]}-{body[4:8]}-{body[8:12]}"


# ==================== 5. Supabase HTTPS RPC 客户端（零额外 pip 依赖） ====================


def _build_safe_urlopen_openers() -> list[urllib.request.OpenerDirector]:
    """
    修复 Windows 系统代理在 Python 3.12/3.13 urllib 中的经典 SSL EOF Bug：
    Windows 注册表 ProxyServer=127.0.0.1:7897 会被 urllib 解析成 {'https': 'https://127.0.0.1:7897'}，
    导致向本地 HTTP 代理端口发起外层 TLS 握手失败。此处自动将其修正为 'http://...' 并保留直连兜底。
    """
    openers: list[urllib.request.OpenerDirector] = []
    sys_proxies = urllib.request.getproxies()
    if sys_proxies:
        fixed: dict[str, str] = {}
        for k, v in sys_proxies.items():
            val = str(v or "").strip()
            if k == "https" and val.startswith("https://127.0.0.1") or val.startswith("https://localhost"):
                val = "http://" + val[len("https://") :]
            fixed[k] = val
        openers.append(urllib.request.build_opener(urllib.request.ProxyHandler(fixed)))
    openers.append(urllib.request.build_opener(urllib.request.ProxyHandler({})))
    return openers


def _supabase_rpc(
    fn_name: str,
    params: dict[str, Any],
    api_key_override: str = "",
    bearer_jwt_override: str = "",
) -> dict[str, Any]:
    cfg = load_auth_backend_config()
    base_url = cfg["supabase_url"]
    key = (api_key_override or cfg["supabase_anon_key"]).strip()
    if not base_url or not key:
        raise ValueError("尚未配置 Supabase URL 或 API Key")

    url = f"{base_url}/rest/v1/rpc/{fn_name}"
    body_bytes = json.dumps(params, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "apikey": key,
    }
    # 若传入了已通过 Supabase Auth 验证的用户 JWT（例如 Email OTP 登录成功），优先携带用户 Bearer JWT
    if bearer_jwt_override:
        headers["Authorization"] = f"Bearer {bearer_jwt_override}"
    elif key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"

    last_net_err: Exception | None = None
    for opener in _build_safe_urlopen_openers():
        req = urllib.request.Request(url, data=body_bytes, method="POST", headers=headers)
        try:
            with opener.open(req, timeout=10) as resp:
                txt = resp.read().decode("utf-8")
                data = json.loads(txt) if txt else {}
                if isinstance(data, dict) and data.get("ok") is False:
                    raise ValueError(data.get("error") or "云端校验未通过")
                return data
        except urllib.error.HTTPError as he:
            err_body = he.read().decode("utf-8", errors="ignore")
            try:
                err_json = json.loads(err_body)
                msg = err_json.get("message") or err_json.get("error") or err_body
            except Exception:
                msg = err_body or str(he)
            raise ValueError(f"云端认证服务返回错误: {msg}")
        except (urllib.error.URLError, OSError) as net_e:
            last_net_err = net_e
            continue

    raise ConnectionError(f"无法连接云端认证服务器 ({last_net_err})")


# ==================== 6. 核心业务 API：模拟公众号取码 / 登录 / 状态查询 / 卡密充值 / 解绑设备 ====================


def simulate_wechat_mp_login_code(wechat_user_tag: str = "wx_surfer_demo") -> dict[str, Any]:
    """
    本地沙盒调试专用：模拟摄影师在微信里向公众号发送『登录』，公众号自动回复 6 位动态验证码。
    （正式接入 Supabase + 微信公众号后，此动作由微信服务器触发 Supabase Edge Function 自动完成。）
    """
    cfg = load_auth_backend_config()
    if cfg["mode"] == "supabase":
        raise ValueError("当前已连接正式 Supabase 云端环境，请直接用微信扫码向公众号发送『登录』获取真实验证码！")

    init_auth_sandbox_tables()
    now = time.time()
    openid = f"gh_sandbox_{(wechat_user_tag or 'surfer').strip()}"

    with get_conn() as conn:
        conn.execute("DELETE FROM auth_login_codes WHERE expire_at < ?", (now,))
        code = ""
        for _ in range(10):
            cand = f"{secrets.randbelow(900000) + 100000}"
            exists = conn.execute("SELECT 1 FROM auth_login_codes WHERE code = ? AND used = 0", (cand,)).fetchone()
            if not exists:
                code = cand
                break
        if not code:
            code = f"{secrets.randbelow(900000) + 100000}"

        conn.execute(
            """
            INSERT INTO auth_login_codes (code, wechat_openid, expire_at, used, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (code, openid, now + LOGIN_CODE_TTL_SEC, now),
        )

    return {
        "code": code,
        "ttl_sec": LOGIN_CODE_TTL_SEC,
        "mock_reply": f"【{cfg['wechat_mp_name']} · 本地沙盒模拟】您的登录验证码为：{code}（5分钟内有效）",
    }


def login_with_wechat_code(code: str) -> dict[str, Any]:
    """使用公众号获取的 6 位动态验证码登录并自动绑定当前电脑硬件码。"""
    clean_code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(clean_code) != 6:
        raise ValueError("请输入从公众号获取的 6 位数字登录验证码")

    cfg = load_auth_backend_config()
    m_info = get_machine_info()
    now = time.time()

    if cfg["mode"] == "supabase":
        data = _supabase_rpc(
            "verify_wechat_login_code",
            {
                "p_code": clean_code,
                "p_machine_id": m_info["machine_id"],
                "p_device_name": m_info["device_name"],
            },
        )
        _sync_remote_to_local_cache(data)
        return get_client_auth_status(force_online=False)

    # 本地同构沙盒登录
    init_auth_sandbox_tables()
    fail_err: str | None = None
    with get_conn() as conn:
        _check_rate_limit_sandbox(conn, m_info["machine_id"])
        row = conn.execute(
            "SELECT * FROM auth_login_codes WHERE code = ? AND used = 0",
            (clean_code,),
        ).fetchone()
        if not row or float(row["expire_at"]) < now:
            _record_fail_sandbox(conn, m_info["machine_id"])
            fail_err = "验证码无效或已过期（5分钟有效），请在公众号重新发送『登录』获取"
        else:
            _clear_fail_sandbox(conn, m_info["machine_id"])
            conn.execute("UPDATE auth_login_codes SET used = 1 WHERE id = ?", (row["id"],))
            openid = str(row["wechat_openid"])
            user = conn.execute("SELECT * FROM auth_users WHERE wechat_openid = ?", (openid,)).fetchone()
            new_token = secrets.token_urlsafe(32)
            if not user:
                suffix = hashlib.md5(openid.encode("utf-8")).hexdigest()[:5].upper()
                nickname = f"冲浪摄影师_{suffix}"
                cur = conn.execute(
                    """
                    INSERT INTO auth_users (wechat_openid, nickname, vip_expire_at, ai_credits, max_devices, session_token, created_at)
                    VALUES (?, ?, 0, 0, 2, ?, ?)
                    """,
                    (openid, nickname, new_token, now),
                )
                uid = int(cur.lastrowid)
                max_dev = 2
            else:
                if int(user["is_banned"]):
                    raise ValueError("该账号已被冻结，请联系管理员")
                uid = int(user["id"])
                max_dev = int(user["max_devices"])
                conn.execute("UPDATE auth_users SET session_token = ? WHERE id = ?", (new_token, uid))

            devs = [
                dict(d)
                for d in conn.execute("SELECT * FROM auth_devices WHERE user_id = ? ORDER BY last_active_at DESC", (uid,)).fetchall()
            ]
            already_bound = any(d["machine_id"] == m_info["machine_id"] for d in devs)
            if not already_bound and len(devs) >= max_dev:
                dev_names = "、".join(d["device_name"] or d["machine_id"] for d in devs)
                raise ValueError(f"该账号已绑定满 {max_dev} 台电脑（{dev_names}），请先解绑旧设备后再登录")

            conn.execute(
                """
                INSERT INTO auth_devices (user_id, machine_id, device_name, last_active_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, machine_id) DO UPDATE SET
                    device_name = excluded.device_name,
                    last_active_at = excluded.last_active_at
                """,
                (uid, m_info["machine_id"], m_info["device_name"], now),
            )

            fresh_user = dict(conn.execute("SELECT * FROM auth_users WHERE id = ?", (uid,)).fetchone())
            fresh_devs = [
                {
                    "machine_id": d["machine_id"],
                    "device_name": d["device_name"],
                    "is_current": d["machine_id"] == m_info["machine_id"],
                    "last_active_str": datetime.fromtimestamp(d["last_active_at"]).strftime("%Y-%m-%d %H:%M"),
                }
                for d in conn.execute("SELECT * FROM auth_devices WHERE user_id = ? ORDER BY last_active_at DESC", (uid,)).fetchall()
            ]

    if fail_err:
        raise ValueError(fail_err)

    cache = _load_local_cache()
    cache.update(
        {
            "session_token": new_token,
            "user_id": str(fresh_user["id"]),
            "nickname": fresh_user["nickname"],
            "vip_expire_at": float(fresh_user["vip_expire_at"]),
            "ai_credits": int(fresh_user["ai_credits"]),
            "max_devices": int(fresh_user["max_devices"]),
            "bound_devices": fresh_devs,
            "last_online_sync_at": now,
        }
    )
    _save_local_cache(cache)
    return get_client_auth_status(force_online=False)


def _supabase_auth_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    """调用 Supabase 原生 GoTrue Auth REST 接口 (/auth/v1/otp 与 /auth/v1/verify)，实现全球免微信 Email 验证码登录。"""
    cfg = load_auth_backend_config()
    base_url = cfg["supabase_url"]
    key = cfg["supabase_anon_key"]
    if not base_url or not key:
        raise ValueError("Supabase URL / Anon Key not configured")

    url = f"{base_url}{path}"
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "apikey": key,
    }
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"

    last_net_err: Exception | None = None
    for opener in _build_safe_urlopen_openers():
        req = urllib.request.Request(url, data=body_bytes, method="POST", headers=headers)
        try:
            with opener.open(req, timeout=12) as resp:
                txt = resp.read().decode("utf-8")
                return json.loads(txt) if txt else {}
        except urllib.error.HTTPError as he:
            err_body = he.read().decode("utf-8", errors="ignore")
            try:
                ej = json.loads(err_body)
                msg = ej.get("msg") or ej.get("error_description") or ej.get("message") or err_body
            except Exception:
                msg = err_body or str(he)
            raise ValueError(msg)
        except (urllib.error.URLError, OSError) as net_e:
            last_net_err = net_e
            continue

    raise ConnectionError(f"Unable to reach cloud auth server ({last_net_err})")


def send_email_login_code(email: str) -> dict[str, Any]:
    """
    向用户邮箱发送登录验证码（海外/无微信摄影师通用）：
    - Supabase 云端模式：调用原生 `/auth/v1/otp` 发送邮件验证码；
    - 本地沙盒模式：生成 6 位本地测试验证码并直接返回供调试。
    """
    clean_email = (email or "").strip().lower()
    if "@" not in clean_email or "." not in clean_email.split("@")[-1] or len(clean_email) < 5:
        raise ValueError("请输入有效的邮箱地址 / Please enter a valid email address")

    cfg = load_auth_backend_config()
    if cfg["mode"] == "supabase":
        _supabase_auth_post("/auth/v1/otp", {"email": clean_email, "create_user": True})
        return {
            "sent": True,
            "mode": "supabase",
            "email": clean_email,
            "message": f"Verification code sent to {clean_email} / 验证码已发送至邮箱，请查收（含垃圾箱）",
        }

    # 本地沙盒模式：直接生成 6 位模拟邮箱验证码
    init_auth_sandbox_tables()
    now = time.time()
    account_key = f"email:{clean_email}"
    with get_conn() as conn:
        conn.execute("DELETE FROM auth_login_codes WHERE expire_at < ?", (now,))
        code = f"{secrets.randbelow(900000) + 100000}"
        conn.execute(
            """
            INSERT OR REPLACE INTO auth_login_codes (code, wechat_openid, expire_at, used, created_at)
            VALUES (?, ?, ?, 0, ?)
            """,
            (code, account_key, now + LOGIN_CODE_TTL_SEC, now),
        )
    return {
        "sent": True,
        "mode": "local_sandbox",
        "email": clean_email,
        "sandbox_code": code,
        "message": f"【本地沙盒模拟邮件】发送至 {clean_email} 的验证码为：{code}",
    }


def login_with_email_code(email: str, code_or_link: str) -> dict[str, Any]:
    """
    校验邮箱 6~8 位验证码（同时兼容用户直接粘贴 Supabase Magic Link 邮件链接）并绑定本机硬件码。
    """
    clean_email = (email or "").strip().lower()
    raw_token = (code_or_link or "").strip()
    if not clean_email or "@" not in clean_email:
        raise ValueError("请输入有效的邮箱地址 / Please enter a valid email")
    if not raw_token:
        raise ValueError("请输入邮件中的验证码 / Please enter the verification code from your email")

    cfg = load_auth_backend_config()
    m_info = get_machine_info()

    if cfg["mode"] == "supabase":
        access_token = ""
        # 兼容1：若用户还未将 Supabase 邮件模板改为 {{ .Token }}，直接复制了邮件里的确认链接也能识别！
        if "http://" in raw_token or "https://" in raw_token:
            parsed = urllib.parse.urlparse(raw_token)
            qs = urllib.parse.parse_qs(parsed.query)
            frag_qs = urllib.parse.parse_qs(parsed.fragment)
            if frag_qs.get("access_token"):
                access_token = frag_qs["access_token"][0]
            else:
                th = (qs.get("token_hash") or qs.get("token") or [""])[0]
                v_type = (qs.get("type") or ["email"])[0]
                if not th:
                    raise ValueError("链接中未找到有效验证令牌 / Invalid magic link")
                verify_res = _supabase_auth_post("/auth/v1/verify", {"type": v_type, "token_hash": th})
                access_token = str(verify_res.get("access_token") or "")
        else:
            clean_otp = "".join(ch for ch in raw_token if ch.isalnum())
            last_verify_err: Exception | None = None
            for otp_type in ("email", "signup", "magiclink"):
                try:
                    verify_res = _supabase_auth_post(
                        "/auth/v1/verify",
                        {"type": otp_type, "email": clean_email, "token": clean_otp},
                    )
                    access_token = str(verify_res.get("access_token") or "")
                    if access_token:
                        break
                except Exception as ve:
                    last_verify_err = ve
                    continue
            if not access_token:
                raise ValueError(f"邮箱验证码无效或已过期 / Invalid or expired code ({last_verify_err})")

        data = _supabase_rpc(
            "bind_email_auth_user",
            {
                "p_machine_id": m_info["machine_id"],
                "p_device_name": m_info["device_name"],
            },
            bearer_jwt_override=access_token,
        )
        _sync_remote_to_local_cache(data)
        return get_client_auth_status(force_online=False)

    # 本地沙盒模式直接复用验证码登录表（校验该验证码对应的邮箱一致）
    init_auth_sandbox_tables()
    clean_otp = "".join(ch for ch in raw_token if ch.isdigit())
    with get_conn() as conn:
        row = conn.execute(
            "SELECT wechat_openid FROM auth_login_codes WHERE code = ? AND used = 0",
            (clean_otp,),
        ).fetchone()
        if row and str(row["wechat_openid"]) != f"email:{clean_email}":
            raise ValueError("验证码与所填邮箱不匹配 / Code does not match email")
    return login_with_wechat_code(clean_otp)


def _sync_remote_to_local_cache(remote_data: dict[str, Any]) -> None:
    m_info = get_machine_info()
    cache = _load_local_cache()
    devs_raw = remote_data.get("bound_devices") or []
    formatted_devs = []
    for d in devs_raw:
        mid = str(d.get("machine_id") or "")
        ts_val = float(d.get("last_active_at") or time.time())
        formatted_devs.append(
            {
                "machine_id": mid,
                "device_name": d.get("device_name") or mid,
                "is_current": mid == m_info["machine_id"],
                "last_active_str": datetime.fromtimestamp(ts_val).strftime("%Y-%m-%d %H:%M"),
            }
        )

    if remote_data.get("session_token"):
        cache["session_token"] = str(remote_data["session_token"])
    cache.update(
        {
            "user_id": str(remote_data.get("user_id") or cache.get("user_id") or ""),
            "nickname": str(remote_data.get("nickname") or cache.get("nickname") or "摄影师用户"),
            "vip_expire_at": float(remote_data.get("vip_expire_at") or 0.0),
            "ai_credits": int(remote_data.get("ai_credits") or 0),
            "max_devices": int(remote_data.get("max_devices") or 2),
            "bound_devices": formatted_devs or cache.get("bound_devices", []),
            "last_online_sync_at": time.time(),
        }
    )
    _save_local_cache(cache)


def redeem_cdkey_for_current_user(raw_code: str) -> dict[str, Any]:
    """单事务原子核销兑换码：为当前已登录账号叠加会员天数与云端 AI 点数。"""
    cache = _load_local_cache()
    token = str(cache.get("session_token") or "").strip()
    if not token:
        raise ValueError("请先完成公众号验证码登录，再输入兑换码充值到您的账号！")

    formatted_code = _format_cdkey_raw(raw_code)
    if len(formatted_code) < 10:
        raise ValueError("兑换码格式不正确，请核对后重试（如 SURF-XXXX-XXXX-XXXX）")

    cfg = load_auth_backend_config()
    m_info = get_machine_info()
    now = time.time()

    if cfg["mode"] == "supabase":
        data = _supabase_rpc(
            "redeem_cdkey",
            {
                "p_session_token": token,
                "p_machine_id": m_info["machine_id"],
                "p_cdkey": formatted_code,
            },
        )
        _sync_remote_to_local_cache(data)
        status = get_client_auth_status(force_online=False)
        status["redeem_summary"] = data.get("redeem_summary") or "兑换成功！"
        return status

    # 本地沙盒单事务原子核销
    init_auth_sandbox_tables()
    redeem_err: str | None = None
    with get_conn() as conn:
        _check_rate_limit_sandbox(conn, m_info["machine_id"])
        user = conn.execute("SELECT * FROM auth_users WHERE session_token = ?", (token,)).fetchone()
        if not user:
            raise ValueError("登录状态已失效，请重新获取验证码登录")
        uid = int(user["id"])

        code_row = conn.execute("SELECT * FROM auth_redeem_codes WHERE code = ?", (formatted_code,)).fetchone()
        if not code_row:
            _record_fail_sandbox(conn, m_info["machine_id"])
            redeem_err = "兑换码不存在，请检查是否有拼写错误"
        elif int(code_row["status"]) == 1:
            redeem_err = "该兑换码已被使用过，无法重复兑换"
        elif int(code_row["status"]) != 0:
            redeem_err = "该兑换码已作废或冻结"
        else:
            # 原子更新 status 0 -> 1 并校验受影响行数 == 1，彻底杜绝并发一码多刷
            upd = conn.execute(
                """
                UPDATE auth_redeem_codes
                   SET status = 1, used_by_user_id = ?, used_at = ?
                 WHERE id = ? AND status = 0
                """,
                (uid, now, int(code_row["id"])),
            )
            if upd.rowcount != 1:
                redeem_err = "兑换码刚被核销，请勿重复提交"
            else:
                _clear_fail_sandbox(conn, m_info["machine_id"])
                add_days = int(code_row["add_days"])
                add_credits = int(code_row["add_credits"])
                old_exp = float(user["vip_expire_at"])
                base_ts = old_exp if old_exp > now else now
                new_exp = base_ts + add_days * 86400 if add_days > 0 else old_exp
                new_credits = int(user["ai_credits"]) + add_credits

                conn.execute(
                    "UPDATE auth_users SET vip_expire_at = ?, ai_credits = ? WHERE id = ?",
                    (new_exp, new_credits, uid),
                )
                plan_name = str(code_row["plan_name"])

    if redeem_err:
        raise ValueError(redeem_err)

    cache["vip_expire_at"] = new_exp
    cache["ai_credits"] = new_credits
    cache["last_online_sync_at"] = now
    _save_local_cache(cache)

    status = get_client_auth_status(force_online=False)
    parts = []
    if add_days > 0:
        parts.append(f"+{add_days}天会员")
    if add_credits > 0:
        parts.append(f"+{add_credits}点云端AI额度")
    status["redeem_summary"] = f"🎉 成功激活【{plan_name}】（{'，'.join(parts)}）！"
    return status


def unbind_user_device(target_machine_id: str) -> dict[str, Any]:
    """解绑账号下的一台设备（若解绑的是当前电脑，自动退出本机登录）。"""
    cache = _load_local_cache()
    token = str(cache.get("session_token") or "").strip()
    if not token:
        raise ValueError("尚未登录")

    cfg = load_auth_backend_config()
    m_info = get_machine_info()

    if cfg["mode"] == "supabase":
        data = _supabase_rpc(
            "unbind_user_device",
            {
                "p_session_token": token,
                "p_target_machine_id": target_machine_id,
            },
        )
        if target_machine_id == m_info["machine_id"]:
            logout_current_user()
            return get_client_auth_status(force_online=False)
        _sync_remote_to_local_cache(data)
        return get_client_auth_status(force_online=False)

    init_auth_sandbox_tables()
    with get_conn() as conn:
        user = conn.execute("SELECT * FROM auth_users WHERE session_token = ?", (token,)).fetchone()
        if not user:
            raise ValueError("登录状态已过期")
        uid = int(user["id"])
        conn.execute(
            "DELETE FROM auth_devices WHERE user_id = ? AND machine_id = ?",
            (uid, target_machine_id),
        )
        fresh_devs = [
            {
                "machine_id": d["machine_id"],
                "device_name": d["device_name"],
                "is_current": d["machine_id"] == m_info["machine_id"],
                "last_active_str": datetime.fromtimestamp(d["last_active_at"]).strftime("%Y-%m-%d %H:%M"),
            }
            for d in conn.execute("SELECT * FROM auth_devices WHERE user_id = ? ORDER BY last_active_at DESC", (uid,)).fetchall()
        ]

    if target_machine_id == m_info["machine_id"]:
        logout_current_user()
        return get_client_auth_status(force_online=False)

    cache["bound_devices"] = fresh_devs
    _save_local_cache(cache)
    return get_client_auth_status(force_online=False)


def logout_current_user() -> dict[str, Any]:
    cache = _load_local_cache()
    trial_used = int(cache.get("trial_exports_used") or 0)
    reset_cache = {
        "session_token": "",
        "user_id": "",
        "nickname": "",
        "vip_expire_at": 0.0,
        "ai_credits": 0,
        "trial_exports_used": trial_used,
        "bound_devices": [],
        "max_devices": 2,
        "last_online_sync_at": 0.0,
        "max_seen_wall_ts": float(cache.get("max_seen_wall_ts") or time.time()),
    }
    _save_local_cache(reset_cache)
    return get_client_auth_status(force_online=False)


def get_client_auth_status(force_online: bool = False) -> dict[str, Any]:
    """
    获取客户端完整会员授权状态（含离线宽限期判断、系统时钟回调防作弊、剩余免费导出张数）。
    """
    cfg = load_auth_backend_config()
    m_info = get_machine_info()
    cache = _load_local_cache()
    now = time.time()

    token = str(cache.get("session_token") or "").strip()
    online_error = ""

    if token and force_online:
        if cfg["mode"] == "supabase":
            try:
                remote = _supabase_rpc(
                    "get_account_status",
                    {
                        "p_session_token": token,
                        "p_machine_id": m_info["machine_id"],
                    },
                )
                _sync_remote_to_local_cache(remote)
                cache = _load_local_cache()
            except ConnectionError:
                online_error = "当前处于海边离线/弱网环境，已启用本地离线授权凭证"
            except ValueError as ve:
                # 账号被封或本设备已被远程解绑踢下线
                logout_current_user()
                cache = _load_local_cache()
                token = ""
                online_error = str(ve)
        else:
            init_auth_sandbox_tables()
            with get_conn() as conn:
                u = conn.execute("SELECT * FROM auth_users WHERE session_token = ?", (token,)).fetchone()
                if not u or int(u["is_banned"]):
                    logout_current_user()
                    cache = _load_local_cache()
                    token = ""
                else:
                    uid = int(u["id"])
                    dev_ok = conn.execute(
                        "SELECT 1 FROM auth_devices WHERE user_id = ? AND machine_id = ?",
                        (uid, m_info["machine_id"]),
                    ).fetchone()
                    if not dev_ok:
                        logout_current_user()
                        cache = _load_local_cache()
                        token = ""
                    else:
                        devs = [
                            {
                                "machine_id": d["machine_id"],
                                "device_name": d["device_name"],
                                "is_current": d["machine_id"] == m_info["machine_id"],
                                "last_active_str": datetime.fromtimestamp(d["last_active_at"]).strftime("%Y-%m-%d %H:%M"),
                            }
                            for d in conn.execute(
                                "SELECT * FROM auth_devices WHERE user_id = ? ORDER BY last_active_at DESC", (uid,)
                            ).fetchall()
                        ]
                        cache.update(
                            {
                                "vip_expire_at": float(u["vip_expire_at"]),
                                "ai_credits": int(u["ai_credits"]),
                                "bound_devices": devs,
                                "last_online_sync_at": now,
                            }
                        )
                        _save_local_cache(cache)

    # 检测系统时间恶意回调（超过 1 小时回拨）
    max_wall = float(cache.get("max_seen_wall_ts") or 0.0)
    clock_tampered = now < (max_wall - 3600)

    vip_exp = float(cache.get("vip_expire_at") or 0.0)
    last_sync = float(cache.get("last_online_sync_at") or 0.0)
    offline_age = now - last_sync if last_sync > 0 else 999999999.0
    offline_grace_valid = offline_age <= OFFLINE_GRACE_SEC

    is_logged_in = bool(token and cache.get("user_id"))
    is_vip = bool(is_logged_in and not clock_tampered and vip_exp > now and offline_grace_valid)
    vip_days_left = max(0, int((vip_exp - now) // 86400) + 1) if is_vip else 0
    vip_expire_str = datetime.fromtimestamp(vip_exp).strftime("%Y-%m-%d %H:%M") if vip_exp > 0 else "未开通"

    trial_limit = max(0, int(cfg.get("free_trial_export_limit") or FREE_TRIAL_EXPORT_PHOTOS))
    trial_used = int(cache.get("trial_exports_used") or 0)
    trial_left = max(0, trial_limit - trial_used)

    if not clock_tampered and now > max_wall + 60:
        _save_local_cache(cache)

    return {
        "backend_mode": cfg["mode"],  # 'local_sandbox' | 'supabase'
        "machine_id": m_info["machine_id"],
        "device_name": m_info["device_name"],
        "is_logged_in": is_logged_in,
        "user_id": cache.get("user_id", ""),
        "nickname": cache.get("nickname", ""),
        "is_vip": is_vip,
        "vip_days_left": vip_days_left,
        "vip_expire_str": vip_expire_str,
        "ai_credits": int(cache.get("ai_credits") or 0) if is_logged_in else 0,
        "trial_export_limit": trial_limit,
        "trial_exports_used": trial_used,
        "trial_exports_left": trial_left,
        "bound_devices": cache.get("bound_devices", []) if is_logged_in else [],
        "max_devices": int(cache.get("max_devices") or 2),
        "clock_tampered": clock_tampered,
        "offline_grace_days_left": max(0, round((OFFLINE_GRACE_SEC - offline_age) / 86400, 1)) if is_logged_in else 0,
        "online_notice": online_error,
        "wechat_mp_name": cfg["wechat_mp_name"],
        "wechat_qr_image_url": cfg["wechat_qr_image_url"],
        "wechat_reply_keyword": cfg["wechat_reply_keyword"],
        "purchase_tip": cfg["purchase_tip"],
    }


def check_and_consume_export_quota(photo_count_to_export: int) -> dict[str, Any]:
    """
    导出原片前强制权限门禁（服务端真实拦截）：
    - 若当前处于有效专业版 VIP 期内（含 7 天海边离线宽限期），无限放行；
    - 若未激活 VIP，检查本机剩余免费导出体验张数，够用则扣减放行，不够则抛出 PermissionError 触发前端弹激活窗。
    """
    status = get_client_auth_status(force_online=True)
    if status["clock_tampered"]:
        raise PermissionError("检测到电脑系统时间被回调，请恢复正确系统时间并联网刷新会员状态后再导出！")

    if status["is_vip"]:
        return {"allowed": True, "mode": "vip", "remaining_trial": status["trial_exports_left"]}

    need = max(1, int(photo_count_to_export))
    left = int(status["trial_exports_left"])
    if need <= left:
        cache = _load_local_cache()
        cache["trial_exports_used"] = int(cache.get("trial_exports_used") or 0) + need
        _save_local_cache(cache)
        return {"allowed": True, "mode": "trial", "remaining_trial": left - need}

    if not status["is_logged_in"]:
        raise PermissionError(
            f"本次需导出 {need} 张照片，已超出未激活免费体验额度（剩余 {left} 张）。请点击顶部『👤 微信登录 / 激活』扫码登录并输入兑换码解锁无限导出！"
        )
    raise PermissionError(
        f"本次需导出 {need} 张照片，您的免费体验额度剩余 {left} 张且会员未激活/已到期。请输入兑换码充值会员后解锁无限批量导出！"
    )


# ==================== 7. 作者专属发卡与用户管理后台接口 (/admin) ====================


def admin_generate_cdkeys(
    count: int = 10,
    add_days: int = 30,
    add_credits: int = 0,
    plan_name: str = "冲浪旺季月卡",
    batch_tag: str = "",
    supabase_service_key: str = "",
) -> dict[str, Any]:
    """作者批量生成兑换码（支持本地沙盒与正式 Supabase 云端库直写）。"""
    cnt = max(1, min(500, int(count)))
    days = max(0, int(add_days))
    credits = max(0, int(add_credits))
    if days == 0 and credits == 0:
        raise ValueError("会员天数和云端AI点数不能同时为 0")

    if not batch_tag.strip():
        batch_tag = f"BATCH_{datetime.now().strftime('%Y%m%d_%H%M')}"

    cfg = load_auth_backend_config()
    if cfg["mode"] == "supabase":
        srv_key = (supabase_service_key or os.environ.get("SURF_SUPABASE_SERVICE_KEY") or "").strip()
        if not srv_key:
            raise ValueError("当前已连接正式 Supabase 云端，生成卡密需在下方填入 Supabase Service Role Key（管理员私钥，切勿打包发给客户）")
        codes = [generate_random_cdkey() for _ in range(cnt)]
        res = _supabase_rpc(
            "admin_insert_cdkeys",
            {
                "p_codes": codes,
                "p_batch_tag": batch_tag.strip(),
                "p_plan_name": plan_name.strip() or "专业版会员",
                "p_add_days": days,
                "p_add_credits": credits,
            },
            api_key_override=srv_key,
        )
        return {
            "mode": "supabase",
            "generated_count": len(codes),
            "batch_tag": batch_tag,
            "plan_name": plan_name,
            "add_days": days,
            "add_credits": credits,
            "codes": codes,
            "cloud_result": res,
        }

    init_auth_sandbox_tables()
    now = time.time()
    codes: list[str] = []
    with get_conn() as conn:
        while len(codes) < cnt:
            cand = generate_random_cdkey()
            if cand in codes:
                continue
            exists = conn.execute("SELECT 1 FROM auth_redeem_codes WHERE code = ?", (cand,)).fetchone()
            if not exists:
                codes.append(cand)
        conn.executemany(
            """
            INSERT INTO auth_redeem_codes (code, batch_tag, plan_name, add_days, add_credits, status, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            [(c, batch_tag.strip(), plan_name.strip() or "专业版会员", days, credits, now) for c in codes],
        )

    return {
        "mode": "local_sandbox",
        "generated_count": len(codes),
        "batch_tag": batch_tag,
        "plan_name": plan_name,
        "add_days": days,
        "add_credits": credits,
        "codes": codes,
    }


def admin_get_dashboard(supabase_service_key: str = "") -> dict[str, Any]:
    """查询发卡台统计概览、最近生成的兑换码列表与已注册摄影师列表。"""
    cfg = load_auth_backend_config()
    if cfg["mode"] == "supabase":
        srv_key = (supabase_service_key or os.environ.get("SURF_SUPABASE_SERVICE_KEY") or "").strip()
        if not srv_key:
            return {
                "mode": "supabase",
                "needs_service_key": True,
                "config": {k: v for k, v in cfg.items() if k != "supabase_anon_key"},
                "stats": {"total_users": 0, "vip_users": 0, "unused_codes": 0, "used_codes": 0},
                "codes": [],
                "users": [],
            }
        data = _supabase_rpc("admin_dashboard_overview", {}, api_key_override=srv_key)
        data["mode"] = "supabase"
        data["config"] = cfg
        return data

    init_auth_sandbox_tables()
    now = time.time()
    with get_conn() as conn:
        u_rows = conn.execute("SELECT * FROM auth_users ORDER BY id DESC LIMIT 100").fetchall()
        c_rows = conn.execute(
            """
            SELECT c.*, u.nickname AS used_by_nickname
            FROM auth_redeem_codes c
            LEFT JOIN auth_users u ON u.id = c.used_by_user_id
            ORDER BY c.id DESC LIMIT 200
            """
        ).fetchall()
        unused_cnt = conn.execute("SELECT COUNT(*) FROM auth_redeem_codes WHERE status = 0").fetchone()[0]
        used_cnt = conn.execute("SELECT COUNT(*) FROM auth_redeem_codes WHERE status = 1").fetchone()[0]
        total_u = conn.execute("SELECT COUNT(*) FROM auth_users").fetchone()[0]
        vip_u = conn.execute("SELECT COUNT(*) FROM auth_users WHERE vip_expire_at > ?", (now,)).fetchone()[0]

    return {
        "mode": "local_sandbox",
        "needs_service_key": False,
        "config": cfg,
        "stats": {
            "total_users": int(total_u),
            "vip_users": int(vip_u),
            "unused_codes": int(unused_cnt),
            "used_codes": int(used_cnt),
        },
        "codes": [
            {
                "id": int(r["id"]),
                "code": r["code"],
                "batch_tag": r["batch_tag"],
                "plan_name": r["plan_name"],
                "add_days": int(r["add_days"]),
                "add_credits": int(r["add_credits"]),
                "status": int(r["status"]),
                "used_by_nickname": r["used_by_nickname"] or "",
                "used_str": datetime.fromtimestamp(r["used_at"]).strftime("%m-%d %H:%M") if r["used_at"] else "",
                "created_str": datetime.fromtimestamp(r["created_at"]).strftime("%m-%d %H:%M"),
            }
            for r in c_rows
        ],
        "users": [
            {
                "id": int(u["id"]),
                "nickname": u["nickname"],
                "wechat_openid": u["wechat_openid"],
                "is_vip": float(u["vip_expire_at"]) > now,
                "vip_expire_str": datetime.fromtimestamp(u["vip_expire_at"]).strftime("%Y-%m-%d %H:%M")
                if u["vip_expire_at"]
                else "未开通",
                "ai_credits": int(u["ai_credits"]),
                "max_devices": int(u["max_devices"]),
                "is_banned": bool(u["is_banned"]),
                "created_str": datetime.fromtimestamp(u["created_at"]).strftime("%Y-%m-%d %H:%M"),
            }
            for u in u_rows
        ],
    }
