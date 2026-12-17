#!/usr/bin/env python3
"""
LokaBot - Web Panel & TikTok Live Recorder (Production Build)
Fitur Lengkap:
- First-time Owner Registration, Register Akun Free, & Manajemen Tier (Owner / Paid / Free)
- Login TikTok via SessionID atau Upload file cookies.txt + Dukungan Proxy
- Pilih Resolusi + Estimasi Ukuran File & Kompresi FFmpeg Sebelum Simpan
- Watermark LokaBot: Logo PNG / Teks, 4 Sudut Posisi, Transparansi & Lebar (Wajib + 30m/hari untuk Free)
- Notifikasi, Auto-Upload (<50 MB auto-kompresi), Bot Listener Tombol Inline & Console Web Terpadu
"""

import hashlib
import hmac
import html
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel
from starlette.middleware.sessions import SessionMiddleware

from platform_checker import (
    BROWSER_UA,
    DEFAULT_QUALITIES,
    get_platform_choices,
    PLATFORMS,
    build_recording_target,
    check_live_stream,
    normalize_target,
    pick_direct_url_for_quality,
    sanitize_folder_name,
    sanitize_stream_title,
)
from telegram_listener import TelegramBotManager
from tiktok_auth import TikTokLoginManager, VALID_BROWSERS, is_playwright_installed

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
RECORDINGS_DIR = BASE_DIR / "Records"
LEGACY_RECORDINGS_DIR = BASE_DIR / "recordings"
LEGACY_PREFIX = "__legacy__/"
_file_save_lock = threading.Lock()
COOKIES_DIR = BASE_DIR / "cookies_store"
ASSETS_DIR = BASE_DIR / "assets"
LOCAL_BIN_DIR = BASE_DIR / "bin"
DB_PATH = BASE_DIR / "lokabot.db"
ENV_PATH = BASE_DIR / ".env"

RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)
COOKIES_DIR.mkdir(parents=True, exist_ok=True)
ASSETS_DIR.mkdir(parents=True, exist_ok=True)


def ensure_env_file() -> None:
    """Membuat file .env otomatis dengan kunci rahasia acak jika belum ada."""
    if not ENV_PATH.exists():
        generated_secret = secrets.token_hex(32)
        ENV_PATH.write_text(
            f"LOKABOT_SECRET={generated_secret}\nLOKABOT_HOST=0.0.0.0\nLOKABOT_PORT=8000\n",
            encoding="utf-8",
        )


ensure_env_file()
load_dotenv(ENV_PATH)

SECRET_KEY = (os.getenv("LOKABOT_SECRET") or "").strip()
if not SECRET_KEY or SECRET_KEY.startswith("ganti_dengan_"):
    SECRET_KEY = secrets.token_hex(32)

FREE_DAILY_LIMIT_SECONDS = 30 * 60  # 30 menit per hari
VALID_WM_POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right")
TG_MAX_UPLOAD_BYTES = 49 * 1024 * 1024
TG_TARGET_COMPRESS_MB = 45
DEFAULT_TG_COMMANDS = ["check", "record", "auto", "status", "stop", "stopall", "files", "quota"]

# DEFAULT_QUALITIES diimpor dari platform_checker.py

COMPRESS_PRESETS = {
    "light": {"crf": "24", "label": "Ringan (CRF 24)", "factor": 0.72},
    "balanced": {"crf": "28", "label": "Seimbang (CRF 28)", "factor": 0.50},
    "heavy": {"crf": "32", "label": "Hemat Maksimal (CRF 32)", "factor": 0.35},
}


# ==========================================
# TOOL EXECUTABLE DISCOVERY (PORTABLE SAFE)
# ==========================================
def find_binary(name: str) -> Optional[str]:
    ext = ".exe" if os.name == "nt" else ""
    local_candidate = LOCAL_BIN_DIR / f"{name}{ext}"
    if local_candidate.is_file():
        return str(local_candidate)
    return shutil.which(name)


def get_ytdlp_cmd() -> list[str]:
    return [sys.executable, "-m", "yt_dlp"]


def get_system_health() -> dict:
    ffmpeg_path = find_binary("ffmpeg")
    ffprobe_path = find_binary("ffprobe")
    ytdlp_ok = False
    ytdlp_version = ""
    try:
        proc = subprocess.run(
            [*get_ytdlp_cmd(), "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            ytdlp_ok = True
            ytdlp_version = proc.stdout.strip()
    except Exception:
        pass

    return {
        "python_version": sys.version.split()[0],
        "ytdlp_ok": ytdlp_ok,
        "ytdlp_version": ytdlp_version,
        "ffmpeg_ok": bool(ffmpeg_path),
        "ffprobe_ok": bool(ffprobe_path),
        "playwright_ok": is_playwright_installed(),
        "ready": bool(ytdlp_ok and ffmpeg_path),
    }


# ==========================================
# LOGGING & COMMAND HISTORY
# ==========================================
logs: deque[dict] = deque(maxlen=200)
log_lock = threading.Lock()
tg_command_history: deque[dict] = deque(maxlen=100)
history_lock = threading.Lock()


def add_log(level: str, message: str) -> None:
    with log_lock:
        logs.appendleft({
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": str(message),
        })


def add_command_history(entry: dict) -> None:
    with history_lock:
        tg_command_history.appendleft(entry)


# ==========================================
# DATABASE, AUTH & QUOTA HELPERS
# ==========================================
def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with get_db() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'free',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                tiktok_auth_mode TEXT NOT NULL DEFAULT 'none',
                sessionid TEXT DEFAULT '',
                cookies_path TEXT DEFAULT '',
                account_cookies_path TEXT DEFAULT '',
                account_label TEXT DEFAULT '',
                browser_name TEXT DEFAULT 'chrome',
                proxy_url TEXT DEFAULT '',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )
        us_cols = [r["name"] for r in conn.execute("PRAGMA table_info(user_settings)").fetchall()]
        if "account_cookies_path" not in us_cols:
            conn.execute("ALTER TABLE user_settings ADD COLUMN account_cookies_path TEXT DEFAULT ''")
        if "account_label" not in us_cols:
            conn.execute("ALTER TABLE user_settings ADD COLUMN account_label TEXT DEFAULT ''")
        if "browser_name" not in us_cols:
            conn.execute("ALTER TABLE user_settings ADD COLUMN browser_name TEXT DEFAULT 'chrome'")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telegram_settings (
                user_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0,
                bot_token TEXT DEFAULT '',
                chat_id TEXT DEFAULT '',
                notify_start INTEGER NOT NULL DEFAULT 1,
                notify_finish INTEGER NOT NULL DEFAULT 1,
                auto_upload INTEGER NOT NULL DEFAULT 1,
                auto_compress_tg INTEGER NOT NULL DEFAULT 1,
                delete_after_upload INTEGER NOT NULL DEFAULT 0,
                bot_commands INTEGER NOT NULL DEFAULT 1,
                public_base_url TEXT DEFAULT '',
                allowed_commands TEXT DEFAULT 'check,record,auto,status,stop,stopall,files,quota',
                updated_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )
        # Migrasi aman untuk database lama
        tg_cols = [r["name"] for r in conn.execute("PRAGMA table_info(telegram_settings)").fetchall()]
        if "bot_commands" not in tg_cols:
            conn.execute("ALTER TABLE telegram_settings ADD COLUMN bot_commands INTEGER NOT NULL DEFAULT 1")
        if "public_base_url" not in tg_cols:
            conn.execute("ALTER TABLE telegram_settings ADD COLUMN public_base_url TEXT DEFAULT ''")
        if "allowed_commands" not in tg_cols:
            conn.execute(
                "ALTER TABLE telegram_settings ADD COLUMN allowed_commands TEXT DEFAULT 'check,record,auto,status,stop,stopall,files,quota'"
            )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_usage (
                user_id INTEGER NOT NULL,
                usage_date TEXT NOT NULL,
                used_seconds INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, usage_date),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS recordings_meta (
                rel_path TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL,
                owner_username TEXT NOT NULL,
                target_username TEXT NOT NULL,
                platform TEXT NOT NULL DEFAULT 'tiktok',
                stream_title TEXT DEFAULT '',
                recorded_date TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS watermark_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                wm_mode TEXT NOT NULL DEFAULT 'text',
                logo_path TEXT DEFAULT '',
                position TEXT NOT NULL DEFAULT 'bottom-right',
                opacity REAL NOT NULL DEFAULT 0.80,
                scale_width INTEGER NOT NULL DEFAULT 160,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO watermark_settings (id, wm_mode, logo_path, position, opacity, scale_width, updated_at)
            VALUES (1, 'text', '', 'bottom-right', 0.80, 160, ?)
            """,
            (datetime.now().isoformat(),),
        )
        conn.commit()


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def has_owner() -> bool:
    with get_db() as conn:
        row = conn.execute("SELECT COUNT(*) AS total FROM users WHERE role = 'owner'").fetchone()
        return row["total"] > 0


def get_user_by_username(username: str) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None


def get_user_by_id(user_id: int) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


def get_daily_used_seconds(user_id: int) -> int:
    with get_db() as conn:
        row = conn.execute(
            "SELECT used_seconds FROM daily_usage WHERE user_id = ? AND usage_date = ?",
            (user_id, today_str()),
        ).fetchone()
        return int(row["used_seconds"]) if row else 0


def add_daily_used_seconds(user_id: int, seconds: int) -> int:
    if seconds <= 0:
        return get_daily_used_seconds(user_id)
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO daily_usage (user_id, usage_date, used_seconds)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, usage_date)
            DO UPDATE SET used_seconds = used_seconds + excluded.used_seconds
            """,
            (user_id, today_str(), int(seconds)),
        )
        conn.commit()
    return get_daily_used_seconds(user_id)


def get_remaining_seconds(user: dict) -> Optional[int]:
    if user["role"] in ("owner", "paid"):
        return None
    used = get_daily_used_seconds(user["id"])
    return max(0, FREE_DAILY_LIMIT_SECONDS - used)


VALID_TIKTOK_AUTH_MODES = ("none", "account", "browser", "sessionid", "cookies")


def get_user_settings(user_id: int) -> dict:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM user_settings WHERE user_id = ?", (user_id,)).fetchone()
        if not row:
            return {
                "tiktok_auth_mode": "none",
                "sessionid": "",
                "cookies_path": "",
                "account_cookies_path": "",
                "account_label": "",
                "browser_name": "chrome",
                "proxy_url": "",
            }
        data = dict(row)
        data.setdefault("account_cookies_path", "")
        data.setdefault("account_label", "")
        data.setdefault("browser_name", "chrome")
        return data


def save_user_settings(
    user_id: int,
    tiktok_auth_mode: Optional[str] = None,
    sessionid: Optional[str] = None,
    cookies_path: Optional[str] = None,
    account_cookies_path: Optional[str] = None,
    account_label: Optional[str] = None,
    browser_name: Optional[str] = None,
    proxy_url: Optional[str] = None,
) -> dict:
    current = get_user_settings(user_id)
    raw_mode = current["tiktok_auth_mode"] if tiktok_auth_mode is None else tiktok_auth_mode
    new_mode = raw_mode if raw_mode in VALID_TIKTOK_AUTH_MODES else "none"
    new_sessionid = current["sessionid"] if sessionid is None else sessionid.strip()
    new_cookies_path = current["cookies_path"] if cookies_path is None else cookies_path.strip()
    new_acc_cookies = current.get("account_cookies_path", "") if account_cookies_path is None else account_cookies_path.strip()
    new_acc_label = current.get("account_label", "") if account_label is None else account_label.strip()
    raw_browser = current.get("browser_name", "chrome") if browser_name is None else browser_name.strip().lower()
    new_browser = raw_browser if raw_browser in VALID_BROWSERS else "chrome"
    new_proxy = current["proxy_url"] if proxy_url is None else proxy_url.strip()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO user_settings (
                user_id, tiktok_auth_mode, sessionid, cookies_path,
                account_cookies_path, account_label, browser_name, proxy_url, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                tiktok_auth_mode = excluded.tiktok_auth_mode,
                sessionid = excluded.sessionid,
                cookies_path = excluded.cookies_path,
                account_cookies_path = excluded.account_cookies_path,
                account_label = excluded.account_label,
                browser_name = excluded.browser_name,
                proxy_url = excluded.proxy_url,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                new_mode,
                new_sessionid,
                new_cookies_path,
                new_acc_cookies,
                new_acc_label,
                new_browser,
                new_proxy,
                datetime.now().isoformat(),
            ),
        )
        conn.commit()
    return get_user_settings(user_id)


