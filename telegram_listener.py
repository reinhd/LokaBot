#!/usr/bin/env python3
"""
LokaBot - Telegram Bot Listener (Multi-Platform Inline + 1-Second Realtime Live Status + Web Command Engine)
Menyelaraskan seluruh fitur Web Panel ke Bot Telegram (chat & tombol inline) serta menampilkan
status rekaman realtime yang diperbarui setiap 1 detik setelah rekaman dimulai.
"""

import html
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Callable, Optional

QUALITY_TOKENS = {"best", "1080", "1080p", "720", "720p", "480", "480p", "360", "360p"}
PRESET_TOKENS = {"light", "balanced", "heavy"}
ALL_COMMANDS = ("check", "record", "auto", "status", "stop", "stopall", "files", "quota")
WIZARD_TTL_SECONDS = 900  # 15 menit
REALTIME_TICK_SECONDS = 1.0  # Update status setiap 1 detik setelah memilih Rekam

PLATFORM_ALIASES = {
    "tiktok": "tiktok", "tt": "tiktok",
    "youtube": "youtube", "yt": "youtube",
    "twitch": "twitch", "tw": "twitch",
    "kick": "kick",
    "facebook": "facebook", "fb": "facebook",
    "instagram": "instagram", "ig": "instagram",
    "bilibili": "bilibili", "bili": "bilibili",
    "bigo": "bigo",
    "shopee": "shopee",
    "custom": "custom", "url": "custom",
}

PLATFORM_CHOICES = [
    ("tiktok", "TikTok"),
    ("youtube", "YouTube"),
    ("twitch", "Twitch"),
    ("kick", "Kick"),
    ("facebook", "Facebook"),
    ("instagram", "Instagram"),
    ("bilibili", "Bilibili"),
    ("bigo", "Bigo"),
    ("shopee", "Shopee"),
    ("custom", "Custom"),
]


def _tg_api_call(bot_token: str, method: str, payload: Optional[dict] = None, timeout: int = 25) -> dict:
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def _strip_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", "", text or "")
    return html.unescape(clean)


def _is_valid_public_url(url: str) -> bool:
    u = (url or "").strip().lower()
    if not u.startswith(("http://", "https://")):
        return False
    blocked = ("localhost", "127.0.0.1", "0.0.0.0")
    return not any(host in u for host in blocked)


def _encode_url_path(rel_path: str) -> str:
    return "/".join(urllib.parse.quote(seg, safe="") for seg in (rel_path or "").split("/"))


def _parse_seconds_token(token: str) -> Optional[int]:
    t = (token or "").lower().strip()
    if t.endswith("m") and t[:-1].isdigit():
        return int(t[:-1]) * 60
    if t.endswith(("s", "d")) and t[:-1].isdigit():
        return int(t[:-1])
    if t.isdigit():
        return int(t)
    return None


def _parse_record_options(tokens: list[str], mode: str) -> dict:
    quality = "best"
    interval = 60
    duration: Optional[int] = None
    compress = False
    compress_preset = "balanced"
    add_watermark = True

    for raw in tokens:
        t = raw.strip().lower()
        if not t:
            continue
        if t in QUALITY_TOKENS:
            quality = "best" if t == "best" else t.rstrip("p")
        elif t in ("compress", "kompres"):
            compress = True
        elif t in PRESET_TOKENS:
            compress = True
            compress_preset = t
        elif t in ("nowm", "tanpawm"):
            add_watermark = False
        elif t in ("wm", "watermark"):
            add_watermark = True
        elif t.startswith("dur:"):
            val = _parse_seconds_token(t[4:])
            if val and val > 0:
                duration = val
        else:
            val = _parse_seconds_token(t)
            if val and val > 0:
                if mode == "manual":
                    duration = val
                else:
                    interval = max(15, val)

    return {
        "quality": quality,
        "interval": interval,
        "duration": duration,
        "compress_before_save": compress,
        "compress_preset": compress_preset,
        "add_watermark": add_watermark,
    }


def _format_hms(sec_val: Optional[int]) -> str:
    if sec_val is None or sec_val < 0:
        return "00:00:00"
    sec = int(sec_val)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


class _TokenPoller:
    def __init__(self, bot_token: str, manager: "TelegramBotManager"):
        self.bot_token = bot_token
        self.manager = manager
        self.stop_event = threading.Event()
        self.offset = 0
        self.started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.last_error = ""
        self.running = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.running = False

    def register_menu(self) -> tuple[bool, str]:
        try:
            _tg_api_call(self.bot_token, "deleteWebhook", {"drop_pending_updates": True}, timeout=15)
            _tg_api_call(
                self.bot_token,
                "setMyCommands",
                {
                    "commands": [
                        {"command": "start", "description": "Buka Menu Utama Multi-Platform"},
                        {"command": "check", "description": "Cek live: /check [platform] @user/url"},
                        {"command": "record", "description": "Rekam sekali: /record [platform] @user [720p]"},
                        {"command": "auto", "description": "Pantau otomatis: /auto [platform] @user [60]"},
                        {"command": "status", "description": "Status tugas & kontrol inline"},
                        {"command": "files", "description": "Daftar rekaman & kirim ke chat"},
                        {"command": "stop", "description": "Hentikan tugas: /stop <id atau target>"},
                        {"command": "stopall", "description": "Hentikan semua tugas aktif"},
                        {"command": "quota", "description": "Cek paket & sisa kuota harian"},
                        {"command": "myid", "description": "Tampilkan Chat ID Telegram Anda"},
                    ]
                },
                timeout=15,
            )
            return True, "Menu perintah Telegram disinkronkan."
        except Exception as exc:
            self.last_error = str(exc)
            self.manager.log("WARN", f"[TG-Listener] Gagal inisialisasi menu bot: {exc}")
            return False, str(exc)

    def _run(self) -> None:
        self.register_menu()
        self.running = True
        self.manager.log("INFO", "[TG-Listener] Bot polling aktif (Message + Inline Button + Realtime 1s).")

        while not self.stop_event.is_set():
            try:
                res = _tg_api_call(
                    self.bot_token,
                    "getUpdates",
                    {
                        "offset": self.offset,
                        "timeout": 20,
                        "allowed_updates": ["message", "callback_query"],
                    },
                    timeout=28,
                )
                if not res.get("ok"):
                    time.sleep(5)
                    continue

                self.last_error = ""
                for update in res.get("result") or []:
                    upd_id = update.get("update_id", 0)
                    if upd_id >= self.offset:
                        self.offset = upd_id + 1

                    if update.get("callback_query"):
                        self.manager.handle_callback_query(self.bot_token, update["callback_query"])
                    elif update.get("message"):
                        msg = update["message"]
                        if isinstance(msg.get("text"), str):
                            self.manager.handle_message(self.bot_token, msg)

            except urllib.error.HTTPError as exc:
                self.last_error = f"HTTP {exc.code}"
                if exc.code == 409:
                    self.manager.log("WARN", "[TG-Listener] Konflik 409: Token bot dipakai proses lain.")
                    time.sleep(10)
                elif exc.code in (401, 404):
                    self.manager.log("ERROR", f"[TG-Listener] Bot Token tidak valid ({exc.code}). Polling dihentikan.")
                    self.running = False
                    break
                else:
                    time.sleep(5)
            except Exception as exc:
                self.last_error = str(exc)
                if not self.stop_event.is_set():
                    time.sleep(4)
        self.running = False


