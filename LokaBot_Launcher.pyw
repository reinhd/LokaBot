#!/usr/bin/env python3
"""
LokaBot — Tombol 1-Click Setup & Start (Desktop GUI Launcher)
Cukup klik 1 tombol untuk:
1. Membuat virtual environment (.venv)
2. Instal seluruh dependensi (requirements.txt)
3. Cek FFmpeg & auto-generate .env
4. Menjalankan LokaBot Web Panel & membuka browser otomatis
"""

import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
import tkinter as tk
from tkinter import scrolledtext, messagebox

BASE_DIR = Path(__file__).resolve().parent
VENV_DIR = BASE_DIR / ".venv"
ENV_FILE = BASE_DIR / ".env"
REQ_FILE = BASE_DIR / "requirements.txt"
WEB_PANEL = BASE_DIR / "web_panel.py"


def get_venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def read_port() -> int:
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.strip().startswith("LOKABOT_PORT="):
                val = line.split("=", 1)[1].strip()
                if val.isdigit():
                    return int(val)
    return 8000


class LokaBotLauncherApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("LokaBot — 1-Click Setup & Start")
        self.root.geometry("720x500")
        self.root.configure(bg="#020617")
        self.server_proc = None
        self.busy = False

        # Header
        header = tk.Frame(root, bg="#0f172a", pady=14, padx=16)
        header.pack(fill="x")

        tk.Label(
            header,
            text="LokaBot Recorder — Control Launcher",
            font=("Segoe UI", 15, "bold"),
            fg="#22d3ee",
            bg="#0f172a",
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Setup otomatis (.venv, paket Python, .env, cek FFmpeg) & jalankan Web Panel dalam 1 klik.",
            font=("Segoe UI", 9),
            fg="#94a3b8",
            bg="#0f172a",
        ).pack(anchor="w", pady=(2, 0))

        # Status & Buttons
        ctrl = tk.Frame(root, bg="#020617", pady=14, padx=16)
        ctrl.pack(fill="x")

        self.btn_setup_start = tk.Button(
            ctrl,
            text="⚡ 1-CLICK SETUP & START",
            font=("Segoe UI", 11, "bold"),
            bg="#06b6d4",
            fg="#020617",
            activebackground="#22d3ee",
            relief="flat",
            padx=18,
            pady=10,
            cursor="hand2",
            command=self.on_click_setup_start,
        )
        self.btn_setup_start.pack(side="left", padx=(0, 10))

        self.btn_open = tk.Button(
            ctrl,
            text="🌐 Buka Web Panel",
            font=("Segoe UI", 10, "bold"),
            bg="#1e293b",
            fg="#e2e8f0",
            activebackground="#334155",
            relief="flat",
            padx=14,
            pady=10,
            cursor="hand2",
            command=self.open_browser,
        )
        self.btn_open.pack(side="left", padx=(0, 10))

        self.btn_stop = tk.Button(
            ctrl,
            text="⏹ Stop Server",
            font=("Segoe UI", 10, "bold"),
            bg="#9f1239",
            fg="#ffffff",
            activebackground="#be123c",
            relief="flat",
            padx=14,
            pady=10,
            cursor="hand2",
            state="disabled",
            command=self.stop_server,
        )
        self.btn_stop.pack(side="left")

        self.status_var = tk.StringVar(value="Status: Siap — klik tombol 1-CLICK SETUP & START")
        tk.Label(
            root,
            textvariable=self.status_var,
            font=("Segoe UI", 9, "bold"),
            fg="#38bdf8",
            bg="#020617",
            padx=16,
        ).pack(anchor="w")

        # Console Log
        self.log_box = scrolledtext.ScrolledText(
            root,
            bg="#0f172a",
            fg="#e2e8f0",
            insertbackground="#22d3ee",
            font=("Consolas", 9),
            relief="flat",
            padx=10,
            pady=10,
        )
        self.log_box.pack(fill="both", expand=True, padx=16, pady=(6, 16))
        self.log("LokaBot Launcher siap digunakan.")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def log(self, msg: str) -> None:
        def _append():
            self.log_box.insert("end", msg + "\n")
            self.log_box.see("end")
        self.root.after(0, _append)

    def set_status(self, text: str) -> None:
        self.root.after(0, lambda: self.status_var.set(f"Status: {text}"))

    def open_browser(self) -> None:
        port = read_port()
        webbrowser.open(f"http://127.0.0.1:{port}")

    def on_click_setup_start(self) -> None:
        if self.busy:
            return
        if self.server_proc and self.server_proc.poll() is None:
            self.open_browser()
            return
        self.busy = True
        self.btn_setup_start.config(state="disabled")
        threading.Thread(target=self._setup_and_start_worker, daemon=True).start()

    def _run_step(self, cmd: list[str], title: str) -> bool:
        self.log(f"\n>>> {title}...")
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            creationflags=creationflags,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            clean = line.rstrip()
            if clean:
                self.log(clean)
        proc.wait()
        return proc.returncode == 0

    def _setup_and_start_worker(self) -> None:
        try:
            # 1. Buat .env jika belum ada
            if not ENV_FILE.is_file():
                self.set_status("Membuat file .env...")
                ENV_FILE.write_text(
                    f"LOKABOT_SECRET={secrets.token_hex(32)}\nLOKABOT_HOST=0.0.0.0\nLOKABOT_PORT=8000\n",
                    encoding="utf-8",
                )
                self.log("[OK] File .env dibuat dengan kunci rahasia acak.")

            # 2. Buat .venv jika belum ada
            venv_py = get_venv_python()
            if not venv_py.is_file():
                self.set_status("Membuat Virtual Environment (.venv)...")
                if not self._run_step([sys.executable, "-m", "venv", str(VENV_DIR)], "Membuat .venv"):
                    self.set_status("Gagal membuat .venv")
                    self.busy = False
                    self.root.after(0, lambda: self.btn_setup_start.config(state="normal"))
                    return

            # 3. Install requirements
            self.set_status("Menginstal dependensi Python (FastAPI, yt-dlp, dll)...")
            if not self._run_step([str(venv_py), "-m", "pip", "install", "--upgrade", "pip"], "Update pip"):
                self.log("[WARN] Update pip dilewati, lanjut instal dependensi...")
            if not self._run_step([str(venv_py), "-m", "pip", "install", "-r", str(REQ_FILE)], "Instal requirements.txt"):
                self.set_status("Gagal instal dependensi")
                self.busy = False
                self.root.after(0, lambda: self.btn_setup_start.config(state="normal"))
                return

            # 4. Cek FFmpeg
            ffmpeg_found = shutil.which("ffmpeg") or (BASE_DIR / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")).is_file()
            if ffmpeg_found:
                self.log("[OK] FFmpeg terdeteksi.")
            else:
                self.log("[WARN] FFmpeg belum terdeteksi di PATH! Fitur watermark & kompresi butuh FFmpeg.")
                if os.name == "nt" and shutil.which("winget"):
                    self.set_status("Menginstal FFmpeg otomatis via winget...")
                    self._run_step(
                        ["winget", "install", "-e", "--id", "Gyan.FFmpeg", "--accept-source-agreements", "--accept-package-agreements"],
                        "Instal FFmpeg via winget",
                    )

            # 5. Start Web Panel
            port = read_port()
            self.set_status(f"Menjalankan LokaBot Web Panel di port {port}...")
            self.log(f"\n>>> Menjalankan LokaBot Web Panel di http://127.0.0.1:{port} ...")
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self.server_proc = subprocess.Popen(
                [str(venv_py), str(WEB_PANEL)],
                cwd=str(BASE_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                creationflags=creationflags,
            )
            self.root.after(0, lambda: self.btn_stop.config(state="normal"))
            self.root.after(0, lambda: self.btn_setup_start.config(text="✅ Server Berjalan", state="normal"))
            self.busy = False

            # Tunggu server siap lalu buka browser otomatis
            threading.Thread(target=self._wait_and_open_browser, args=(port,), daemon=True).start()

            assert self.server_proc.stdout is not None
            for line in self.server_proc.stdout:
                clean = line.rstrip()
                if clean:
                    self.log(clean)

            self.server_proc.wait()
            self.log("[INFO] Server LokaBot berhenti.")
            self.set_status("Server berhenti")
            self.root.after(0, lambda: self.btn_stop.config(state="disabled"))
            self.root.after(0, lambda: self.btn_setup_start.config(text="⚡ 1-CLICK SETUP & START", state="normal"))
        except Exception as exc:
            self.log(f"[ERROR] {exc}")
            self.set_status("Terjadi error")
            self.busy = False
            self.root.after(0, lambda: self.btn_setup_start.config(state="normal"))

    def _wait_and_open_browser(self, port: int) -> None:
        url = f"http://127.0.0.1:{port}/api/auth/status"
        for _ in range(30):
            if not self.server_proc or self.server_proc.poll() is not None:
                return
            try:
                with urllib.request.urlopen(url, timeout=1.5) as resp:
                    if resp.status == 200:
                        self.set_status(f"BERJALAN di http://127.0.0.1:{port}")
                        webbrowser.open(f"http://127.0.0.1:{port}")
                        return
            except Exception:
                time.sleep(0.5)

    def stop_server(self) -> None:
        if self.server_proc and self.server_proc.poll() is None:
            self.log(">>> Menghentikan server LokaBot...")
            self.server_proc.terminate()
            try:
                self.server_proc.wait(timeout=5)
            except Exception:
                self.server_proc.kill()
            self.server_proc = None

    def on_close(self) -> None:
        if self.server_proc and self.server_proc.poll() is None:
            if messagebox.askyesno("Tutup LokaBot", "Server LokaBot masih berjalan. Hentikan server dan tutup launcher?"):
                self.stop_server()
                self.root.destroy()
        else:
            self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    LokaBotLauncherApp(root)
    root.mainloop()