def get_telegram_settings(user_id: int) -> dict:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM telegram_settings WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        return {
            "enabled": False,
            "bot_token": "",
            "chat_id": "",
            "notify_start": True,
            "notify_finish": True,
            "auto_upload": True,
            "auto_compress_tg": True,
            "delete_after_upload": False,
            "bot_commands": True,
            "public_base_url": "",
            "allowed_commands": list(DEFAULT_TG_COMMANDS),
        }
    raw_allowed = row["allowed_commands"]
    if raw_allowed is None:
        allowed_list = list(DEFAULT_TG_COMMANDS)
    else:
        allowed_list = [c.strip() for c in raw_allowed.split(",") if c.strip() in DEFAULT_TG_COMMANDS]
    return {
        "enabled": bool(row["enabled"]),
        "bot_token": row["bot_token"] or "",
        "chat_id": row["chat_id"] or "",
        "notify_start": bool(row["notify_start"]),
        "notify_finish": bool(row["notify_finish"]),
        "auto_upload": bool(row["auto_upload"]),
        "auto_compress_tg": bool(row["auto_compress_tg"]),
        "delete_after_upload": bool(row["delete_after_upload"]),
        "bot_commands": bool(row["bot_commands"]),
        "public_base_url": (row["public_base_url"] or "").strip(),
        "allowed_commands": allowed_list,
    }


def save_telegram_settings(
    user_id: int,
    enabled: bool,
    bot_token: Optional[str],
    chat_id: str,
    notify_start: bool,
    notify_finish: bool,
    auto_upload: bool,
    auto_compress_tg: bool,
    delete_after_upload: bool,
    bot_commands: bool = True,
    public_base_url: str = "",
    allowed_commands: Optional[list[str]] = None,
) -> dict:
    current = get_telegram_settings(user_id)
    final_token = current["bot_token"] if (bot_token is None or bot_token.strip() == "") else bot_token.strip()
    final_chat = chat_id.strip()
    final_url = public_base_url.strip().rstrip("/")
    if allowed_commands is None:
        clean_cmds = current["allowed_commands"]
    else:
        clean_cmds = [c for c in allowed_commands if c in DEFAULT_TG_COMMANDS]
    cmds_csv = ",".join(clean_cmds)

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO telegram_settings (
                user_id, enabled, bot_token, chat_id,
                notify_start, notify_finish, auto_upload,
                auto_compress_tg, delete_after_upload, bot_commands,
                public_base_url, allowed_commands, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                enabled = excluded.enabled,
                bot_token = excluded.bot_token,
                chat_id = excluded.chat_id,
                notify_start = excluded.notify_start,
                notify_finish = excluded.notify_finish,
                auto_upload = excluded.auto_upload,
                auto_compress_tg = excluded.auto_compress_tg,
                delete_after_upload = excluded.delete_after_upload,
                bot_commands = excluded.bot_commands,
                public_base_url = excluded.public_base_url,
                allowed_commands = excluded.allowed_commands,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                int(enabled),
                final_token,
                final_chat,
                int(notify_start),
                int(notify_finish),
                int(auto_upload),
                int(auto_compress_tg),
                int(delete_after_upload),
                int(bot_commands),
                final_url,
                cmds_csv,
                datetime.now().isoformat(),
            ),
        )
        conn.commit()
    return get_telegram_settings(user_id)


def get_watermark_settings() -> dict:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM watermark_settings WHERE id = 1").fetchone()
    if not row:
        return {
            "wm_mode": "text",
            "logo_path": "",
            "position": "bottom-right",
            "opacity": 0.80,
            "scale_width": 160,
            "updated_at": "",
            "has_logo": False,
        }
    data = dict(row)
    logo_exists = bool(data["logo_path"] and Path(data["logo_path"]).is_file())
    data["has_logo"] = logo_exists
    if data["wm_mode"] == "image" and not logo_exists:
        data["wm_mode"] = "text"
    return data


def save_watermark_settings(
    wm_mode: Optional[str] = None,
    logo_path: Optional[str] = None,
    position: Optional[str] = None,
    opacity: Optional[float] = None,
    scale_width: Optional[int] = None,
) -> dict:
    cur = get_watermark_settings()
    new_mode = cur["wm_mode"] if wm_mode is None else (wm_mode if wm_mode in ("text", "image") else "text")
    new_logo = cur["logo_path"] if logo_path is None else logo_path
    new_pos = cur["position"] if position is None else (position if position in VALID_WM_POSITIONS else "bottom-right")
    new_opacity = cur["opacity"] if opacity is None else max(0.1, min(1.0, round(float(opacity), 2)))
    new_scale = cur["scale_width"] if scale_width is None else max(60, min(400, int(scale_width)))

    with get_db() as conn:
        conn.execute(
            """
            UPDATE watermark_settings
            SET wm_mode = ?, logo_path = ?, position = ?, opacity = ?, scale_width = ?, updated_at = ?
            WHERE id = 1
            """,
            (new_mode, new_logo, new_pos, new_opacity, new_scale, datetime.now().isoformat()),
        )
        conn.commit()
    return get_watermark_settings()


def get_tiktok_cookie_material(user_id: int) -> tuple[Optional[str], str, str]:
    """Mengembalikan (cookie_file_path, sessionid, proxy_url) untuk TikTok Webcast API."""
    s = get_user_settings(user_id)
    mode = s.get("tiktok_auth_mode", "none")
    proxy = (s.get("proxy_url") or "").strip()
    cookie_file: Optional[str] = None
    sid = ""
    if mode == "account":
        acc = (s.get("account_cookies_path") or "").strip()
        if acc and Path(acc).is_file():
            cookie_file = acc
        sid = (s.get("sessionid") or "").strip()
    elif mode == "cookies":
        cp = (s.get("cookies_path") or "").strip()
        if cp and Path(cp).is_file():
            cookie_file = cp
    elif mode == "sessionid":
        sid = (s.get("sessionid") or "").strip()
    return cookie_file, sid, proxy


def resolve_ytdlp_auth_proxy_args(user_id: int, platform: str = "tiktok") -> list[str]:
    settings = get_user_settings(user_id)
    args: list[str] = []
    mode = settings.get("tiktok_auth_mode", "none")

    if mode == "browser":
        bname = (settings.get("browser_name") or "chrome").strip().lower()
        if bname in VALID_BROWSERS:
            args.extend(["--cookies-from-browser", bname])
    elif platform == "tiktok":
        if mode == "account":
            acc_path = settings.get("account_cookies_path", "").strip()
            if acc_path and Path(acc_path).is_file():
                args.extend(["--cookies", acc_path])
        elif mode == "sessionid":
            sid = settings.get("sessionid", "").strip()
            if sid:
                sid_file = COOKIES_DIR / f"user_{user_id}_sessionid.txt"
                cookie_content = (
                    "# Netscape HTTP Cookie File\n"
                    f".tiktok.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\t{sid}\n"
                    f".tiktok.com\tTRUE\t/\tTRUE\t2147483647\tsessionid_ss\t{sid}\n"
                )
                sid_file.write_text(cookie_content, encoding="utf-8")
                args.extend(["--cookies", str(sid_file)])
        elif mode == "cookies":
            cpath = settings.get("cookies_path", "").strip()
            if cpath and Path(cpath).is_file():
                args.extend(["--cookies", cpath])

    proxy_url = settings.get("proxy_url", "").strip()
    if proxy_url:
        args.extend(["--proxy", proxy_url])

    ffmpeg_bin = find_binary("ffmpeg")
    if ffmpeg_bin:
        args.extend(["--ffmpeg-location", str(Path(ffmpeg_bin).parent)])

    return args


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 150_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt, expected_hex = stored_hash.split("$", 1)
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 150_000)
    return hmac.compare_digest(dk.hex(), expected_hex)


def require_user(request: Request) -> dict:
    username = request.session.get("user")
    if not username:
        raise HTTPException(status_code=401, detail="Silakan login terlebih dahulu.")
    user = get_user_by_username(username)
    if not user:
        request.session.clear()
        raise HTTPException(status_code=401, detail="Sesi tidak valid. Silakan login kembali.")
    return user


def require_owner(user: dict = Depends(require_user)) -> dict:
    if user["role"] != "owner":
        raise HTTPException(status_code=403, detail="Akses khusus Owner.")
    return user


# ==========================================
# TELEGRAM BOT DELIVERY HELPERS
# ==========================================
def normalize_bot_token(raw_token: str) -> str:
    token = (raw_token or "").strip().strip('"').strip("'")
    # Jika user menempel URL lengkap api.telegram.org/bot.../
    m = re.search(r"api\.telegram\.org/bot([^/\s?]+)", token, re.IGNORECASE)
    if m:
        token = m.group(1)
    # Hapus awalan 'bot' jika ikut tertempel (mis. bot123456:AAH...)
    if re.match(r"^bot\d+:", token, re.IGNORECASE):
        token = token[3:]
    return token.strip()


def validate_telegram_token(bot_token: str) -> tuple[bool, str]:
    if not re.match(r"^\d+:[A-Za-z0-9_-]{25,}$", bot_token):
        return (
            False,
            "Format Bot Token tidak valid. Gunakan token asli dari @BotFather (contoh: 1234567890:AAH... tanpa kata 'bot').",
        )
    url = f"https://api.telegram.org/bot{bot_token}/getMe"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if data.get("ok"):
                bot_uname = (data.get("result") or {}).get("username", "")
                return True, f"@{bot_uname}" if bot_uname else "OK"
            return False, data.get("description") or "Token ditolak Telegram."
    except urllib.error.HTTPError as exc:
        return False, f"Bot Token ditolak Telegram (HTTP {exc.code}). Periksa kembali token dari @BotFather."
    except Exception as exc:
        return False, f"Gagal memverifikasi token ke Telegram: {exc}"


def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    reply_markup: Optional[dict] = None,
) -> tuple[bool, str]:
    bot_token = normalize_bot_token(bot_token)
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload: dict = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if data.get("ok"):
                return True, "Pesan terkirim"
            return False, data.get("description") or "Gagal mengirim pesan"
    except urllib.error.HTTPError as exc:
        err_raw = exc.read().decode("utf-8", errors="ignore")
        try:
            desc = json.loads(err_raw).get("description", err_raw)
        except Exception:
            desc = err_raw or str(exc)
        return False, f"HTTP {exc.code}: {desc}"
    except Exception as exc:
        return False, str(exc)


def send_telegram_document(
    bot_token: str,
    chat_id: str,
    file_path: Path,
    caption: str = "",
    reply_markup: Optional[dict] = None,
) -> tuple[bool, str]:
    boundary = f"----LokaBotBoundary{secrets.token_hex(12)}"
    safe_name = (
        file_path.name
        .replace('"', "_")
        .replace("\r", "")
        .replace("\n", "")
        .replace(";", "_")
    )
    file_size = file_path.stat().st_size

    prefix_parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        b'Content-Disposition: form-data; name="chat_id"\r\n\r\n',
        f"{chat_id}\r\n".encode("utf-8"),
    ]
    if caption:
        prefix_parts.extend([
            f"--{boundary}\r\n".encode("utf-8"),
            b'Content-Disposition: form-data; name="caption"\r\n\r\n',
            f"{caption}\r\n".encode("utf-8"),
            f"--{boundary}\r\n".encode("utf-8"),
            b'Content-Disposition: form-data; name="parse_mode"\r\n\r\n',
            b"HTML\r\n",
        ])
    if reply_markup:
        prefix_parts.extend([
            f"--{boundary}\r\n".encode("utf-8"),
            b'Content-Disposition: form-data; name="reply_markup"\r\n\r\n',
            f"{json.dumps(reply_markup)}\r\n".encode("utf-8"),
        ])
    prefix_parts.extend([
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="document"; filename="{safe_name}"\r\n'.encode("utf-8"),
        b"Content-Type: video/mp4\r\n\r\n",
    ])
    prefix_bytes = b"".join(prefix_parts)
    suffix_bytes = f"\r\n--{boundary}--\r\n".encode("utf-8")
    total_length = len(prefix_bytes) + file_size + len(suffix_bytes)

    conn = http.client.HTTPSConnection("api.telegram.org", timeout=300)
    try:
        conn.putrequest("POST", f"/bot{normalize_bot_token(bot_token)}/sendDocument")
        conn.putheader("Content-Type", f"multipart/form-data; boundary={boundary}")
        conn.putheader("Content-Length", str(total_length))
        conn.endheaders()

        conn.send(prefix_bytes)
        with file_path.open("rb") as f:
            while True:
                chunk = f.read(256 * 1024)
                if not chunk:
                    break
                conn.send(chunk)
        conn.send(suffix_bytes)

        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="ignore")
        data = json.loads(raw) if raw else {}
        if resp.status == 200 and data.get("ok"):
            return True, "Upload berhasil"
        return False, data.get("description") or f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)
    finally:
        conn.close()


