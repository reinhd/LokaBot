#!/usr/bin/env python3
"""
LokaBot - Multi-Platform Live Checker & Direct Stream Resolver
Mendukung:
- TikTok Live (Multi-Layer: Web API api-live/user/room -> Webcast room/info -> HTML SIGI/UNIVERSAL -> yt-dlp)
- YouTube Live, Twitch, Kick, Facebook Live, Instagram Live, Bilibili, Bigo Live, Shopee Live, & Custom URL (semua platform yt-dlp)
- Informasi Check Live lengkap sebelum Record: Judul Stream, Nama User/Host, Waktu Mulai, Durasi Total Stream Berjalan, Penonton, & Daftar Resolusi
"""

import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

PLATFORMS = {
    "tiktok": {"label": "TikTok Live", "placeholder": "@username atau link TikTok Live"},
    "youtube": {"label": "YouTube Live", "placeholder": "@channel, handle, atau URL YouTube Live"},
    "twitch": {"label": "Twitch", "placeholder": "username atau https://twitch.tv/username"},
    "kick": {"label": "Kick", "placeholder": "username atau https://kick.com/username"},
    "facebook": {"label": "Facebook Live", "placeholder": "username/page atau URL Facebook Live"},
    "instagram": {"label": "Instagram Live", "placeholder": "username atau URL Instagram Live"},
    "bilibili": {"label": "Bilibili Live", "placeholder": "room_id atau https://live.bilibili.com/..."},
    "bigo": {"label": "Bigo Live", "placeholder": "bigo_id atau https://www.bigo.tv/..."},
    "shopee": {"label": "Shopee Live", "placeholder": "Tempel URL Shopee Live"},
    "custom": {"label": "Platform Lain / Custom URL", "placeholder": "Tempel URL (Douyin, Rumble, Vimeo, m3u8, dll)"},
}

DEFAULT_QUALITIES = [
    {"id": "best", "label": "Terbaik (Otomatis)", "height": 0, "kbps": 3200, "mb_per_min": 23.4, "mb_per_hour": 1406, "estimated": True, "direct_url": ""},
    {"id": "1080", "label": "1080p Full HD", "height": 1080, "kbps": 3000, "mb_per_min": 22.0, "mb_per_hour": 1318, "estimated": True, "direct_url": ""},
    {"id": "720", "label": "720p HD", "height": 720, "kbps": 1900, "mb_per_min": 13.9, "mb_per_hour": 835, "estimated": True, "direct_url": ""},
    {"id": "480", "label": "480p SD", "height": 480, "kbps": 1000, "mb_per_min": 7.3, "mb_per_hour": 439, "estimated": True, "direct_url": ""},
    {"id": "360", "label": "360p Hemat", "height": 360, "kbps": 550, "mb_per_min": 4.0, "mb_per_hour": 242, "estimated": True, "direct_url": ""},
]

TIKTOK_QUALITY_META = {
    "origin": ("Origin / Sumber Asli", 1080, 3200),
    "origion": ("Origin / Sumber Asli", 1080, 3200),
    "uhd": ("1080p+ UHD", 1080, 3000),
    "uhd_60": ("1080p 60fps", 1080, 3500),
    "full_hd1": ("1080p Full HD", 1080, 2800),
    "hd": ("720p HD", 720, 1900),
    "hd_60": ("720p 60fps", 720, 2400),
    "hd1": ("720p HD", 720, 1800),
    "sd": ("480p SD", 480, 1000),
    "sd1": ("540p SD", 540, 1200),
    "sd2": ("480p SD", 480, 900),
    "ld": ("360p Hemat", 360, 550),
    "ao": ("Audio Only", 0, 128),
}


def estimate_kbps_by_height(height: int) -> int:
    if height >= 1080:
        return 3000
    if height >= 720:
        return 1900
    if height >= 480:
        return 1000
    if height >= 360:
        return 550
    return 400


def calc_size_metrics(kbps: float) -> tuple[float, int]:
    mb_per_min = round((kbps * 60) / 8192, 1)
    mb_per_hour = round(mb_per_min * 60)
    return mb_per_min, mb_per_hour


def get_platform_choices() -> list[dict]:
    """Mengembalikan daftar platform resmi beserta label pendek untuk tombol inline Telegram."""
    short_labels = {
        "tiktok": "TikTok",
        "youtube": "YouTube",
        "twitch": "Twitch",
        "kick": "Kick",
        "facebook": "Facebook",
        "instagram": "Instagram",
        "bilibili": "Bilibili",
        "bigo": "Bigo",
        "shopee": "Shopee",
        "custom": "Custom URL",
    }
    return [
        {
            "id": key,
            "label": val["label"],
            "short_label": short_labels.get(key, val["label"]),
            "placeholder": val["placeholder"],
        }
        for key, val in PLATFORMS.items()
    ]


