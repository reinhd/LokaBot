#!/usr/bin/env python3
"""
LokaBot - TikTok Account Login Manager
Memungkinkan user login langsung menggunakan akun TikTok sendiri:
- Mode Jendela Browser (PC / Windows RDP): Login via Username/Email & Password, Google, Nomor HP, atau QR Code
- Mode QR Code di Web Panel (Headless / Linux VPS): Tampilkan QR Code TikTok langsung di browser untuk di-scan HP
- Otomatis menangkap cookie sessionid & mengekspor ke format Netscape cookies.txt untuk yt-dlp
"""

import importlib.util
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

VALID_BROWSERS = ("chrome", "edge", "firefox", "brave", "opera", "chromium")
LOGIN_TIMEOUT_SECONDS = 300  # 5 menit


def is_playwright_installed() -> bool:
    return importlib.util.find_spec("playwright") is not None


def _build_playwright_proxy(proxy_url: str) -> Optional[dict]:
    raw = (proxy_url or "").strip()
    if not raw:
        return None
    parsed = urllib.parse.urlparse(raw)
    if not parsed.scheme or not parsed.hostname:
        return None
    host_port = f"{parsed.hostname}:{parsed.port}" if parsed.port else parsed.hostname
    cfg: dict = {"server": f"{parsed.scheme}://{host_port}"}
    if parsed.username:
        cfg["username"] = urllib.parse.unquote(parsed.username)
    if parsed.password:
        cfg["password"] = urllib.parse.unquote(parsed.password)
    return cfg


def _write_netscape_cookies(cookies: list[dict], dest_path: Path) -> str:
    """Menulis cookie TikTok dari Playwright ke file Netscape cookies.txt dan mengembalikan nilai sessionid."""
    lines = ["# Netscape HTTP Cookie File", "# Generated automatically by LokaBot TikTok Login"]
    found_sid = ""

    for c in cookies:
        domain = str(c.get("domain") or "").strip()
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "")
        if not domain or not name:
            continue
        if "tiktok" not in domain.lower() and "bytedance" not in domain.lower():
            continue

        include_sub = "TRUE" if domain.startswith(".") else "FALSE"
        path = str(c.get("path") or "/")
        secure = "TRUE" if c.get("secure") else "FALSE"
        raw_exp = c.get("expires", -1)
        try:
            exp_int = int(float(raw_exp))
        except Exception:
            exp_int = 0
        if exp_int <= 0:
            exp_int = 2147483647

        lines.append(f"{domain}\t{include_sub}\t{path}\t{secure}\t{exp_int}\t{name}\t{value}")

        if name in ("sessionid", "sessionid_ss") and value and not found_sid:
            found_sid = value

    dest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return found_sid


def _extract_tiktok_handle(page) -> str:
    """Mencoba membaca @username akun TikTok yang baru login dari halaman."""
    try:
        handle = page.evaluate(
            """() => {
                try {
                    const rehyd = document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__');
                    if (rehyd && rehyd.textContent) {
                        const data = JSON.parse(rehyd.textContent);
                        const scope = data['__DEFAULT_SCOPE__'] || {};
                        const appCtx = scope['webapp.app-context'] || {};
                        const u = appCtx.user || {};
                        if (u.uniqueId) return '@' + u.uniqueId;
                    }
                } catch (e) {}
                try {
                    const link = document.querySelector('a[data-e2e="nav-profile"], a[href*="/@"]');
                    if (link) {
                        const m = (link.getAttribute('href') || '').match(/\\/@([A-Za-z0-9._]+)/);
                        if (m && m[1]) return '@' + m[1];
                    }
                } catch (e) {}
                return '';
            }"""
        )
        if isinstance(handle, str) and handle.strip():
            return handle.strip()
    except Exception:
        pass
    return "Akun TikTok Terhubung"


def _launch_browser_with_fallback(playwright_obj, headless: bool, proxy_cfg: Optional[dict]):
    """Mencoba Edge/Chrome sistem lalu Chromium Playwright agar langsung jalan di Windows/Linux."""
    base_args = [
        "--disable-blink-features=AutomationControlled",
        "--no-sandbox",
    ]
    if os.name == "nt":
        attempts = [{"channel": "msedge"}, {"channel": "chrome"}, {}]
    else:
        attempts = [{}, {"channel": "chrome"}, {"channel": "msedge"}]

    last_err = None
    for extra in attempts:
        launch_kwargs = {"headless": headless, "args": base_args, **extra}
        if proxy_cfg:
            launch_kwargs["proxy"] = proxy_cfg
        try:
            return playwright_obj.chromium.launch(**launch_kwargs)
        except Exception as exc:
            last_err = exc
            continue
    raise RuntimeError(
        f"Browser gagal dibuka ({last_err}). Klik tombol 'Pasang Mesin Login' atau pastikan Chrome/Edge terpasang."
    )