def compress_video_for_telegram(src_file: Path, target_mb: int = TG_TARGET_COMPRESS_MB) -> Optional[Path]:
    ffmpeg_bin = find_binary("ffmpeg")
    if not ffmpeg_bin:
        return None
    duration = max(1, get_media_duration_seconds(src_file, 60))
    total_kbps = (target_mb * 8192) / duration
    audio_kbps = 128 if total_kbps >= 450 else 64
    video_kbps = max(120, int(total_kbps - audio_kbps))

    temp_out = src_file.parent / f"._tg_{src_file.name}"
    cmd = [
        ffmpeg_bin,
        "-y",
        "-i", str(src_file),
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-b:v", f"{video_kbps}k",
        "-maxrate", f"{int(video_kbps * 1.25)}k",
        "-bufsize", f"{int(video_kbps * 2)}k",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", f"{audio_kbps}k",
        "-movflags", "+faststart",
        str(temp_out),
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if proc.returncode == 0 and temp_out.exists() and temp_out.stat().st_size > 0:
            return temp_out
    except Exception:
        pass
    temp_out.unlink(missing_ok=True)
    return None


def deliver_recording_to_telegram(
    user_id: int,
    owner_username: str,
    file_path: Path,
    target_tiktok: str = "",
    allow_delete_local: bool = True,
    force_upload: bool = False,
) -> tuple[bool, str]:
    cfg = get_telegram_settings(user_id)
    if not cfg["bot_token"] or not cfg["chat_id"]:
        return False, "Bot Token atau Chat ID Telegram belum diisi."
    if not force_upload and not cfg["enabled"]:
        return False, "Telegram dinonaktifkan."

    size_bytes = file_path.stat().st_size
    size_mb = size_bytes / (1024 * 1024)
    dur_sec = get_media_duration_seconds(file_path, 0)
    dur_label = f"{dur_sec // 60}m {dur_sec % 60}d"
    raw_target = (target_tiktok or "").strip()
    if not raw_target:
        raw_target = f"@{file_path.parent.parent.name}" if file_path.parent != RECORDINGS_DIR else file_path.parent.name
    elif not raw_target.startswith(("@", "[")):
        raw_target = f"@{raw_target}"
    safe_target = html.escape(raw_target)
    safe_name = html.escape(file_path.name)

    kb_rows = [
        [
            {"text": "📁 File Rekaman", "callback_data": "menu:files"},
            {"text": "📊 Status Tugas", "callback_data": "menu:status"},
        ]
    ]
    pub_url = (cfg.get("public_base_url") or "").strip().rstrip("/")
    if pub_url.startswith(("http://", "https://")) and not any(h in pub_url.lower() for h in ("localhost", "127.0.0.1", "0.0.0.0")):
        kb_rows.append([{"text": "🌐 Buka Web Panel", "url": pub_url}])
    doc_kb = {"inline_keyboard": kb_rows}

    should_upload = force_upload or cfg["auto_upload"]
    if not should_upload:
        if cfg["notify_finish"]:
            msg = (
                f"<b>Rekaman Selesai — LokaBot</b>\n"
                f"Target: <code>{safe_target}</code>\n"
                f"File: <code>{safe_name}</code>\n"
                f"Durasi: {dur_label} | Ukuran: {size_mb:.2f} MB"
            )
            ok, info = send_telegram_message(cfg["bot_token"], cfg["chat_id"], msg, doc_kb)
            if ok:
                add_log("OK", f"[{owner_username}] Notifikasi selesai terkirim ke Telegram.")
            else:
                add_log("WARN", f"[{owner_username}] Gagal kirim notifikasi Telegram: {info}")
            return ok, info
        return True, "Tidak ada aksi Telegram."

    upload_target = file_path
    temp_tg_file: Optional[Path] = None
    compressed_note = ""

    try:
        if size_bytes > TG_MAX_UPLOAD_BYTES:
            if cfg["auto_compress_tg"]:
                add_log("INFO", f"[{owner_username}] Ukuran {size_mb:.2f} MB > 49 MB. Mengompresi sementara untuk Telegram...")
                temp_tg_file = compress_video_for_telegram(file_path, TG_TARGET_COMPRESS_MB)
                if temp_tg_file and temp_tg_file.stat().st_size <= TG_MAX_UPLOAD_BYTES:
                    upload_target = temp_tg_file
                    tg_mb = temp_tg_file.stat().st_size / (1024 * 1024)
                    compressed_note = f"\n<i>Dikompresi untuk Telegram: {size_mb:.2f} MB → {tg_mb:.2f} MB</i>"
                else:
                    msg = (
                        f"<b>Rekaman Selesai (Melebihi 50 MB) — LokaBot</b>\n"
                        f"Target: <code>{safe_target}</code>\n"
                        f"File: <code>{safe_name}</code> ({size_mb:.2f} MB, {dur_label})\n"
                        f"File terlalu besar untuk Bot API Telegram (maks 50 MB). Unduh melalui Web Panel."
                    )
                    send_telegram_message(cfg["bot_token"], cfg["chat_id"], msg, doc_kb)
                    add_log("WARN", f"[{owner_username}] Upload TG dilewati: file masih > 50 MB setelah kompresi.")
                    return False, "File masih melebihi limit 50 MB Telegram."
            else:
                msg = (
                    f"<b>Rekaman Selesai (Skip Upload &gt;50 MB) — LokaBot</b>\n"
                    f"Target: <code>{safe_target}</code>\n"
                    f"File: <code>{safe_name}</code> ({size_mb:.2f} MB, {dur_label})\n"
                    f"Aktifkan Kompresi Telegram atau unduh langsung di Web Panel."
                )
                send_telegram_message(cfg["bot_token"], cfg["chat_id"], msg, doc_kb)
                add_log("WARN", f"[{owner_username}] Upload TG dilewati: ukuran {size_mb:.2f} MB > 50 MB.")
                return False, "Ukuran file melebihi limit 50 MB Telegram."

        caption = (
            f"<b>LokaBot Recorder</b>\n"
            f"Target: <code>{safe_target}</code>\n"
            f"Durasi: {dur_label} | Ukuran: {upload_target.stat().st_size / (1024 * 1024):.2f} MB"
            f"{compressed_note}"
        )
        ok, info = send_telegram_document(cfg["bot_token"], cfg["chat_id"], upload_target, caption, doc_kb)
        if ok:
            add_log("OK", f"[{owner_username}] Berhasil upload ke Telegram: {file_path.name}")
            if allow_delete_local and cfg["delete_after_upload"] and file_path.exists():
                file_path.unlink(missing_ok=True)
                add_log("INFO", f"[{owner_username}] File lokal dihapus otomatis setelah upload TG: {file_path.name}")
        else:
            add_log("ERROR", f"[{owner_username}] Gagal upload ke Telegram ({file_path.name}): {info}")
            if cfg["notify_finish"]:
                send_telegram_message(
                    cfg["bot_token"],
                    cfg["chat_id"],
                    f"<b>Rekaman Selesai (Gagal Upload) — LokaBot</b>\nTarget: <code>{safe_target}</code>\nFile: <code>{safe_name}</code>\nError: {html.escape(info)}",
                    doc_kb,
                )
        return ok, info
    finally:
        if temp_tg_file and temp_tg_file.exists():
            temp_tg_file.unlink(missing_ok=True)


# ==========================================
# FFMPEG, WATERMARK (PNG / TEXT) & MEDIA HELPERS
# ==========================================
def find_system_font() -> Optional[str]:
    candidates = [
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    ]
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


def get_drawtext_position(position: str, margin: int = 24) -> str:
    pos_map = {
        "top-left": f"x={margin}:y={margin}",
        "top-right": f"x=w-tw-{margin}:y={margin}",
        "bottom-left": f"x={margin}:y=h-th-{margin}",
        "bottom-right": f"x=w-tw-{margin}:y=h-th-{margin}",
    }
    return pos_map.get(position, pos_map["bottom-right"])


def get_overlay_position(position: str, margin: int = 24) -> str:
    pos_map = {
        "top-left": f"x={margin}:y={margin}",
        "top-right": f"x=W-w-{margin}:y={margin}",
        "bottom-left": f"x={margin}:y=H-h-{margin}",
        "bottom-right": f"x=W-w-{margin}:y=H-h-{margin}",
    }
    return pos_map.get(position, pos_map["bottom-right"])


def build_text_watermark_filter(text: str, position: str, opacity: float, use_fontfile: bool = True) -> str:
    font_arg = ""
    if use_fontfile:
        font_path = find_system_font()
        if font_path:
            escaped_font = font_path.replace("\\", "/").replace(":", "\\:")
            font_arg = f"fontfile={escaped_font}:"
    alpha = max(0.1, min(1.0, float(opacity)))
    box_alpha = round(alpha * 0.5, 2)
    pos_expr = get_drawtext_position(position)
    return (
        f"drawtext={font_arg}text='{text}':"
        f"fontcolor=white@{alpha:.2f}:fontsize=28:"
        f"box=1:boxcolor=black@{box_alpha:.2f}:boxborderw=8:"
        f"{pos_expr}"
    )


def build_image_watermark_filter_complex(position: str, opacity: float, scale_width: int) -> str:
    alpha = max(0.1, min(1.0, float(opacity)))
    width = max(60, min(400, int(scale_width)))
    pos_expr = get_overlay_position(position)
    return (
        f"[1:v]scale={width}:-1,format=rgba,colorchannelmixer=aa={alpha:.2f}[wm];"
        f"[0:v][wm]overlay={pos_expr},format=yuv420p[outv]"
    )


def get_media_duration_seconds(file_path: Path, fallback_seconds: float) -> int:
    ffprobe_bin = find_binary("ffprobe")
    if ffprobe_bin:
        cmd = [
            ffprobe_bin,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(file_path),
        ]
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15)
            if proc.returncode == 0 and proc.stdout.strip():
                return max(1, int(round(float(proc.stdout.strip()))))
        except Exception:
            pass
    return max(1, int(round(fallback_seconds)))


# ==========================================
# MULTI-PLATFORM LIVE CHECK & FORMAT HELPERS
# ==========================================
def fetch_live_info(platform: str, raw_target: str, user_id: int) -> dict:
    norm = normalize_target(platform, raw_target)
    plat = norm["platform"]
    extra_args = resolve_ytdlp_auth_proxy_args(user_id, platform=plat)
    cookie_file, sid, proxy_url = get_tiktok_cookie_material(user_id)
    return check_live_stream(
        platform=plat,
        raw_target=raw_target,
        ytdlp_cmd=get_ytdlp_cmd(),
        extra_args=extra_args,
        proxy_url=proxy_url,
        tiktok_cookie_file=cookie_file,
        tiktok_sessionid=sid,
    )


