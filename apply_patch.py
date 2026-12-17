#!/usr/bin/env python3
"""
LokaBot Patcher v5 — Sinkronisasi Penuh Multi-Platform ke Telegram Inline + Realtime Status 1 Detik
Kompatibel untuk instalasi LokaBot v1, v2, v3, maupun v4 tanpa setup ulang.
Data lama (.env, lokabot.db, .venv, Records/, recordings/, assets/) tetap aman.
"""

import argparse
import json
import os
import py_compile
import re
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

PATCH_VERSION = "v5-tg-multiplatform-realtime1s"
SCRIPT_DIR = Path(__file__).resolve().parent
PAYLOAD_DIR = SCRIPT_DIR / "files"


def print_header() -> None:
    print("=" * 66)
    print("  LokaBot Recorder — Patch v5")
    print("  • Telegram Inline : Picker Multi-Platform + /check + /record + /auto")
    print("  • Realtime Status : Update status rekaman otomatis setiap 1 detik")
    print("  • Folder & Rename : Records\\[namauser]\\[YYYY-MM-DD]\\@namauser - [judul].mp4")
    print("=" * 66)
    print()


def is_lokabot_dir(path: Path) -> bool:
    return (
        path.is_dir()
        and (path / "web_panel.py").is_file()
        and (path / "static").is_dir()
        and path.resolve() != PAYLOAD_DIR.resolve()
    )


def detect_target_dir(cli_target: Optional[str]) -> Optional[Path]:
    candidates: list[Path] = []
    if cli_target:
        candidates.append(Path(cli_target).expanduser())

    candidates.extend([
        SCRIPT_DIR.parent,
        SCRIPT_DIR,
        SCRIPT_DIR.parent / "LokaBot-Recorder",
        Path.cwd(),
        Path.cwd() / "LokaBot-Recorder",
        Path.cwd().parent,
    ])

    seen = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except Exception:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if is_lokabot_dir(resolved):
            return resolved
    return None


def find_target_python(target_dir: Path) -> Path:
    venv_py = (
        target_dir / ".venv" / "Scripts" / "python.exe"
        if os.name == "nt"
        else target_dir / ".venv" / "bin" / "python"
    )
    if venv_py.is_file():
        return venv_py
    return Path(sys.executable)


def _normalize_token_quick(raw: str) -> str:
    tok = (raw or "").strip().strip('"').strip("'")
    m = re.search(r"api\.telegram\.org/bot([^/\s?]+)", tok, re.IGNORECASE)
    if m:
        tok = m.group(1)
    if re.match(r"^bot\d+:", tok, re.IGNORECASE):
        tok = tok[3:]
    return tok.strip()


def migrate_database_if_exists(target_dir: Path, backup_dir: Path) -> None:
    db_path = target_dir / "lokabot.db"
    if not db_path.is_file():
        print("[INFO] lokabot.db belum ada (akan dibuat otomatis saat server dijalankan).")
        return

    shutil.copy2(db_path, backup_dir / "lokabot.db.bak")
    print(f"[OK] Backup database disimpan: {backup_dir / 'lokabot.db.bak'}")

    conn = sqlite3.connect(db_path, timeout=30.0)
    try:
        conn.row_factory = sqlite3.Row
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        changes = []

        if "recordings_meta" not in tables:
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
            changes.append("tabel recordings_meta")

        if "user_settings" in tables:
            us_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_settings)").fetchall()}
            for col, ddl in [
                ("account_cookies_path", "TEXT DEFAULT ''"),
                ("account_label", "TEXT DEFAULT ''"),
                ("browser_name", "TEXT DEFAULT 'chrome'"),
            ]:
                if col not in us_cols:
                    conn.execute(f"ALTER TABLE user_settings ADD COLUMN {col} {ddl}")
                    changes.append(f"user_settings.{col}")

        if "telegram_settings" in tables:
            tg_cols = {r["name"] for r in conn.execute("PRAGMA table_info(telegram_settings)").fetchall()}
            for col, ddl in [
                ("bot_commands", "INTEGER NOT NULL DEFAULT 1"),
                ("public_base_url", "TEXT DEFAULT ''"),
                ("allowed_commands", "TEXT DEFAULT 'check,record,auto,status,stop,stopall,files,quota'"),
            ]:
                if col not in tg_cols:
                    conn.execute(f"ALTER TABLE telegram_settings ADD COLUMN {col} {ddl}")
                    changes.append(f"telegram_settings.{col}")

            rows = conn.execute("SELECT user_id, bot_token, allowed_commands FROM telegram_settings").fetchall()
            cleaned_tokens = 0
            for r in rows:
                ac = (r["allowed_commands"] or "").strip()
                new_ac = f"check,{ac}" if (ac and "check" not in ac.split(",")) else ac
                old_tok = r["bot_token"] or ""
                new_tok = _normalize_token_quick(old_tok)
                if new_tok != old_tok:
                    cleaned_tokens += 1
                if new_ac != ac or new_tok != old_tok:
                    conn.execute(
                        "UPDATE telegram_settings SET bot_token = ?, allowed_commands = ? WHERE user_id = ?",
                        (new_tok, new_ac, r["user_id"]),
                    )
            if cleaned_tokens:
                changes.append(f"normalisasi {cleaned_tokens} bot_token")

        conn.commit()
        if changes:
            print(f"[OK] Migrasi database selesai: {', '.join(changes)}")
        else:
            print("[OK] Struktur lokabot.db sudah up-to-date.")
    finally:
        conn.close()