class _LoginSession:
    def __init__(
        self,
        user_id: int,
        cookies_dir: Path,
        headless_qr: bool,
        proxy_url: str,
        on_success: Callable[[int, Path, str, str], None],
        log_fn: Callable[[str, str], None],
    ):
        self.user_id = user_id
        self.cookies_dir = cookies_dir
        self.headless_qr = headless_qr
        self.proxy_url = proxy_url
        self.on_success = on_success
        self.log = log_fn

        self.status = "starting"
        self.message = "Membuka halaman login TikTok..."
        self.account_label = ""
        self.has_screenshot = False
        self.screenshot_ts = 0.0
        self.screenshot_path = cookies_dir / f"._login_qr_{user_id}.png"
        self.cancel_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def cancel(self) -> None:
        self.cancel_event.set()
        if self.status in ("starting", "waiting"):
            self.status = "cancelled"
            self.message = "Proses login TikTok dibatalkan."

    def _cleanup_screenshot(self) -> None:
        self.has_screenshot = False
        try:
            self.screenshot_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _run(self) -> None:
        if not is_playwright_installed():
            self.status = "failed"
            self.message = "Playwright belum terpasang. Klik tombol 'Pasang Mesin Login (Playwright)' terlebih dahulu."
            return

        from playwright.sync_api import sync_playwright

        proxy_cfg = _build_playwright_proxy(self.proxy_url)
        login_url = "https://www.tiktok.com/login/qrcode" if self.headless_qr else "https://www.tiktok.com/login"

        try:
            with sync_playwright() as p:
                browser = _launch_browser_with_fallback(p, headless=self.headless_qr, proxy_cfg=proxy_cfg)
                try:
                    context = browser.new_context(
                        viewport={"width": 980, "height": 740},
                        user_agent=(
                            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/131.0.0.0 Safari/537.36"
                        ),
                    )
                    page = context.new_page()
                    page.set_default_timeout(30000)

                    self.status = "waiting"
                    self.message = (
                        "Scan QR Code TikTok di bawah menggunakan aplikasi TikTok di HP Anda..."
                        if self.headless_qr
                        else "Jendela login TikTok terbuka. Silakan login dengan akun TikTok Anda (Password / Google / QR)..."
                    )

                    try:
                        page.goto(login_url, wait_until="domcontentloaded", timeout=30000)
                    except Exception:
                        pass

                    started = time.time()
                    last_shot = 0.0

                    while not self.cancel_event.is_set():
                        if time.time() - started > LOGIN_TIMEOUT_SECONDS:
                            self.status = "failed"
                            self.message = "Waktu login habis (5 menit). Silakan coba lagi."
                            return

                        if page.is_closed():
                            self.status = "cancelled"
                            self.message = "Jendela browser ditutup sebelum login selesai."
                            return

                        if self.headless_qr and (time.time() - last_shot >= 2.0):
                            try:
                                page.screenshot(path=str(self.screenshot_path), full_page=False)
                                self.has_screenshot = True
                                self.screenshot_ts = time.time()
                                last_shot = time.time()
                            except Exception:
                                pass

                        try:
                            cookies = context.cookies()
                        except Exception:
                            cookies = []

                        has_sid = any(
                            ("tiktok" in (c.get("domain") or "").lower())
                            and (c.get("name") in ("sessionid", "sessionid_ss"))
                            and bool(c.get("value"))
                            for c in cookies
                        )

                        if has_sid:
                            time.sleep(2.5)
                            try:
                                cookies = context.cookies()
                            except Exception:
                                pass
                            account_label = _extract_tiktok_handle(page)
                            dest_path = self.cookies_dir / f"user_{self.user_id}_account_cookies.txt"
                            sid_val = _write_netscape_cookies(cookies, dest_path)

                            self.account_label = account_label
                            self.on_success(self.user_id, dest_path, sid_val, account_label)
                            self.status = "success"
                            self.message = f"Login berhasil! Terhubung sebagai {account_label}."
                            return

                        time.sleep(1.2)

                    self.status = "cancelled"
                    self.message = "Proses login dibatalkan."
                finally:
                    try:
                        browser.close()
                    except Exception:
                        pass
                    self._cleanup_screenshot()
        except Exception as exc:
            self._cleanup_screenshot()
            self.status = "failed"
            self.message = f"Gagal membuka login TikTok: {exc}"
            self.log("ERROR", f"[TikTok-Login] User #{self.user_id}: {exc}")