# ==========================================
# RECORDER MANAGER
# ==========================================
def _graceful_stop_process(proc: Optional[subprocess.Popen]) -> None:
    if not proc or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            try:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            except Exception:
                proc.terminate()
        else:
            proc.send_signal(signal.SIGINT)
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class RecorderTask:
    def __init__(
        self,
        owner_user: dict,
        username: str,
        mode: str,
        interval: int,
        duration: Optional[int],
        quality: str = "best",
        compress_before_save: bool = False,
        compress_preset: str = "balanced",
        add_watermark: bool = True,
        platform: str = "tiktok",
        direct_stream_url: Optional[str] = None,
        stream_title: Optional[str] = None,
    ):
        self.id = str(uuid.uuid4())[:8]
        self.owner_id = owner_user["id"]
        self.owner_username = owner_user["username"]
        self.owner_role = owner_user["role"]

        norm = normalize_target(platform, username)
        self.platform = norm["platform"]
        self.platform_label = PLATFORMS.get(self.platform, PLATFORMS["custom"])["label"]
        self.target_raw = username.strip()
        self.stream_url = norm["url"]
        self.username = norm["clean_name"]
        self.display_target = norm["display_target"]

        self.mode = mode
        self.interval = max(15, int(interval))
        self.duration = int(duration) if (duration and int(duration) > 0) else None
        self.quality = quality or "best"
        self.compress_before_save = bool(compress_before_save)
        self.compress_preset = compress_preset if compress_preset in COMPRESS_PRESETS else "balanced"
        self.add_watermark = True if self.owner_role == "free" else bool(add_watermark)
        self.direct_stream_url = (direct_stream_url or "").strip()
        self.live_meta: dict = {}
        self.stream_title = (stream_title or "").strip()
        self.host_name = self.display_target

        self.status = "Memulai..."
        self.created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.stop_event = threading.Event()
        self.force_abort = threading.Event()
        self.process: Optional[subprocess.Popen] = None
        self.thread = threading.Thread(target=self._run_safe, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self, abort_postprocess: bool = False) -> None:
        self.stop_event.set()
        if abort_postprocess:
            self.force_abort.set()
        _graceful_stop_process(self.process)
        if abort_postprocess or self.status not in ("Memproses Video...", "Upload ke Telegram..."):
            self.status = "Dihentikan"
        add_log("WARN", f"[{self.owner_username}] Tugas {self.platform_label} {self.display_target} ({self.id}) dihentikan.")

    def _check_live(self) -> dict:
        info = fetch_live_info(self.platform, self.target_raw, self.owner_id)
        self.live_meta = info
        if info.get("live"):
            self.stream_title = info.get("title") or self.stream_title
            self.host_name = info.get("display_name") or self.display_target
            picked = pick_direct_url_for_quality(info.get("formats") or [], self.quality)
            if picked:
                self.direct_stream_url = picked
        return info

    def _build_format_args(self) -> list[str]:
        q = self.quality.strip()
        if not q or q == "best" or q.startswith("direct:"):
            return []
        if q.startswith("fmt:"):
            fmt_id = q.split(":", 1)[1]
            return ["-f", f"{fmt_id}/best"]
        if q.isdigit():
            return ["-f", f"bestvideo[height<={q}]+bestaudio/best[height<={q}]/best"]
        return []

    def _effective_duration(self) -> Optional[int]:
        fresh_user = get_user_by_id(self.owner_id)
        if not fresh_user:
            return 0
        self.owner_role = fresh_user["role"]
        if self.owner_role == "free":
            self.add_watermark = True
            rem = get_remaining_seconds(fresh_user)
            if rem is not None:
                if rem <= 0:
                    return 0
                if self.duration:
                    return min(self.duration, rem)
                return rem
        return self.duration

    def _notify_telegram_start(self) -> None:
        cfg = get_telegram_settings(self.owner_id)
        if not (cfg["enabled"] and cfg["notify_start"] and cfg["bot_token"] and cfg["chat_id"]):
            return

        def _send():
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            title_line = f"\nJudul: <i>{html.escape(self.stream_title[:120])}</i>" if self.stream_title else ""
            msg = (
                f"<b>Mulai Merekam Live — LokaBot</b>\n"
                f"Platform: <b>{html.escape(self.platform_label)}</b>\n"
                f"Target: <code>{html.escape(self.display_target)}</code>{title_line}\n"
                f"Mode: {self.mode.capitalize()} | Kualitas: {html.escape(self.quality)}\n"
                f"Waktu: {now_str}"
            )
            kb = {
                "inline_keyboard": [[
                    {"text": "⏹ Stop Rekaman Ini", "callback_data": f"stop:{self.id}"},
                    {"text": "📊 Status Tugas", "callback_data": "menu:status"},
                ]]
            }
            clean_tok = normalize_bot_token(cfg["bot_token"])
            ok, info = send_telegram_message(clean_tok, cfg["chat_id"], msg, kb)
            if not ok:
                add_log("WARN", f"[{self.owner_username}] Gagal kirim notifikasi mulai TG: {info}")

        threading.Thread(target=_send, daemon=True).start()

    def _run_ffmpeg_cmd(self, cmd: list[str], effective_dur: Optional[int] = None) -> tuple[int, str, float]:
        started_at = time.time()
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creationflags,
        )
        while self.process.poll() is None:
            if self.force_abort.is_set() or (effective_dur is not None and self.stop_event.is_set()):
                _graceful_stop_process(self.process)
                break
            if effective_dur and (time.time() - started_at) >= effective_dur + 4:
                _graceful_stop_process(self.process)
                break
            time.sleep(0.5)

        stderr_tail = ""
        try:
            _, err = self.process.communicate(timeout=3)
            if err:
                lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
                stderr_tail = lines[-1] if lines else ""
        except Exception:
            pass
        ret_code = self.process.returncode if self.process.returncode is not None else -1
        self.process = None
        return ret_code, stderr_tail, time.time() - started_at

    def _postprocess_video(self, raw_file: Path, final_file: Path) -> bool:
        ffmpeg_bin = find_binary("ffmpeg")
        if not ffmpeg_bin:
            add_log("ERROR", f"[{self.owner_username}] FFmpeg tidak ditemukan! Instal FFmpeg untuk Watermark/Kompresi.")
            if self.owner_role == "free" and self.add_watermark:
                raw_file.unlink(missing_ok=True)
                return False
            os.replace(raw_file, final_file)
            return True

        raw_mb = raw_file.stat().st_size / (1024 * 1024)
        preset_cfg = COMPRESS_PRESETS.get(self.compress_preset, COMPRESS_PRESETS["balanced"])
        crf = preset_cfg["crf"] if self.compress_before_save else "20"
        wm_cfg = get_watermark_settings()
        use_logo_png = self.add_watermark and wm_cfg["wm_mode"] == "image" and wm_cfg["has_logo"]

        actions = []
        if self.add_watermark:
            wm_kind = "Logo PNG" if use_logo_png else "Teks LokaBot"
            actions.append(f"WM {wm_kind} ({wm_cfg['position']}, {int(wm_cfg['opacity'] * 100)}%)")
        if self.compress_before_save:
            actions.append(f"Kompresi {preset_cfg['label']}")
        action_label = " + ".join(actions)

        self.status = "Memproses Video..."
        add_log("INFO", f"[{self.owner_username}] {action_label} untuk {self.display_target} ({raw_mb:.2f} MB)...")

        def _build_cmd(use_fontfile: bool = True) -> list[str]:
            cmd = [ffmpeg_bin, "-y", "-i", str(raw_file)]
            if use_logo_png:
                fc = build_image_watermark_filter_complex(
                    position=wm_cfg["position"],
                    opacity=wm_cfg["opacity"],
                    scale_width=wm_cfg["scale_width"],
                )
                cmd.extend(["-i", wm_cfg["logo_path"], "-filter_complex", fc, "-map", "[outv]", "-map", "0:a?"])
            elif self.add_watermark:
                vf = build_text_watermark_filter("LokaBot", wm_cfg["position"], wm_cfg["opacity"], use_fontfile=use_fontfile)
                cmd.extend(["-vf", vf, "-pix_fmt", "yuv420p"])
            else:
                cmd.extend(["-pix_fmt", "yuv420p"])

            cmd.extend([
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", crf,
                "-c:a", "aac",
                "-b:a", "128k",
                "-movflags", "+faststart",
                str(final_file),
            ])
            return cmd

        ret_code, err_tail, _ = self._run_ffmpeg_cmd(_build_cmd(use_fontfile=True))
        if ret_code != 0 and self.add_watermark and not use_logo_png and not self.force_abort.is_set():
            final_file.unlink(missing_ok=True)
            ret_code, err_tail, _ = self._run_ffmpeg_cmd(_build_cmd(use_fontfile=False))

        if ret_code == 0 and final_file.exists() and final_file.stat().st_size > 0:
            final_mb = final_file.stat().st_size / (1024 * 1024)
            raw_file.unlink(missing_ok=True)
            add_log("OK", f"[{self.owner_username}] Tersimpan ({action_label}): {final_file.name} ({raw_mb:.2f} MB -> {final_mb:.2f} MB)")
            return True

        final_file.unlink(missing_ok=True)
        err_note = f" ({err_tail})" if err_tail else ""
        if self.owner_role == "free" and self.add_watermark:
            raw_file.unlink(missing_ok=True)
            add_log("ERROR", f"[{self.owner_username}] Gagal memasang Watermark LokaBot{err_note}. File dibatalkan.")
            return False

        os.replace(raw_file, final_file)
        add_log("WARN", f"[{self.owner_username}] Post-proses gagal/dibatalkan{err_note}. File asli disimpan: {final_file.name}")
        return True

    def _record_via_direct_ffmpeg(self, direct_url: str, record_target: Path, effective_dur: Optional[int]) -> tuple[bool, str, float]:
        ffmpeg_bin = find_binary("ffmpeg")
        if not ffmpeg_bin or not direct_url:
            return False, "FFmpeg atau direct URL tidak tersedia", 0.0

        cmd = [
            ffmpeg_bin,
            "-y",
            "-loglevel", "warning",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
            "-headers", f"Referer: https://www.tiktok.com/\r\nUser-Agent: {BROWSER_UA}\r\n",
            "-i", direct_url,
        ]
        if effective_dur:
            cmd.extend(["-t", str(effective_dur)])
        cmd.extend(["-c", "copy", "-movflags", "+faststart", str(record_target)])

        ret_code, err_tail, elapsed = self._run_ffmpeg_cmd(cmd, effective_dur=effective_dur or 0)
        ok = record_target.exists() and record_target.stat().st_size > 0
        return ok, err_tail, elapsed

    def _record_via_ytdlp(self, record_target: Path, effective_dur: Optional[int]) -> tuple[bool, str, float]:
        extra_args = resolve_ytdlp_auth_proxy_args(self.owner_id, platform=self.platform)
        cmd = [
            *get_ytdlp_cmd(),
            "--no-part",
            "--no-playlist",
            "--user-agent", BROWSER_UA,
            "--remux-video", "mp4",
            "--merge-output-format", "mp4",
            *extra_args,
            *self._build_format_args(),
            "-o", str(record_target),
        ]
        if effective_dur:
            cmd.extend(["--downloader", "ffmpeg", "--downloader-args", f"ffmpeg_i:-t {effective_dur}"])
        cmd.append(self.stream_url)

        started_at = time.time()
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        self.process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creationflags,
        )
        while self.process.poll() is None:
            if self.stop_event.is_set():
                _graceful_stop_process(self.process)
                break
            if effective_dur and (time.time() - started_at) >= effective_dur + 4:
                _graceful_stop_process(self.process)
                break
            time.sleep(0.5)

        yt_err_tail = ""
        try:
            _, err = self.process.communicate(timeout=3)
            if err:
                lines = [ln.strip() for ln in err.splitlines() if ln.strip()]
                yt_err_tail = lines[-1] if lines else ""
        except Exception:
            pass
        self.process = None
        elapsed = time.time() - started_at
        ok = record_target.exists() and record_target.stat().st_size > 0
        return ok, yt_err_tail, elapsed

    def _locate_temp_output(self, date_dir: Path, expected_target: Path) -> Optional[Path]:
        if expected_target.exists() and expected_target.stat().st_size > 0:
            return expected_target
        stem = f"._tmp_{self.id}"
        for cand in sorted(date_dir.glob(f"{stem}*")):
            if cand.is_file() and not cand.name.endswith((".part", ".ytdl")) and cand.stat().st_size > 0:
                return cand
        return None

    def _cleanup_temp_outputs(self, date_dir: Path) -> None:
        stem = f"._tmp_{self.id}"
        for cand in list(date_dir.glob(f"{stem}*")):
            if cand.is_file():
                cand.unlink(missing_ok=True)

    def _record_once(self) -> bool:
        effective_dur = self._effective_duration()
        if effective_dur == 0:
            self.status = "Kuota Harian Habis"
            add_log("WARN", f"[{self.owner_username}] Kuota rekaman harian 30 menit telah habis.")
            return False

        now_start = datetime.now()
        date_str = now_start.strftime("%Y-%m-%d")
        time_str = now_start.strftime("%H-%M-%S")
        safe_user = sanitize_folder_name(self.username)
        date_dir = RECORDINGS_DIR / safe_user / date_str
        date_dir.mkdir(parents=True, exist_ok=True)

        # Pastikan judul live tersedia untuk nama file "@namauser - [judul live].mp4"
        if not self.stream_title:
            cached_title = (self.live_meta or {}).get("title") or ""
            if cached_title:
                self.stream_title = cached_title
            else:
                try:
                    info_meta = fetch_live_info(self.platform, self.target_raw, self.owner_id)
                    if info_meta.get("title"):
                        self.stream_title = str(info_meta["title"]).strip()
                    if not self.direct_stream_url and info_meta.get("live"):
                        picked = pick_direct_url_for_quality(info_meta.get("formats") or [], self.quality)
                        if picked:
                            self.direct_stream_url = picked
                except Exception:
                    pass

        needs_post = self.compress_before_save or self.add_watermark
        # Rekam ke file sementara ASCII agar aman dari karakter khusus/emoji pada judul live
        record_target = date_dir / f"._tmp_{self.id}.mp4"

        self.status = "Merekam"
        flags = []
        if self.add_watermark:
            flags.append("WM")
        if self.compress_before_save:
            flags.append(f"Kompres:{self.compress_preset}")
        if effective_dur:
            flags.append(f"Maks:{effective_dur}d")
        flag_str = f" | {', '.join(flags)}" if flags else ""
        add_log("OK", f"[{self.owner_username}] Mulai merekam [{self.platform_label}] @{safe_user} ({self.quality}{flag_str})")
        self._notify_telegram_start()

        recorded_ok = False
        err_tail = ""
        elapsed = 0.0
        _, _, proxy_url = get_tiktok_cookie_material(self.owner_id)
        can_use_direct = (
            self.platform == "tiktok"
            and bool(self.direct_stream_url)
            and not proxy_url
            and bool(find_binary("ffmpeg"))
        )

        if can_use_direct:
            recorded_ok, err_tail, elapsed = self._record_via_direct_ffmpeg(self.direct_stream_url, record_target, effective_dur)
            if not recorded_ok and not self.stop_event.is_set():
                add_log("WARN", f"[{self.owner_username}] Direct stream TikTok gagal ({err_tail or 'timeout'}), mencoba fallback yt-dlp...")
                recorded_ok, err_tail, elapsed = self._record_via_ytdlp(record_target, effective_dur)
        else:
            recorded_ok, err_tail, elapsed = self._record_via_ytdlp(record_target, effective_dur)

        actual_raw = self._locate_temp_output(date_dir, record_target)
        if actual_raw and actual_raw.stat().st_size > 0:
            actual_sec = get_media_duration_seconds(actual_raw, elapsed)
            add_daily_used_seconds(self.owner_id, actual_sec)

            title_for_file = self.stream_title or (self.live_meta or {}).get("title") or ""
            with _file_save_lock:
                _, final_file, final_user, final_title, final_date = build_recording_target(
                    records_root=RECORDINGS_DIR,
                    namauser=safe_user,
                    stream_title=title_for_file,
                    date_str=date_str,
                    fallback_time=time_str,
                )
                try:
                    final_file.touch(exist_ok=False)
                except FileExistsError:
                    _, final_file, final_user, final_title, final_date = build_recording_target(
                        records_root=RECORDINGS_DIR,
                        namauser=safe_user,
                        stream_title=f"{title_for_file or f'Live {time_str}'} {self.id}",
                        date_str=date_str,
                        fallback_time=time_str,
                    )
                    final_file.touch(exist_ok=True)

            saved_ok = True
            if needs_post and not self.force_abort.is_set():
                saved_ok = self._postprocess_video(actual_raw, final_file)
            else:
                os.replace(actual_raw, final_file)
                size_mb = final_file.stat().st_size / (1024 * 1024)
                add_log("OK", f"[{self.owner_username}] Rekaman tersimpan: {final_user}/{final_date}/{final_file.name} ({size_mb:.2f} MB)")

            self._cleanup_temp_outputs(date_dir)

            if saved_ok and final_file.exists() and final_file.stat().st_size > 0:
                rel_path = final_file.relative_to(RECORDINGS_DIR).as_posix()
                register_recording_meta(
                    rel_path=rel_path,
                    owner_id=self.owner_id,
                    owner_username=self.owner_username,
                    target_username=final_user,
                    platform=self.platform,
                    stream_title=final_title,
                    recorded_date=final_date,
                )
                if not self.force_abort.is_set():
                    tg_cfg = get_telegram_settings(self.owner_id)
                    if tg_cfg["enabled"] and tg_cfg["bot_token"] and tg_cfg["chat_id"]:
                        self.status = "Upload ke Telegram..." if tg_cfg["auto_upload"] else "Mengirim Notifikasi..."
                        deliver_recording_to_telegram(
                            user_id=self.owner_id,
                            owner_username=self.owner_username,
                            file_path=final_file,
                            target_tiktok=f"[{self.platform_label}] @{final_user}",
                            allow_delete_local=True,
                            force_upload=False,
                        )
            else:
                if final_file.exists() and final_file.stat().st_size == 0:
                    final_file.unlink(missing_ok=True)
            return True

        self._cleanup_temp_outputs(date_dir)
        cleanup_empty_dirs(date_dir, RECORDINGS_DIR)
        err_info = f" ({err_tail})" if err_tail else ""
        add_log("WARN", f"[{self.owner_username}] Sesi rekaman {self.display_target} berakhir tanpa file valid{err_info}.")
        return True

    def _run_safe(self) -> None:
        try:
            self._run()
        except Exception as exc:
            self.status = "Error"
            add_log("ERROR", f"[{self.owner_username}] Error tak terduga pada {self.display_target}: {exc}")

    def _run(self) -> None:
        if self.mode == "manual":
            self.status = "Memeriksa Live"
            info = self._check_live()
            if info.get("live"):
                ok = self._record_once()
                if ok and not self.stop_event.is_set():
                    self.status = "Selesai"
            else:
                self.status = "Tidak Live"
                add_log("WARN", f"[{self.owner_username}] {info.get('message') or f'{self.display_target} sedang tidak live.'}")
            return

        add_log("INFO", f"[{self.owner_username}] Memantau [{self.platform_label}] {self.display_target} setiap {self.interval} detik.")
        while not self.stop_event.is_set():
            if self._effective_duration() == 0:
                self.status = "Kuota Harian Habis"
                add_log("WARN", f"[{self.owner_username}] Pemantauan {self.display_target} berhenti: kuota 30 mnt habis.")
                return

            self.status = "Memantau"
            info = self._check_live()
            if info.get("live"):
                add_log("OK", f"[{self.owner_username}] [{self.platform_label}] {self.display_target} terdeteksi LIVE!")
                ok = self._record_once()
                if not ok:
                    return
            else:
                self.status = f"Menunggu ({self.interval}d)"

            for _ in range(self.interval):
                if self.stop_event.is_set():
                    break
                time.sleep(1)

        self.status = "Dihentikan"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "owner_username": self.owner_username,
            "platform": self.platform,
            "platform_label": self.platform_label,
            "username": self.username,
            "display_target": self.display_target,
            "stream_title": self.stream_title,
            "host_name": self.host_name,
            "mode": self.mode,
            "interval": self.interval,
            "duration": self.duration,
            "quality": self.quality,
            "compress_before_save": self.compress_before_save,
            "compress_preset": self.compress_preset,
            "add_watermark": self.add_watermark,
            "status": self.status,
            "created_at": self.created_at,
            "active": self.thread.is_alive() and not self.stop_event.is_set(),
        }


