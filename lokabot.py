#!/usr/bin/env python3
"""
LokaBot - TikTok Live Recorder (CLI Mode)
Mendukung mode Manual dan Automatic (auto-monitor & auto-record).
Menyimpan ke: Records\[namauser]\[YYYY-MM-DD]\@namauser - [judul live tiktok].mp4
"""

import argparse
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from platform_checker import build_recording_target, check_live_stream, sanitize_folder_name

try:
    from colorama import Fore, Style, init
    init(autoreset=True)
except ImportError:
    class _NoColor:
        CYAN = GREEN = YELLOW = RED = WHITE = LIGHTBLACK_EX = RESET_ALL = ""
    Fore = Style = _NoColor()

BANNER = f"""{Fore.CYAN}
╔══════════════════════════════════════════╗
║           LokaBot - Recorder             ║
║        TikTok Live Auto-Recorder         ║
╚══════════════════════════════════════════╝
{Style.RESET_ALL}"""


def ytdlp_base_cmd() -> list[str]:
    return [sys.executable, "-m", "yt_dlp"]


def log(level: str, message: str) -> None:
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    colors = {
        "INFO": Fore.CYAN,
        "OK": Fore.GREEN,
        "WARN": Fore.YELLOW,
        "ERROR": Fore.RED,
    }
    color = colors.get(level, Fore.WHITE)
    print(f"{Fore.LIGHTBLACK_EX}[{timestamp}]{Style.RESET_ALL} {color}[{level}]{Style.RESET_ALL} {message}")


def clean_username(raw_username: str) -> str:
    return sanitize_folder_name(raw_username)


def _fetch_live_info(username: str, proxy: Optional[str] = None, cookies: Optional[str] = None) -> dict:
    extra_args: list[str] = []
    if proxy:
        extra_args.extend(["--proxy", proxy])
    if cookies and Path(cookies).is_file():
        extra_args.extend(["--cookies", cookies])
    return check_live_stream(
        platform="tiktok",
        raw_target=username,
        ytdlp_cmd=ytdlp_base_cmd(),
        extra_args=extra_args,
        proxy_url=proxy or "",
        tiktok_cookie_file=cookies,
    )


def record_stream(
    username: str,
    output_dir: str,
    duration: Optional[int] = None,
    proxy: Optional[str] = None,
    cookies: Optional[str] = None,
    stream_title: str = "",
) -> None:
    safe_user = sanitize_folder_name(username)
    url = f"https://www.tiktok.com/@{safe_user}/live"
    now = datetime.now()
    date_str = now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H-%M-%S")

    extra_args: list[str] = []
    if proxy:
        extra_args.extend(["--proxy", proxy])
    if cookies and Path(cookies).is_file():
        extra_args.extend(["--cookies", cookies])

    if not stream_title:
        info = _fetch_live_info(safe_user, proxy, cookies)
        stream_title = info.get("title") or ""

    date_dir = Path(output_dir) / safe_user / date_str
    date_dir.mkdir(parents=True, exist_ok=True)
    temp_file = date_dir / f"._tmp_{os.getpid()}.mp4"

    cmd = [
        *ytdlp_base_cmd(),
        "--no-part",
        "--remux-video", "mp4",
        "--merge-output-format", "mp4",
        *extra_args,
        "-o", str(temp_file),
    ]
    if duration and duration > 0:
        cmd.extend(["--downloader", "ffmpeg", "--downloader-args", f"ffmpeg_i:-t {duration}"])
    cmd.append(url)

    log("OK", f"Mulai merekam @{safe_user} -> {date_dir}")
    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    process = subprocess.Popen(cmd, creationflags=creationflags)

    try:
        process.wait()
    except KeyboardInterrupt:
        log("WARN", "Perekaman dihentikan oleh pengguna. Menyimpan file dengan aman...")
        try:
            if os.name == "nt":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                process.send_signal(signal.SIGINT)
            process.wait(timeout=8)
        except Exception:
            process.terminate()

    if temp_file.exists() and temp_file.stat().st_size > 0:
        _, final_file, _, _, _ = build_recording_target(
            records_root=Path(output_dir),
            namauser=safe_user,
            stream_title=stream_title,
            date_str=date_str,
            fallback_time=time_str,
        )
        os.replace(temp_file, final_file)
        size_mb = final_file.stat().st_size / (1024 * 1024)
        log("OK", f"Rekaman selesai: {final_file} ({size_mb:.2f} MB)")
    else:
        temp_file.unlink(missing_ok=True)
        log("WARN", f"Rekaman berakhir tanpa file output yang valid untuk @{safe_user}.")


def run_manual(username: str, output_dir: str, duration: Optional[int], proxy: Optional[str], cookies: Optional[str]) -> None:
    log("INFO", f"Mode Manual | Memeriksa status live @{username}...")
    info = _fetch_live_info(username, proxy, cookies)
    if not info.get("live"):
        log("WARN", info.get("message") or f"@{username} sedang tidak live.")
        return
    record_stream(username, output_dir, duration, proxy, cookies, stream_title=info.get("title") or "")


def run_automatic(username: str, output_dir: str, interval: int, duration: Optional[int], proxy: Optional[str], cookies: Optional[str]) -> None:
    interval = max(15, interval)
    log("INFO", f"Mode Automatic | Memantau @{username} setiap {interval} detik...")
    while True:
        try:
            info = _fetch_live_info(username, proxy, cookies)
            if info.get("live"):
                log("OK", f"@{username} terdeteksi sedang LIVE! Judul: {info.get('title') or '-'}")
                record_stream(username, output_dir, duration, proxy, cookies, stream_title=info.get("title") or "")
                log("INFO", f"Kembali memantau @{username} dalam {interval} detik...")
            else:
                log("INFO", f"@{username} belum live. Cek ulang dalam {interval} detik...")
            time.sleep(interval)
        except KeyboardInterrupt:
            log("WARN", "LokaBot dihentikan.")
            break


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="LokaBot", description="LokaBot - TikTok Live Recorder (CLI)")
    parser.add_argument("-u", "--user", required=True, help="Username TikTok target")
    parser.add_argument("-m", "--mode", choices=["manual", "automatic"], default="manual")
    parser.add_argument("-o", "--output", default="Records")
    parser.add_argument("-i", "--interval", type=int, default=60)
    parser.add_argument("-d", "--duration", type=int, default=None)
    parser.add_argument("--proxy", default=None, help="URL Proxy (opsional)")
    parser.add_argument("--cookies", default=None, help="Path file cookies.txt (opsional)")
    return parser.parse_args()


def main() -> None:
    print(BANNER)
    args = parse_args()
    username = clean_username(args.user)
    if args.mode == "manual":
        run_manual(username, args.output, args.duration, args.proxy, args.cookies)
    else:
        run_automatic(username, args.output, args.interval, args.duration, args.proxy, args.cookies)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