class _RealtimeStatusTracker:
    """Memperbarui pesan status rekaman di Telegram setiap 1 detik setelah memilih Rekam."""

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        message_id: int,
        task_id: str,
        manager: "TelegramBotManager",
    ):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.message_id = message_id
        self.task_id = task_id
        self.manager = manager
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _run(self) -> None:
        started_wall = time.time()
        last_rendered = ""
        last_edit_wall = 0.0
        max_watch_seconds = 6 * 3600  # Batas aman pemantauan 1 pesan realtime (6 jam)

        while not self.stop_event.is_set():
            now_wall = time.time()
            if now_wall - started_wall > max_watch_seconds:
                break

            task = self.manager.get_task_fn(self.task_id) if self.manager.get_task_fn else None
            if not task:
                text, kb = self.manager.build_realtime_task_view(None, self.task_id, int(now_wall - started_wall), finished=True)
                self.manager._edit_message_only(self.bot_token, self.chat_id, self.message_id, text, kb)
                break

            is_active = bool(task.get("active"))
            elapsed = int(now_wall - started_wall)
            text, kb = self.manager.build_realtime_task_view(task, self.task_id, elapsed, finished=not is_active)

            # Edit pesan setiap 1 detik saat teks berubah (dengan jeda minimal 0.92s agar aman dari rate-limit TG)
            if text != last_rendered and (now_wall - last_edit_wall) >= 0.92:
                ok_edit = self.manager._edit_message_only(self.bot_token, self.chat_id, self.message_id, text, kb)
                if ok_edit:
                    last_rendered = text
                    last_edit_wall = time.time()

            if not is_active:
                # Beri 1 kali kesempatan terakhir jika status akhir baru berubah sesaat setelah loop
                time.sleep(0.5)
                final_t = self.manager.get_task_fn(self.task_id) if self.manager.get_task_fn else task
                final_txt, final_kb = self.manager.build_realtime_task_view(final_t or task, self.task_id, int(time.time() - started_wall), finished=True)
                if final_txt != last_rendered:
                    self.manager._edit_message_only(self.bot_token, self.chat_id, self.message_id, final_txt, final_kb)
                break

            time.sleep(REALTIME_TICK_SECONDS)