tasks: dict[str, RecorderTask] = {}


# ==========================================
# SHARED TASK & RECORDING OPERATIONS (WEB + TELEGRAM)
# ==========================================
def get_active_telegram_routes() -> dict[str, dict[str, int]]:
    routes: dict[str, dict[str, int]] = {}
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT ts.user_id, ts.bot_token, ts.chat_id, u.role
            FROM telegram_settings ts
            JOIN users u ON u.id = ts.user_id
            WHERE ts.enabled = 1 AND ts.bot_commands = 1 AND ts.bot_token != '' AND ts.chat_id != ''
            ORDER BY CASE WHEN u.role = 'owner' THEN 1 ELSE 0 END ASC
            """
        ).fetchall()
    for r in rows:
        token = normalize_bot_token(r["bot_token"])
        cid = r["chat_id"].strip()
        if token and cid:
            routes.setdefault(token, {})[cid] = r["user_id"]
    return routes


def start_task_for_user(user: dict, data: dict) -> tuple[bool, str, Optional[dict]]:
    raw_target = str(data.get("username", "")).strip()
    platform = str(data.get("platform") or "tiktok").strip().lower()
    mode = data.get("mode", "automatic")
    if not raw_target:
        return False, "Username atau URL target wajib diisi.", None
    if mode not in ("manual", "automatic"):
        return False, "Mode tidak valid.", None

    if user["role"] == "free":
        rem = get_remaining_seconds(user)
        if rem is not None and rem <= 0:
            return False, "Kuota rekaman harian (30 menit) untuk akun Free sudah habis.", None
        active_own = [
            t for t in tasks.values()
            if t.owner_id == user["id"] and t.thread.is_alive() and not t.stop_event.is_set()
        ]
        if len(active_own) >= 1:
            return False, "Akun Free hanya dapat menjalankan 1 tugas aktif pada satu waktu.", None

    use_watermark = True if user["role"] == "free" else bool(data.get("add_watermark", True))
    task = RecorderTask(
        owner_user=user,
        username=raw_target,
        mode=mode,
        interval=int(data.get("interval") or 60),
        duration=data.get("duration"),
        quality=str(data.get("quality") or "best"),
        compress_before_save=bool(data.get("compress_before_save", False)),
        compress_preset=str(data.get("compress_preset") or "balanced"),
        add_watermark=use_watermark,
        platform=platform,
        direct_stream_url=data.get("direct_stream_url"),
        stream_title=data.get("stream_title"),
    )
    tasks[task.id] = task
    task.start()
    return True, "Tugas dimulai.", task.to_dict()


def list_tasks_for_user(user: dict) -> list[dict]:
    return [
        t.to_dict()
        for t in reversed(list(tasks.values()))
        if user["role"] == "owner" or t.owner_id == user["id"]
    ]


def stop_task_by_ref(user: dict, ref: str) -> tuple[bool, str]:
    clean_ref = sanitize_folder_name(ref.strip()).lower()
    task = tasks.get(ref.strip())
    if task and (user["role"] == "owner" or task.owner_id == user["id"]):
        task.stop(abort_postprocess=False)
        return True, f"Tugas {task.id} (@{task.username}) dihentikan."

    matched = [
        t for t in tasks.values()
        if t.username.lower() == clean_ref
        and (user["role"] == "owner" or t.owner_id == user["id"])
        and t.thread.is_alive()
        and not t.stop_event.is_set()
    ]
    if not matched:
        return False, f"Tidak ditemukan tugas aktif dengan ID atau username '{ref}'."

    for t in matched:
        t.stop(abort_postprocess=False)
    return True, f"{len(matched)} tugas aktif untuk @{matched[0].username} dihentikan."


def stop_all_tasks_for_user(user: dict) -> int:
    stopped = 0
    for t in list(tasks.values()):
        if (user["role"] == "owner" or t.owner_id == user["id"]) and t.thread.is_alive() and not t.stop_event.is_set():
            t.stop(abort_postprocess=False)
            stopped += 1
    return stopped


def register_recording_meta(
    rel_path: str,
    owner_id: int,
    owner_username: str,
    target_username: str,
    platform: str,
    stream_title: str,
    recorded_date: str,
) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO recordings_meta (
                rel_path, owner_id, owner_username, target_username,
                platform, stream_title, recorded_date, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                owner_id = excluded.owner_id,
                owner_username = excluded.owner_username,
                target_username = excluded.target_username,
                platform = excluded.platform,
                stream_title = excluded.stream_title,
                recorded_date = excluded.recorded_date
            """,
            (
                rel_path,
                owner_id,
                owner_username,
                target_username,
                platform,
                stream_title,
                recorded_date,
                datetime.now().isoformat(),
            ),
        )
        conn.commit()


def get_recording_meta(rel_path: str) -> Optional[dict]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM recordings_meta WHERE rel_path = ?", (rel_path,)).fetchone()
        return dict(row) if row else None