class TikTokLoginManager:
    def __init__(self, cookies_dir: Path, log_fn: Callable[[str, str], None]):
        self.cookies_dir = cookies_dir
        self.log = log_fn
        self._lock = threading.Lock()
        self._sessions: dict[int, _LoginSession] = {}
        self._installing = False
        self._install_message = ""

    def start_login(
        self,
        user_id: int,
        headless_qr: bool,
        proxy_url: str,
        on_success: Callable[[int, Path, str, str], None],
    ) -> tuple[bool, str]:
        if not is_playwright_installed():
            return False, "Mesin login (Playwright) belum terpasang. Klik tombol 'Pasang Mesin Login' di panel."

        with self._lock:
            existing = self._sessions.get(user_id)
            if existing and existing.status in ("starting", "waiting"):
                existing.cancel()

            sess = _LoginSession(
                user_id=user_id,
                cookies_dir=self.cookies_dir,
                headless_qr=headless_qr,
                proxy_url=proxy_url,
                on_success=on_success,
                log_fn=self.log,
            )
            self._sessions[user_id] = sess
            sess.start()

        mode_name = "QR Code di Web" if headless_qr else "Jendela Browser"
        self.log("INFO", f"[TikTok-Login] Memulai sesi login ({mode_name}) untuk user #{user_id}.")
        return True, sess.message

    def cancel_login(self, user_id: int) -> tuple[bool, str]:
        with self._lock:
            sess = self._sessions.get(user_id)
            if sess:
                sess.cancel()
                return True, "Proses login TikTok dibatalkan."
        return True, "Tidak ada sesi login yang sedang berjalan."

    def get_status(self, user_id: int) -> dict:
        with self._lock:
            sess = self._sessions.get(user_id)
        if not sess:
            return {
                "status": "idle",
                "message": "",
                "account_label": "",
                "headless_qr": False,
                "has_screenshot": False,
                "screenshot_ts": 0,
                "playwright_ok": is_playwright_installed(),
                "installing": self._installing,
                "install_message": self._install_message,
            }
        return {
            "status": sess.status,
            "message": sess.message,
            "account_label": sess.account_label,
            "headless_qr": sess.headless_qr,
            "has_screenshot": sess.has_screenshot and sess.screenshot_path.is_file(),
            "screenshot_ts": int(sess.screenshot_ts),
            "playwright_ok": is_playwright_installed(),
            "installing": self._installing,
            "install_message": self._install_message,
        }

    def get_screenshot_path(self, user_id: int) -> Optional[Path]:
        with self._lock:
            sess = self._sessions.get(user_id)
        if sess and sess.has_screenshot and sess.screenshot_path.is_file():
            return sess.screenshot_path
        return None

    def start_install_playwright(self) -> tuple[bool, str]:
        if self._installing:
            return True, "Instalasi Playwright sedang berjalan di latar belakang..."

        self._installing = True
        self._install_message = "Menginstal paket Playwright & Chromium..."

        def _worker():
            try:
                self.log("INFO", "[TikTok-Login] Memasang Playwright via pip...")
                p1 = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "playwright"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=300,
                )
                if p1.returncode != 0:
                    self._install_message = "Gagal menginstal pip playwright."
                    self.log("ERROR", f"[TikTok-Login] Gagal pip install playwright: {p1.stdout[-200:]}")
                    return

                self.log("INFO", "[TikTok-Login] Memasang browser Chromium untuk Playwright...")
                subprocess.run(
                    [sys.executable, "-m", "playwright", "install", "chromium"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=600,
                )
                self._install_message = "Mesin login TikTok (Playwright) berhasil terpasang!"
                self.log("OK", "[TikTok-Login] Playwright & browser siap digunakan.")
            except Exception as exc:
                self._install_message = f"Gagal instalasi: {exc}"
                self.log("ERROR", f"[TikTok-Login] Error instal Playwright: {exc}")
            finally:
                self._installing = False

        threading.Thread(target=_worker, daemon=True).start()
        return True, "Memasang mesin login TikTok (Playwright) di latar belakang. Tunggu 1–2 menit..."

    def stop_all(self) -> None:
        with self._lock:
            for sess in self._sessions.values():
                sess.cancel()
            self._sessions.clear()