class TelegramBotManager:
    def __init__(
        self,
        get_bot_routes: Callable[[], dict[str, dict[str, int]]],
        get_user_by_id: Callable[[int], Optional[dict]],
        get_user_tg_settings: Callable[[int], dict],
        get_quota_info: Callable[[dict], dict],
        check_live_fn: Callable[[dict, str, str], dict],
        start_task_fn: Callable[[dict, dict], tuple[bool, str, Optional[dict]]],
        list_tasks_fn: Callable[[dict], list[dict]],
        stop_task_fn: Callable[[dict, str], tuple[bool, str]],
        stop_all_fn: Callable[[dict], int],
        list_recordings_fn: Callable[[dict], list[dict]],
        send_recording_fn: Callable[[dict, str], tuple[bool, str]],
        delete_recording_fn: Callable[[dict, str], tuple[bool, str]],
        send_msg_fn: Callable[[str, str, str, Optional[dict]], tuple[bool, str]],
        log_fn: Callable[[str, str], None],
        record_history_fn: Callable[[dict], None],
        get_task_fn: Optional[Callable[[str], Optional[dict]]] = None,
    ):
        self.get_bot_routes = get_bot_routes
        self.get_user_by_id = get_user_by_id
        self.get_user_tg_settings = get_user_tg_settings
        self.get_quota_info = get_quota_info
        self.check_live_fn = check_live_fn
        self.start_task_fn = start_task_fn
        self.list_tasks_fn = list_tasks_fn
        self.stop_task_fn = stop_task_fn
        self.stop_all_fn = stop_all_fn
        self.list_recordings_fn = list_recordings_fn
        self.send_recording_fn = send_recording_fn
        self.delete_recording_fn = delete_recording_fn
        self.send_msg = send_msg_fn
        self.log = log_fn
        self.record_history = record_history_fn
        self.get_task_fn = get_task_fn

        self._lock = threading.Lock()
        self._pollers: dict[str, _TokenPoller] = {}
        self._routes: dict[str, dict[str, int]] = {}
        self._wizard_state: dict[tuple[str, str], dict] = {}
        self._file_cache: dict[int, list[dict]] = {}
        self._realtime_watchers: dict[tuple[str, str, int], _RealtimeStatusTracker] = {}

    def sync_bots(self, force_refresh_menu: bool = False) -> dict:
        new_routes = self.get_bot_routes()
        with self._lock:
            self._routes = new_routes
            active_tokens = set(new_routes.keys())
            running_tokens = set(self._pollers.keys())

            for removed in running_tokens - active_tokens:
                poller = self._pollers.pop(removed)
                poller.stop()
                self.log("INFO", "[TG-Listener] Polling untuk salah satu bot dihentikan.")

            for added in active_tokens - running_tokens:
                poller = _TokenPoller(added, self)
                self._pollers[added] = poller
                poller.start()

            if force_refresh_menu:
                for tok in active_tokens & running_tokens:
                    self._pollers[tok].register_menu()

        return self.get_status_summary()

    def stop_all_pollers(self) -> None:
        with self._lock:
            for w in self._realtime_watchers.values():
                w.stop()
            self._realtime_watchers.clear()
            for poller in self._pollers.values():
                poller.stop()
            self._pollers.clear()

    def get_status_summary(self, user_id: Optional[int] = None) -> dict:
        with self._lock:
            poller_list = []
            user_listener_active = False
            for tok, p in self._pollers.items():
                masked = (tok[:8] + "..." + tok[-4:]) if len(tok) > 14 else "***"
                chats = self._routes.get(tok, {})
                if user_id is not None and user_id in chats.values():
                    user_listener_active = p.running
                poller_list.append({
                    "token_masked": masked,
                    "running": p.running,
                    "started_at": p.started_at,
                    "last_error": p.last_error,
                    "connected_chats": len(chats),
                })
            return {
                "active_pollers": sum(1 for p in poller_list if p["running"]),
                "total_pollers": len(poller_list),
                "user_listener_active": user_listener_active,
                "pollers": poller_list,
            }

    def _cleanup_expired_wizards(self) -> None:
        now = time.time()
        expired = [k for k, v in self._wizard_state.items() if now - v.get("ts", 0) > WIZARD_TTL_SECONDS]
        for k in expired:
            self._wizard_state.pop(k, None)

    def _is_cmd_allowed(self, user: dict, cmd_key: str) -> bool:
        if cmd_key not in ALL_COMMANDS:
            return True
        cfg = self.get_user_tg_settings(user["id"])
        allowed = cfg.get("allowed_commands")
        if allowed is None:
            return True
        return cmd_key in allowed

    def _public_url_row(self, user: dict) -> list[dict]:
        cfg = self.get_user_tg_settings(user["id"])
        base = (cfg.get("public_base_url") or "").strip().rstrip("/")
        if _is_valid_public_url(base):
            return [{"text": "🌐 Buka Web Panel", "url": base}]
        return []

    def _answer_callback(self, bot_token: str, callback_id: str, text: str = "", show_alert: bool = False) -> None:
        try:
            _tg_api_call(
                bot_token,
                "answerCallbackQuery",
                {"callback_query_id": callback_id, "text": text[:190], "show_alert": show_alert},
                timeout=10,
            )
        except Exception:
            pass

    def _edit_message_only(
        self,
        bot_token: str,
        chat_id: str,
        message_id: int,
        text: str,
        reply_markup: Optional[dict] = None,
    ) -> bool:
        payload: dict = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            res = _tg_api_call(bot_token, "editMessageText", payload, timeout=12)
            return bool(res.get("ok"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="ignore")
            if "message is not modified" in body.lower():
                return True
            return False
        except Exception:
            return False

    def _edit_or_send(
        self,
        bot_token: str,
        chat_id: str,
        message_id: Optional[int],
        text: str,
        reply_markup: Optional[dict] = None,
    ) -> Optional[int]:
        if message_id:
            if self._edit_message_only(bot_token, chat_id, message_id, text, reply_markup):
                return message_id
        # Kirim pesan baru dan ambil message_id bila tersedia
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload: dict = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=20) as resp:
                parsed = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if parsed.get("ok"):
                    return (parsed.get("result") or {}).get("message_id")
        except Exception:
            pass
        self.send_msg(bot_token, chat_id, text, reply_markup)
        return None

    def _start_realtime_watcher(self, bot_token: str, chat_id: str, message_id: Optional[int], task_id: str) -> None:
        if not message_id or not task_id:
            return
        key = (bot_token, chat_id, int(message_id))
        with self._lock:
            old = self._realtime_watchers.pop(key, None)
            if old:
                old.stop()
            watcher = _RealtimeStatusTracker(bot_token, chat_id, int(message_id), task_id, self)
            self._realtime_watchers[key] = watcher
            watcher.start()

    def _push_history(self, user: dict, source: str, command: str, status: str, detail: str) -> None:
        self.record_history({
            "time": datetime.now().strftime("%H:%M:%S"),
            "username": user["username"],
            "source": source,
            "command": command,
            "status": status,
            "detail": detail[:140],
        })

    # ==========================================
    # BUILDER TAMPILAN, REALTIME STATUS & INLINE KEYBOARD
    # ==========================================
    def build_realtime_task_view(
        self,
        task: Optional[dict],
        task_id: str,
        elapsed_sec: int,
        finished: bool = False,
    ) -> tuple[str, dict]:
        t = task or {}
        plat_lbl = t.get("platform_label") or (t.get("platform") or "TikTok").upper()
        target_lbl = t.get("display_target") or (f"@{t['username']}" if t.get("username") else task_id)
        mode_lbl = (t.get("mode") or "manual").capitalize()
        qual_lbl = t.get("quality") or "best"
        status_lbl = t.get("status") or ("Selesai" if finished else "Berjalan")
        title_lbl = t.get("stream_title") or ""
        clock_now = datetime.now().strftime("%H:%M:%S")
        elapsed_hms = _format_hms(elapsed_sec)

        state_header = "🟢 <b>REALTIME STATUS (Update 1s)</b>" if not finished else "🏁 <b>STATUS REKAMAN SELESAI</b>"
        extra_flags = []
        if t.get("add_watermark"):
            extra_flags.append("WM:ON")
        if t.get("compress_before_save"):
            extra_flags.append(f"Kompres:{t.get('compress_preset') or 'balanced'}")
        if t.get("duration"):
            extra_flags.append(f"Batas:{t['duration']}s")
        flags_line = f"\nOpsi: <code>{html.escape(', '.join(extra_flags))}</code>" if extra_flags else ""
        title_line = f"\nJudul: <i>{html.escape(title_lbl[:110])}</i>" if title_lbl else ""

        text = (
            f"{state_header}\n"
            f"ID Tugas: <code>{html.escape(task_id)}</code> • Jam: <code>{clock_now}</code>\n"
            f"Platform: <b>{html.escape(plat_lbl)}</b>\n"
            f"Target: <code>{html.escape(target_lbl)}</code>{title_line}\n"
            f"Mode: <b>{html.escape(mode_lbl)}</b> | Kualitas: <code>{html.escape(str(qual_lbl))}</code>{flags_line}\n"
            f"Status Saat Ini: <b>{html.escape(status_lbl)}</b>\n"
            f"Waktu Pantau/Rekam: <code>{elapsed_hms}</code>"
        )

        if not finished:
            kb = {
                "inline_keyboard": [
                    [
                        {"text": "⏹ Stop Tugas Ini", "callback_data": f"stop:{task_id}"},
                        {"text": "📊 Semua Tugas", "callback_data": "menu:status"},
                    ],
                    [{"text": "🏠 Menu Utama", "callback_data": "menu:main"}],
                ]
            }
        else:
            kb = {
                "inline_keyboard": [
                    [
                        {"text": "📁 Lihat File Rekaman", "callback_data": "menu:files"},
                        {"text": "📊 Status Tugas", "callback_data": "menu:status"},
                    ],
                    [{"text": "🏠 Menu Utama", "callback_data": "menu:main"}],
                ]
            }
        return text, kb

    def build_main_menu(self, user: dict) -> tuple[str, dict]:
        role_upper = user["role"].upper()
        wm_note = "Opsional (bisa matikan)" if user["role"] in ("owner", "paid") else "Wajib aktif (akun Free)"
        text = (
            f"<b>LokaBot Command Center (Multi-Platform)</b>\n"
            f"Akun: <code>{html.escape(user['username'])}</code> (<b>{role_upper}</b>)\n"
            f"Watermark: {wm_note}\n\n"
            f"Pilih aksi melalui tombol di bawah atau ketik perintah:\n"
            f"• <code>/check [platform] @user/url</code>\n"
            f"• <code>/record [platform] @user 720p 10m compress</code>\n"
            f"• <code>/auto [platform] @user 60 720p</code>\n"
            f"• <code>/status</code> | <code>/files</code> | <code>/stop &lt;id&gt;</code> | <code>/quota</code>"
        )
        rows = [
            [
                {"text": "🎬 Rekam (Multi-Platform)", "callback_data": "menu:wiz:manual"},
                {"text": "🔄 Auto Pantau", "callback_data": "menu:wiz:auto"},
            ],
            [
                {"text": "🔍 Cek Live", "callback_data": "menu:wiz:check"},
                {"text": "📊 Status Tugas", "callback_data": "menu:status"},
            ],
            [
                {"text": "📁 File Rekaman", "callback_data": "menu:files"},
                {"text": "⏱️ Cek Kuota", "callback_data": "menu:quota"},
            ],
            [{"text": "🛑 Stop Semua Tugas", "callback_data": "menu:stopall"}],
        ]
        url_row = self._public_url_row(user)
        if url_row:
            rows.append(url_row)
        return text, {"inline_keyboard": rows}

    def build_platform_picker_view(self, state: dict, action_label: str) -> tuple[str, dict]:
        cur_plat = state.get("platform") or "tiktok"
        text = (
            f"<b>{html.escape(action_label)} — Pilih Platform</b>\n"
            f"Platform terpilih saat ini: <b>{cur_plat.upper()}</b>\n\n"
            f"Klik tombol platform di bawah, atau langsung ketik <code>@username</code> / tempel URL live."
        )
        rows: list[list[dict]] = []
        for i in range(0, len(PLATFORM_CHOICES), 2):
            row = []
            for pid, plbl in PLATFORM_CHOICES[i:i + 2]:
                mark = "✅ " if cur_plat == pid else ""
                row.append({"text": f"{mark}{plbl}", "callback_data": f"wiz:p:{pid}"})
            rows.append(row)
        rows.append([{"text": "❌ Batal", "callback_data": "wiz:cancel"}])
        return text, {"inline_keyboard": rows}

    def build_status_view(self, user: dict) -> tuple[str, dict]:
        items = self.list_tasks_fn(user)
        active = [t for t in items if t["active"]]
        rows: list[list[dict]] = []

        if not active:
            text = "<b>Status Tugas LokaBot</b>\nTidak ada tugas yang sedang aktif saat ini."
        else:
            lines = [f"<b>Tugas Aktif ({len(active)}):</b>"]
            for t in active[:10]:
                owner_info = f" [{t['owner_username']}]" if user["role"] == "owner" else ""
                plat_tag = f"[{t['platform_label']}] " if t.get("platform_label") else ""
                target_lbl = t.get("display_target") or f"@{t['username']}"
                lines.append(
                    f"• <code>{t['id']}</code> — {html.escape(plat_tag)}<b>{html.escape(target_lbl)}</b>{html.escape(owner_info)}\n"
                    f"  {t['mode'].capitalize()} | {html.escape(t['quality'])} | <b>{html.escape(t['status'])}</b>"
                )
                rows.append([
                    {"text": f"📡 Realtime 1s ({t['id']})", "callback_data": f"rt:{t['id']}"},
                    {"text": f"⏹ Stop ({t['id']})", "callback_data": f"stop:{t['id']}"},
                ])
            text = "\n".join(lines)
            rows.append([{"text": "🛑 Stop Semua Tugas", "callback_data": "menu:stopall"}])

        rows.append([
            {"text": "🔄 Refresh Status", "callback_data": "menu:status"},
            {"text": "🏠 Menu Utama", "callback_data": "menu:main"},
        ])
        return text, {"inline_keyboard": rows}

    def build_quota_view(self, user: dict) -> tuple[str, dict]:
        q = self.get_quota_info(user)
        used_m, used_s = divmod(q["used_seconds"], 60)
        if q["remaining_seconds"] is None:
            rem_line = "Sisa Kuota: <b>Unlimited</b>"
        else:
            rem_m, rem_s = divmod(q["remaining_seconds"], 60)
            rem_line = f"Sisa Kuota Hari Ini: <b>{rem_m}m {rem_s}d</b> / 30m"

        text = (
            f"<b>Status Akun & Kuota LokaBot</b>\n"
            f"User: <code>{html.escape(user['username'])}</code>\n"
            f"Paket: <b>{user['role'].upper()}</b>\n"
            f"Terpakai Hari Ini: {used_m}m {used_s}d\n"
            f"{rem_line}"
        )
        kb = {
            "inline_keyboard": [[
                {"text": "🔄 Refresh Kuota", "callback_data": "menu:quota"},
                {"text": "🏠 Menu Utama", "callback_data": "menu:main"},
            ]]
        }
        return text, kb

    def build_files_view(self, user: dict) -> tuple[str, dict]:
        files = self.list_recordings_fn(user)[:8]
        self._file_cache[user["id"]] = files
        cfg = self.get_user_tg_settings(user["id"])
        base = (cfg.get("public_base_url") or "").strip().rstrip("/")
        has_pub = _is_valid_public_url(base)
        rows: list[list[dict]] = []

        if not files:
            text = "<b>File Hasil Rekaman</b>\nBelum ada file rekaman yang tersimpan."
        else:
            lines = [f"<b>Rekaman Terbaru ({len(files)} file):</b>"]
            for idx, f in enumerate(files):
                folder_note = f"\n   📁 <i>{html.escape(f['folder'])}</i>" if f.get("folder") else ""
                lines.append(f"{idx + 1}. <code>{html.escape(f['name'])}</code> ({f['size_mb']} MB){folder_note}")
                btn_row = [
                    {"text": f"📤 Kirim #{idx + 1}", "callback_data": f"file:send:{idx}"},
                    {"text": f"🗑 Hapus #{idx + 1}", "callback_data": f"file:del:{idx}"},
                ]
                if has_pub:
                    dl_url = f"{base}/api/recordings/download/{_encode_url_path(f['path'])}"
                    btn_row.insert(1, {"text": "⬇️ Web", "url": dl_url})
                rows.append(btn_row)
            text = "\n".join(lines)

        rows.append([
            {"text": "🔄 Refresh File", "callback_data": "menu:files"},
            {"text": "🏠 Menu Utama", "callback_data": "menu:main"},
        ])
        return text, {"inline_keyboard": rows}

    def build_wizard_config_view(self, user: dict, state: dict) -> tuple[str, dict]:
        mode_label = "Manual (Sekali)" if state["mode"] == "manual" else f"Automatic (Tiap {state['interval']}d)"
        wm_locked = user["role"] == "free"
        wm_active = True if wm_locked else state["add_watermark"]
        comp_active = state["compress_before_save"]
        q = state["quality"]
        plat = state.get("platform") or "tiktok"

        text = (
            f"<b>Konfigurasi Rekam Live</b>\n"
            f"Platform: <b>{html.escape(plat.upper())}</b>\n"
            f"Target: <code>{html.escape(state['username'])}</code>\n"
            f"Mode: <b>{mode_label}</b>\n"
            f"Kualitas: <b>{html.escape(q.upper() if q == 'best' else q + 'p')}</b>\n"
            f"Kompresi FFmpeg: <b>{'AKTIF' if comp_active else 'NONAKTIF'}</b>\n"
            f"Watermark LokaBot: <b>{'WAJIB (Free)' if wm_locked else ('AKTIF' if wm_active else 'NONAKTIF')}</b>\n\n"
            f"Atur opsi di bawah lalu tekan <b>Mulai Rekam</b> (status realtime 1s akan aktif otomatis)."
        )
        q_row = [
            {"text": ("✅ " if q == val else "") + lbl, "callback_data": f"wiz:q:{val}"}
            for val, lbl in [("best", "Best"), ("1080", "1080p"), ("720", "720p"), ("480", "480p")]
        ]
        opt_row = [
            {"text": f"🗜 Kompres: {'ON' if comp_active else 'OFF'}", "callback_data": "wiz:c:toggle"},
            {"text": f"🏷 WM: {'LOCK' if wm_locked else ('ON' if wm_active else 'OFF')}", "callback_data": "wiz:w:toggle"},
        ]
        action_row = [
            {"text": "✅ Mulai Rekam", "callback_data": "wiz:go"},
            {"text": "❌ Batal", "callback_data": "wiz:cancel"},
        ]
        return text, {"inline_keyboard": [q_row, opt_row, action_row]}

    # ==========================================
    # ENGINE PERINTAH TERPADU (TELEGRAM + WEB)
    # ==========================================
    def execute_command(
        self,
        user: dict,
        raw_text: str,
        source: str = "Web Console",
        also_send_telegram: bool = False,
        return_task_id: bool = False,
    ) -> dict:
        text = (raw_text or "").strip()
        if not text:
            return {
                "ok": False,
                "command": "",
                "html_reply": "Perintah tidak boleh kosong.",
                "plain_reply": "Perintah tidak boleh kosong.",
                "reply_markup": None,
                "telegram_sent": False,
                "telegram_error": "",
                "task_id": None,
            }

        if not text.startswith("/"):
            text = "/" + text

        parts = text.split()
        cmd = parts[0].split("@", 1)[0].lower()
        args = parts[1:]

        cmd_key = cmd.lstrip("/")
        if cmd_key == "tasks":
            cmd_key = "status"
        if cmd_key in ALL_COMMANDS and not self._is_cmd_allowed(user, cmd_key):
            msg = f"Perintah <code>/{cmd_key}</code> sedang dinonaktifkan pada pengaturan Bot Telegram Anda."
            self._push_history(user, source, text, "BLOCKED", f"/{cmd_key} nonaktif")
            return {
                "ok": False,
                "command": text,
                "html_reply": msg,
                "plain_reply": _strip_html(msg),
                "reply_markup": None,
                "telegram_sent": False,
                "telegram_error": "",
                "task_id": None,
            }

        ok = True
        html_reply = ""
        reply_markup: Optional[dict] = None
        started_task_id: Optional[str] = None

        if cmd in ("/start", "/help", "/menu"):
            html_reply, reply_markup = self.build_main_menu(user)
        elif cmd == "/quota":
            html_reply, reply_markup = self.build_quota_view(user)
        elif cmd in ("/status", "/tasks"):
            html_reply, reply_markup = self.build_status_view(user)
        elif cmd == "/files":
            html_reply, reply_markup = self.build_files_view(user)
        elif cmd == "/check":
            if not args:
                ok = False
                html_reply = "Contoh: <code>/check @rezgaming_</code> atau <code>/check youtube @channel</code>"
            else:
                plat = "tiktok"
                target_arg = args[0].strip()
                if len(args) >= 2 and args[0].strip().lower() in PLATFORM_ALIASES:
                    plat = PLATFORM_ALIASES[args[0].strip().lower()]
                    target_arg = args[1].strip()
                info = self.check_live_fn(user, plat, target_arg)
                st_badge = "🔴 SEDANG LIVE" if info.get("live") else ("🟡 TERJADWAL" if info.get("status_code") == "upcoming" else "⚫ OFFLINE")
                viewers_line = f"\nPenonton: <b>{int(info['viewer_count']):,}</b>" if info.get("viewer_count") is not None else ""
                start_line = f"\nMulai: <code>{html.escape(info['started_at_str'])}</code>" if info.get("started_at_str") else ""
                html_reply = (
                    f"<b>Check Live — {st_badge}</b>\n"
                    f"Platform: <b>{html.escape(info.get('platform_label') or plat)}</b> ({html.escape(info.get('detector') or '-')})\n"
                    f"Host: <b>{html.escape(info.get('display_name') or target_arg)}</b> (<code>{html.escape(info.get('username') or target_arg)}</code>)\n"
                    f"Judul: <i>{html.escape(info.get('title') or '-')}</i>\n"
                    f"Durasi Stream: <b>{html.escape(info.get('duration_text') or '-')}</b>{start_line}{viewers_line}\n"
                    f"Info: {html.escape(info.get('message') or '-')}"
                )
                reply_markup = {
                    "inline_keyboard": [[
                        {"text": "📊 Status Tugas", "callback_data": "menu:status"},
                        {"text": "🏠 Menu Utama", "callback_data": "menu:main"},
                    ]]
                }
        elif cmd in ("/record", "/auto"):
            mode = "manual" if cmd == "/record" else "automatic"
            if not args:
                ok = False
                contoh = "/record @username 720p 10m atau /record youtube @channel 720p" if mode == "manual" else "/auto @username 60 720p"
                html_reply = f"Format salah. Contoh:\n<code>{contoh}</code>"
            else:
                plat = "tiktok"
                if len(args) >= 2 and args[0].strip().lower() in PLATFORM_ALIASES:
                    plat = PLATFORM_ALIASES[args[0].strip().lower()]
                    target = args[1].strip()
                    opt_tokens = args[2:]
                else:
                    target = args[0].strip()
                    opt_tokens = args[1:]
                opts = _parse_record_options(opt_tokens, mode)
                ok, err_msg, task = self.start_task_fn(user, {"platform": plat, "username": target, "mode": mode, **opts})
                if not ok or not task:
                    ok = False
                    html_reply = f"<b>Gagal memulai tugas:</b>\n{html.escape(err_msg)}"
                else:
                    started_task_id = task["id"]
                    html_reply, reply_markup = self.build_realtime_task_view(task, task["id"], 0, finished=False)
        elif cmd == "/stop":
            if not args:
                ok = False
                html_reply = "Sebutkan Task ID atau target.\nContoh: <code>/stop a1b2c3d4</code> atau <code>/stop @rezgaming_</code>"
            else:
                ok, message = self.stop_task_fn(user, args[0].strip())
                prefix = "<b>Berhasil:</b>" if ok else "<b>Gagal:</b>"
                html_reply = f"{prefix} {html.escape(message)}"
                reply_markup = {
                    "inline_keyboard": [[
                        {"text": "📊 Status Tugas", "callback_data": "menu:status"},
                        {"text": "🏠 Menu Utama", "callback_data": "menu:main"},
                    ]]
                }
        elif cmd == "/stopall":
            count = self.stop_all_fn(user)
            html_reply = f"Berhasil menghentikan <b>{count}</b> tugas aktif."
            reply_markup = {
                "inline_keyboard": [[
                    {"text": "📊 Status Tugas", "callback_data": "menu:status"},
                    {"text": "🏠 Menu Utama", "callback_data": "menu:main"},
                ]]
            }
        else:
            ok = False
            html_reply = "Perintah tidak dikenal. Ketik <code>/help</code> atau <code>/menu</code> untuk melihat daftar perintah."

        plain = _strip_html(html_reply)
        self._push_history(user, source, text, "OK" if ok else "ERROR", plain.splitlines()[0] if plain else "-")

        tg_sent = False
        tg_error = ""
        if also_send_telegram:
            cfg = self.get_user_tg_settings(user["id"])
            if cfg.get("bot_token") and cfg.get("chat_id"):
                tg_sent, tg_error = self.send_msg(cfg["bot_token"], cfg["chat_id"], html_reply, reply_markup)
            else:
                tg_error = "Bot Token / Chat ID belum diatur."

        out = {
            "ok": ok,
            "command": text,
            "html_reply": html_reply,
            "plain_reply": plain,
            "reply_markup": reply_markup,
            "telegram_sent": tg_sent,
            "telegram_error": tg_error,
        }
        if return_task_id:
            out["task_id"] = started_task_id
        return out

    def send_menu_to_user(self, user: dict) -> tuple[bool, str]:
        cfg = self.get_user_tg_settings(user["id"])
        if not cfg.get("bot_token") or not cfg.get("chat_id"):
            return False, "Simpan Bot Token dan Chat ID terlebih dahulu."
        text, kb = self.build_main_menu(user)
        ok, info = self.send_msg(cfg["bot_token"], cfg["chat_id"], text, kb)
        self._push_history(user, "Web Panel", "/menu (Push Inline)", "OK" if ok else "ERROR", info)
        return ok, info

    # ==========================================
    # HANDLER PESAN & CALLBACK INLINE TELEGRAM
    # ==========================================
    def _resolve_user(self, bot_token: str, chat_id: str) -> Optional[dict]:
        with self._lock:
            user_id = (self._routes.get(bot_token) or {}).get(chat_id)
        return self.get_user_by_id(user_id) if user_id else None

    def handle_message(self, bot_token: str, msg: dict) -> None:
        self._cleanup_expired_wizards()
        chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
        raw_text = (msg.get("text") or "").strip()
        if not chat_id or not raw_text:
            return

        if raw_text.split()[0].split("@", 1)[0].lower() == "/myid":
            self.send_msg(
                bot_token,
                chat_id,
                f"<b>Chat ID Anda:</b> <code>{html.escape(chat_id)}</code>\n"
                f"Masukkan ID ini pada menu <b>Telegram Bot</b> di LokaBot Web Panel.",
                None,
            )
            return

        user = self._resolve_user(bot_token, chat_id)
        if not user:
            if raw_text.startswith("/"):
                self.send_msg(
                    bot_token,
                    chat_id,
                    f"<b>Akses Ditolak</b>\nChat ID <code>{html.escape(chat_id)}</code> belum terhubung atau perintah bot dinonaktifkan.",
                    None,
                )
            return

        wiz_key = (bot_token, chat_id)
        if not raw_text.startswith("/") and wiz_key in self._wizard_state:
            state = self._wizard_state[wiz_key]
            if state.get("step") == "await_username":
                target = raw_text.split()[0].strip()
                if not target:
                    self.send_msg(bot_token, chat_id, "Target tidak valid. Kirim contoh: <code>@rezgaming_</code> atau URL live.", None)
                    return
                state["username"] = target
                state["ts"] = time.time()
                if state.get("mode") == "check":
                    self._wizard_state.pop(wiz_key, None)
                    res = self.execute_command(user, f"/check {state.get('platform') or 'tiktok'} {target}", source="TG Inline", also_send_telegram=False)
                    self.send_msg(bot_token, chat_id, res["html_reply"], res["reply_markup"])
                    return
                state["step"] = "configure"
                text, kb = self.build_wizard_config_view(user, state)
                self.send_msg(bot_token, chat_id, text, kb)
                return

        if not raw_text.startswith("/"):
            return

        self._wizard_state.pop(wiz_key, None)
        parts = raw_text.split()
        cmd_name = parts[0].split("@", 1)[0].lower()
        result = self.execute_command(user, raw_text, source="Telegram Chat", also_send_telegram=False, return_task_id=True)
        sent_mid = self._edit_or_send(bot_token, chat_id, None, result["html_reply"], result["reply_markup"])
        if cmd_name in ("/record", "/auto") and result.get("ok") and result.get("task_id"):
            self._start_realtime_watcher(bot_token, chat_id, sent_mid, result["task_id"])

    def handle_callback_query(self, bot_token: str, cb: dict) -> None:
        self._cleanup_expired_wizards()
        cb_id = cb.get("id", "")
        data = (cb.get("data") or "").strip()
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", "")).strip()
        msg_id = msg.get("message_id")

        if not chat_id or not data:
            self._answer_callback(bot_token, cb_id)
            return

        user = self._resolve_user(bot_token, chat_id)
        if not user:
            self._answer_callback(bot_token, cb_id, "Akses ditolak / sesi tidak terhubung.", show_alert=True)
            return

        wiz_key = (bot_token, chat_id)

        if data == "menu:main":
            self._wizard_state.pop(wiz_key, None)
            self._answer_callback(bot_token, cb_id)
            text, kb = self.build_main_menu(user)
            self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            return

        if data == "menu:status":
            if not self._is_cmd_allowed(user, "status"):
                self._answer_callback(bot_token, cb_id, "Perintah /status dinonaktifkan.", show_alert=True)
                return
            self._answer_callback(bot_token, cb_id, "Status diperbarui")
            text, kb = self.build_status_view(user)
            self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            self._push_history(user, "TG Inline", "menu:status", "OK", "Lihat status tugas")
            return

        if data == "menu:quota":
            if not self._is_cmd_allowed(user, "quota"):
                self._answer_callback(bot_token, cb_id, "Perintah /quota dinonaktifkan.", show_alert=True)
                return
            self._answer_callback(bot_token, cb_id)
            text, kb = self.build_quota_view(user)
            self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            self._push_history(user, "TG Inline", "menu:quota", "OK", "Cek kuota")
            return

        if data == "menu:files":
            if not self._is_cmd_allowed(user, "files"):
                self._answer_callback(bot_token, cb_id, "Perintah /files dinonaktifkan.", show_alert=True)
                return
            self._answer_callback(bot_token, cb_id, "Daftar rekaman dimuat")
            text, kb = self.build_files_view(user)
            self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            self._push_history(user, "TG Inline", "menu:files", "OK", "Lihat daftar rekaman")
            return

        if data == "menu:stopall":
            if not self._is_cmd_allowed(user, "stopall"):
                self._answer_callback(bot_token, cb_id, "Perintah /stopall dinonaktifkan.", show_alert=True)
                return
            count = self.stop_all_fn(user)
            self._answer_callback(bot_token, cb_id, f"{count} tugas dihentikan.")
            self._push_history(user, "TG Inline", "/stopall", "OK", f"{count} tugas dihentikan")
            text, kb = self.build_status_view(user)
            self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            return

        if data.startswith("rt:"):
            task_id = data.split(":", 1)[1]
            t_obj = self.get_task_fn(task_id) if self.get_task_fn else None
            self._answer_callback(bot_token, cb_id, "Realtime 1s aktif")
            rt_txt, rt_kb = self.build_realtime_task_view(t_obj, task_id, 0, finished=not bool(t_obj and t_obj.get("active")))
            mid = self._edit_or_send(bot_token, chat_id, msg_id, rt_txt, rt_kb)
            if t_obj and t_obj.get("active"):
                self._start_realtime_watcher(bot_token, chat_id, mid, task_id)
            return

        if data.startswith("stop:"):
            if not self._is_cmd_allowed(user, "stop"):
                self._answer_callback(bot_token, cb_id, "Perintah /stop dinonaktifkan.", show_alert=True)
                return
            task_id = data.split(":", 1)[1]
            ok, info = self.stop_task_fn(user, task_id)
            self._answer_callback(bot_token, cb_id, info, show_alert=not ok)
            self._push_history(user, "TG Inline", f"/stop {task_id}", "OK" if ok else "ERROR", info)
            t_obj = self.get_task_fn(task_id) if self.get_task_fn else None
            if t_obj:
                rt_txt, rt_kb = self.build_realtime_task_view(t_obj, task_id, 0, finished=True)
                self._edit_or_send(bot_token, chat_id, msg_id, rt_txt, rt_kb)
            else:
                text, kb = self.build_status_view(user)
                self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            return

        if data.startswith("file:send:") or data.startswith("file:del:"):
            if not self._is_cmd_allowed(user, "files"):
                self._answer_callback(bot_token, cb_id, "Akses file dinonaktifkan.", show_alert=True)
                return
            _, action, idx_str = data.split(":", 2)
            cached = self._file_cache.get(user["id"]) or []
            if not idx_str.isdigit() or int(idx_str) >= len(cached):
                self._answer_callback(bot_token, cb_id, "Daftar file kadaluarsa. Klik Refresh File.", show_alert=True)
                return
            target_file = cached[int(idx_str)]
            if action == "send":
                ok, info = self.send_recording_fn(user, target_file["path"])
                self._answer_callback(bot_token, cb_id, "Mengunggah ke Telegram..." if ok else info, show_alert=not ok)
                self._push_history(user, "TG Inline", f"send:{target_file['name']}", "OK" if ok else "ERROR", info)
            else:
                ok, info = self.delete_recording_fn(user, target_file["path"])
                self._answer_callback(bot_token, cb_id, info, show_alert=not ok)
                self._push_history(user, "TG Inline", f"del:{target_file['name']}", "OK" if ok else "ERROR", info)
                text, kb = self.build_files_view(user)
                self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            return

        if data in ("menu:wiz:manual", "menu:wiz:auto", "menu:wiz:check"):
            mode = "manual" if data.endswith("manual") else ("automatic" if data.endswith("auto") else "check")
            cmd_req = "record" if mode == "manual" else ("auto" if mode == "automatic" else "check")
            if not self._is_cmd_allowed(user, cmd_req):
                self._answer_callback(bot_token, cb_id, f"Perintah /{cmd_req} dinonaktifkan.", show_alert=True)
                return
            state = {
                "step": "pick_platform",
                "mode": mode,
                "platform": "tiktok",
                "username": "",
                "quality": "best",
                "interval": 60,
                "compress_before_save": False,
                "compress_preset": "balanced",
                "add_watermark": True,
                "ts": time.time(),
            }
            self._wizard_state[wiz_key] = state
            self._answer_callback(bot_token, cb_id)
            act_lbl = "Rekam Cepat (Manual)" if mode == "manual" else ("Auto Pantau (Automatic)" if mode == "automatic" else "Cek Live")
            text, kb = self.build_platform_picker_view(state, act_lbl)
            self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            return

        if data.startswith("wiz:"):
            if data == "wiz:cancel":
                self._wizard_state.pop(wiz_key, None)
                self._answer_callback(bot_token, cb_id, "Dibatalkan")
                text, kb = self.build_main_menu(user)
                self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
                return

            state = self._wizard_state.get(wiz_key)
            if not state:
                self._answer_callback(bot_token, cb_id, "Sesi wizard habis. Mulai ulang dari Menu Utama.", show_alert=True)
                return

            state["ts"] = time.time()
            if data.startswith("wiz:p:"):
                chosen_plat = data.split(":", 2)[2]
                if chosen_plat in PLATFORM_ALIASES.values():
                    state["platform"] = chosen_plat
                state["step"] = "await_username"
                self._answer_callback(bot_token, cb_id, f"Platform: {state['platform'].upper()}")
                kb = {"inline_keyboard": [[{"text": "❌ Batal", "callback_data": "wiz:cancel"}]]}
                self._edit_or_send(
                    bot_token,
                    chat_id,
                    msg_id,
                    f"<b>Platform: {html.escape(state['platform'].upper())}</b>\n"
                    f"Kirim <b>@username</b> atau <b>URL Live</b> target sekarang.\n"
                    f"Contoh: <code>@rezgaming_</code> atau URL live platform.",
                    kb,
                )
                return

            if state.get("step") != "configure":
                self._answer_callback(bot_token, cb_id, "Kirim @username atau URL target terlebih dahulu.", show_alert=True)
                return

            if data.startswith("wiz:q:"):
                state["quality"] = data.split(":", 2)[2]
                self._answer_callback(bot_token, cb_id, f"Kualitas: {state['quality']}")
                text, kb = self.build_wizard_config_view(user, state)
                self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            elif data == "wiz:c:toggle":
                state["compress_before_save"] = not state["compress_before_save"]
                self._answer_callback(bot_token, cb_id, f"Kompresi: {'ON' if state['compress_before_save'] else 'OFF'}")
                text, kb = self.build_wizard_config_view(user, state)
                self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            elif data == "wiz:w:toggle":
                if user["role"] == "free":
                    self._answer_callback(bot_token, cb_id, "Watermark wajib aktif untuk akun Free.", show_alert=True)
                    return
                state["add_watermark"] = not state["add_watermark"]
                self._answer_callback(bot_token, cb_id, f"Watermark: {'ON' if state['add_watermark'] else 'OFF'}")
                text, kb = self.build_wizard_config_view(user, state)
                self._edit_or_send(bot_token, chat_id, msg_id, text, kb)
            elif data == "wiz:go":
                self._wizard_state.pop(wiz_key, None)
                ok, err_msg, task = self.start_task_fn(user, state)
                if not ok or not task:
                    self._answer_callback(bot_token, cb_id, err_msg, show_alert=True)
                    self._push_history(user, "TG Inline", f"/{state['mode']} {state['username']}", "ERROR", err_msg)
                    return
                self._answer_callback(bot_token, cb_id, "Rekam dimulai! Status realtime 1s aktif.")
                self._push_history(
                    user,
                    "TG Inline",
                    f"/{state['mode']} {state.get('platform') or 'tiktok'} {state['username']} {state['quality']}",
                    "OK",
                    f"ID {task['id']}",
                )
                rt_txt, rt_kb = self.build_realtime_task_view(task, task["id"], 0, finished=False)
                mid = self._edit_or_send(bot_token, chat_id, msg_id, rt_txt, rt_kb)
                self._start_realtime_watcher(bot_token, chat_id, mid, task["id"])
            return

        self._answer_callback(bot_token, cb_id)