def get_all_recording_meta_map() -> dict[str, dict]:
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM recordings_meta").fetchall()
        return {r["rel_path"]: dict(r) for r in rows}


def delete_recording_meta(rel_path: str) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM recordings_meta WHERE rel_path = ?", (rel_path,))
        conn.commit()


def cleanup_empty_dirs(start_dir: Path, stop_root: Path) -> None:
    """Menghapus folder tanggal/user jika sudah kosong tanpa menghapus folder root Records."""
    try:
        root_resolved = stop_root.resolve()
        cur = start_dir.resolve()
        while cur != root_resolved and cur.is_relative_to(root_resolved):
            if any(cur.iterdir()):
                break
            cur.rmdir()
            cur = cur.parent
    except Exception:
        pass


def _is_temp_recording_name(name: str) -> bool:
    return name.startswith(("._tmp_", "._temp_", "._tg_"))


def _resolve_allowed_recording(file_path: str, user: dict) -> Path:
    norm_rel = (file_path or "").replace("\\", "/").lstrip("/")
    if norm_rel.startswith(LEGACY_PREFIX):
        sub_rel = norm_rel[len(LEGACY_PREFIX):]
        allowed_root = LEGACY_RECORDINGS_DIR.resolve() if user["role"] == "owner" else (LEGACY_RECORDINGS_DIR / user["username"]).resolve()
        target = (LEGACY_RECORDINGS_DIR / sub_rel).resolve()
        if not target.is_relative_to(allowed_root) or not target.is_file():
            raise HTTPException(status_code=404, detail="File tidak ditemukan.")
        return target

    root_resolved = RECORDINGS_DIR.resolve()
    target = (RECORDINGS_DIR / norm_rel).resolve()
    if not target.is_relative_to(root_resolved) or not target.is_file():
        raise HTTPException(status_code=404, detail="File tidak ditemukan.")

    if user["role"] != "owner":
        canon_rel = target.relative_to(root_resolved).as_posix()
        meta = get_recording_meta(canon_rel)
        if not meta or int(meta["owner_id"]) != int(user["id"]):
            raise HTTPException(status_code=404, detail="File tidak ditemukan.")
    return target


def list_recordings_for_user(user: dict) -> list[dict]:
    files = []
    meta_map = get_all_recording_meta_map()

    if RECORDINGS_DIR.exists():
        root_resolved = RECORDINGS_DIR.resolve()
        for path in RECORDINGS_DIR.rglob("*.mp4"):
            if _is_temp_recording_name(path.name):
                continue
            try:
                rel_path = path.resolve().relative_to(root_resolved).as_posix()
            except ValueError:
                continue
            meta = meta_map.get(rel_path)
            if user["role"] != "owner":
                if not meta or int(meta["owner_id"]) != int(user["id"]):
                    continue
            stat = path.stat()
            if stat.st_size == 0:
                continue
            folder_rel = path.parent.resolve().relative_to(root_resolved).as_posix()
            files.append({
                "name": path.name,
                "path": rel_path,
                "folder": f"Records/{folder_rel}" if folder_rel != "." else "Records",
                "target_user": (meta or {}).get("target_username") or (path.parent.parent.name if path.parent != RECORDINGS_DIR else ""),
                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })

    # Fallback read-only untuk rekaman lama di folder recordings\
    if LEGACY_RECORDINGS_DIR.exists():
        legacy_root = LEGACY_RECORDINGS_DIR.resolve()
        scan_legacy = LEGACY_RECORDINGS_DIR if user["role"] == "owner" else (LEGACY_RECORDINGS_DIR / user["username"])
        if scan_legacy.exists():
            for path in scan_legacy.rglob("*.mp4"):
                if _is_temp_recording_name(path.name):
                    continue
                try:
                    sub_rel = path.resolve().relative_to(legacy_root).as_posix()
                except ValueError:
                    continue
                stat = path.stat()
                if stat.st_size == 0:
                    continue
                folder_sub = path.parent.resolve().relative_to(legacy_root).as_posix()
                files.append({
                    "name": path.name,
                    "path": f"{LEGACY_PREFIX}{sub_rel}",
                    "folder": f"recordings/{folder_sub}" if folder_sub != "." else "recordings",
                    "target_user": path.parent.name,
                    "size_mb": round(stat.st_size / (1024 * 1024), 2),
                    "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                })

    files.sort(key=lambda x: x["modified"], reverse=True)
    return files


def send_recording_for_user(user: dict, rel_path: str) -> tuple[bool, str]:
    try:
        target = _resolve_allowed_recording(rel_path, user)
    except HTTPException as exc:
        return False, exc.detail
    cfg = get_telegram_settings(user["id"])
    if not cfg["bot_token"] or not cfg["chat_id"]:
        return False, "Bot Token atau Chat ID belum diisi."

    norm_rel = (rel_path or "").replace("\\", "/").lstrip("/")
    meta = None if norm_rel.startswith(LEGACY_PREFIX) else get_recording_meta(norm_rel)
    if meta:
        target_label = f"@{meta['target_username']}"
    elif norm_rel.startswith(LEGACY_PREFIX):
        target_label = target.parent.name
    else:
        target_label = f"@{target.parent.parent.name}" if target.parent != RECORDINGS_DIR else target.parent.name

    threading.Thread(
        target=deliver_recording_to_telegram,
        kwargs={
            "user_id": user["id"],
            "owner_username": user["username"],
            "file_path": target,
            "target_tiktok": target_label,
            "allow_delete_local": False,
            "force_upload": True,
        },
        daemon=True,
    ).start()
    return True, f"Mengunggah {target.name} ke Telegram."


def delete_recording_for_user(user: dict, rel_path: str) -> tuple[bool, str]:
    try:
        target = _resolve_allowed_recording(rel_path, user)
    except HTTPException as exc:
        return False, exc.detail
    norm_rel = (rel_path or "").replace("\\", "/").lstrip("/")
    stop_root = LEGACY_RECORDINGS_DIR if norm_rel.startswith(LEGACY_PREFIX) else RECORDINGS_DIR
    parent_dir = target.parent
    target.unlink(missing_ok=True)
    if not norm_rel.startswith(LEGACY_PREFIX):
        delete_recording_meta(norm_rel)
    cleanup_empty_dirs(parent_dir, stop_root)
    add_log("WARN", f"[{user['username']}] File rekaman dihapus: {target.name}")
    return True, f"File {target.name} berhasil dihapus."


def get_task_snapshot_by_id(task_id: str) -> Optional[dict]:
    t = tasks.get((task_id or "").strip())
    return t.to_dict() if t else None


tg_bot_manager = TelegramBotManager(
    get_bot_routes=get_active_telegram_routes,
    get_user_by_id=get_user_by_id,
    get_user_tg_settings=get_telegram_settings,
    get_quota_info=lambda u: {
        "used_seconds": get_daily_used_seconds(u["id"]),
        "remaining_seconds": get_remaining_seconds(u),
    },
    check_live_fn=lambda u, plat, tgt: fetch_live_info(plat, tgt, u["id"]),
    start_task_fn=start_task_for_user,
    get_task_fn=get_task_snapshot_by_id,
    list_tasks_fn=list_tasks_for_user,
    stop_task_fn=stop_task_by_ref,
    stop_all_fn=stop_all_tasks_for_user,
    list_recordings_fn=list_recordings_for_user,
    send_recording_fn=send_recording_for_user,
    delete_recording_fn=delete_recording_for_user,
    send_msg_fn=send_telegram_message,
    log_fn=add_log,
    record_history_fn=add_command_history,
)


# ==========================================
# FASTAPI APP & LIFESPAN
# ==========================================
tiktok_login_manager = TikTokLoginManager(cookies_dir=COOKIES_DIR, log_fn=add_log)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    tg_bot_manager.sync_bots()
    health = get_system_health()
    add_log("INFO", f"LokaBot Web Panel aktif (Python {health['python_version']}, yt-dlp: {'OK' if health['ytdlp_ok'] else 'MISSING'}, FFmpeg: {'OK' if health['ffmpeg_ok'] else 'MISSING'}).")
    yield
    tiktok_login_manager.stop_all()
    tg_bot_manager.stop_all_pollers()
    for t in list(tasks.values()):
        t.stop(abort_postprocess=True)


app = FastAPI(title="LokaBot Web Panel", lifespan=lifespan)
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    session_cookie="lokabot_session",
    max_age=86400 * 7,
    same_site="lax",
)


# ==========================================
# SCHEMAS
# ==========================================
class AuthPayload(BaseModel):
    username: str
    password: str
    confirm_password: Optional[str] = None


class TaskPayload(BaseModel):
    platform: str = "tiktok"
    username: str
    mode: str = "automatic"
    interval: int = 60
    duration: Optional[int] = None
    quality: str = "best"
    compress_before_save: bool = False
    compress_preset: str = "balanced"
    add_watermark: bool = True
    direct_stream_url: Optional[str] = None
    stream_title: Optional[str] = None


class SettingsPayload(BaseModel):
    tiktok_auth_mode: str = "none"
    sessionid: Optional[str] = None
    browser_name: str = "chrome"
    proxy_url: str = ""


class TikTokLoginStartPayload(BaseModel):
    headless_qr: bool = False


class TelegramSettingsPayload(BaseModel):
    enabled: bool = False
    bot_token: Optional[str] = None
    chat_id: str = ""
    notify_start: bool = True
    notify_finish: bool = True
    auto_upload: bool = True
    auto_compress_tg: bool = True
    delete_after_upload: bool = False
    bot_commands: bool = True
    public_base_url: str = ""
    allowed_commands: Optional[list[str]] = None


class WebCommandPayload(BaseModel):
    command: str
    also_send_telegram: bool = False


class QuickSetupPayload(BaseModel):
    target_username: Optional[str] = None
    push_telegram_menu: bool = True


class WatermarkSettingsPayload(BaseModel):
    wm_mode: str = "text"
    position: str = "bottom-right"
    opacity: float = 0.80
    scale_width: int = 160


class RoleUpdatePayload(BaseModel):
    role: str


# ==========================================
# PAGE ROUTES
# ==========================================
@app.get("/", response_class=HTMLResponse)
def index_page(request: Request):
    if not has_owner():
        return RedirectResponse(url="/setup", status_code=302)
    if not request.session.get("user"):
        return RedirectResponse(url="/login", status_code=302)
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/setup", response_class=HTMLResponse)
def setup_page():
    if has_owner():
        return RedirectResponse(url="/login", status_code=302)
    return FileResponse(STATIC_DIR / "auth.html")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if not has_owner():
        return RedirectResponse(url="/setup", status_code=302)
    if request.session.get("user"):
        return RedirectResponse(url="/", status_code=302)
    return FileResponse(STATIC_DIR / "auth.html")


# ==========================================
# SYSTEM HEALTH & 1-CLICK SETUP/START API
# ==========================================
@app.get("/api/system/health")
def system_health_api(_: dict = Depends(require_user)):
    return get_system_health()


@app.post("/api/system/quick-setup-start")
def quick_setup_start_api(payload: QuickSetupPayload, user: dict = Depends(require_user)):
    steps = []
    health = get_system_health()
    steps.append(f"yt-dlp: {'OK (' + health['ytdlp_version'] + ')' if health['ytdlp_ok'] else 'Belum terpasang'}")
    steps.append(f"FFmpeg: {'OK' if health['ffmpeg_ok'] else 'Belum terpasang'}")

    summary = tg_bot_manager.sync_bots(force_refresh_menu=True)
    steps.append(f"Telegram Listener: {summary['active_pollers']} bot aktif")

    tg_cfg = get_telegram_settings(user["id"])
    if payload.push_telegram_menu and tg_cfg["enabled"] and tg_cfg["bot_token"] and tg_cfg["chat_id"]:
        ok_menu, info_menu = tg_bot_manager.send_menu_to_user(user)
        steps.append(f"Menu Inline TG: {'Terkirim' if ok_menu else info_menu}")

    started_task = None
    if payload.target_username and payload.target_username.strip():
        ok_t, msg_t, task_obj = start_task_for_user(
            user,
            {
                "username": payload.target_username.strip(),
                "mode": "automatic",
                "interval": 60,
                "quality": "best",
                "compress_before_save": False,
                "add_watermark": True,
            },
        )
        steps.append(f"Auto-Record @{payload.target_username.strip().lstrip('@')}: {'Dimulai' if ok_t else msg_t}")
        started_task = task_obj

    add_log("OK", f"[{user['username']}] 1-Click Setup & Start selesai: {' | '.join(steps)}")
    return {"message": " | ".join(steps), "health": health, "listener": summary, "task": started_task}


# ==========================================
# AUTH API
# ==========================================
@app.get("/api/auth/status")
def auth_status(request: Request):
    username = request.session.get("user")
    user = get_user_by_username(username) if username else None
    if not user:
        return {
            "needs_setup": not has_owner(),
            "authenticated": False,
            "username": None,
            "role": None,
        }

    used_sec = get_daily_used_seconds(user["id"])
    rem_sec = get_remaining_seconds(user)
    return {
        "needs_setup": False,
        "authenticated": True,
        "username": user["username"],
        "role": user["role"],
        "can_toggle_watermark": user["role"] in ("owner", "paid"),
        "daily_limit_seconds": None if user["role"] in ("owner", "paid") else FREE_DAILY_LIMIT_SECONDS,
        "daily_used_seconds": used_sec,
        "daily_remaining_seconds": rem_sec,
    }


@app.post("/api/auth/setup")
def register_owner(payload: AuthPayload, request: Request):
    if has_owner():
        raise HTTPException(status_code=403, detail="Akun Owner sudah terdaftar.")

    username = payload.username.strip()
    if len(username) < 3 or not username.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(status_code=400, detail="Username minimal 3 karakter (huruf/angka/_/-).")
    if len(payload.password) < 6:
        raise HTTPException(status_code=400, detail="Password minimal 6 karakter.")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Konfirmasi password tidak cocok.")

    pw_hash = hash_password(payload.password)
    with get_db() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, 'owner', ?)",
            (username, pw_hash, datetime.now().isoformat()),
        )
        conn.commit()

    request.session["user"] = username
    add_log("OK", f"Akun Owner '{username}' berhasil didaftarkan.")
    return {"message": "Akun Owner berhasil dibuat.", "username": username}