def ensure_records_folder(target_dir: Path) -> None:
    (target_dir / "Records").mkdir(parents=True, exist_ok=True)


def update_dependencies(target_dir: Path, skip_pip: bool = False) -> None:
    if skip_pip:
        print("[INFO] Pembaruan paket dilewati (--skip-pip).")
        return

    py_bin = find_target_python(target_dir)
    chk_yt = subprocess.run([str(py_bin), "-c", "import yt_dlp"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if chk_yt.returncode != 0:
        subprocess.run([str(py_bin), "-m", "pip", "install", "-U", "yt-dlp"])

    chk_pw = subprocess.run([str(py_bin), "-c", "import playwright"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if chk_pw.returncode != 0:
        subprocess.run([str(py_bin), "-m", "pip", "install", "playwright>=1.45.0"])


def apply_patch(target_dir: Path, skip_pip: bool = False) -> int:
    payload_files = sorted(p for p in PAYLOAD_DIR.rglob("*") if p.is_file())
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = target_dir / "backups" / f"patch_{PATCH_VERSION}_{ts}"
    backup_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "patch_version": PATCH_VERSION,
        "applied_at": datetime.now().isoformat(),
        "overwritten_files": [],
        "added_files": [],
    }

    print(f"[1/4] Folder target ditemukan: {target_dir}")
    print(f"[2/4] Backup & menyalin {len(payload_files)} file pembaruan...")

    for src in payload_files:
        rel = src.relative_to(PAYLOAD_DIR)
        dest = target_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)

        if dest.is_file():
            bak_file = backup_dir / rel
            bak_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, bak_file)
            manifest["overwritten_files"].append(rel.as_posix())
            action = "UPDATE"
        else:
            manifest["added_files"].append(rel.as_posix())
            action = "BARU  "

        shutil.copy2(src, dest)
        if dest.suffix == ".sh" and os.name != "nt":
            try:
                os.chmod(dest, 0o755)
            except Exception:
                pass
        print(f"      [{action}] {rel.as_posix()}")

    (backup_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print("[3/4] Migrasi database, folder Records & verifikasi sintaks...")
    migrate_database_if_exists(target_dir, backup_dir)
    ensure_records_folder(target_dir)

    for rel_py in ("platform_checker.py", "tiktok_auth.py", "telegram_listener.py", "web_panel.py", "lokabot.py"):
        py_path = target_dir / rel_py
        if py_path.is_file():
            py_compile.compile(str(py_path), doraise=True)
    print("[OK] Seluruh file Python valid tanpa error sintaks.")

    print("[4/4] Memeriksa dependensi...")
    update_dependencies(target_dir, skip_pip=skip_pip)

    print()
    print("=" * 66)
    print("  PATCH v5 BERHASIL DITERAPKAN!")
    print(f"  Folder Backup : {backup_dir}")
    print("  Telegram Inline: Picker 10 Platform + Cek Live + Realtime 1s")
    print("  Web Panel     : Realtime Status 1 Detik setelah memilih Rekam")
    print("  Langkah Akhir : Restart LokaBot lalu tekan Ctrl+F5 di browser.")
    print("=" * 66)
    return 0


def rollback_latest(target_dir: Path) -> int:
    backups_root = target_dir / "backups"
    if not backups_root.is_dir():
        print("[ERROR] Folder backups tidak ditemukan.")
        return 1

    candidates = sorted(
        (d for d in backups_root.iterdir() if d.is_dir() and (d / "manifest.json").is_file()),
        key=lambda d: d.name,
        reverse=True,
    )
    if not candidates:
        print("[ERROR] Tidak ada riwayat backup patch untuk di-rollback.")
        return 1

    latest = candidates[0]
    manifest = json.loads((latest / "manifest.json").read_text(encoding="utf-8"))
    print(f"[INFO] Mengembalikan backup dari: {latest}")

    for rel in manifest.get("overwritten_files", []):
        bak = latest / rel
        if bak.is_file():
            dest = target_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bak, dest)
            print(f"      [RESTORE] {rel}")

    for rel in manifest.get("added_files", []):
        added_path = target_dir / rel
        if added_path.is_file():
            added_path.unlink()
            print(f"      [HAPUS  ] {rel}")

    print("[OK] Rollback selesai! Restart LokaBot.")
    return 0


def main() -> int:
    print_header()
    parser = argparse.ArgumentParser(description="LokaBot v5 Patch Updater")
    parser.add_argument("--target", default=None, help="Path ke folder LokaBot-Recorder")
    parser.add_argument("--skip-pip", action="store_true", help="Lewati cek/instalasi pip")
    parser.add_argument("--rollback", action="store_true", help="Kembalikan ke backup patch terakhir")
    args = parser.parse_args()

    target_dir = detect_target_dir(args.target)
    if not target_dir:
        print("[INFO] Folder LokaBot-Recorder tidak terdeteksi otomatis.")
        raw = input("Seret (drag & drop) atau ketik path folder LokaBot-Recorder lalu Enter: ").strip().strip('"').strip("'")
        if not raw or not is_lokabot_dir(Path(raw)):
            print("[ERROR] Folder bukan instalasi LokaBot-Recorder (web_panel.py tidak ditemukan).")
            return 1
        target_dir = Path(raw).resolve()

    if args.rollback:
        return rollback_latest(target_dir)
    return apply_patch(target_dir, skip_pip=args.skip_pip)


if __name__ == "__main__":
    sys.exit(main())
