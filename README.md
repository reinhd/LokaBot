# LokaBot — TikTok Live Recorder & Telegram Control Panel

## Cara Menjalankan (1-Click Setup & Start)

### Windows (PC / RDP / VPS Windows)
Pilih salah satu:
1. **Mode Tombol GUI (Disarankan):** Klik ganda **`Buka_Tombol_Launcher.bat`**, lalu klik tombol **⚡ 1-CLICK SETUP & START**.
2. **Mode Terminal Otomatis:** Klik ganda **`1-CLICK-SETUP-AND-START.bat`**.

### Linux / Ubuntu VPS
```bash
chmod +x 1-click-setup-and-start.sh
./1-click-setup-and-start.sh
```

## Setup Pertama Kali
1. Buka `http://127.0.0.1:8000` (atau `http://IP-VPS:8000`).
2. Buat akun **Owner** pada halaman `/setup` (halaman otomatis terkunci setelah akun Owner dibuat).
3. Login ke Dashboard untuk mengatur:
   - **1-Click Setup & Start Panel** (cek yt-dlp/FFmpeg, sinkronisasi Bot Telegram, kirim menu inline).
   - **Login TikTok Lengkap**: Login langsung akun TikTok sendiri (Password/Google/QR via Browser PC/RDP atau QR di Web VPS), ambil sesi otomatis dari Browser PC (Chrome/Edge/Firefox/Brave), `sessionid`, atau upload `cookies.txt` + **Proxy** (`http://` / `socks5://`).
   - **Telegram Bot**: Notifikasi, Auto-Upload (auto-kompresi <49 MB), Bot Listener Tombol Inline, dan Web Command Console.
   - **Watermark LokaBot**: Upload Logo PNG transparan atau Teks, pilih 4 posisi sudut, transparansi, & lebar logo.
   - **Tier Akun**: Owner & Berbayar bebas toggle watermark & tanpa batas durasi; akun Free otomatis watermark aktif & kuota 30 menit/hari.

## Struktur Folder & Nama File Rekaman (v4)
```text
Records/
└── [namauser]/
    └── [YYYY-MM-DD]/
        └── @namauser - [judul live].mp4
```
* File rekaman lama di folder `recordings/` tetap ditampilkan secara *read-only* di Web Panel.
* Validasi otomatis token Bot Telegram (`/getMe` + auto-hapus awalan `bot` ganda) dan berhenti polling otomatis saat HTTP 401/404.