@app.post("/api/auth/register")
def register_free_user(payload: AuthPayload, request: Request):
    if not has_owner():
        raise HTTPException(status_code=400, detail="Sistem belum di-setup oleh Owner.")

    username = payload.username.strip()
    if len(username) < 3 or not username.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(status_code=400, detail="Username minimal 3 karakter (huruf/angka/_/-).")
    if len(payload.password) < 6:
        raise HTTPException(status_code=400, detail="Password minimal 6 karakter.")
    if payload.password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="Konfirmasi password tidak cocok.")
    if get_user_by_username(username):
        raise HTTPException(status_code=409, detail="Username sudah digunakan.")

    pw_hash = hash_password(payload.password)
    with get_db() as conn:
        conn.execute(
            "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, 'free', ?)",
            (username, pw_hash, datetime.now().isoformat()),
        )
        conn.commit()

    request.session["user"] = username
    add_log("OK", f"Akun Free baru terdaftar: '{username}'.")
    return {"message": "Akun Free berhasil dibuat.", "username": username}


@app.post("/api/auth/login")
def login_user(payload: AuthPayload, request: Request):
    if not has_owner():
        raise HTTPException(status_code=400, detail="Belum ada akun Owner. Silakan setup terlebih dahulu.")

    user = get_user_by_username(payload.username.strip())
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Username atau password salah.")

    request.session["user"] = user["username"]
    add_log("INFO", f"{user['role'].upper()} '{user['username']}' masuk ke Web Panel.")
    return {"message": "Login berhasil.", "username": user["username"], "role": user["role"]}


@app.post("/api/auth/logout")
def logout_user(request: Request):
    request.session.clear()
    return {"message": "Logout berhasil."}


# ==========================================
# SETTINGS API (TIKTOK AUTH, PROXY & TELEGRAM)
# ==========================================
@app.get("/api/settings")
def get_settings_api(user: dict = Depends(require_user)):
    s = get_user_settings(user["id"])
    has_cookie_file = bool(s["cookies_path"] and Path(s["cookies_path"]).is_file())
    has_account_login = bool(s.get("account_cookies_path") and Path(s["account_cookies_path"]).is_file())
    sid = s["sessionid"] or ""
    masked_sid = (sid[:4] + "..." + sid[-4:]) if len(sid) > 8 else ("*" * len(sid))
    return {
        "tiktok_auth_mode": s["tiktok_auth_mode"],
        "has_account_login": has_account_login,
        "account_label": s.get("account_label") or ("Akun TikTok Terhubung" if has_account_login else ""),
        "browser_name": s.get("browser_name") or "chrome",
        "playwright_ok": is_playwright_installed(),
        "has_sessionid": bool(sid),
        "sessionid_masked": masked_sid,
        "has_cookies_file": has_cookie_file,
        "cookies_filename": Path(s["cookies_path"]).name if has_cookie_file else "",
        "proxy_url": s["proxy_url"] or "",
    }


@app.post("/api/settings")
def update_settings_api(payload: SettingsPayload, user: dict = Depends(require_user)):
    if payload.tiktok_auth_mode not in VALID_TIKTOK_AUTH_MODES:
        raise HTTPException(status_code=400, detail="Mode autentikasi TikTok tidak valid.")

    if payload.tiktok_auth_mode == "browser" and payload.browser_name.strip().lower() not in VALID_BROWSERS:
        raise HTTPException(status_code=400, detail="Browser tidak didukung. Pilih Chrome, Edge, Firefox, Brave, atau Opera.")

    proxy = payload.proxy_url.strip()
    if proxy and not proxy.startswith(("http://", "https://", "socks5://", "socks4://")):
        raise HTTPException(status_code=400, detail="Proxy harus diawali http://, https://, socks4://, atau socks5://")

    sid_to_save = None if (payload.sessionid is None or payload.sessionid == "") else payload.sessionid.strip()
    if payload.tiktok_auth_mode == "none":
        sid_to_save = None

    save_user_settings(
        user_id=user["id"],
        tiktok_auth_mode=payload.tiktok_auth_mode,
        sessionid=sid_to_save,
        browser_name=payload.browser_name,
        proxy_url=proxy,
    )
    add_log("INFO", f"[{user['username']}] Pengaturan TikTok Auth ({payload.tiktok_auth_mode}) & Proxy diperbarui.")
    return {"message": "Pengaturan berhasil disimpan."}


@app.post("/api/tiktok/login/start")
def start_tiktok_account_login(payload: TikTokLoginStartPayload, user: dict = Depends(require_user)):
    s = get_user_settings(user["id"])

    def _on_login_success(uid: int, cookie_file: Path, sid_val: str, acc_label: str) -> None:
        save_user_settings(
            user_id=uid,
            tiktok_auth_mode="account",
            account_cookies_path=str(cookie_file),
            account_label=acc_label,
            sessionid=sid_val or None,
        )
        add_log("OK", f"[{user['username']}] Akun TikTok berhasil login & terhubung ({acc_label}).")

    ok, msg = tiktok_login_manager.start_login(
        user_id=user["id"],
        headless_qr=payload.headless_qr,
        proxy_url=s.get("proxy_url") or "",
        on_success=_on_login_success,
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"message": msg}


@app.get("/api/tiktok/login/status")
def get_tiktok_account_login_status(user: dict = Depends(require_user)):
    return tiktok_login_manager.get_status(user["id"])