def format_duration_hms(total_seconds: Optional[int]) -> str:
    if total_seconds is None or total_seconds < 0:
        return "-"
    sec = int(total_seconds)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h} jam {m:02d} menit {s:02d} detik"
    if m > 0:
        return f"{m} menit {s:02d} detik"
    return f"{s} detik"


WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_folder_name(raw: str) -> str:
    """Membersihkan nama folder/user sambil mempertahankan underscore (mis. rezgaming_)."""
    clean = (raw or "").strip().lstrip("@")
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", clean)
    clean = re.sub(r"\s+", "_", clean)
    clean = clean.strip(" .")
    if not clean:
        return "stream"
    if clean.split(".")[0].upper() in WINDOWS_RESERVED_NAMES:
        clean = f"{clean}_"
    return clean[:64]


def sanitize_stream_title(raw_title: str, fallback_ts: Optional[str] = None, max_len: int = 120) -> str:
    """Membersihkan judul live agar aman untuk nama file Windows & Linux (tetap mendukung spasi & Unicode)."""
    title = (raw_title or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").strip()
    title = title.replace(":", " - ")
    title = re.sub(r'[<>"/\\|?*\x00-\x1f]+', " ", title)
    title = re.sub(r"\s+", " ", title).strip(" .")
    if len(title) > max_len:
        title = title[:max_len].rstrip(" .")
    if not title:
        return f"Live {fallback_ts}" if fallback_ts else "Live"
    if title.split(".")[0].upper() in WINDOWS_RESERVED_NAMES:
        title = f"{title}_"
    return title


def build_recording_target(
    records_root: Path,
    namauser: str,
    stream_title: str,
    date_str: Optional[str] = None,
    fallback_time: Optional[str] = None,
) -> tuple[Path, Path, str, str, str]:
    """
    Menyusun struktur folder & nama file unik:
    Records\{namauser}\{YYYY-MM-DD}\@{namauser} - {judul live}.mp4
    Jika nama file sudah ada pada tanggal yang sama, otomatis menambah (2), (3), dst.
    """
    now = datetime.now()
    safe_user = sanitize_folder_name(namauser)
    safe_date = date_str or now.strftime("%Y-%m-%d")
    safe_ts = fallback_time or now.strftime("%H-%M-%S")
    safe_title = sanitize_stream_title(stream_title, fallback_ts=safe_ts)

    date_dir = records_root / safe_user / safe_date
    date_dir.mkdir(parents=True, exist_ok=True)

    base_stem = f"@{safe_user} - {safe_title}"
    candidate = date_dir / f"{base_stem}.mp4"
    counter = 2
    while candidate.exists():
        candidate = date_dir / f"{base_stem} ({counter}).mp4"
        counter += 1

    return date_dir, candidate, safe_user, safe_title, safe_date


def detect_platform_from_input(raw_input: str, fallback: str = "tiktok") -> str:
    s = (raw_input or "").strip().lower()
    if s.startswith(("http://", "https://")):
        host = urllib.parse.urlparse(s).netloc.lower()
        if "tiktok.com" in host:
            return "tiktok"
        if "youtube.com" in host or "youtu.be" in host:
            return "youtube"
        if "twitch.tv" in host:
            return "twitch"
        if "kick.com" in host:
            return "kick"
        if "facebook.com" in host or "fb.watch" in host or "fb.gg" in host:
            return "facebook"
        if "instagram.com" in host:
            return "instagram"
        if "bilibili.com" in host:
            return "bilibili"
        if "bigo.tv" in host:
            return "bigo"
        if "shopee." in host:
            return "shopee"
        return "custom"
    return fallback if fallback in PLATFORMS else "tiktok"


def normalize_target(platform: str, raw_target: str) -> dict:
    """Mengubah input username / URL menjadi platform, url stream, dan nama target bersih."""
    raw = (raw_target or "").strip()
    plat = detect_platform_from_input(raw, fallback=platform if platform in PLATFORMS else "tiktok")
    is_url = raw.lower().startswith(("http://", "https://"))

    if plat == "tiktok":
        if is_url:
            m = re.search(r"/@([A-Za-z0-9._]+)", raw)
            uname = m.group(1) if m else sanitize_folder_name(urllib.parse.urlparse(raw).path.strip("/"))
            url = f"https://www.tiktok.com/@{uname}/live" if m else raw
        else:
            uname = raw.lstrip("@").strip().strip("/")
            url = f"https://www.tiktok.com/@{uname}/live"
        return {"platform": "tiktok", "url": url, "clean_name": uname, "display_target": f"@{uname}"}

    if plat == "youtube":
        if is_url:
            parsed = urllib.parse.urlparse(raw)
            seg = [x for x in parsed.path.split("/") if x]
            clean = seg[0] if seg else "youtube_live"
            if clean in ("watch", "live", "shorts") and parsed.query:
                qs = urllib.parse.parse_qs(parsed.query)
                clean = (qs.get("v") or [clean])[0]
            elif clean == "live" and len(seg) > 1:
                clean = seg[1]
            url = raw
        else:
            t = raw.strip().strip("/")
            if t.startswith("@"):
                url = f"https://www.youtube.com/{t}/live"
                clean = t
            elif t.startswith("UC") and len(t) >= 20:
                url = f"https://www.youtube.com/channel/{t}/live"
                clean = t
            else:
                url = f"https://www.youtube.com/@{t}/live"
                clean = f"@{t}"
        return {"platform": "youtube", "url": url, "clean_name": sanitize_folder_name(clean.lstrip("@")), "display_target": clean}

    if plat == "twitch":
        if is_url:
            seg = [x for x in urllib.parse.urlparse(raw).path.split("/") if x]
            uname = seg[0] if seg else "twitch_live"
            url = raw
        else:
            uname = raw.lstrip("@").strip().strip("/")
            url = f"https://www.twitch.tv/{uname}"
        return {"platform": "twitch", "url": url, "clean_name": sanitize_folder_name(uname), "display_target": uname}

    if plat == "kick":
        if is_url:
            seg = [x for x in urllib.parse.urlparse(raw).path.split("/") if x]
            uname = seg[0] if seg else "kick_live"
            url = raw
        else:
            uname = raw.lstrip("@").strip().strip("/")
            url = f"https://kick.com/{uname}"
        return {"platform": "kick", "url": url, "clean_name": sanitize_folder_name(uname), "display_target": uname}

    if plat == "facebook":
        if is_url:
            seg = [x for x in urllib.parse.urlparse(raw).path.split("/") if x]
            uname = seg[0] if seg else "fb_live"
            url = raw
        else:
            uname = raw.lstrip("@").strip().strip("/")
            url = f"https://www.facebook.com/{uname}/live"
        return {"platform": "facebook", "url": url, "clean_name": sanitize_folder_name(uname), "display_target": uname}

    if plat == "instagram":
        if is_url:
            seg = [x for x in urllib.parse.urlparse(raw).path.split("/") if x]
            uname = seg[0] if seg else "ig_live"
            url = raw
        else:
            uname = raw.lstrip("@").strip().strip("/")
            url = f"https://www.instagram.com/{uname}/live/"
        return {"platform": "instagram", "url": url, "clean_name": sanitize_folder_name(uname), "display_target": f"@{uname}"}

    if plat == "bilibili":
        if is_url:
            seg = [x for x in urllib.parse.urlparse(raw).path.split("/") if x]
            uname = seg[-1] if seg else "bilibili_live"
            url = raw
        else:
            uname = raw.strip().strip("/")
            url = f"https://live.bilibili.com/{uname}"
        return {"platform": "bilibili", "url": url, "clean_name": sanitize_folder_name(uname), "display_target": uname}

    if plat == "bigo":
        if is_url:
            seg = [x for x in urllib.parse.urlparse(raw).path.split("/") if x]
            uname = seg[-1] if seg else "bigo_live"
            url = raw
        else:
            uname = raw.strip().strip("/")
            url = f"https://www.bigo.tv/{uname}"
        return {"platform": "bigo", "url": url, "clean_name": sanitize_folder_name(uname), "display_target": uname}

    if plat == "shopee":
        url = raw if is_url else f"https://live.shopee.co.id/share?from=live&session={raw}"
        clean = sanitize_folder_name(urllib.parse.urlparse(url).netloc + "_" + raw[-12:])
        return {"platform": "shopee", "url": url, "clean_name": clean, "display_target": raw[:40]}

    url = raw if is_url else f"https://{raw}"
    parsed = urllib.parse.urlparse(url)
    host_slug = (parsed.netloc or "custom").replace("www.", "")
    path_seg = [x for x in parsed.path.split("/") if x]
    label = f"{host_slug}/{path_seg[0]}" if path_seg else host_slug
    return {"platform": "custom", "url": url, "clean_name": sanitize_folder_name(label), "display_target": label[:50]}


# ==========================================
# HTTP HELPER WITH COOKIES & PROXY (FOR TIKTOK NATIVE API)
# ==========================================
def _build_cookie_header(cookie_file: Optional[str] = None, sessionid: str = "") -> str:
    pairs = []
    if cookie_file and Path(cookie_file).is_file():
        try:
            for line in Path(cookie_file).read_text(encoding="utf-8", errors="ignore").splitlines():
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    dom, name, val = parts[0].lower(), parts[5].strip(), parts[6].strip()
                    if ("tiktok" in dom or "bytedance" in dom) and name:
                        pairs.append(f"{name}={val}")
        except Exception:
            pass
    if sessionid and not any(p.startswith("sessionid=") for p in pairs):
        pairs.append(f"sessionid={sessionid}")
        pairs.append(f"sessionid_ss={sessionid}")
    return "; ".join(pairs)


def _http_get_text(
    url: str,
    proxy_url: str = "",
    cookie_header: str = "",
    referer: str = "https://www.tiktok.com/",
    timeout: int = 12,
) -> tuple[int, str, str]:
    handlers = []
    p = (proxy_url or "").strip()
    if p.startswith(("http://", "https://")):
        handlers.append(urllib.request.ProxyHandler({"http": p, "https": p}))
    opener = urllib.request.build_opener(*handlers)

    headers = {
        "User-Agent": BROWSER_UA,
        "Accept": "application/json, text/html, */*;q=0.8",
        "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": referer,
    }
    if cookie_header:
        headers["Cookie"] = cookie_header

    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
            return resp.status, raw, ""
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        return exc.code, body, f"HTTP {exc.code}"
    except Exception as exc:
        return 0, "", str(exc)


# ==========================================
# TIKTOK MULTI-LAYER LIVE CHECKER & FORMAT EXTRACTOR
# ==========================================
def _extract_tiktok_formats_from_stream_url(stream_url_obj: dict) -> list[dict]:
    """Mengekstrak daftar resolusi & direct stream URL dari payload Webcast/LiveRoom TikTok."""
    parsed = []
    seen = set()

    sdk_raw = (
        ((stream_url_obj.get("live_core_sdk_data") or {}).get("pull_data") or {}).get("stream_data")
        or ((stream_url_obj.get("pull_data") or {}).get("stream_data"))
    )
    if isinstance(sdk_raw, str) and sdk_raw.strip().startswith("{"):
        try:
            sdk_json = json.loads(sdk_raw)
            data_map = sdk_json.get("data") or {}
            for key, item in data_map.items():
                main = (item or {}).get("main") or {}
                flv = main.get("flv") or ""
                hls = main.get("hls") or ""
                best_direct = flv or hls
                if not best_direct:
                    continue
                k_low = key.lower()
                meta_label, def_h, def_kbps = TIKTOK_QUALITY_META.get(k_low, (key.upper(), 720, 1800))

                sdk_params_raw = main.get("sdk_params")
                vbitrate_kbps = 0
                height = def_h
                width = 0
                if isinstance(sdk_params_raw, str) and sdk_params_raw.strip().startswith("{"):
                    try:
                        sp = json.loads(sdk_params_raw)
                        vb = int(sp.get("vbitrate") or 0)
                        if vb > 10000:
                            vbitrate_kbps = round(vb / 1000)
                        elif vb > 0:
                            vbitrate_kbps = vb
                        res_str = str(sp.get("resolution") or "")
                        if "x" in res_str:
                            rw, rh = res_str.lower().split("x", 1)
                            if rw.isdigit() and rh.isdigit():
                                width, height = int(rw), int(rh)
                    except Exception:
                        pass

                is_est = vbitrate_kbps <= 0
                kbps = vbitrate_kbps if vbitrate_kbps > 0 else def_kbps
                mb_min, mb_hr = calc_size_metrics(float(kbps))
                label = f"{meta_label} ({width}x{height})" if (width and height) else meta_label
                dedup = (k_low, best_direct)
                if dedup in seen:
                    continue
                seen.add(dedup)
                parsed.append({
                    "id": f"direct:{k_low}",
                    "label": label,
                    "height": height,
                    "kbps": kbps,
                    "mb_per_min": mb_min,
                    "mb_per_hour": mb_hr,
                    "estimated": is_est,
                    "direct_url": best_direct,
                })
        except Exception:
            pass

    if not parsed:
        flv_map = stream_url_obj.get("flv_pull_url") or {}
        hls_map = stream_url_obj.get("hls_pull_url_map") or {}
        combined = {}
        if isinstance(flv_map, dict):
            combined.update(flv_map)
        if isinstance(hls_map, dict):
            for k, v in hls_map.items():
                combined.setdefault(k, v)
        for key, direct in combined.items():
            if not direct or not isinstance(direct, str):
                continue
            k_low = key.lower()
            meta_label, def_h, def_kbps = TIKTOK_QUALITY_META.get(k_low, (key.upper(), 720, 1800))
            mb_min, mb_hr = calc_size_metrics(float(def_kbps))
            parsed.append({
                "id": f"direct:{k_low}",
                "label": meta_label,
                "height": def_h,
                "kbps": def_kbps,
                "mb_per_min": mb_min,
                "mb_per_hour": mb_hr,
                "estimated": True,
                "direct_url": direct,
            })

    if not parsed:
        single = stream_url_obj.get("rtmp_pull_url") or stream_url_obj.get("hls_pull_url") or ""
        if single:
            mb_min, mb_hr = calc_size_metrics(2200.0)
            parsed.append({
                "id": "direct:default",
                "label": "Default Live Stream",
                "height": 720,
                "kbps": 2200,
                "mb_per_min": mb_min,
                "mb_per_hour": mb_hr,
                "estimated": True,
                "direct_url": single,
            })

    if not parsed:
        return []

    parsed.sort(key=lambda x: (x["height"], x["kbps"]), reverse=True)
    top = parsed[0]
    return [
        {
            "id": "best",
            "label": f"Terbaik / Otomatis ({top['height']}p)" if top["height"] else "Terbaik / Otomatis",
            "height": top["height"],
            "kbps": top["kbps"],
            "mb_per_min": top["mb_per_min"],
            "mb_per_hour": top["mb_per_hour"],
            "estimated": top["estimated"],
            "direct_url": top["direct_url"],
        },
        *parsed,
    ]


def pick_direct_url_for_quality(formats: list[dict], quality: str) -> str:
    """Memilih direct stream URL yang paling sesuai dengan kualitas pilihan user."""
    if not formats:
        return ""
    q = (quality or "best").strip().lower()
    if q == "best":
        return formats[0].get("direct_url") or ""
    for f in formats:
        if (f.get("id") or "").lower() == q:
            return f.get("direct_url") or ""
    if q.isdigit():
        target_h = int(q)
        cands = [f for f in formats if f.get("direct_url") and int(f.get("height") or 0) <= target_h]
        if cands:
            cands.sort(key=lambda x: (int(x.get("height") or 0), int(x.get("kbps") or 0)), reverse=True)
            return cands[0].get("direct_url") or ""
    return formats[0].get("direct_url") or ""


def _check_tiktok_native(
    username: str,
    proxy_url: str = "",
    cookie_file: Optional[str] = None,
    sessionid: str = "",
) -> Optional[dict]:
    """
    Mengecek live TikTok langsung via Web API & Webcast Room Info TikTok
    (mengatasi false-offline yt-dlp pada live yang sedang berjalan seperti @rezgaming_).
    """
    cookie_hdr = _build_cookie_header(cookie_file, sessionid)
    room_id = ""
    nickname = ""
    avatar = ""
    title = ""
    started_at: Optional[int] = None
    viewer_count: Optional[int] = None
    live_status_code: Optional[int] = None
    stream_url_obj: dict = {}

    # Layer 1A: https://www.tiktok.com/api-live/user/room/?uniqueId={username}&sourceType=54
    api1 = f"https://www.tiktok.com/api-live/user/room/?uniqueId={urllib.parse.quote(username)}&sourceType=54"
    st1, raw1, _ = _http_get_text(api1, proxy_url=proxy_url, cookie_header=cookie_hdr)
    if st1 == 200 and raw1.strip().startswith("{"):
        try:
            j1 = json.loads(raw1)
            data1 = j1.get("data") or {}
            user1 = data1.get("user") or {}
            room1 = data1.get("liveRoom") or {}
            nickname = user1.get("nickname") or ""
            avatar = user1.get("avatarThumb") or user1.get("avatarMedium") or ""
            room_id = str(user1.get("roomId") or room1.get("roomId") or "").strip()
            if room1:
                if room1.get("status") is not None:
                    live_status_code = int(room1.get("status"))
                title = room1.get("title") or ""
                st_time = room1.get("startTime") or room1.get("createTime")
                if st_time and int(st_time) > 1_000_000_000:
                    started_at = int(st_time)
                stats1 = room1.get("liveRoomStats") or {}
                if stats1.get("userCount") is not None:
                    viewer_count = int(stats1.get("userCount"))
                if room1.get("streamData"):
                    stream_url_obj = room1.get("streamData") or {}
        except Exception:
            pass

    # Layer 1B: HTML scrape fallback jika room_id belum didapat
    if not room_id:
        live_page_url = f"https://www.tiktok.com/@{urllib.parse.quote(username)}/live"
        st_h, html_body, _ = _http_get_text(live_page_url, proxy_url=proxy_url, cookie_header=cookie_hdr)
        if st_h == 200 and html_body:
            m_sigi = re.search(r'<script[^>]+id="SIGI_STATE"[^>]*>(.*?)</script>', html_body, re.S)
            if m_sigi:
                try:
                    sigi = json.loads(m_sigi.group(1))
                    lr = (sigi.get("LiveRoom") or {}).get("liveRoomUserInfo") or {}
                    u_info = lr.get("user") or {}
                    r_info = lr.get("liveRoom") or {}
                    nickname = nickname or u_info.get("nickname") or ""
                    avatar = avatar or u_info.get("avatarThumb") or ""
                    room_id = str(u_info.get("roomId") or r_info.get("roomId") or "").strip()
                    if r_info:
                        if r_info.get("status") is not None:
                            live_status_code = int(r_info.get("status"))
                        title = title or r_info.get("title") or ""
                        st_time = r_info.get("startTime") or r_info.get("createTime")
                        if st_time and int(st_time) > 1_000_000_000:
                            started_at = int(st_time)
                        if r_info.get("streamData"):
                            stream_url_obj = r_info.get("streamData") or {}
                except Exception:
                    pass
            if not room_id:
                m_rid = re.search(r'"roomId"\s*:\s*"(\d{10,25})"', html_body)
                if m_rid:
                    room_id = m_rid.group(1)

    # Layer 1C: Webcast Room Info API untuk detail paling akurat
    if room_id and room_id.isdigit() and int(room_id) > 0:
        api2 = f"https://webcast.tiktok.com/webcast/room/info/?aid=1988&room_id={room_id}"
        st2, raw2, _ = _http_get_text(api2, proxy_url=proxy_url, cookie_header=cookie_hdr)
        if st2 == 200 and raw2.strip().startswith("{"):
            try:
                j2 = json.loads(raw2)
                d2 = j2.get("data") or {}
                if d2.get("status") is not None:
                    live_status_code = int(d2.get("status"))
                title = d2.get("title") or title
                owner2 = d2.get("owner") or {}
                nickname = owner2.get("nickname") or nickname
                if not avatar:
                    av_list = (owner2.get("avatar_thumb") or {}).get("url_list") or []
                    if av_list:
                        avatar = av_list[0]
                ct = d2.get("create_time")
                if ct and int(ct) > 1_000_000_000:
                    started_at = int(ct)
                if d2.get("user_count") is not None:
                    viewer_count = int(d2.get("user_count"))
                if d2.get("stream_url"):
                    stream_url_obj = d2.get("stream_url") or stream_url_obj
            except Exception:
                pass

    if live_status_code is None and not room_id:
        return None

    # Di TikTok Webcast API: status == 2 adalah LIVE
    is_live = live_status_code == 2
    formats = _extract_tiktok_formats_from_stream_url(stream_url_obj) if is_live else []
    if is_live and not formats:
        formats = list(DEFAULT_QUALITIES)

    elapsed_sec = max(0, int(time.time()) - started_at) if (is_live and started_at) else None
    started_str = datetime.fromtimestamp(started_at).strftime("%Y-%m-%d %H:%M:%S") if started_at else ""
    best_direct = formats[0].get("direct_url", "") if formats else ""

    return {
        "live": is_live,
        "status_code": "live" if is_live else "offline",
        "platform": "tiktok",
        "platform_label": PLATFORMS["tiktok"]["label"],
        "url": f"https://www.tiktok.com/@{username}/live",
        "username": f"@{username}",
        "display_name": nickname or f"@{username}",
        "title": title or (f"Live @{username}" if is_live else ""),
        "started_at": started_at,
        "started_at_str": started_str,
        "duration_seconds": elapsed_sec,
        "duration_text": format_duration_hms(elapsed_sec),
        "viewer_count": viewer_count,
        "avatar": avatar,
        "room_id": room_id,
        "direct_stream_url": best_direct,
        "detector": "TikTok Webcast API",
        "message": (
            f"@{username} sedang LIVE! Ditemukan {max(0, len(formats) - 1)} pilihan kualitas stream."
            if is_live
            else f"@{username} sedang tidak live (status TikTok: offline)."
        ),
        "formats": formats if is_live else list(DEFAULT_QUALITIES),
    }


def _extract_ytdlp_formats(info: dict) -> list[dict]:
    raw_formats = info.get("formats") or []
    parsed = []
    seen_keys = set()

    for fmt in raw_formats:
        if fmt.get("vcodec") == "none":
            continue
        fmt_id = str(fmt.get("format_id", "")).strip()
        if not fmt_id:
            continue

        height = int(fmt.get("height") or 0)
        width = int(fmt.get("width") or 0)
        tbr = fmt.get("tbr") or ((fmt.get("vbr") or 0) + (fmt.get("abr") or 0))
        is_estimated = False

        if not tbr or tbr <= 0:
            tbr = estimate_kbps_by_height(height)
            is_estimated = True

        mb_per_min, mb_per_hour = calc_size_metrics(float(tbr))
        res_text = f"{height}p" if height > 0 else (fmt.get("format_note") or fmt_id)
        if width and height:
            res_text = f"{height}p ({width}x{height})"

        dedup_key = (height, round(float(tbr), -1), fmt_id)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        parsed.append({
            "id": f"fmt:{fmt_id}",
            "label": f"{res_text} [{fmt_id}]",
            "height": height,
            "kbps": round(float(tbr)),
            "mb_per_min": mb_per_min,
            "mb_per_hour": mb_per_hour,
            "estimated": is_estimated,
            "direct_url": fmt.get("url") or "",
        })

    if not parsed:
        return list(DEFAULT_QUALITIES)

    parsed.sort(key=lambda x: (x["height"], x["kbps"]), reverse=True)
    top = parsed[0]
    return [
        {
            "id": "best",
            "label": f"Terbaik / Otomatis ({top['height']}p)" if top["height"] else "Terbaik / Otomatis",
            "height": top["height"],
            "kbps": top["kbps"],
            "mb_per_min": top["mb_per_min"],
            "mb_per_hour": top["mb_per_hour"],
            "estimated": top["estimated"],
            "direct_url": top.get("direct_url", ""),
        },
        *parsed,
    ]


def check_live_stream(
    platform: str,
    raw_target: str,
    ytdlp_cmd: list[str],
    extra_args: list[str],
    proxy_url: str = "",
    tiktok_cookie_file: Optional[str] = None,
    tiktok_sessionid: str = "",
) -> dict:
    """
    Memeriksa status live, judul stream, nama host, durasi total berjalan, dan daftar resolusi
    untuk TikTok, YouTube, Twitch, Kick, Facebook, Instagram, Bilibili, Bigo, Shopee, dan Custom URL.
    """
    norm = normalize_target(platform, raw_target)
    plat = norm["platform"]
    stream_url = norm["url"]
    clean_name = norm["clean_name"]
    display_target = norm["display_target"]
    plat_label = PLATFORMS.get(plat, PLATFORMS["custom"])["label"]

    # 1. Khusus TikTok: gunakan Native Webcast API terlebih dahulu (mengatasi false-offline yt-dlp!)
    tiktok_native_result = None
    if plat == "tiktok" and not (proxy_url or "").strip().lower().startswith("socks"):
        tiktok_native_result = _check_tiktok_native(
            username=clean_name,
            proxy_url=proxy_url,
            cookie_file=tiktok_cookie_file,
            sessionid=tiktok_sessionid,
        )
        if tiktok_native_result and tiktok_native_result["live"]:
            return tiktok_native_result

    # 2. Jalankan yt-dlp -J untuk semua platform (atau fallback TikTok jika Webcast API gagal/SOCKS5)
    cmd = [
        *ytdlp_cmd,
        "-J",
        "--no-warnings",
        "--no-playlist",
        "--skip-download",
        "--user-agent", BROWSER_UA,
        *extra_args,
        stream_url,
    ]

    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {
            "live": False,
            "status_code": "error",
            "platform": plat,
            "platform_label": plat_label,
            "url": stream_url,
            "username": display_target,
            "display_name": display_target,
            "title": "",
            "started_at": None,
            "started_at_str": "",
            "duration_seconds": None,
            "duration_text": "-",
            "viewer_count": None,
            "avatar": "",
            "room_id": "",
            "direct_stream_url": "",
            "detector": "yt-dlp",
            "message": f"Timeout saat memeriksa {plat_label} (periksa koneksi atau Proxy). Menampilkan preset standar.",
            "formats": list(DEFAULT_QUALITIES),
        }
    except Exception as exc:
        return {
            "live": False,
            "status_code": "error",
            "platform": plat,
            "platform_label": plat_label,
            "url": stream_url,
            "username": display_target,
            "display_name": display_target,
            "title": "",
            "started_at": None,
            "started_at_str": "",
            "duration_seconds": None,
            "duration_text": "-",
            "viewer_count": None,
            "avatar": "",
            "room_id": "",
            "direct_stream_url": "",
            "detector": "yt-dlp",
            "message": f"Gagal menjalankan yt-dlp ({exc}). Menampilkan preset standar.",
            "formats": list(DEFAULT_QUALITIES),
        }

    if proc.returncode != 0 or not proc.stdout.strip():
        if tiktok_native_result is not None:
            return tiktok_native_result

        err_lines = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
        err_tail = err_lines[-1] if err_lines else ""
        hint = ""
        low_err = err_tail.lower()
        if any(k in low_err for k in ("login", "cookie", "sign in", "age", "18+", "captcha", "403", "forbidden")):
            hint = " (Coba aktifkan Login Akun / Cookies atau ganti Proxy)"
        short_err = f" — Detail: {err_tail[:140]}" if err_tail else ""
        return {
            "live": False,
            "status_code": "offline",
            "platform": plat,
            "platform_label": plat_label,
            "url": stream_url,
            "username": display_target,
            "display_name": display_target,
            "title": "",
            "started_at": None,
            "started_at_str": "",
            "duration_seconds": None,
            "duration_text": "-",
            "viewer_count": None,
            "avatar": "",
            "room_id": "",
            "direct_stream_url": "",
            "detector": "yt-dlp",
            "message": f"{display_target} ({plat_label}) tidak terdeteksi live{hint}{short_err}",
            "formats": list(DEFAULT_QUALITIES),
        }

    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {
            "live": False,
            "status_code": "error",
            "platform": plat,
            "platform_label": plat_label,
            "url": stream_url,
            "username": display_target,
            "display_name": display_target,
            "title": "",
            "started_at": None,
            "started_at_str": "",
            "duration_seconds": None,
            "duration_text": "-",
            "viewer_count": None,
            "avatar": "",
            "room_id": "",
            "direct_stream_url": "",
            "detector": "yt-dlp",
            "message": f"Gagal membaca metadata {plat_label}. Menampilkan preset standar.",
            "formats": list(DEFAULT_QUALITIES),
        }

    live_status = str(info.get("live_status") or "").lower()
    is_upcoming = live_status == "is_upcoming"
    is_live = bool(info.get("is_live")) or live_status == "is_live"

    if not is_live and not is_upcoming and plat in ("custom", "shopee", "bigo") and (info.get("formats") or info.get("url")):
        is_live = True

    title = info.get("title") or info.get("fulltitle") or f"Live {display_target}"
    display_name = info.get("uploader") or info.get("channel") or info.get("creator") or display_target
    uname_meta = info.get("uploader_id") or display_target
    viewer_count = info.get("concurrent_view_count")
    if viewer_count is None and is_live:
        viewer_count = info.get("view_count")

    started_at: Optional[int] = None
    for ts_key in ("release_timestamp", "timestamp"):
        raw_ts = info.get(ts_key)
        if raw_ts and isinstance(raw_ts, (int, float)) and int(raw_ts) > 1_000_000_000:
            started_at = int(raw_ts)
            break

    elapsed_sec: Optional[int] = None
    if is_live and started_at:
        elapsed_sec = max(0, int(time.time()) - started_at)
    elif info.get("duration") and isinstance(info.get("duration"), (int, float)):
        elapsed_sec = int(info["duration"])
        if is_live and not started_at:
            started_at = int(time.time()) - elapsed_sec

    started_str = datetime.fromtimestamp(started_at).strftime("%Y-%m-%d %H:%M:%S") if started_at else ""
    formats = _extract_ytdlp_formats(info) if is_live else list(DEFAULT_QUALITIES)

    if is_upcoming:
        msg = f"{display_name} ({plat_label}) berstatus TERJADWAL (belum mulai). Jadwal: {started_str or 'Segera'}."
        status_code = "upcoming"
    elif is_live:
        msg = f"{display_name} ({plat_label}) sedang LIVE! Ditemukan {max(0, len(formats) - 1)} pilihan kualitas."
        status_code = "live"
    else:
        msg = f"{display_name} ({plat_label}) saat ini sedang tidak live (VOD/Offline)."
        status_code = "offline"

    return {
        "live": is_live,
        "status_code": status_code,
        "platform": plat,
        "platform_label": plat_label,
        "url": stream_url,
        "username": str(uname_meta),
        "display_name": str(display_name),
        "title": str(title),
        "started_at": started_at,
        "started_at_str": started_str,
        "duration_seconds": elapsed_sec,
        "duration_text": format_duration_hms(elapsed_sec),
        "viewer_count": int(viewer_count) if isinstance(viewer_count, (int, float)) else None,
        "avatar": info.get("thumbnail") or "",
        "room_id": str(info.get("id") or ""),
        "direct_stream_url": formats[0].get("direct_url", "") if (is_live and formats) else "",
        "detector": "yt-dlp",
        "message": msg,
        "formats": formats,
    }