@app.get("/api/tiktok/login/screenshot")
def get_tiktok_login_screenshot(user: dict = Depends(require_user)):
    shot = tiktok_login_manager.get_screenshot_path(user["id"])
    if not shot:
        raise HTTPException(status_code=404, detail="Tangkapan layar QR belum siap.")
    return FileResponse(shot, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.post("/api/tiktok/login/cancel")
def cancel_tiktok_account_login(user: dict = Depends(require_user)):
    _, msg = tiktok_login_manager.cancel_login(user["id"])
    return {"message": msg}


@app.post("/api/tiktok/logout")
def logout_tiktok_account(user: dict = Depends(require_user)):
    s = get_user_settings(user["id"])
    acc_file = s.get("account_cookies_path") or ""
    if acc_file and Path(acc_file).is_file():
        Path(acc_file).unlink(missing_ok=True)
    save_user_settings(
        user_id=user["id"],
        tiktok_auth_mode="none" if s.get("tiktok_auth_mode") == "account" else s.get("tiktok_auth_mode"),
        account_cookies_path="",
        account_label="",
    )
    add_log("WARN", f"[{user['username']}] Koneksi akun TikTok diputuskan.")
    return {"message": "Akun TikTok berhasil diputuskan."}


@app.post("/api/tiktok/install-playwright")
def install_playwright_api(user: dict = Depends(require_user)):
    _, msg = tiktok_login_manager.start_install_playwright()
    return {"message": msg}


@app.post("/api/settings/cookies")
async def upload_cookies_file(file: UploadFile = File(...), user: dict = Depends(require_user)):
    if not file.filename or not file.filename.lower().endswith(".txt"):
        raise HTTPException(status_code=400, detail="File cookies harus berformat .txt (Netscape cookies.txt).")

    raw_bytes = await file.read()
    if len(raw_bytes) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Ukuran file cookies maksimal 2 MB.")

    content = raw_bytes.decode("utf-8", errors="ignore")
    if "tiktok.com" not in content.lower():
        raise HTTPException(status_code=400, detail="File cookies tidak mengandung domain tiktok.com.")

    dest = COOKIES_DIR / f"user_{user['id']}_cookies.txt"
    dest.write_text(content, encoding="utf-8")

    save_user_settings(
        user_id=user["id"],
        tiktok_auth_mode="cookies",
        cookies_path=str(dest),
    )
    add_log("OK", f"[{user['username']}] File cookies TikTok berhasil diunggah ({file.filename}).")
    return {"message": "File cookies berhasil diunggah dan diaktifkan.", "filename": dest.name}


@app.get("/api/telegram/settings")
def get_telegram_settings_api(user: dict = Depends(require_user)):
    cfg = get_telegram_settings(user["id"])
    tok = cfg["bot_token"]
    masked_token = (tok[:8] + "..." + tok[-4:]) if len(tok) > 14 else ("*" * len(tok))
    return {
        "enabled": cfg["enabled"],
        "has_token": bool(tok),
        "token_masked": masked_token,
        "chat_id": cfg["chat_id"],
        "notify_start": cfg["notify_start"],
        "notify_finish": cfg["notify_finish"],
        "auto_upload": cfg["auto_upload"],
        "auto_compress_tg": cfg["auto_compress_tg"],
        "delete_after_upload": cfg["delete_after_upload"],
        "bot_commands": cfg["bot_commands"],
        "public_base_url": cfg["public_base_url"],
        "allowed_commands": cfg["allowed_commands"],
    }


@app.post("/api/telegram/settings")
def save_telegram_settings_api(payload: TelegramSettingsPayload, user: dict = Depends(require_user)):
    cur = get_telegram_settings(user["id"])
    raw_input_token = normalize_bot_token(payload.bot_token) if (payload.bot_token and payload.bot_token.strip()) else ""
    effective_token = raw_input_token or normalize_bot_token(cur["bot_token"])
    if payload.enabled and (not effective_token or not payload.chat_id.strip()):
        raise HTTPException(status_code=400, detail="Isi Bot Token dan Chat ID sebelum mengaktifkan Telegram Bot.")

    bot_info_note = ""
    if raw_input_token or payload.enabled:
        ok_tok, info_tok = validate_telegram_token(effective_token)
        if not ok_tok:
            raise HTTPException(status_code=400, detail=info_tok)
        if info_tok and info_tok.startswith("@"):
            bot_info_note = f" • {info_tok}"

    save_telegram_settings(
        user_id=user["id"],
        enabled=payload.enabled,
        bot_token=effective_token,
        chat_id=payload.chat_id,
        notify_start=payload.notify_start,
        notify_finish=payload.notify_finish,
        auto_upload=payload.auto_upload,
        auto_compress_tg=payload.auto_compress_tg,
        delete_after_upload=payload.delete_after_upload,
        bot_commands=payload.bot_commands,
        public_base_url=payload.public_base_url,
        allowed_commands=payload.allowed_commands,
    )
    tg_bot_manager.sync_bots()
    state_label = "AKTIF" if payload.enabled else "NONAKTIF"
    add_log("OK", f"[{user['username']}] Pengaturan Telegram Bot disimpan ({state_label}).")
    return {"message": f"Pengaturan Telegram Bot berhasil disimpan ({state_label}{bot_info_note})."}


@app.post("/api/telegram/test")
def test_telegram_connection(user: dict = Depends(require_user)):
    cfg = get_telegram_settings(user["id"])
    if not cfg["bot_token"] or not cfg["chat_id"]:
        raise HTTPException(status_code=400, detail="Simpan Bot Token dan Chat ID terlebih dahulu sebelum tes koneksi.")

    msg = (
        f"<b>Tes Koneksi Berhasil — LokaBot</b>\n"
        f"Akun Panel: <code>{html.escape(user['username'])}</code>\n"
        f"Waktu: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Bot siap menerima notifikasi, perintah chat & tombol inline."
    )
    kb = {"inline_keyboard": [[{"text": "🏠 Buka Menu Utama", "callback_data": "menu:main"}]]}
    clean_tok = normalize_bot_token(cfg["bot_token"])
    ok, info = send_telegram_message(clean_tok, cfg["chat_id"], msg, kb)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Gagal mengirim pesan tes: {info}")
    add_log("OK", f"[{user['username']}] Tes koneksi Telegram berhasil.")
    return {"message": "Pesan tes berhasil dikirim ke Telegram!"}


@app.get("/api/telegram/bot-status")
def get_telegram_bot_status(user: dict = Depends(require_user)):
    summary = tg_bot_manager.get_status_summary(user_id=user["id"])
    with history_lock:
        if user["role"] == "owner":
            history = list(tg_command_history)
        else:
            history = [h for h in tg_command_history if h["username"] == user["username"]]
    return {
        "listener": summary,
        "history": history[:30],
    }


@app.post("/api/telegram/sync")
def sync_telegram_listener(user: dict = Depends(require_user)):
    summary = tg_bot_manager.sync_bots(force_refresh_menu=True)
    add_log("INFO", f"[{user['username']}] Sinkronisasi listener & menu perintah Telegram selesai.")
    return {"message": "Listener & menu perintah Telegram disinkronkan.", "listener": summary}


@app.post("/api/telegram/send-menu")
def send_inline_menu_to_telegram(user: dict = Depends(require_user)):
    ok, info = tg_bot_manager.send_menu_to_user(user)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Gagal mengirim menu inline: {info}")
    return {"message": "Menu tombol inline berhasil dikirim ke chat Telegram Anda!"}


@app.post("/api/telegram/execute")
def execute_bot_command_from_web(payload: WebCommandPayload, user: dict = Depends(require_user)):
    return tg_bot_manager.execute_command(
        user=user,
        raw_text=payload.command,
        source="Web Console",
        also_send_telegram=payload.also_send_telegram,
        return_task_id=True,
    )


# ==========================================
# WATERMARK API (UPLOAD PNG, POSISI & TRANSPARANSI)
# ==========================================
@app.get("/api/watermark")
def get_watermark_api(_: dict = Depends(require_user)):
    cfg = get_watermark_settings()
    return {
        "wm_mode": cfg["wm_mode"],
        "has_logo": cfg["has_logo"],
        "position": cfg["position"],
        "opacity": cfg["opacity"],
        "scale_width": cfg["scale_width"],
        "logo_url": f"/api/watermark/logo?v={int(time.time())}" if cfg["has_logo"] else None,
    }


@app.post("/api/watermark/settings")
def update_watermark_settings_api(payload: WatermarkSettingsPayload, owner: dict = Depends(require_owner)):
    if payload.wm_mode not in ("text", "image"):
        raise HTTPException(status_code=400, detail="Tipe watermark tidak valid.")
    if payload.position not in VALID_WM_POSITIONS:
        raise HTTPException(status_code=400, detail="Posisi watermark tidak valid.")
    if not (0.1 <= payload.opacity <= 1.0):
        raise HTTPException(status_code=400, detail="Transparansi harus di antara 10% sampai 100%.")
    if not (60 <= payload.scale_width <= 400):
        raise HTTPException(status_code=400, detail="Lebar logo harus di antara 60px sampai 400px.")

    cur = get_watermark_settings()
    if payload.wm_mode == "image" and not cur["has_logo"]:
        raise HTTPException(status_code=400, detail="Unggah file logo PNG terlebih dahulu sebelum mengaktifkan mode Logo PNG.")

    updated = save_watermark_settings(
        wm_mode=payload.wm_mode,
        position=payload.position,
        opacity=payload.opacity,
        scale_width=payload.scale_width,
    )
    add_log(
        "OK",
        f"[{owner['username']}] Pengaturan Watermark disimpan ({updated['wm_mode']}, {updated['position']}, {int(updated['opacity'] * 100)}%).",
    )
    return {"message": "Pengaturan Watermark LokaBot berhasil disimpan.", "settings": updated}


@app.post("/api/watermark/logo")
async def upload_watermark_logo(file: UploadFile = File(...), owner: dict = Depends(require_owner)):
    if not file.filename or not file.filename.lower().endswith(".png"):
        raise HTTPException(status_code=400, detail="File logo watermark harus berformat .png (disarankan transparan).")

    raw_bytes = await file.read()
    if len(raw_bytes) > 5 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Ukuran file logo maksimal 5 MB.")
    if not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(status_code=400, detail="File bukan gambar PNG yang valid.")

    dest = ASSETS_DIR / "watermark_logo.png"
    dest.write_bytes(raw_bytes)

    save_watermark_settings(wm_mode="image", logo_path=str(dest))
    add_log("OK", f"[{owner['username']}] Logo PNG watermark berhasil diunggah ({file.filename}).")
    return {
        "message": "Logo PNG berhasil diunggah dan diaktifkan sebagai watermark.",
        "logo_url": f"/api/watermark/logo?v={int(time.time())}",
    }


@app.delete("/api/watermark/logo")
def delete_watermark_logo(owner: dict = Depends(require_owner)):
    dest = ASSETS_DIR / "watermark_logo.png"
    dest.unlink(missing_ok=True)
    save_watermark_settings(wm_mode="text", logo_path="")
    add_log("WARN", f"[{owner['username']}] Logo PNG watermark dihapus, kembali ke teks 'LokaBot'.")
    return {"message": "Logo PNG dihapus. Watermark kembali menggunakan teks 'LokaBot'."}


@app.get("/api/watermark/logo")
def serve_watermark_logo(_: dict = Depends(require_user)):
    dest = ASSETS_DIR / "watermark_logo.png"
    if not dest.is_file():
        raise HTTPException(status_code=404, detail="Logo watermark belum diunggah.")
    return FileResponse(dest, media_type="image/png", headers={"Cache-Control": "no-store"})


# ==========================================
# OWNER USER MANAGEMENT API
# ==========================================
@app.get("/api/admin/users")
def list_all_users(_: dict = Depends(require_owner)):
    with get_db() as conn:
        rows = conn.execute("SELECT id, username, role, created_at FROM users ORDER BY id ASC").fetchall()
    result = []
    for r in rows:
        used_sec = get_daily_used_seconds(r["id"])
        result.append({
            "id": r["id"],
            "username": r["username"],
            "role": r["role"],
            "created_at": r["created_at"],
            "daily_used_seconds": used_sec,
        })
    return {"users": result}


@app.post("/api/admin/users/{user_id}/role")
def update_user_role(user_id: int, payload: RoleUpdatePayload, owner: dict = Depends(require_owner)):
    if payload.role not in ("free", "paid"):
        raise HTTPException(status_code=400, detail="Role hanya bisa diubah ke 'free' atau 'paid'.")
    target = get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")
    if target["role"] == "owner":
        raise HTTPException(status_code=400, detail="Role akun Owner tidak dapat diubah.")

    with get_db() as conn:
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (payload.role, user_id))
        conn.commit()
    add_log("OK", f"[{owner['username']}] Mengubah paket user '{target['username']}' menjadi {payload.role.upper()}.")
    return {"message": f"User {target['username']} sekarang berstatus {payload.role}."}


@app.post("/api/admin/users/{user_id}/reset-quota")
def reset_user_quota(user_id: int, owner: dict = Depends(require_owner)):
    target = get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")
    with get_db() as conn:
        conn.execute("DELETE FROM daily_usage WHERE user_id = ? AND usage_date = ?", (user_id, today_str()))
        conn.commit()
    add_log("INFO", f"[{owner['username']}] Mereset kuota harian user '{target['username']}'.")
    return {"message": "Kuota harian direset."}


# ==========================================
# LIVE FORMATS, RECORDER & FILES API
# ==========================================
@app.get("/api/platforms")
def list_platforms_api(_: dict = Depends(require_user)):
    return {"platforms": get_platform_choices()}


@app.get("/api/live/check")
def check_live_api(
    target: str = Query(..., min_length=1),
    platform: str = Query("tiktok"),
    user: dict = Depends(require_user),
):
    return fetch_live_info(platform, target, user["id"])


@app.get("/api/live/formats")
def get_live_formats(
    username: str = Query(..., min_length=1),
    platform: str = Query("tiktok"),
    user: dict = Depends(require_user),
):
    return fetch_live_info(platform, username, user["id"])


@app.get("/api/tasks")
def list_tasks(user: dict = Depends(require_user)):
    return {"tasks": list_tasks_for_user(user)}


@app.post("/api/tasks")
def create_task(payload: TaskPayload, user: dict = Depends(require_user)):
    ok, msg, task_dict = start_task_for_user(user, payload.model_dump())
    if not ok or not task_dict:
        status_code = 403 if "Kuota" in msg else 400
        raise HTTPException(status_code=status_code, detail=msg)
    return {"task": task_dict}


@app.post("/api/tasks/stop-all")
def stop_all_tasks_api(user: dict = Depends(require_user)):
    count = stop_all_tasks_for_user(user)
    add_command_history({
        "time": datetime.now().strftime("%H:%M:%S"),
        "username": user["username"],
        "source": "Web Panel",
        "command": "/stopall",
        "status": "OK",
        "detail": f"{count} tugas dihentikan",
    })
    return {"message": f"Berhasil menghentikan {count} tugas aktif.", "stopped": count}


@app.post("/api/tasks/{task_id}/stop")
def stop_task(task_id: str, user: dict = Depends(require_user)):
    task = tasks.get(task_id)
    if not task or (user["role"] != "owner" and task.owner_id != user["id"]):
        raise HTTPException(status_code=404, detail="Tugas tidak ditemukan.")
    task.stop(abort_postprocess=False)
    return {"message": "Tugas dihentikan."}


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str, user: dict = Depends(require_user)):
    task = tasks.get(task_id)
    if not task or (user["role"] != "owner" and task.owner_id != user["id"]):
        raise HTTPException(status_code=404, detail="Tugas tidak ditemukan.")
    tasks.pop(task_id, None)
    task.stop(abort_postprocess=True)
    return {"message": "Tugas dihapus."}


@app.get("/api/logs")
def get_logs(user: dict = Depends(require_user)):
    with log_lock:
        if user["role"] == "owner":
            return {"logs": list(logs)}
        prefix = f"[{user['username']}]"
        return {"logs": [l for l in logs if prefix in l["message"]]}


@app.get("/api/recordings")
def list_recordings(user: dict = Depends(require_user)):
    return {"recordings": list_recordings_for_user(user)}


@app.get("/api/recordings/download/{file_path:path}")
def download_recording(file_path: str, user: dict = Depends(require_user)):
    target = _resolve_allowed_recording(file_path, user)
    return FileResponse(target, filename=target.name, media_type="video/mp4")


@app.post("/api/recordings/send-telegram/{file_path:path}")
def send_recording_to_telegram_manual(file_path: str, user: dict = Depends(require_user)):
    ok, msg = send_recording_for_user(user, file_path)
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"message": f"{msg} Pantau progres di Log Aktivitas."}


@app.delete("/api/recordings/{file_path:path}")
def delete_recording(file_path: str, user: dict = Depends(require_user)):
    ok, msg = delete_recording_for_user(user, file_path)
    if not ok:
        raise HTTPException(status_code=404, detail=msg)
    return {"message": msg}


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("LOKABOT_HOST", "0.0.0.0")
    port = int(os.getenv("LOKABOT_PORT", "8000"))
    uvicorn.run("web_panel:app", host=host, port=port, reload=False)
