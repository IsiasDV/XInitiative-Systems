#!/usr/bin/env python3
"""
FlipX Menu & Storefront (Python / pygame-ce)

Features:
  - HOME: Installed games shelf, Account & Shop navigation, auto-close on launch,
    and automatic menu reopen when the launched game/web-window closes.
  - ACCOUNT: 2-screen setup (Username + FlipX ID) saved to account.json.
  - SHOP: Syncs game info & thumbnails from https://IsaiahDew.itch.io/,
    downloads & auto-extracts .zip game builds into games/<slug>/, and launches
    web games inside an integrated Python window (pywebview).

Requirements:
    pip install -r requirements.txt
"""

from __future__ import annotations

import argparse
import base64
import html
import http.cookiejar
import html.parser
import json
import math
import os
import platform
import random
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pygame

# ---------------------------------------------------------------------------
# Paths & Constants
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = BASE_DIR / "assets"
SHOP_DIR = BASE_DIR / "testshop_directory"
SHOP_JSON_DIR = SHOP_DIR / "json"
SHOP_IMG_DIR = SHOP_DIR / "images"
GAMES_DIR = BASE_DIR / "games"

ACCOUNT_FILE = BASE_DIR / "account.json"
ACCOUNTS_DB_FILE = BASE_DIR / "accounts.json"
FRIENDS_FILE = BASE_DIR / "friends.json"
SAVES_FILE = BASE_DIR / "save_slots.json"
CONTROLLER_CONFIG_FILE = BASE_DIR / "controller_config.json"
SYSTEM_SETTINGS_FILE = BASE_DIR / "system_settings.json"
AVAILABLE_PFPS = [
    ("xinit", "Stylish", "pfps/XinitLogo.png"),
    ("classic", "Classic", "pfps/ClassicPfp.png"),
    ("dark", "Darker", "pfps/DarkPfp.png"),
    ("bright", "Brighter", "pfps/BrightPfp.png"),
    ("sleek", "Sleek", "pfps/SleekPfp.png"),
    ("emptiness", "Emptiness", "pfps/EmptinessPfp.png"),
]
DEFAULT_PFP = "xinit"
STORE_STRUCT_FILE = BASE_DIR / "StoreStruct.json"
INSTALLED_GAMES_FILE = BASE_DIR / "installed_games.json"

ROL_ARCHIVE_URL = "https://riseoflyric.com/downloads/rol.tar.gz"
ROL_INSTALL_DIR = GAMES_DIR / "rise-of-lyric"
ROL_SYNC_META = ROL_INSTALL_DIR / ".rol_sync.json"


def _find_rol_windows_exe() -> Path | None:
    """Locate riseoflyric.exe inside the system game folders (games/rise-of-lyric/, games/rise_of_lyric/, etc.)."""
    candidates = [
        GAMES_DIR / "rise-of-lyric",
        GAMES_DIR / "rise_of_lyric",
        GAMES_DIR,
    ]
    for folder in candidates:
        if not folder.exists():
            continue
        for item in folder.iterdir():
            if item.is_file() and item.name.lower() == "riseoflyric.exe":
                return item
    if GAMES_DIR.exists():
        for cand in sorted(GAMES_DIR.rglob("*")):
            if cand.is_file() and cand.name.lower() == "riseoflyric.exe":
                return cand
    return None


def _find_rol_play_sh(root: Path) -> Path | None:
    direct = root / "play.sh"
    if direct.is_file():
        return direct
    if root.exists():
        for cand in sorted(root.rglob("play.sh")):
            if cand.is_file():
                return cand
    return None


def _check_rol_update() -> dict[str, Any]:
    """Fast HEAD check for https://riseoflyric.com/downloads/rol.tar.gz without downloading."""
    ROL_INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    meta = load_json(ROL_SYNC_META, {}) if ROL_SYNC_META.exists() else {}
    existing_sh = _find_rol_play_sh(ROL_INSTALL_DIR)
    res: dict[str, Any] = {
        "existing_sh": str(existing_sh) if existing_sh else "",
        "remote_etag": "",
        "remote_lm": "",
        "remote_len": 0,
        "needs_update": existing_sh is None,
        "checked_ok": False,
        "error": "",
    }
    try:
        req = urllib.request.Request(ROL_ARCHIVE_URL, method="HEAD", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=6) as resp:
            res["remote_etag"] = str(resp.headers.get("ETag") or "").strip()
            res["remote_lm"] = str(resp.headers.get("Last-Modified") or "").strip()
            cl = str(resp.headers.get("Content-Length") or "").strip()
            if cl.isdigit():
                res["remote_len"] = int(cl)
            res["checked_ok"] = True
    except Exception as exc:
        res["error"] = str(exc)
        return res
    if existing_sh is not None and (res["remote_etag"] or res["remote_lm"] or res["remote_len"]):
        same_etag = (not res["remote_etag"]) or (res["remote_etag"].strip() == str(meta.get("etag", "")).strip())
        same_lm = (not res["remote_lm"]) or (res["remote_lm"].strip() == str(meta.get("last_modified", "")).strip())
        same_len = (not res["remote_len"]) or (str(res["remote_len"]).strip() == str(meta.get("content_length", "")).strip())
        res["needs_update"] = not (same_etag and same_lm and same_len)
    return res


def _download_and_extract_rol(progress_cb: Any = None, expected_meta: dict[str, Any] | None = None) -> tuple[Path | None, str]:
    """Download & safely extract rol.tar.gz with live progress callback(done_bytes, total_bytes, phase)."""
    import tarfile as _tarfile
    ROL_INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    tmp_tar = ROL_INSTALL_DIR / "_rol_download.tar.gz"
    remote_etag = str((expected_meta or {}).get("remote_etag", ""))
    remote_lm = str((expected_meta or {}).get("remote_lm", ""))
    remote_len = int((expected_meta or {}).get("remote_len", 0) or 0)
    try:
        req = urllib.request.Request(ROL_ARCHIVE_URL, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=45) as resp:
            if not remote_etag:
                remote_etag = str(resp.headers.get("ETag") or "").strip()
            if not remote_lm:
                remote_lm = str(resp.headers.get("Last-Modified") or "").strip()
            cl = str(resp.headers.get("Content-Length") or "").strip()
            if cl.isdigit():
                remote_len = int(cl)
            done = 0
            if progress_cb:
                progress_cb(0, remote_len, "downloading")
            with tmp_tar.open("wb") as fh:
                while True:
                    chunk = resp.read(131072)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    if progress_cb:
                        progress_cb(done, remote_len, "downloading")
        if progress_cb:
            progress_cb(remote_len or done, remote_len or done, "extracting")
        for child in list(ROL_INSTALL_DIR.iterdir()):
            if child.name in ("_rol_download.tar.gz", ".rol_sync.json", "saves"):
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except Exception:
                    pass
        with _tarfile.open(str(tmp_tar), "r:gz") as tf:
            base_resolved = ROL_INSTALL_DIR.resolve()
            for m in tf.getmembers():
                if m.isdev() or m.issym() or m.islnk():
                    continue
                target = (ROL_INSTALL_DIR / m.name).resolve()
                if base_resolved not in target.parents and target != base_resolved:
                    continue
                tf.extract(m, path=str(ROL_INSTALL_DIR))
        try:
            tmp_tar.unlink()
        except Exception:
            pass
        play_sh = _find_rol_play_sh(ROL_INSTALL_DIR)
        if play_sh is None:
            return None, "Archive extracted, but play.sh was not found."
        try:
            os.chmod(play_sh, 0o755)
        except Exception:
            pass
        save_json(ROL_SYNC_META, {
            "archive_url": ROL_ARCHIVE_URL,
            "etag": remote_etag,
            "last_modified": remote_lm,
            "content_length": str(remote_len) if remote_len else "",
            "synced_at": int(time.time()),
            "play_sh": str(play_sh),
        })
        return play_sh, ""
    except Exception as exc:
        try:
            if tmp_tar.exists():
                tmp_tar.unlink()
        except Exception:
            pass
        return None, str(exc)


def _sync_rol_archive(force_check: bool = True) -> Path | None:
    """Download & extract https://riseoflyric.com/downloads/rol.tar.gz if missing or updated; returns play.sh path."""
    import tarfile as _tarfile
    ROL_INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    meta = load_json(ROL_SYNC_META, {}) if ROL_SYNC_META.exists() else {}
    existing_sh = _find_rol_play_sh(ROL_INSTALL_DIR)

    remote_etag = ""
    remote_lm = ""
    remote_len = ""
    need_download = existing_sh is None
    if force_check or need_download:
        try:
            req = urllib.request.Request(ROL_ARCHIVE_URL, method="HEAD", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=8) as resp:
                remote_etag = str(resp.headers.get("ETag") or "").strip()
                remote_lm = str(resp.headers.get("Last-Modified") or "").strip()
                remote_len = str(resp.headers.get("Content-Length") or "").strip()
        except Exception:
            pass
        if existing_sh is not None and (remote_etag or remote_lm or remote_len):
            same_etag = (not remote_etag) or (remote_etag == str(meta.get("etag", "")))
            same_lm = (not remote_lm) or (remote_lm == str(meta.get("last_modified", "")))
            same_len = (not remote_len) or (remote_len == str(meta.get("content_length", "")))
            need_download = not (same_etag and same_lm and same_len)

    if need_download:
        tmp_tar = ROL_INSTALL_DIR / "_rol_download.tar.gz"
        try:
            req = urllib.request.Request(ROL_ARCHIVE_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                if not remote_etag:
                    remote_etag = str(resp.headers.get("ETag") or "").strip()
                if not remote_lm:
                    remote_lm = str(resp.headers.get("Last-Modified") or "").strip()
                if not remote_len:
                    remote_len = str(resp.headers.get("Content-Length") or "").strip()
                with tmp_tar.open("wb") as fh:
                    while True:
                        chunk = resp.read(262144)
                        if not chunk:
                            break
                        fh.write(chunk)
            # Clear old files except sync metadata & saves
            for child in list(ROL_INSTALL_DIR.iterdir()):
                if child.name in ("_rol_download.tar.gz", ".rol_sync.json", "saves"):
                    continue
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    try:
                        child.unlink()
                    except Exception:
                        pass
            with _tarfile.open(str(tmp_tar), "r:gz") as tf:
                base_resolved = ROL_INSTALL_DIR.resolve()
                for m in tf.getmembers():
                    if m.isdev() or m.issym() or m.islnk():
                        continue
                    target = (ROL_INSTALL_DIR / m.name).resolve()
                    if base_resolved not in target.parents and target != base_resolved:
                        continue
                    tf.extract(m, path=str(ROL_INSTALL_DIR))
            try:
                tmp_tar.unlink()
            except Exception:
                pass
            play_sh = _find_rol_play_sh(ROL_INSTALL_DIR)
            if play_sh is not None:
                try:
                    os.chmod(play_sh, 0o755)
                except Exception:
                    pass
                save_json(ROL_SYNC_META, {
                    "archive_url": ROL_ARCHIVE_URL,
                    "etag": remote_etag,
                    "last_modified": remote_lm,
                    "content_length": remote_len,
                    "synced_at": int(time.time()),
                    "play_sh": str(play_sh),
                })
                return play_sh
        except Exception:
            try:
                if tmp_tar.exists():
                    tmp_tar.unlink()
            except Exception:
                pass
            return existing_sh
    return existing_sh



def _frame_win32_exe_to_flipx(proc: Any) -> None:
    """Force a Windows native game window into FlipX's exact centered full-height 4:3 pillarbox."""
    if platform.system() != "Windows" or proc is None:
        return

    def _worker() -> None:
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            sw = int(user32.GetSystemMetrics(0)) or 1280
            sh = int(user32.GetSystemMetrics(1)) or 720
            cw = min(sw, int(round(sh * (NATIVE_W / float(NATIVE_H)))))
            cx = max(0, (sw - cw) // 2)

            GWL_STYLE = -16
            WS_POPUP = 0x80000000
            WS_VISIBLE = 0x10000000
            WS_CAPTION = 0x00C00000
            WS_THICKFRAME = 0x00040000
            WS_MINIMIZEBOX = 0x00020000
            WS_MAXIMIZEBOX = 0x00010000
            WS_SYSMENU = 0x00080000
            WS_BORDER = 0x00800000
            STRIP_MASK = WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU | WS_BORDER
            HWND_TOPMOST = -1
            SWP_FRAMECHANGED = 0x0020
            SWP_SHOWWINDOW = 0x0040

            EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            target_pid = int(getattr(proc, "pid", 0) or 0)
            if target_pid <= 0:
                return

            framed_hwnds: set[int] = set()
            t_start = time.time()
            while proc.poll() is None:
                found: list[int] = []

                def _enum_cb(hwnd: int, _lparam: int) -> bool:
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    pid = wintypes.DWORD(0)
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if int(pid.value) == target_pid:
                        rect = wintypes.RECT()
                        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                            if (rect.right - rect.left) >= 160 and (rect.bottom - rect.top) >= 120:
                                found.append(int(hwnd))
                    return True

                user32.EnumWindows(EnumProc(_enum_cb), 0)
                for hwnd in found:
                    rect = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rect))
                    cur_x, cur_y = int(rect.left), int(rect.top)
                    cur_w, cur_h = int(rect.right - rect.left), int(rect.bottom - rect.top)
                    need_pos = (hwnd not in framed_hwnds) or abs(cur_x - cx) > 4 or abs(cur_y) > 4 or abs(cur_w - cw) > 4 or abs(cur_h - sh) > 4
                    if need_pos:
                        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
                        new_style = (style & ~STRIP_MASK) | WS_POPUP | WS_VISIBLE
                        if new_style != style:
                            user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)
                        user32.SetWindowPos(hwnd, HWND_TOPMOST, cx, 0, cw, sh, SWP_FRAMECHANGED | SWP_SHOWWINDOW)
                        framed_hwnds.add(hwnd)
                elapsed = time.time() - t_start
                time.sleep(0.15 if elapsed < 12.0 else 0.5)
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()

def _find_bash_executable() -> str | None:
    if platform.system() != "Windows":
        return shutil.which("bash") or "/bin/bash"
    for cand in (
        shutil.which("bash"),
        r"C:\Program Files\Gitinash.exe",
        r"C:\Program Files (x86)\Gitinash.exe",
        shutil.which("sh"),
    ):
        if cand and Path(cand).is_file():
            return str(cand)
    return None
STOREFRONT_FILE = SHOP_JSON_DIR / "storefront.json"
PENDING_FILE = SHOP_JSON_DIR / "pending.json"

NATIVE_W, NATIVE_H = 640, 480
FPS = 60
USER_AGENT = "FlipX-Menu-Python/1.0"
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
ITCH_USERNAME = "IsaiahDew"
SERVER_URL = os.environ.get("XINIT_SERVER_URL", "https://xinit.riseoflyric.com:2053").rstrip("/")
MAIN_SHOP_URL = os.environ.get("XINIT_SHOP_URL", "https://xinit2.riseoflyric.com").rstrip("/")
SERVER_LINK_FILE = BASE_DIR / "server_link.json"
SYSTEM_KEY = "flipx"
APP_VERSION = "2.2.33"
# Set this to "username/repo" (e.g. "IsaiahDew/XInitiative-Systems") to pull updates directly from GitHub
GITHUB_REPO = os.environ.get("XINIT_GITHUB_REPO", "IsiasDV/XInitiative-Systems").strip()
UPDATE_ZIP_NAME = "FlipX_Python.zip"
UPDATE_STATE_FILE = BASE_DIR / "update_state.json"
AVATAR_CANVAS_SIZE = 128
CUSTOM_AVATAR_DIR = BASE_DIR / "data"
CUSTOM_AVATAR_PNG = CUSTOM_AVATAR_DIR / "custom_avatar.png"
CUSTOM_AVATAR_LAYERS = CUSTOM_AVATAR_DIR / "custom_avatar_layers.json"
CUSTOM_AVATAR_BRUSH_PNG = CUSTOM_AVATAR_DIR / "custom_avatar_brush.png"
AVATAR_BRUSH_PX = 1



def get_stripe_server_url() -> str:
    """Resolve the main XInitiative server URL used for Stripe Checkout & ownership checks.

    Priority:
      1. STRIPE_SERVER_URL or XINIT_STRIPE_SERVER_URL env var
      2. server_link.json next to the console script ({"stripe_server_url": "https://..."})
      3. SERVER_URL fallback (default public https://xinit.riseoflyric.com:2053)
    """
    env_url = (
        os.environ.get("STRIPE_SERVER_URL", "").strip()
        or os.environ.get("XINIT_STRIPE_SERVER_URL", "").strip()
    )
    if env_url:
        return env_url.rstrip("/")
    if SERVER_LINK_FILE.is_file():
        try:
            data = json.loads(SERVER_LINK_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                raw = str(data.get("stripe_server_url") or data.get("server_url") or "").strip()
                if raw.startswith(("http://", "https://")):
                    return raw.rstrip("/")
        except Exception:
            pass
    return SERVER_URL


def is_remote_stripe_server() -> bool:
    """True when store/Stripe calls point at a remote main XInitiative server."""
    parsed = urllib.parse.urlparse(get_stripe_server_url())
    return parsed.hostname not in ("127.0.0.1", "localhost", None)


def _http_json_request(base_url: str, method: str, endpoint: str, payload: dict[str, Any] | None = None, timeout: int = 8) -> tuple[int, dict[str, Any]]:
    """Send a JSON HTTP request to base_url + endpoint; returns (http_status, json_dict)."""
    url = f"{base_url.rstrip('/')}{endpoint}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw)
        except json.JSONDecodeError:
            return err.code, {"error": f"Server error ({err.code})"}
    except Exception:
        return 0, {"error": "Online server unreachable."}


def api_request(method: str, endpoint: str, payload: dict[str, Any] | None = None, timeout: int = 8) -> tuple[int, dict[str, Any]]:
    """Call the shared XInitiative online server (server_link.json / XINIT_SERVER_URL / default public host)."""
    return _http_json_request(get_stripe_server_url(), method, endpoint, payload=payload, timeout=timeout)


def store_api_request(method: str, endpoint: str, payload: dict[str, Any] | None = None, timeout: int = 8) -> tuple[int, dict[str, Any]]:
    """Call the main XInitiative payment/store server (server_link.json / STRIPE_SERVER_URL)."""
    return _http_json_request(get_stripe_server_url(), method, endpoint, payload=payload, timeout=timeout)



def ensure_local_server_running() -> None:
    """Auto-start xinitiative_server.py if SERVER_URL is local and not yet responding."""
    parsed = urllib.parse.urlparse(SERVER_URL)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        return
    status, h_res = api_request("GET", "/api/health", timeout=1)
    if status == 200:
        caps = h_res.get("capabilities", []) if isinstance(h_res, dict) else []
        if "store_stripe" in caps:
            return
        # Outdated background server still holding port — leave note & return
        return
    server_script = BASE_DIR / "xinitiative_server.py"
    if not server_script.exists():
        return
    port = str(parsed.port or 8787)
    kwargs: dict[str, Any] = {
        "cwd": str(BASE_DIR),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if platform.system() == "Windows":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    subprocess.Popen([sys.executable, str(server_script), "--host", "0.0.0.0", "--port", port], **kwargs)
    for _ in range(20):
        st, _ = api_request("GET", "/api/health", timeout=1)
        if st == 200:
            return
        time.sleep(0.1)


# ---------------------------------------------------------------------------
# Embedded Python Web-Game Window (--web-window)
# ---------------------------------------------------------------------------
def _normalize_web_url(raw_url: str) -> str:
    u = raw_url.strip().replace("\\/", "/")
    if u.startswith("//"):
        return "https:" + u
    return u


def resolve_itch_embed_url(page_url: str) -> str:
    """
    Fetch an itch.io game page and extract the direct HTML5 game iframe URL
    (e.g. https://html-classic.itch.zone/html/<id>/index.html) so the game runs
    immediately without the itch.io webpage or 'Run game' button.
    """
    if not page_url or Path(page_url).exists():
        return page_url
    if "itch.zone/html/" in page_url or "hwcdn.net/html/" in page_url:
        return _normalize_web_url(page_url)

    headers = {
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://itch.io/",
    }
    try:
        req = urllib.request.Request(page_url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            page_html = resp.read().decode("utf-8", errors="replace")
        unescaped = html.unescape(page_html).replace("\\/", "/")
        patterns = (
            r'data-iframe="[^"]*?src=[\x27"]((?:https?:)?//[^\x27"]+?(?:itch\.zone|hwcdn\.net)/html/[^\x27"]+)[\x27"]',
            r'<iframe[^>]+src=[\x27"]((?:https?:)?//[^\x27"]+?(?:itch\.zone|hwcdn\.net)/html/[^\x27"]+)[\x27"]',
            r'((?:https?:)?//(?:html-classic|html)\.itch\.zone/html/\d+/[^\s"\x27<>]+)',
            r'((?:https?:)?//[^\s"\x27<>]+?\.hwcdn\.net/html/\d+/[^\s"\x27<>]+)',
            r'data-iframe="[^"]*?src=[\x27"]((?:https?:)?//itch\.io/embed-upload/\d+[^\x27"]*)[\x27"]',
            r'((?:https?:)?//itch\.io/embed-upload/\d+[^\s"\x27<>]*)',
        )
        for pattern in patterns:
            m = re.search(pattern, unescaped, re.IGNORECASE)
            if m:
                found = _normalize_web_url(m.group(1))
                if "/embed-upload/" in found:
                    try:
                        req2 = urllib.request.Request(found, headers=headers)
                        with urllib.request.urlopen(req2, timeout=12) as resp2:
                            sub_html = html.unescape(resp2.read().decode("utf-8", errors="replace")).replace("\\/", "/")
                        for p2 in patterns[:4]:
                            m2 = re.search(p2, sub_html, re.IGNORECASE)
                            if m2:
                                return _normalize_web_url(m2.group(1))
                    except Exception:
                        pass
                return found
    except Exception:
        pass
    return page_url


# ---------------------------------------------------------------------------
# Built-In Per-Game Save Storage (Web + Downloaded/Native)
# ---------------------------------------------------------------------------
SKIP_SAVE_DIRS = {
    "temp", "tmp", "cache", "code cache", "gpucache", "shadercache", "crashdumps",
    "microsoft", "google", "mozilla", "bravesoftware", "packages", "npm", "pip",
    "node_modules", "__pycache__", ".git", "steam", "discord", "nvidia", "amd",
    "intel", "adobe", "python", "programs", "windows", "logs",
}
SKIP_SAVE_EXTS = {
    ".exe", ".dll", ".so", ".dylib", ".pak", ".pck", ".wad", ".zip", ".7z",
    ".rar", ".tar", ".gz", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp3",
    ".ogg", ".wav", ".mp4", ".webm", ".ttf", ".otf", ".woff", ".woff2",
    ".log", ".tmp", ".lock", ".pid", ".pdb", ".msi", ".bat", ".cmd", ".sh",
}
MAX_SAVE_FILE_BYTES = 8 * 1024 * 1024


def get_game_save_file_path(slug: str, uid: int, slot: int) -> Path:
    return GAMES_DIR / slug / f"save_{int(uid)}_file_{int(slot)}.json"


def get_game_storage_profile_path(slug: str) -> Path:
    return GAMES_DIR / slug / "storage_profile.json"


def ensure_save_file_json(
    game_title: str,
    slug: str,
    uid: int,
    slot: int,
    storage_type: str = "unknown",
) -> Path:
    save_path = get_game_save_file_path(slug, uid, slot)
    save_path.parent.mkdir(parents=True, exist_ok=True)
    if not save_path.exists():
        payload = {
            "account_id": int(uid),
            "game_title": game_title,
            "slug": slug,
            "slot": int(slot),
            "storage_type": storage_type,
            "updated_at": int(time.time()),
            "web_data": {"localStorage": {}, "sessionStorage": {}, "indexedDB": {}},
            "native_data": {"files": {}},
        }
        save_json(save_path, payload)
    return save_path


def _update_storage_profile(
    profile_path: Path,
    game_title: str,
    slug: str,
    storage_type: str,
    detection_notes: str,
    save_roots: list[str] | None = None,
    tracked_paths: list[dict[str, str]] | None = None,
    web_keys: list[str] | None = None,
) -> None:
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    existing: dict[str, Any] = {}
    if profile_path.exists():
        try:
            existing = json.loads(profile_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    if not isinstance(existing, dict):
        existing = {}
    existing["game_title"] = game_title or existing.get("game_title", slug)
    existing["slug"] = slug
    existing["storage_type"] = storage_type
    existing["detection_notes"] = detection_notes
    if save_roots is not None:
        existing["save_roots"] = save_roots
    if tracked_paths is not None:
        existing["tracked_paths"] = tracked_paths
    if web_keys is not None:
        existing["web_keys"] = web_keys
    existing["updated_at"] = int(time.time())
    save_json(profile_path, existing)


def _get_native_save_roots(game_dir: Path) -> dict[str, Path]:
    roots: dict[str, Path] = {"game_dir": game_dir}
    sys_name = platform.system()
    if sys_name == "Windows":
        if os.environ.get("APPDATA"):
            roots["appdata_roaming"] = Path(os.environ["APPDATA"])
        if os.environ.get("LOCALAPPDATA"):
            roots["appdata_local"] = Path(os.environ["LOCALAPPDATA"])
        userprofile = os.environ.get("USERPROFILE", "")
        if userprofile:
            up = Path(userprofile)
            roots["appdata_locallow"] = up / "AppData" / "LocalLow"
            roots["saved_games"] = up / "Saved Games"
            roots["documents_my_games"] = up / "Documents" / "My Games"
    else:
        xdg_data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        roots["xdg_data"] = xdg_data
        roots["xdg_config"] = xdg_cfg
        if sys_name == "Darwin":
            roots["mac_app_support"] = Path.home() / "Library" / "Application Support"
    return {k: v for k, v in roots.items() if v.exists()}


def _is_ignored_save_file(root_name: str, path: Path) -> bool:
    name_l = path.name.lower()
    if root_name == "game_dir":
        if (name_l.startswith("save_") and "_file_" in name_l and name_l.endswith(".json")) or name_l == "storage_profile.json":
            return True
    if path.suffix.lower() in SKIP_SAVE_EXTS:
        return True
    return False


def _snapshot_save_roots(roots: dict[str, Path], max_depth: int = 5) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for root_name, root_path in roots.items():
        if not root_path.exists():
            continue
        stack: list[tuple[Path, int]] = [(root_path, 0)]
        while stack:
            cur_dir, depth = stack.pop()
            if depth > max_depth:
                continue
            try:
                with os.scandir(cur_dir) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if entry.name.lower() in SKIP_SAVE_DIRS or entry.name.startswith("."):
                                    continue
                                stack.append((Path(entry.path), depth + 1))
                            elif entry.is_file(follow_symlinks=False):
                                p = Path(entry.path)
                                if _is_ignored_save_file(root_name, p):
                                    continue
                                st = entry.stat(follow_symlinks=False)
                                if st.st_size <= MAX_SAVE_FILE_BYTES:
                                    rel = p.relative_to(root_path).as_posix()
                                    snap[f"{root_name}::{rel}"] = (int(st.st_mtime_ns), int(st.st_size))
                        except OSError:
                            continue
            except OSError:
                continue
    return snap


def _serialize_file_for_json(path: Path) -> dict[str, str] | None:
    try:
        raw = path.read_bytes()
        if len(raw) > MAX_SAVE_FILE_BYTES:
            return None
        try:
            txt = raw.decode("utf-8")
            return {"encoding": "utf-8", "content": txt}
        except UnicodeDecodeError:
            return {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii")}
    except OSError:
        return None


def _prepare_native_save_slot(
    game_title: str,
    slug: str,
    uid: int,
    slot: int,
    game_dir: Path,
) -> tuple[Path, Path, dict[str, tuple[int, int]]]:
    game_dir.mkdir(parents=True, exist_ok=True)
    save_path = ensure_save_file_json(game_title, slug, uid, slot, storage_type="native_filesystem")
    profile_path = get_game_storage_profile_path(slug)
    roots = _get_native_save_roots(game_dir)

    try:
        save_data = json.loads(save_path.read_text(encoding="utf-8"))
    except Exception:
        save_data = {}
    slot_files: dict[str, Any] = save_data.get("native_data", {}).get("files", {})
    if not isinstance(slot_files, dict):
        slot_files = {}

    profile_data: dict[str, Any] = {}
    if profile_path.exists():
        try:
            profile_data = json.loads(profile_path.read_text(encoding="utf-8"))
        except Exception:
            profile_data = {}

    # Clear previously tracked save files not belonging to this slot so slots stay isolated
    for tp in profile_data.get("tracked_paths", []):
        if not isinstance(tp, dict):
            continue
        r_name = tp.get("root", "")
        rel = tp.get("rel", "")
        key = f"{r_name}::{rel}"
        if r_name in roots and rel and key not in slot_files:
            target = roots[r_name] / rel
            if target.exists() and target.is_file():
                try:
                    target.unlink()
                except OSError:
                    pass

    # Restore this slot's saved files into their exact target locations
    for key, entry in slot_files.items():
        if "::" not in key or not isinstance(entry, dict):
            continue
        r_name, rel = key.split("::", 1)
        if r_name not in roots:
            continue
        target = roots[r_name] / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            enc = entry.get("encoding", "utf-8")
            content = entry.get("content", "")
            if enc == "base64":
                target.write_bytes(base64.b64decode(content.encode("ascii")))
            else:
                target.write_text(str(content), encoding="utf-8")
        except OSError:
            pass

    pre_snap = _snapshot_save_roots(roots)
    return save_path, profile_path, pre_snap


def _capture_native_save_slot(
    game_title: str,
    slug: str,
    uid: int,
    slot: int,
    game_dir: Path,
    save_path: Path,
    profile_path: Path,
    pre_snap: dict[str, tuple[int, int]],
) -> None:
    roots = _get_native_save_roots(game_dir)
    post_snap = _snapshot_save_roots(roots)

    changed_keys = {
        k for k, meta in post_snap.items() if pre_snap.get(k) != meta
    }

    profile_data: dict[str, Any] = {}
    if profile_path.exists():
        try:
            profile_data = json.loads(profile_path.read_text(encoding="utf-8"))
        except Exception:
            profile_data = {}

    for tp in profile_data.get("tracked_paths", []):
        if isinstance(tp, dict) and tp.get("root") and tp.get("rel"):
            k = f"{tp['root']}::{tp['rel']}"
            if k in post_snap:
                changed_keys.add(k)

    try:
        save_data = json.loads(save_path.read_text(encoding="utf-8"))
    except Exception:
        save_data = {}
    if not isinstance(save_data, dict):
        save_data = {}
    native_files = save_data.get("native_data", {}).get("files", {})
    if not isinstance(native_files, dict):
        native_files = {}

    for k in sorted(changed_keys):
        r_name, rel = k.split("::", 1)
        if r_name not in roots:
            continue
        target = roots[r_name] / rel
        if target.exists() and target.is_file():
            ser = _serialize_file_for_json(target)
            if ser is not None:
                native_files[k] = ser

    save_data["account_id"] = int(uid)
    save_data["game_title"] = game_title
    save_data["slug"] = slug
    save_data["slot"] = int(slot)
    save_data["storage_type"] = "native_filesystem"
    save_data["updated_at"] = int(time.time())
    save_data.setdefault("web_data", {"localStorage": {}, "sessionStorage": {}, "indexedDB": {}})
    save_data["native_data"] = {"files": native_files}
    save_json(save_path, save_data)

    all_keys = sorted(set(native_files.keys()))
    detected_roots = sorted({k.split("::", 1)[0] for k in all_keys if "::" in k}) or ["game_dir"]
    tracked_list = [
        {"root": k.split("::", 1)[0], "rel": k.split("::", 1)[1]}
        for k in all_keys
        if "::" in k
    ]
    notes = (
        f"Detected {len(tracked_list)} save file(s) in {', '.join(detected_roots)}"
        if tracked_list
        else "No external save files modified yet; monitoring game folder & OS save dirs"
    )
    _update_storage_profile(
        profile_path,
        game_title=game_title,
        slug=slug,
        storage_type="native_filesystem",
        detection_notes=notes,
        save_roots=detected_roots,
        tracked_paths=tracked_list,
    )


def run_web_window(
    url: str,
    title: str,
    save_file_str: str = "",
    profile_file_str: str = "",
    social_context_str: str = "",
) -> None:
    social_ctx: dict[str, Any] = {}
    if social_context_str:
        try:
            sp = Path(social_context_str)
            if sp.exists():
                loaded_sc = json.loads(sp.read_text(encoding="utf-8"))
                if isinstance(loaded_sc, dict):
                    social_ctx = loaded_sc
        except Exception:
            social_ctx = {}
    """Open ONLY the HTML5 game directly in a fullscreen Python window with built-in JSON save storage."""
    local_srv = None
    if url and Path(url).exists():
        import functools
        import http.server

        entry_path = Path(url).resolve()
        serve_dir = entry_path.parent if entry_path.is_file() else entry_path
        entry_name = entry_path.name if entry_path.is_file() else "index.html"

        class _COOPHandler(http.server.SimpleHTTPRequestHandler):
            def end_headers(self) -> None:
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
                self.send_header("Cache-Control", "no-store")
                super().end_headers()

            def log_message(self, fmt: str, *args: Any) -> None:
                pass

        handler = functools.partial(_COOPHandler, directory=str(serve_dir))
        local_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=local_srv.serve_forever, daemon=True).start()
        game_url = f"http://127.0.0.1:{local_srv.server_address[1]}/{entry_name}"
    else:
        game_url = resolve_itch_embed_url(url)
    save_path = Path(save_file_str) if save_file_str else None
    profile_path = Path(profile_file_str) if profile_file_str else None

    initial_web_data: dict[str, Any] = {"localStorage": {}, "sessionStorage": {}, "indexedDB": {}}
    if save_path and save_path.exists():
        try:
            loaded = json.loads(save_path.read_text(encoding="utf-8"))
            wd = loaded.get("web_data", {})
            if isinstance(wd, dict):
                initial_web_data["localStorage"] = wd.get("localStorage", {}) or {}
                initial_web_data["sessionStorage"] = wd.get("sessionStorage", {}) or {}
                initial_web_data["indexedDB"] = wd.get("indexedDB", {}) or {}
        except Exception:
            pass

    def _write_web_snapshot(payload: dict[str, Any]) -> None:
        if not save_path:
            return
        try:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            existing: dict[str, Any] = {}
            if save_path.exists():
                try:
                    existing = json.loads(save_path.read_text(encoding="utf-8"))
                except Exception:
                    existing = {}
            if not isinstance(existing, dict):
                existing = {}
            ls = payload.get("localStorage", {})
            ss = payload.get("sessionStorage", {})
            idb = payload.get("indexedDB", {})
            if isinstance(ss, dict):
                ss = {k: v for k, v in ss.items() if not str(k).startswith("__xinit_")}
            existing["storage_type"] = "web_storage"
            existing["updated_at"] = int(time.time())
            existing["web_data"] = {
                "localStorage": ls if isinstance(ls, dict) else {},
                "sessionStorage": ss if isinstance(ss, dict) else {},
                "indexedDB": idb if isinstance(idb, dict) else {},
            }
            existing.setdefault("native_data", {"files": {}})
            save_json(save_path, existing)

            if profile_path:
                keys = sorted(list((ls or {}).keys())) if isinstance(ls, dict) else []
                _update_storage_profile(
                    profile_path,
                    game_title=str(existing.get("game_title", title)),
                    slug=save_path.parent.name,
                    storage_type="web_storage",
                    detection_notes=f"Browser localStorage/sessionStorage synced ({len(keys)} key(s))",
                    web_keys=keys,
                )
        except Exception:
            pass

    class WebSaveBridge:
        def get_social_context(self) -> str:
            try:
                return json.dumps(social_ctx)
            except Exception:
                return "{}"

        def send_lobby_invite(self, friend_id: str, lobby_code: str = "") -> bool:
            try:
                invites = load_json(LOBBY_INVITES_FILE, [])
                if not isinstance(invites, list):
                    invites = []
                inv = {
                    "from_user": social_ctx.get("user", {}),
                    "to_friend_id": str(friend_id),
                    "game_id": str(social_ctx.get("game_id", "")),
                    "lobby_code": str(lobby_code),
                    "ts": time.time(),
                }
                invites.append(inv)
                save_json(LOBBY_INVITES_FILE, invites[-50:])
                try:
                    api_request("POST", "/api/lobby/invite", inv, timeout=3)
                except Exception:
                    pass
                return True
            except Exception:
                return False

        def sync_storage(self, payload_json: str) -> bool:
            try:
                data = json.loads(payload_json)
                if isinstance(data, dict):
                    _write_web_snapshot(data)
                return True
            except Exception:
                return False

        def sweep_stale_cache(self) -> dict[str, Any]:
            """Sweep WebView2/browser disk cache dirs while keeping Local Storage & IndexedDB saves untouched."""
            removed_dirs: list[str] = []
            try:
                target_root = Path(web_storage_dir) if "web_storage_dir" in locals() and web_storage_dir else None
            except Exception:
                target_root = None
            if target_root is None:
                try:
                    target_root = Path(save_path).parent / "webview_profile" if save_path else None
                except Exception:
                    target_root = None
            if target_root and target_root.exists():
                for sub_name in ("Cache", "Code Cache", "GPUCache", "Service Worker/CacheStorage"):
                    for candidate in target_root.rglob(sub_name):
                        if candidate.is_dir():
                            try:
                                shutil.rmtree(candidate, ignore_errors=True)
                                removed_dirs.append(str(candidate.name))
                            except Exception:
                                pass
            return {"ok": True, "removed": removed_dirs}

        def handle_origin_error(self, error_code: str, current_url: str, snippet: str = "") -> dict[str, Any]:
            """Auto-hard-refresh & stale cache sweeper for Cloudflare 523/52x/50x origin errors."""
            import urllib.parse
            max_retries = 3
            st = getattr(self, "_origin_err_state", None)
            if not isinstance(st, dict):
                st = {"attempts": 0, "history": []}
                self._origin_err_state = st
            st["attempts"] = int(st["attempts"]) + 1
            attempt = st["attempts"]
            ts_iso = time.strftime("%Y-%m-%d %H:%M:%S")
            sweep_info = self.sweep_stale_cache() if attempt >= 2 else {"ok": True, "removed": []}
            st["history"].append({
                "attempt": attempt,
                "time": ts_iso,
                "error_code": str(error_code or "unknown"),
                "url": str(current_url or game_url),
                "cache_swept": sweep_info.get("removed", []),
            })
            if attempt <= max_retries:
                delay_ms = (1500, 3000, 5000)[min(attempt - 1, 2)]
                base_url = str(game_url or current_url or "")
                parsed = urllib.parse.urlsplit(base_url)
                clean_base = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
                if attempt < max_retries:
                    q = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                    q = [(k, v) for (k, v) in q if k not in ("_xinit_retry", "_t")]
                    q.append(("_xinit_retry", str(attempt)))
                    q.append(("_t", str(int(time.time() * 1000))))
                    next_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(q), ""))
                else:
                    next_url = clean_base or base_url
                return {
                    "action": "retry",
                    "attempt": attempt,
                    "max_retries": max_retries,
                    "delay_ms": delay_ms,
                    "next_url": next_url,
                    "sweep_cache": attempt >= 2,
                }
            # Before giving up, try fallback_url (e.g. main XInitiative server) if configured & reachable
            fb_candidates: list[str] = []
            cfg_fb = str((social_ctx or {}).get("fallback_url", "")).strip()
            if cfg_fb:
                fb_candidates.append(cfg_fb)
            try:
                srv_base = str(get_stripe_server_url() or "").rstrip("/")
            except Exception:
                srv_base = ""
            if srv_base:
                fb_slug = _slugify(str((social_ctx or {}).get("game_id") or title or "game"))
                fb_candidates.append(f"{srv_base}/games/{fb_slug}/")
            for fb_url in fb_candidates:
                if fb_url and fb_url.rstrip("/") != str(current_url or "").rstrip("/"):
                    try:
                        req_fb = urllib.request.Request(fb_url, method="HEAD", headers={"User-Agent": "XInitiative-FallbackCheck"})
                        with urllib.request.urlopen(req_fb, timeout=3) as resp_fb:
                            if 200 <= getattr(resp_fb, "status", 200) < 400:
                                st["history"].append({
                                    "attempt": attempt,
                                    "time": ts_iso,
                                    "error_code": "failover",
                                    "url": fb_url,
                                    "cache_swept": [],
                                })
                                return {
                                    "action": "retry",
                                    "attempt": attempt,
                                    "max_retries": max_retries,
                                    "delay_ms": 800,
                                    "next_url": fb_url,
                                    "sweep_cache": False,
                                }
                    except Exception:
                        pass
            # Persistent error after all retries: write diagnostic log file
            log_dir = BASE_DIR / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            safe_slug = _slugify(title or "web_game")
            log_name = f"web_error_{safe_slug}_{time.strftime('%Y%m%d_%H%M%S')}.log"
            log_path = log_dir / log_name
            lines = [
                f"XInitiative Web Origin Error Log",
                f"Game: {title}",
                f"Base URL: {game_url}",
                f"Final URL: {current_url}",
                f"Detected Error: {error_code}",
                f"Timestamp: {ts_iso}",
                f"Recovery Attempts: {attempt - 1} (auto-hard-refresh + cache/SW sweep)",
                "",
                "--- Attempt History ---",
            ]
            for h in st["history"]:
                lines.append(f"Attempt {h['attempt']} @ {h['time']}: code={h['error_code']} url={h['url']} swept={h['cache_swept']}")
            lines.extend([
                "",
                "--- Page Snippet ---",
                str(snippet or "")[:1200],
                "",
                "Suggested checks:",
                "1. Verify the origin server or Cloudflare tunnel is online.",
                "2. Confirm DNS records for the apex domain point to the active origin.",
                "3. Try relaunching after a minute once the origin recovers.",
            ])
            try:
                log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            except Exception:
                pass
            return {
                "action": "show_error",
                "attempt": attempt - 1,
                "max_retries": max_retries,
                "log_file": f"logs/{log_name}",
                "error_code": str(error_code or "523"),
            }

    try:
        if platform.system() == "Windows":
            os.environ.setdefault(
                "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
                "--autoplay-policy=no-user-gesture-required --enable-webgl --ignore-gpu-blocklist",
            )
        import webview  # type: ignore

        bridge = WebSaveBridge()
        # Match the FlipX menu's exact fullscreen 4:3 pillarbox presentation:
        # 1) Fullscreen pure-black backdrop window covering monitor & taskbar
        # 2) Exact 4:3 game window centered horizontally at full monitor height
        _sw, _sh = 1280, 720
        try:
            if sys.platform == "win32":
                import ctypes as _ct
                _sw = int(_ct.windll.user32.GetSystemMetrics(0)) or 1280
                _sh = int(_ct.windll.user32.GetSystemMetrics(1)) or 720
        except Exception:
            pass
        _cw = min(_sw, int(round(_sh * (NATIVE_W / float(NATIVE_H)))))
        _cx = max(0, (_sw - _cw) // 2)
        _win_bg = None
        if _cx > 0:
            _win_bg = webview.create_window(
                (title or "FlipX Game") + " Backdrop",
                html='<!DOCTYPE html><html><body style="margin:0;padding:0;background:#000;overflow:hidden;"></body></html>',
                x=0,
                y=0,
                width=_sw,
                height=_sh,
                frameless=True,
                easy_drag=False,
                fullscreen=True,
                on_top=False,
                resizable=False,
                background_color="#000000",
            )
        win = webview.create_window(
            title or "FlipX Game",
            game_url,
            x=_cx,
            y=0,
            width=_cw,
            height=_sh,
            frameless=True,
            easy_drag=False,
            fullscreen=False,
            on_top=True,
            resizable=False,
            background_color="#000000",
            js_api=bridge,
        )
        if _win_bg is not None:
            def _close_bg() -> None:
                try:
                    _win_bg.destroy()
                except Exception:
                    pass
            try:
                win.events.closed += _close_bg
            except Exception:
                pass

        ls_json = json.dumps(initial_web_data["localStorage"])
        ss_json = json.dumps(initial_web_data["sessionStorage"])
        idb_json = json.dumps(initial_web_data["indexedDB"])
        social_json = json.dumps(social_ctx)

        def _fit_game_to_flipx_bounds() -> None:
            try:
                win.evaluate_js(

                    "(function(){"
                    "function findGameIframe(){"
                    "  var sels=['iframe.game_frame','iframe[src*=html-classic]','iframe[src*=itch.zone]','iframe[src*=hwcdn]','.iframe_placeholder iframe','.game_frame iframe','body > iframe'];"
                    "  for(var i=0;i<sels.length;i++){"
                    "    var el=document.querySelector(sels[i]);"
                    "    if(el){return el;}"
                    "  }"
                    "  var all=document.getElementsByTagName('iframe');"
                    "  var best=null,bestArea=0;"
                    "  for(var j=0;j<all.length;j++){"
                    "    var r=all[j].getBoundingClientRect();"
                    "    var a=r.width*r.height;"
                    "    if(r.width>=160&&r.height>=120&&a>bestArea){best=all[j];bestArea=a;}"
                    "  }"
                    "  return best;"
                    "}"
                    "function applyFit(){"
                    "  var old=document.getElementById('flipx-fill-4x3');"
                    "  if(old&&old.parentNode)old.parentNode.removeChild(old);"
                    "  var st=document.getElementById('xinit-game-fit');"
                    "  if(!st&&document.head){"
                    "    st=document.createElement('style');st.id='xinit-game-fit';"
                    "    document.head.appendChild(st);"
                    "  }"
                    "  var ifr=findGameIframe();"
                    "  if(ifr){"
                    "    if(st){"
                    "      st.textContent='html,body{margin:0!important;padding:0!important;width:100%!important;height:100%!important;overflow:hidden!important;background:#000!important;}'"
                    "      +'header,footer,.header,.footer,.game_header,.game_comments_widget,.game_info_panel_widget,.buy_row,.game_column,.right_col,.left_col,.user_tools{display:none!important;}';"
                    "    }"
                    "    ifr.setAttribute('scrolling','no');"
                    "    ifr.style.setProperty('position','fixed','important');"
                    "    ifr.style.setProperty('top','0','important');"
                    "    ifr.style.setProperty('left','0','important');"
                    "    ifr.style.setProperty('right','0','important');"
                    "    ifr.style.setProperty('bottom','0','important');"
                    "    ifr.style.setProperty('width','100vw','important');"
                    "    ifr.style.setProperty('height','100vh','important');"
                    "    ifr.style.setProperty('max-width','100vw','important');"
                    "    ifr.style.setProperty('max-height','100vh','important');"
                    "    ifr.style.setProperty('margin','0','important');"
                    "    ifr.style.setProperty('padding','0','important');"
                    "    ifr.style.setProperty('border','0','important');"
                    "    ifr.style.setProperty('transform','none','important');"
                    "    ifr.style.setProperty('z-index','999999','important');"
                    "    ifr.style.setProperty('background','#000','important');"
                    "  }else{"
                    "    if(st){"
                    "      st.textContent='html,body{margin:0!important;padding:0!important;width:100%!important;height:100%!important;overflow:hidden!important;background:#000!important;}';"
                    "    }"
                    "    try{"
                    "      var vw=window.innerWidth||640,vh=window.innerHeight||480;"
                    "      var sw=Math.max(document.documentElement.scrollWidth||vw,document.body?document.body.scrollWidth||vw:vw);"
                    "      var sh=Math.max(document.documentElement.scrollHeight||vh,document.body?document.body.scrollHeight||vh:vh);"
                    "      if((sw>vw+8||sh>vh+8)&&sw>0&&sh>0){"
                    "        var sc=Math.min(vw/sw,vh/sh);"
                    "        if(sc>0.25&&sc<0.99&&document.body){"
                    "          document.body.style.zoom=String(sc);"
                    "        }"
                    "      }"
                    "    }catch(_e){}"
                    "  }"
                    "  window.dispatchEvent(new Event('resize'));"
                    "}"
                    "applyFit();"
                    "if(!window.__xinitFitTimer){var n=0;window.__xinitFitTimer=setInterval(function(){applyFit();if(++n>=16)clearInterval(window.__xinitFitTimer);},500);}"
                    "})();"
                )
            except Exception:
                pass

        def on_loaded() -> None:
            _fit_game_to_flipx_bounds()
            js_code = f"""
            (function() {{
                try {{
                    var b64ToBuf = function(b64) {{
                        var bin = atob(b64);
                        var arr = new Uint8Array(bin.length);
                        for (var i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                        return arr;
                    }};
                    var bufToB64 = function(buf) {{
                        var u8 = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
                        var bin = "";
                        for (var i = 0; i < u8.length; i++) bin += String.fromCharCode(u8[i]);
                        return btoa(bin);
                    }};
                    var encodeVal = function(v) {{
                        if (v instanceof ArrayBuffer || ArrayBuffer.isView(v)) {{
                            return {{__xinit_b64__: bufToB64(v instanceof ArrayBuffer ? v : v.buffer)}};
                        }}
                        return v;
                    }};
                    var decodeVal = function(v) {{
                        if (v && typeof v === "object" && typeof v.__xinit_b64__ === "string") {{
                            return b64ToBuf(v.__xinit_b64__);
                        }}
                        return v;
                    }};
                    var restoreIDB = function(targetIDB) {{
                        if (!window.indexedDB || !targetIDB) return Promise.resolve();
                        var dbNames = Object.keys(targetIDB);
                        return Promise.all(dbNames.map(function(dbName) {{
                            return new Promise(function(resolve) {{
                                try {{
                                    var dbSpec = targetIDB[dbName];
                                    var req = indexedDB.open(dbName, dbSpec.version || 1);
                                    req.onupgradeneeded = function(ev) {{
                                        var db = ev.target.result;
                                        var stores = Object.keys(dbSpec.stores || {{}});
                                        for (var s = 0; s < stores.length; s++) {{
                                            if (!db.objectStoreNames.contains(stores[s])) {{
                                                db.createObjectStore(stores[s]);
                                            }}
                                        }}
                                    }};
                                    req.onsuccess = function(ev) {{
                                        var db = ev.target.result;
                                        var stores = Object.keys(dbSpec.stores || {{}}).filter(function(sn) {{
                                            return db.objectStoreNames.contains(sn);
                                        }});
                                        if (!stores.length) {{ db.close(); resolve(); return; }}
                                        var tx = db.transaction(stores, "readwrite");
                                        for (var s = 0; s < stores.length; s++) {{
                                            var stName = stores[s];
                                            var os = tx.objectStore(stName);
                                            var entries = dbSpec.stores[stName] || [];
                                            for (var e = 0; e < entries.length; e++) {{
                                                try {{ os.put(decodeVal(entries[e].v), entries[e].k); }} catch (_) {{}}
                                            }}
                                        }}
                                        tx.oncomplete = function() {{ db.close(); resolve(); }};
                                        tx.onerror = function() {{ db.close(); resolve(); }};
                                    }};
                                    req.onerror = function() {{ resolve(); }};
                                }} catch (_) {{ resolve(); }}
                            }});
                        }}));
                    }};
                    if (!sessionStorage.getItem("__xinit_slot_restored")) {{
                        var hadExisting = localStorage.length > 0;
                        var targetLS = {ls_json};
                        var targetSS = {ss_json};
                        var targetIDB = {idb_json};
                        var targetKeys = Object.keys(targetLS);
                        var idbKeys = Object.keys(targetIDB || {{}});
                        localStorage.clear();
                        for (var i = 0; i < targetKeys.length; i++) {{
                            var k = targetKeys[i];
                            localStorage.setItem(k, String(targetLS[k]));
                        }}
                        var ssKeys = Object.keys(targetSS);
                        for (var j = 0; j < ssKeys.length; j++) {{
                            var sk = ssKeys[j];
                            sessionStorage.setItem(sk, String(targetSS[sk]));
                        }}
                        sessionStorage.setItem("__xinit_slot_restored", "1");
                        if (idbKeys.length > 0) {{
                            restoreIDB(targetIDB).then(function() {{ location.reload(); }});
                            return;
                        }}
                        if (hadExisting || targetKeys.length > 0) {{
                            location.reload();
                            return;
                        }}
                    }}
                    if (!window.__xinit_hooked) {{
                        window.__xinit_hooked = true;
                        var __xinit_timer = null;
                        window.__xinit_collect = function() {{
                            var ls = {{}};
                            for (var i = 0; i < localStorage.length; i++) {{
                                var k = localStorage.key(i);
                                ls[k] = localStorage.getItem(k);
                            }}
                            var ss = {{}};
                            for (var j = 0; j < sessionStorage.length; j++) {{
                                var sk = sessionStorage.key(j);
                                if (sk && sk.indexOf("__xinit_") !== 0) {{
                                    ss[sk] = sessionStorage.getItem(sk);
                                }}
                            }}
                            return JSON.stringify({{localStorage: ls, sessionStorage: ss, indexedDB: {{}}}});
                        }};
                        var scheduleSync = function() {{
                            if (__xinit_timer) clearTimeout(__xinit_timer);
                            __xinit_timer = setTimeout(function() {{
                                if (window.pywebview && window.pywebview.api) {{
                                    window.pywebview.api.sync_storage(window.__xinit_collect());
                                }}
                            }}, 300);
                        }};
                        var origSet = Storage.prototype.setItem;
                        var origRem = Storage.prototype.removeItem;
                        var origClr = Storage.prototype.clear;
                        Storage.prototype.setItem = function(k, v) {{
                            origSet.apply(this, arguments);
                            if (String(k).indexOf("__xinit_") !== 0) scheduleSync();
                        }};
                        Storage.prototype.removeItem = function(k) {{
                            origRem.apply(this, arguments);
                            scheduleSync();
                        }};
                        Storage.prototype.clear = function() {{
                            origClr.apply(this, arguments);
                            scheduleSync();
                        }};
                        window.__xinit_collect_async = function() {{
                            var base = JSON.parse(window.__xinit_collect());
                            if (!window.indexedDB || !indexedDB.databases) {{
                                return Promise.resolve(JSON.stringify(base));
                            }}
                            return indexedDB.databases().then(function(dbs) {{
                                return Promise.all((dbs || []).map(function(info) {{
                                    return new Promise(function(resolve) {{
                                        try {{
                                            var req = indexedDB.open(info.name);
                                            req.onsuccess = function(ev) {{
                                                var db = ev.target.result;
                                                var names = Array.from(db.objectStoreNames || []);
                                                if (!names.length) {{ db.close(); resolve([info.name, {{version: db.version, stores: {{}}}}]); return; }}
                                                var tx = db.transaction(names, "readonly");
                                                var outStores = {{}};
                                                names.forEach(function(sn) {{
                                                    var os = tx.objectStore(sn);
                                                    var rows = [];
                                                    os.openCursor().onsuccess = function(cev) {{
                                                        var cur = cev.target.result;
                                                        if (cur) {{
                                                            rows.push({{k: cur.key, v: encodeVal(cur.value)}});
                                                            cur.continue();
                                                        }} else {{
                                                            outStores[sn] = rows;
                                                        }}
                                                    }};
                                                }});
                                                tx.oncomplete = function() {{ db.close(); resolve([info.name, {{version: db.version, stores: outStores}}]); }};
                                                tx.onerror = function() {{ db.close(); resolve(null); }};
                                            }};
                                            req.onerror = function() {{ resolve(null); }};
                                        }} catch (_) {{ resolve(null); }}
                                    }});
                                }}));
                            }}).then(function(pairs) {{
                                var idbOut = {{}};
                                (pairs || []).forEach(function(p) {{ if (p) idbOut[p[0]] = p[1]; }});
                                base.indexedDB = idbOut;
                                return JSON.stringify(base);
                            }}).catch(function() {{ return JSON.stringify(base); }});
                        }};
                        var pushFullSync = function() {{
                            if (window.pywebview && window.pywebview.api) {{
                                window.__xinit_collect_async().then(function(payload) {{
                                    window.pywebview.api.sync_storage(payload);
                                }});
                            }}
                        }};
                        setInterval(pushFullSync, 1000);
                        document.addEventListener("visibilitychange", function() {{
                            if (document.visibilityState === "hidden") pushFullSync();
                        }});
                        window.addEventListener("pagehide", pushFullSync);
                        window.addEventListener("beforeunload", function() {{
                            if (window.pywebview && window.pywebview.api) {{
                                window.pywebview.api.sync_storage(window.__xinit_collect());
                            }}
                        }});
                    }}
                    // Inject XInitiative system account, friends list & lobby bridge
                    try {{
                        var xinitCtx = {social_json};
                        if (xinitCtx && typeof xinitCtx === "object") {{
                            var xUser = xinitCtx.user || {{}};
                            var xFriends = Array.isArray(xinitCtx.friends) ? xinitCtx.friends : [];
                            var xGameFriends = Array.isArray(xinitCtx.game_friends) ? xinitCtx.game_friends : xFriends.filter(function(f) {{ return Boolean(f && f.owns_game); }});
                            var xAccountRef = String(xUser.account_ref || "");
                            var xFriendNames = xFriends.map(function(f) {{
                                return f.username || f.displayName || f.name || String(f.uniqueID || "");
                            }}).filter(Boolean);
                            var xGameFriendNames = xGameFriends.map(function(f) {{
                                return f.username || f.displayName || f.name || String(f.uniqueID || "");
                            }}).filter(Boolean);
                            try {{
                                localStorage.setItem("xinit_user", JSON.stringify(xUser));
                                localStorage.setItem("xinit_account_ref", xAccountRef);
                                localStorage.setItem("xinit_friends", JSON.stringify(xFriends));
                                localStorage.setItem("xinit_game_friends", JSON.stringify(xGameFriends));
                                localStorage.setItem("xinit_friends_usernames", JSON.stringify(xFriendNames));
                                localStorage.setItem("xinit_game_friends_usernames", JSON.stringify(xGameFriendNames));
                                localStorage.setItem("xinit_system", String(xinitCtx.system || ""));
                                localStorage.setItem("xinit_game_id", String(xinitCtx.game_id || ""));
                                localStorage.setItem("xinit_hub_url", String(xinitCtx.hub_url || ""));
                            }} catch (e) {{}}
                            var xInjectPayload = {{
                                type: "xinit:account-inject",
                                system: String(xinitCtx.system || ""),
                                game_id: String(xinitCtx.game_id || ""),
                                hub_url: String(xinitCtx.hub_url || ""),
                                user: xUser,
                                account_ref: xAccountRef,
                                game_friends: xGameFriends,
                                friends: xFriends,
                                save_slot: xinitCtx.save_slot || 1
                            }};
                            window.XInitiativeAccountInjector = {{
                                version: "1.0",
                                isReady: function() {{ return Boolean(xUser && xUser.uniqueID); }},
                                getAccount: function() {{ return xUser; }},
                                getAccountRef: function() {{ return xAccountRef; }},
                                getMutualFriends: function() {{ return xGameFriends; }},
                                getMutualFriendUsernames: function() {{ return xGameFriendNames; }},
                                getAllFriends: function() {{ return xFriends; }},
                                getInjectionPayload: function() {{ return xInjectPayload; }},
                                onReady: function(cb) {{
                                    if (typeof cb !== "function") return;
                                    try {{ cb(xInjectPayload); }} catch (e) {{}}
                                    window.addEventListener("xinitiative:account-ready", function(ev) {{
                                        try {{ cb(ev && ev.detail ? ev.detail : xInjectPayload); }} catch (e) {{}}
                                    }});
                                }}
                            }};
                            window.XInitiativeBridge = {{
                                getSocialContext: function() {{ return xinitCtx; }},
                                getUser: function() {{ return xUser; }},
                                getFriends: function() {{ return xFriends; }},
                                getGameFriends: function() {{ return xGameFriends; }},
                                getFriendUsernames: function() {{ return xFriendNames; }},
                                getGameFriendUsernames: function() {{ return xGameFriendNames; }},
                                getAccountInjector: function() {{ return window.XInitiativeAccountInjector; }},
                                getSystem: function() {{ return String(xinitCtx.system || ""); }},
                                getGameId: function() {{ return String(xinitCtx.game_id || ""); }},
                                getHubUrl: function() {{ return String(xinitCtx.hub_url || ""); }},
                                sendFriendInvite: function(friendId, lobbyCode) {{
                                    if (window.pywebview && window.pywebview.api && window.pywebview.api.send_lobby_invite) {{
                                        return window.pywebview.api.send_lobby_invite(String(friendId), String(lobbyCode || ""));
                                    }}
                                    return Promise.resolve(false);
                                }},
                                saveNow: function() {{
                                    if (typeof pushFullSync === "function") pushFullSync();
                                    return true;
                                }}
                            }};
                            try {{
                                window.dispatchEvent(new CustomEvent("xinitiative:ready", {{ detail: xinitCtx }}));
                                window.dispatchEvent(new CustomEvent("xinitiative:account-ready", {{ detail: xInjectPayload }}));
                                window.postMessage(xInjectPayload, "*");
                            }} catch (e) {{}}
                        }}
                    }} catch (e) {{}}
                    // Auto-start wrapper frames if present
                    setTimeout(function() {{
                        try {{
                            var btn = document.querySelector(".load_iframe_btn, button.load_iframe_btn, .game_frame .button");
                            if (btn) btn.click();
                        }} catch (e) {{}}
                    }}, 350);
                }} catch (e) {{}}
            }})();
            """
            try:
                win.evaluate_js(js_code)
            except Exception:
                pass

        def on_closing() -> None:
            # Guarantee the webgame process terminates within 0.5s if WebView2 hangs on close
            watchdog = threading.Timer(0.5, lambda: os._exit(0))
            watchdog.daemon = True
            watchdog.start()
            done_evt = threading.Event()

            def _final_sync() -> None:
                try:
                    res = win.evaluate_js(
                        "(function(){ if(window.__xinit_collect) return window.__xinit_collect(); return ''; })()"
                    )
                    if isinstance(res, str) and res:
                        data = json.loads(res)
                        if isinstance(data, dict):
                            _write_web_snapshot(data)
                except Exception:
                    pass
                finally:
                    done_evt.set()

            threading.Thread(target=_final_sync, daemon=True).start()
            done_evt.wait(timeout=0.35)

        def on_loaded_error_guard() -> None:
            guard_js = r"""
            (function() {
                try {
                    if (window.__xinit_err_guard_ran) return;
                    window.__xinit_err_guard_ran = true;
                    var bodyText = String((document.body && document.body.innerText) || "");
                    var titleText = String(document.title || "");
                    var combined = (titleText + "\n" + bodyText).toLowerCase();
                    var hasCf = Boolean(document.getElementById("cf-error-details") || document.querySelector(".cf-error-overview"));
                    var mCode = combined.match(/(?:error\s*code\s*)?(52[0-6]|50[234])/);
                    var isOriginErr = hasCf || combined.indexOf("origin is unreachable") !== -1 || combined.indexOf("error code 523") !== -1 || combined.indexOf("web server is returning an unknown error") !== -1 || combined.indexOf("connection timed out") !== -1 || combined.indexOf("bad gateway") !== -1;
                    if (!isOriginErr) return;
                    var errCode = mCode ? mCode[1] : (combined.indexOf("523") !== -1 ? "523" : "52x");
                    var curUrl = String(window.location.href || "");
                    var snippet = bodyText.slice(0, 1200);
                    var runFallback = function(msg) {
                        var box = document.createElement("div");
                        box.style.cssText = "position:fixed;inset:0;z-index:2147483647;background:#0b1020;color:#eef4ff;font-family:system-ui,Segoe UI,sans-serif;display:flex;align-items:center;justify-content:center;padding:24px;";
                        box.innerHTML = "<div style='max-width:560px;background:#141d34;border:1px solid #4c6ea8;border-radius:14px;padding:28px;box-shadow:0 16px 48px rgba(0,0,0,.55);'><h2 style='margin:0 0 10px;color:#ff8a8a;'>Origin Unreachable (Error " + errCode + ")</h2><p style='margin:0 0 14px;line-height:1.5;color:#cbd8f0;'>" + msg + "</p><button id='xinit_manual_retry' style='background:#2b7de9;color:#fff;border:none;border-radius:8px;padding:10px 18px;font-size:15px;cursor:pointer;'>Retry Now</button></div>";
                        document.body.innerHTML = "";
                        document.body.appendChild(box);
                        var b = document.getElementById("xinit_manual_retry");
                        if (b) b.onclick = function() { window.location.replace(curUrl.split("?")[0] + "?_t=" + Date.now()); };
                    };
                    var sweepClientCaches = function() {
                        var tasks = [];
                        try {
                            if (window.caches && caches.keys) {
                                tasks.push(caches.keys().then(function(keys) {
                                    return Promise.all(keys.map(function(k) { return caches.delete(k); }));
                                }));
                            }
                        } catch (e) {}
                        try {
                            if (navigator.serviceWorker && navigator.serviceWorker.getRegistrations) {
                                tasks.push(navigator.serviceWorker.getRegistrations().then(function(regs) {
                                    return Promise.all(regs.map(function(r) { return r.unregister(); }));
                                }));
                            }
                        } catch (e) {}
                        return Promise.all(tasks).catch(function() {});
                    };
                    if (window.pywebview && window.pywebview.api && window.pywebview.api.handle_origin_error) {
                        window.pywebview.api.handle_origin_error(errCode, curUrl, snippet).then(function(res) {
                            if (!res || res.action === "retry") {
                                var delay = (res && res.delay_ms) ? res.delay_ms : 2000;
                                var nextUrl = (res && res.next_url) ? res.next_url : (curUrl.split("?")[0] + "?_t=" + Date.now());
                                var note = document.createElement("div");
                                note.style.cssText = "position:fixed;bottom:18px;left:50%;transform:translateX(-50%);z-index:2147483647;background:#16223d;color:#eaf2ff;border:1px solid #63a4ff;border-radius:10px;padding:10px 18px;font-family:system-ui,Segoe UI,sans-serif;font-size:14px;";
                                note.textContent = "Detected Error " + errCode + " - sweeping stale cache and retrying (" + ((res && res.attempt) || 1) + "/" + ((res && res.max_retries) || 3) + ")...";
                                document.body.appendChild(note);
                                sweepClientCaches().then(function() {
                                    setTimeout(function() { window.location.replace(nextUrl); }, delay);
                                });
                            } else {
                                var logFile = (res && res.log_file) ? res.log_file : "logs/web_error.log";
                                runFallback("Automatic cache sweep, service worker reset, and " + ((res && res.attempt) || 3) + " hard-refresh attempts could not reach the origin server. Saved diagnostic log to <b>" + logFile + "</b>.");
                            }
                        }).catch(function() {
                            runFallback("Could not reach the origin server after detecting Error " + errCode + ".");
                        });
                    }
                } catch (e) {}
            })();
            """
            try:
                win.evaluate_js(guard_js)
            except Exception:
                pass

        win.events.loaded += on_loaded
        win.events.loaded += on_loaded_error_guard
        win.events.closing += on_closing
        web_storage_dir = ""
        if save_path:
            wsd = save_path.parent / f".web_storage_{save_path.stem}"
            wsd.mkdir(parents=True, exist_ok=True)
            web_storage_dir = str(wsd)
        try:
            webview.start(
                private_mode=False,
                storage_path=web_storage_dir or None,
                user_agent=BROWSER_USER_AGENT,
            )
        except TypeError:
            try:
                webview.start(private_mode=False, user_agent=BROWSER_USER_AGENT)
            except TypeError:
                webview.start()
        if local_srv is not None:
            try:
                local_srv.shutdown()
            except Exception:
                pass
        os._exit(0)
    except Exception:
        pass

    # Fallback: launch Edge/Chrome in standalone fullscreen --app window with slot-isolated profile in game folder
    for browser in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        exe = shutil.which(browser)
        if exe:
            cmd = [exe, f"--app={game_url}", "--start-fullscreen"]
            if save_path:
                slot_dir = save_path.parent / f".web_profile_{save_path.stem}"
                slot_dir.mkdir(parents=True, exist_ok=True)
                cmd.append(f"--user-data-dir={slot_dir}")
            proc = subprocess.Popen(cmd)
            proc.wait()
            return

    # Last-resort tkinter notice if neither pywebview nor Chromium/Edge app mode is present
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.withdraw()
    messagebox.showinfo(
        title or "FlipX Web Game",
        f"Install pywebview (`pip install pywebview`) to run web games inside a Python window.\n\nURL: {url}",
    )
    root.destroy()


# ---------------------------------------------------------------------------
# Easing & Tween Helpers
# ---------------------------------------------------------------------------
def ease_linear(t: float) -> float:
    return t


def ease_in_sine(t: float) -> float:
    return 1.0 - math.cos((t * math.pi) / 2.0)


def ease_out_quad(t: float) -> float:
    return 1.0 - (1.0 - t) * (1.0 - t)


def ease_out_cubic(t: float) -> float:
    return 1.0 - pow(1.0 - t, 3)


def ease_swing_to(t: float) -> float:
    c1 = 1.70158
    c3 = c1 + 1.0
    return 1.0 + c3 * pow(t - 1.0, 3) + c1 * pow(t - 1.0, 2)


EASINGS: dict[str, Callable[[float], float]] = {
    "linear": ease_linear,
    "easeInSine": ease_in_sine,
    "easeOutQuad": ease_out_quad,
    "easeOutCubic": ease_out_cubic,
    "swingTo": ease_swing_to,
}


@dataclass
class Tween:
    start: float
    end: float
    duration: float
    easing: str = "linear"
    elapsed: float = 0.0
    delay: float = 0.0
    finished: bool = False

    def value(self) -> float:
        if self.duration <= 0:
            return self.end
        if self.elapsed < self.delay:
            return self.start
        t = min(1.0, (self.elapsed - self.delay) / self.duration)
        return self.start + (self.end - self.start) * EASINGS.get(self.easing, ease_linear)(t)

    def update(self, dt: float) -> float:
        if not self.finished:
            self.elapsed += dt
            if self.elapsed >= self.delay + self.duration:
                self.finished = True
        return self.value()


# ---------------------------------------------------------------------------
# JSON & File Helpers
# ---------------------------------------------------------------------------
def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    raw = json.dumps(data, indent=4) + "\n"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def ensure_directories() -> None:
    SHOP_JSON_DIR.mkdir(parents=True, exist_ok=True)
    SHOP_IMG_DIR.mkdir(parents=True, exist_ok=True)
    GAMES_DIR.mkdir(parents=True, exist_ok=True)
    if not INSTALLED_GAMES_FILE.exists():
        save_json(INSTALLED_GAMES_FILE, [])
    if not STORE_STRUCT_FILE.exists():
        save_json(STORE_STRUCT_FILE, {"AccountID": 0, "GameID": "NOGAME"})
    if not ACCOUNT_FILE.exists():
        save_json(
            ACCOUNT_FILE,
            {
                "created": False,
                "name": "",
                "uniqueID": 0,
                "pfp": DEFAULT_PFP,
                "itch_username": ITCH_USERNAME,
                "itch_api_key": "",
                "games_dir": str(GAMES_DIR),
            },
        )
    if not STOREFRONT_FILE.exists():
        save_json(STOREFRONT_FILE, [])
    if not ACCOUNTS_DB_FILE.exists():
        save_json(ACCOUNTS_DB_FILE, [])
    if not FRIENDS_FILE.exists():
        save_json(FRIENDS_FILE, {})
    if not SAVES_FILE.exists():
        save_json(SAVES_FILE, {})



def format_size_mb(folder: Path, is_web: bool) -> str:
    if not folder.exists():
        return "Web App" if is_web else "0.0 MB"
    total = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    if is_web:
        return f"Web ({total / 1024:.0f} KB saves)" if total > 0 else "Web App"
    if total <= 0:
        return "0.0 MB"
    mb = total / (1024 * 1024)
    return f"{mb:.1f} MB" if mb >= 1.0 else f"{total / 1024:.0f} KB"


def format_playtime(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


# ---------------------------------------------------------------------------
# itch.io Sync, Download & Zip Extraction
# ---------------------------------------------------------------------------
class _ItchProfileParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.games: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None
        self._cell_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        classes = (attr_map.get("class") or "").split()

        if tag == "div" and "game_cell" in classes and self._current is None:
            self._current = {
                "itch_id": attr_map.get("data-game_id"),
                "title": "",
                "url": "",
                "cover_url": "",
                "is_web": "has_demo" in classes or "web_flag" in classes,
            }
            self._cell_depth = 1
            return

        if self._current is not None:
            if tag == "div":
                self._cell_depth += 1
            if tag == "span" and "web_flag" in classes:
                self._current["is_web"] = True
            if tag == "a" and "game_link" in classes:
                if attr_map.get("href") and not self._current["url"]:
                    self._current["url"] = attr_map["href"]
                if "title" in classes:
                    self._in_title = True
                    self._title_parts = []
            if tag == "img" and not self._current["cover_url"]:
                src = attr_map.get("data-lazy_src") or attr_map.get("src") or ""
                if src:
                    self._current["cover_url"] = src

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._in_title and tag == "a":
            if self._current is not None:
                self._current["title"] = "".join(self._title_parts).strip()
            self._in_title = False
        if self._current is not None and tag == "div":
            self._cell_depth -= 1
            if self._cell_depth <= 0:
                if self._current["title"]:
                    self.games.append(self._current)
                self._current = None


def _http_get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _slugify(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower() or "game"


# ---------------------------------------------------------------------------
# Game Hub Sites Storefront (replaces itch.io integrated shop)
# ---------------------------------------------------------------------------
HUB_SITES_DIR = BASE_DIR / "data"
HUB_SITES_DIR.mkdir(parents=True, exist_ok=True)
HUB_SAVES_DIR = HUB_SITES_DIR / "saves"
HUB_SAVES_DIR.mkdir(parents=True, exist_ok=True)
HUB_SITES_FILE = HUB_SITES_DIR / "hub_sites.json"
SOCIAL_CONTEXT_FILE = HUB_SAVES_DIR / "active_social_context.json"
LOBBY_INVITES_FILE = HUB_SITES_DIR / "lobby_invites.json"
OWNED_GAMES_FILE = HUB_SITES_DIR / "owned_games.json"
MOCK_TEST_CARDS: list[tuple[str, str, str]] = [
    ("4242424242424242", "Approve Card", "4242 **** **** 4242"),
    ("4000000000000002", "Decline Card", "4000 **** **** 0002"),
    ("4000000000000069", "Expired Card", "4000 **** **** 0069"),
]

DEFAULT_HUB_SITES: list[dict[str, Any]] = [
    {
        "id": "rise_of_lyric",
        "title": "Rise of Lyric",
        "source": "hub",
        "hub_url": "https://home.riseoflyric.com",
        "url": "https://riseoflyric.com/",
        "archive_url": "https://riseoflyric.com/downloads/rol.tar.gz",
        "entry_script": "play.sh",
        "description": "3D wave survival game. Auto-syncs rol.tar.gz and launches play.sh (with web fallback).",
        "status": "Live in Browser",
        "is_web": True,
        "supports_save_sync": True,
        "supports_friends_bridge": True,
        "meta": ["3D Wave Survival", "Solo & Co-op", "4 Characters"],
        "thumb": "assets/shop_imgs/hub_rise_of_lyric.png",
        "logo": "assets/shop_imgs/logo_rise_of_lyric.png",
    },
    {
        "id": "endless_shot_3d",
        "title": "Endless Shot 3D",
        "source": "itch_single",
        "hub_url": "",
        "url": "https://isaiahdew.itch.io/endless-shot-3d",
        "description": "HTML5 3D wave shooter by IsaiahDew (controller required). Original prequel to Rise of Lyric.",
        "status": "Live in Browser",
        "is_web": True,
        "supports_save_sync": True,
        "supports_friends_bridge": False,
        "meta": ["3D Shooter", "HTML5", "Controller Required"],
    },
    {
        "id": "payment_test_demo",
        "title": "3D SWORD",
        "source": "mock_paid",
        "hub_url": "",
        "url": "https://isaiahdew.itch.io/the-only-ocarina-remake-you-need",
        "price_cents": 299,
        "currency": "USD",
        "description": "3D action-adventure prototype by IsaiahDew (GDevelop). Controller recommended; keyboard supported.",
        "status": "Mock Checkout Item",
        "is_web": True,
        "supports_save_sync": True,
        "supports_friends_bridge": False,
        "meta": ["3D Adventure", "$2.99 USD", "Mock Checkout"],
        "screenshots": [],
    },
]


def _fetch_remote_hub_links() -> list[Any]:
    """Fetch shared store hub URLs from GitHub so every console displays all linked dev hubs."""
    url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/hub_links.json"
    try:
        raw = _http_get(url, timeout=4)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(data, dict) and isinstance(data.get("hubs"), list):
            return data["hubs"]
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def _load_hub_registry() -> list[dict[str, Any]]:
    custom = load_json(HUB_SITES_FILE, [])
    if isinstance(custom, dict) and isinstance(custom.get("hubs"), list):
        custom = custom["hubs"]
    local_links_p = BASE_DIR / "hub_links.json"
    local_links = load_json(local_links_p, []) if local_links_p.exists() else []
    if isinstance(local_links, dict) and isinstance(local_links.get("hubs"), list):
        local_links = local_links["hubs"]
    remote_links = _fetch_remote_hub_links()

    combined: list[Any] = list(DEFAULT_HUB_SITES)
    if isinstance(remote_links, list):
        combined.extend(remote_links)
    if isinstance(local_links, list):
        combined.extend(local_links)
    if isinstance(custom, list):
        combined.extend(custom)

    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_hubs: set[str] = set()
    for raw in combined:
        if isinstance(raw, str):
            u = raw.strip().rstrip("/")
            if not u.startswith(("http://", "https://")):
                continue
            raw = {"hub_url": u, "title": u.split("//", 1)[-1].split("/", 1)[0], "source": "hub"}
        if not isinstance(raw, dict):
            continue
        hub_url = str(raw.get("hub_url", "")).strip().rstrip("/")
        play_url = str(raw.get("url", raw.get("playUrl", ""))).strip()
        title = str(raw.get("title", "")).strip() or "Hub Game"
        gid = str(raw.get("id", "")).strip() or _slugify(title)
        if gid in seen_ids or (hub_url and hub_url in seen_hubs):
            continue
        seen_ids.add(gid)
        if hub_url:
            seen_hubs.add(hub_url)
        merged.append({
            "id": gid,
            "title": title,
            "hub_url": hub_url,
            "url": play_url,
            "fallback_url": str(raw.get("fallback_url", "")).strip(),
            "description": str(raw.get("description", raw.get("tagline", ""))).strip(),
            "status": str(raw.get("status", "Live")).strip(),
            "is_web": bool(raw.get("is_web", True)),
            "supports_save_sync": bool(raw.get("supports_save_sync", True)),
            "supports_friends_bridge": bool(raw.get("supports_friends_bridge", True)),
            "meta": list(raw.get("meta", [])) if isinstance(raw.get("meta"), list) else [],
            "source": str(raw.get("source", "hub" if hub_url else "itch_single")).strip(),
            "price_cents": int(raw.get("price_cents", 0) or 0),
            "currency": str(raw.get("currency", "USD")).strip().upper(),
            "thumb": str(raw.get("thumb", "")).strip(),
            "logo": str(raw.get("logo", "")).strip(),
            "version": str(raw.get("version", "")).strip(),
            "screenshots": list(raw.get("screenshots", [])) if isinstance(raw.get("screenshots"), list) else [],
        })
    return merged


def _ensure_hub_thumbnail(item: dict[str, Any]) -> str:
    gid = _slugify(item.get("id") or item.get("title") or "hub_game")
    SHOP_IMG_DIR.mkdir(parents=True, exist_ok=True)
    out_p = SHOP_IMG_DIR / f"hub_{gid}.png"
    existing = str(item.get("thumb", "")).strip()
    if existing and Path(existing).exists():
        return existing
    if out_p.exists() and out_p.stat().st_size > 200:
        return str(out_p)
    try:
        surf = pygame.Surface((480, 270))
        # Crisp gradient card for Rise of Lyric / Hub games
        for y in range(270):
            t = y / 269.0
            r = int(12 + 34 * t)
            g = int(10 + 18 * t)
            b = int(32 + 64 * t)
            pygame.draw.line(surf, (r, g, b), (0, y), (480, y))
        pygame.draw.circle(surf, (76, 201, 255), (90, 60), 95, width=2)
        pygame.draw.circle(surf, (168, 85, 247), (390, 210), 110, width=3)
        pygame.draw.rect(surf, (76, 201, 255), (14, 14, 452, 242), width=2, border_radius=18)
        f_title = pygame.font.SysFont("Segoe UI,Arial", 42, bold=True)
        f_sub = pygame.font.SysFont("Segoe UI,Arial", 19)
        t_s = f_title.render(str(item.get("title", "Game Hub")), True, (255, 255, 255))
        surf.blit(t_s, t_s.get_rect(center=(240, 122)))
        sub_txt = str(item.get("status", "Live in Browser")) + "  *  Hub Game"
        s_s = f_sub.render(sub_txt, True, (186, 224, 255))
        surf.blit(s_s, s_s.get_rect(center=(240, 168)))
        pygame.image.save(surf, str(out_p))
        return str(out_p)
    except Exception:
        return ""


def _download_asset_if_changed(url: str, dest_path: Path, timeout: int = 6) -> bool:
    """Download url to dest_path only if content differs by SHA-256. Returns True if updated."""
    import hashlib
    data = _http_get(url, timeout=timeout)
    if not data or len(data) < 128:
        return False
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    new_sha = hashlib.sha256(data).hexdigest()
    if dest_path.exists():
        try:
            old_sha = hashlib.sha256(dest_path.read_bytes()).hexdigest()
            if old_sha == new_sha:
                return False
        except Exception:
            pass
    dest_path.write_bytes(data)
    return True


def sync_hub_storefront() -> list[dict[str, Any]]:
    raw_registry = _load_hub_registry()
    registry: list[dict[str, Any]] = []
    seen_cat_ids: set[str] = {str(x.get("id", "")).strip() for x in raw_registry}
    # Always query the primary XInitiative shop site first so all FlipX/StationX games live in one place.
    _shop_alt = MAIN_SHOP_URL
    _primary_hubs = [MAIN_SHOP_URL]
    if _shop_alt not in _primary_hubs:
        _primary_hubs.append(_shop_alt)

    def _log_shop_sync(msg: str) -> None:
        try:
            _ld = BASE_DIR / "logs"
            _ld.mkdir(parents=True, exist_ok=True)
            with (_ld / "shop_sync.log").open("a", encoding="utf-8") as _fh:
                _fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
        except Exception:
            pass

    def _abs_hub_url(h_base: str, raw_u: Any) -> str:
        s = str(raw_u or "").strip()
        if not s:
            return ""
        if s.startswith(("http://", "https://")):
            return s
        if s.startswith("//"):
            return "https:" + s
        if s.startswith("/"):
            return f"{h_base}{s}"
        return f"{h_base}/{s}"

    def _extract_games_list(cj: Any) -> list[dict[str, Any]]:
        if isinstance(cj, list):
            return [x for x in cj if isinstance(x, dict)]
        if isinstance(cj, dict):
            for _k in ("games", "listings", "items", "catalog", "apps", "products", "data", "results"):
                v = cj.get(_k)
                if isinstance(v, list):
                    return [x for x in v if isinstance(x, dict)]
            # Dict mapping id -> game object
            vals = [v for v in cj.values() if isinstance(v, dict) and (v.get("title") or v.get("name") or v.get("url") or v.get("archive_url") or v.get("download_url"))]
            if vals:
                return vals
        return []

    def _add_catalog_entries(h_base: str, games_list: list[dict[str, Any]]) -> int:
        added = 0
        for g_sub in games_list:
            if not isinstance(g_sub, dict):
                continue
            sub_title = str(g_sub.get("title") or g_sub.get("name") or "").strip()
            sub_id = str(g_sub.get("id") or g_sub.get("slug") or "").strip() or _slugify(sub_title or "game")
            if not sub_title:
                sub_title = sub_id.replace("-", " ").replace("_", " ").title()
            if sub_id.lower() in {x.lower() for x in seen_cat_ids}:
                continue
            _raw_url = _abs_hub_url(h_base, g_sub.get("url") or g_sub.get("playUrl") or g_sub.get("play_url") or g_sub.get("page_url") or g_sub.get("link") or g_sub.get("href"))
            _raw_arch = _abs_hub_url(h_base, g_sub.get("archive_url") or g_sub.get("download_url") or g_sub.get("downloadUrl") or g_sub.get("zip_url") or g_sub.get("file"))
            if not _raw_url and not _raw_arch:
                continue
            if not _raw_url and _raw_arch:
                _raw_url = _raw_arch
            seen_cat_ids.add(sub_id)
            _raw_thumb = _abs_hub_url(h_base, g_sub.get("thumb") or g_sub.get("thumbnail") or g_sub.get("image") or g_sub.get("cover") or g_sub.get("icon"))
            _raw_logo = _abs_hub_url(h_base, g_sub.get("logo"))
            _price_raw = g_sub.get("price_cents", 0)
            try:
                _price_cents = int(_price_raw or 0)
            except Exception:
                _price_cents = 0
            registry.append({
                "id": sub_id,
                "title": sub_title,
                "hub_url": str(g_sub.get("hub_url", h_base)).strip().rstrip("/"),
                "url": _raw_url,
                "archive_url": _raw_arch,
                "entry_script": str(g_sub.get("entry_script", "")).strip(),
                "description": str(g_sub.get("description") or g_sub.get("tagline") or g_sub.get("summary") or "").strip(),
                "status": str(g_sub.get("status", "Live")).strip(),
                "is_web": bool(g_sub.get("is_web", not _raw_arch)),
                "supports_save_sync": bool(g_sub.get("supports_save_sync", True)),
                "supports_friends_bridge": bool(g_sub.get("supports_friends_bridge", True)),
                "meta": list(g_sub.get("meta", [])) if isinstance(g_sub.get("meta"), list) else [],
                "source": str(g_sub.get("source", "hub")).strip(),
                "price_cents": _price_cents,
                "currency": str(g_sub.get("currency", "USD")).strip().upper(),
                "thumb": _raw_thumb,
                "logo": _raw_logo,
                "version": str(g_sub.get("version", "")).strip(),
                "screenshots": list(g_sub.get("screenshots", [])) if isinstance(g_sub.get("screenshots"), list) else [],
            })
            added += 1
        return added

    def _scrape_html_catalog(h_base: str, html_txt: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        # 1) Embedded JSON script tags
        for m_js in re.finditer(r'<script[^>]*type=["\']application/json["\'][^>]*>(.*?)</script>', html_txt, re.I | re.S):
            try:
                gl = _extract_games_list(json.loads(m_js.group(1).strip()))
                if gl:
                    return gl
            except Exception:
                pass
        # 1b) Inline JS arrays like `const games = [...]` or `window.__CATALOG__ = [...]`
        for m_arr in re.finditer(r'(?:games|listings|catalog|store|apps|products|items)\s*[:=]\s*(\[\s*\{[\s\S]{10,40000}?\}\s*\])', html_txt, re.I):
            _raw_arr = m_arr.group(1)
            try:
                gl = _extract_games_list(json.loads(_raw_arr))
                if gl:
                    return gl
            except Exception:
                pass
        # 2) Game / download anchor tags
        _skip_labels = {"home", "shop", "store", "login", "sign in", "signup", "register", "account", "cart", "checkout", "about", "contact", "faq", "help", "settings", "privacy", "terms", "back", "download"}
        seen_href: set[str] = set()
        for m_a in re.finditer(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html_txt, re.I | re.S):
            href = m_a.group(1).strip()
            if not href or href.startswith(("#", "javascript:", "mailto:")):
                continue
            low_h = href.lower()
            is_dl = any(ext in low_h for ext in (".zip", ".tar.gz", ".tgz", ".exe", ".7z"))
            is_game_link = is_dl or any(seg in low_h for seg in ("/game", "/games/", "/play/", "/download/", "/downloads/", "/app/", ".itch.io/"))
            if not is_game_link:
                continue
            abs_h = _abs_hub_url(h_base, href)
            if abs_h in seen_href:
                continue
            seen_href.add(abs_h)
            inner = re.sub(r"<[^>]+>", " ", m_a.group(2))
            label = re.sub(r"\s+", " ", inner).strip()
            if not label or label.lower() in _skip_labels or len(label) < 2:
                stem = href.rstrip("/").split("/")[-1]
                for ext in (".tar.gz", ".tgz", ".zip", ".exe", ".7z"):
                    if stem.lower().endswith(ext):
                        stem = stem[:-len(ext)]
                label = stem.replace("-", " ").replace("_", " ").strip()
            if not label or label.lower() in _skip_labels:
                continue
            out.append({
                "id": _slugify(label),
                "title": label,
                "url": "" if is_dl else abs_h,
                "archive_url": abs_h if is_dl else "",
                "is_web": not is_dl,
                "description": f"Hosted on {h_base}",
                "status": "Available",
            })
        return out

    def _pull_catalog_from_hub(h_base: str) -> bool:
        h_base = h_base.strip().rstrip("/")
        if not h_base:
            return False
        _eps = (
            "/catalog.json",
            "/api/shop/catalog",
            "/api/store/catalog",
            "/api/games",
            "/api/store/games",
            "/api/catalog",
            "/api/listings",
            "/games.json",
            "/store.json",
            "/shop.json",
            "/listings.json",
        )
        for _ep in _eps:
            try:
                raw_cat = _http_get(f"{h_base}{_ep}", timeout=4)
                txt = raw_cat.decode("utf-8", errors="replace").strip()
                if not txt or txt.startswith("<"):
                    continue
                cj = json.loads(txt)
                games_list = _extract_games_list(cj)
                added = _add_catalog_entries(h_base, games_list)
                if added > 0:
                    _log_shop_sync(f"OK {h_base}{_ep} -> added {added} game(s)")
                    return True
            except Exception as _exc:
                _code = f" HTTP {getattr(_exc, 'code', '')}" if getattr(_exc, 'code', None) else ""
                _log_shop_sync(f"MISS {h_base}{_ep}: {type(_exc).__name__}{_code}")
                continue
        # Fallback: parse HTML listings from homepage if no JSON endpoint returned games
        try:
            raw_html = _http_get(f"{h_base}/", timeout=5)
            html_txt = raw_html.decode("utf-8", errors="replace")
            scraped = _scrape_html_catalog(h_base, html_txt)
            added = _add_catalog_entries(h_base, scraped)
            if added > 0:
                _log_shop_sync(f"OK HTML {h_base}/ -> added {added} game(s)")
                return True
            _log_shop_sync(f"EMPTY HTML {h_base}/ (len={len(html_txt)})")
            try:
                _ld = BASE_DIR / "logs"
                _ld.mkdir(parents=True, exist_ok=True)
                _no_b64 = re.sub(r"data:image/[^;]+;base64,[A-Za-z0-9+/=]{80,}", "data:image/...(stripped)", html_txt)
                _fetches = re.findall(r"""fetch\(\s*["']([^"']+)["']""", _no_b64)[:12]
                _sample = _no_b64[:4000]
                (_ld / "shop_html_sample.txt").write_text(
                    f"URL: {h_base}/\nLEN: {len(html_txt)}\nFETCH_URLS: {_fetches}\n\n{_sample}\n",
                    encoding="utf-8",
                )
            except Exception:
                pass
        except Exception as _exc:
            _log_shop_sync(f"FAIL HTML {h_base}/: {type(_exc).__name__}: {_exc}")
        return False

    for _ph in _primary_hubs:
        if _pull_catalog_from_hub(_ph):
            break

    for item in raw_registry:
        h_url = str(item.get("hub_url", "")).strip().rstrip("/")
        # Only add items that have an actual play/archive URL; catalog-only hubs stay invisible.
        if item.get("url") or item.get("archive_url"):
            registry.append(item)
        if h_url and h_url not in _primary_hubs:
            _pull_catalog_from_hub(h_url)
    storefront: list[dict[str, Any]] = []
    for base_item in registry:
        entry = dict(base_item)
        src_kind = str(entry.get("source", "hub")).strip()
        entry["source"] = src_kind
        hub_url = str(entry.get("hub_url", "")).strip().rstrip("/")
        slug_id = _slugify(entry["id"])
        if src_kind == "itch_single" and entry.get("url"):
            try:
                page_html = _http_get(str(entry["url"]), timeout=5).decode("utf-8", errors="replace")
                m_og = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', page_html, re.IGNORECASE)
                if m_og:
                    og_url = m_og.group(1).strip()
                    if og_url.startswith("http"):
                        tpath = SHOP_IMG_DIR / f"hub_{slug_id}.png"
                        try:
                            if _download_asset_if_changed(og_url, tpath, timeout=6):
                                entry["_thumb_updated"] = True
                            if tpath.exists():
                                entry["thumb"] = str(tpath)
                        except Exception:
                            pass
            except Exception:
                pass
        if entry.get("logo") and str(entry["logo"]).startswith(("http://", "https://")):
            lpath = SHOP_IMG_DIR / f"logo_{slug_id}.png"
            try:
                if _download_asset_if_changed(str(entry["logo"]).strip(), lpath, timeout=6):
                    entry["_logo_updated"] = True
                if lpath.exists():
                    entry["logo"] = str(lpath)
            except Exception:
                pass
        if hub_url:
            try:
                raw_g = _http_get(f"{hub_url}/game.json", timeout=5)
                gj = json.loads(raw_g.decode("utf-8", errors="replace"))
                if isinstance(gj, dict):
                    if gj.get("title"):
                        entry["title"] = str(gj["title"]).strip()
                    if gj.get("tagline"):
                        entry["description"] = str(gj["tagline"]).strip()
                    if gj.get("playUrl"):
                        entry["url"] = str(gj["playUrl"]).strip()
                    if gj.get("status"):
                        entry["status"] = str(gj["status"]).strip()
                    if gj.get("version"):
                        entry["version"] = str(gj["version"]).strip()
                    if isinstance(gj.get("meta"), list):
                        entry["meta"] = [str(x) for x in gj["meta"][:4]]
                    if gj.get("downloadUrl"):
                        entry["download_url"] = str(gj["downloadUrl"]).strip()
                    if gj.get("thumbnail"):
                        tu = str(gj["thumbnail"]).strip()
                        if tu.startswith("http"):
                            tpath = SHOP_IMG_DIR / f"hub_{slug_id}.png"
                            try:
                                if _download_asset_if_changed(tu, tpath, timeout=6):
                                    entry["_thumb_updated"] = True
                                if tpath.exists():
                                    entry["thumb"] = str(tpath)
                            except Exception:
                                pass
                    if gj.get("logo"):
                        lu = str(gj["logo"]).strip()
                        if lu.startswith("http"):
                            lpath = SHOP_IMG_DIR / f"logo_{slug_id}.png"
                            try:
                                if _download_asset_if_changed(lu, lpath, timeout=6):
                                    entry["_logo_updated"] = True
                                if lpath.exists():
                                    entry["logo"] = str(lpath)
                            except Exception:
                                pass
                    if isinstance(gj.get("screenshots"), list):
                        local_ss: list[str] = []
                        for s_idx, s_raw in enumerate(gj["screenshots"][:4]):
                            su = str(s_raw).strip()
                            if su.startswith(("http://", "https://")):
                                spath = SHOP_IMG_DIR / f"ss_{slug_id}_{s_idx}.png"
                                try:
                                    if _download_asset_if_changed(su, spath, timeout=6):
                                        entry["_ss_updated"] = True
                                    if spath.exists():
                                        local_ss.append(str(spath))
                                except Exception:
                                    pass
                            elif su:
                                local_ss.append(su)
                        if local_ss:
                            entry["screenshots"] = local_ss
            except Exception:
                pass
            try:
                raw_u = _http_get(f"{hub_url}/updates.json", timeout=4)
                uj = json.loads(raw_u.decode("utf-8", errors="replace"))
                if isinstance(uj, dict) and isinstance(uj.get("updates"), list):
                    entry["latest_update"] = uj["updates"][0] if uj["updates"] else None
            except Exception:
                pass
        entry["thumb"] = _ensure_hub_thumbnail(entry)
        storefront.append(entry)
    save_json(STOREFRONT_FILE, storefront)
    return storefront


def sync_itch_storefront(itch_user: str, itch_api_key: str) -> list[dict[str, Any]]:
    games: list[dict[str, Any]] = []
    if itch_api_key.strip():
        raw = _http_get(f"https://itch.io/api/1/{itch_api_key.strip()}/my-games")
        payload = json.loads(raw.decode("utf-8"))
        if "errors" in payload:
            raise RuntimeError(str(payload["errors"]))
        for g in payload.get("games", []):
            games.append({
                "itch_id": g.get("id"),
                "title": g.get("title", "Untitled"),
                "url": g.get("url", ""),
                "cover_url": g.get("cover_url") or g.get("still_cover_url") or "",
                "is_web": g.get("type") == "html",
            })
    elif itch_user.strip():
        user = itch_user.strip().lstrip("@")
        html_text = _http_get(f"https://{user}.itch.io/").decode("utf-8", errors="replace")
        parser = _ItchProfileParser()
        parser.feed(html_text)
        games = parser.games
        if not games:
            rss_raw = _http_get(f"https://itch.io/games/newest/by-{user}.xml")
            root = ET.fromstring(rss_raw)
            for item in root.findall("./channel/item"):
                desc = item.findtext("description") or ""
                img_match = re.search(r'<img[^>]+src="([^"]+)"', desc)
                games.append({
                    "itch_id": None,
                    "title": (item.findtext("title") or "Untitled").strip(),
                    "url": (item.findtext("link") or "").strip(),
                    "cover_url": img_match.group(1) if img_match else "",
                    "is_web": False,
                })
    else:
        return load_json(STOREFRONT_FILE, [])

    storefront: list[dict[str, Any]] = []
    for idx, g in enumerate(games, start=1001):
        cover_url = g.get("cover_url", "")
        local_rel = ""
        if cover_url:
            ext = Path(urllib.parse.urlparse(cover_url).path).suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                ext = ".png"
            dest = SHOP_IMG_DIR / f"{idx}_{_slugify(g['title'])}{ext}"
            try:
                dest.write_bytes(_http_get(cover_url))
                local_rel = f"testshop_directory/images/{dest.name}"
            except (urllib.error.URLError, OSError):
                local_rel = cover_url

        entry: dict[str, Any] = {
            "id": idx,
            "title": g["title"],
            "thumb": local_rel or cover_url,
            "url": g.get("url", ""),
            "is_web": bool(g.get("is_web", False)),
        }
        if g.get("itch_id") is not None:
            entry["itch_id"] = g["itch_id"]
        storefront.append(entry)

    save_json(STOREFRONT_FILE, storefront)
    return storefront


def find_executable_in_dir(folder: Path) -> Path | None:
    """Locate the main runnable game executable or Python entry script in a folder."""
    if not folder.exists():
        return None

    skip_names = {"unitycrashhandler64.exe", "unitycrashhandler32.exe", "unins000.exe"}
    system = platform.system()
    candidates: list[Path] = []

    for p in folder.rglob("*"):
        if not p.is_file():
            continue
        lname = p.name.lower()
        if lname in skip_names:
            continue
        if system == "Windows" and p.suffix.lower() == ".exe":
            candidates.append(p)
        elif system == "Darwin" and ".app/" in str(p):
            continue
        elif p.suffix.lower() in {".appimage", ".x86_64", ".py"}:
            candidates.append(p)
        elif system != "Windows" and os.access(p, os.X_OK) and p.suffix == "":
            candidates.append(p)

    if not candidates:
        return None
    # Prefer shallowest path, then largest binary
    candidates.sort(key=lambda c: (len(c.parts), -c.stat().st_size))
    return candidates[0]


def find_local_web_entry(folder: Path) -> Path | None:
    """Locate a downloaded HTML5 game's index.html inside games/<slug>/."""
    if not folder.exists():
        return None
    hits = [p for p in folder.rglob("index.html") if p.is_file()]
    if not hits:
        return None
    hits.sort(key=lambda c: len(c.parts))
    return hits[0]


def _fetch_keyless_itch_download_url(game_url: str) -> tuple[str, str]:
    """
    Negotiate a direct signed CDN download URL for a free itch.io game page
    without an API key by extracting csrf_token + the latest data-upload_id
    and POSTing to <game_url>/file/<upload_id>?source=game_page.
    Returns (signed_url, suggested_filename).
    """
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", USER_AGENT)]

    with opener.open(game_url, timeout=20) as resp:
        page_html = resp.read().decode("utf-8", errors="replace")

    # 1. Extract upload IDs (itch.io lists newest uploads first)
    upload_ids = re.findall(r'data-upload_id="(\d+)"', page_html)
    if not upload_ids:
        return "", ""

    # Prefer Windows upload if on Windows and multiple builds exist
    chosen_id = upload_ids[0]
    if platform.system() == "Windows" and len(upload_ids) > 1:
        win_match = re.search(
            r'data-upload_id="(\d+)"[^>]*>.*?icon-windows8',
            page_html,
            re.DOTALL | re.IGNORECASE,
        )
        if win_match:
            chosen_id = win_match.group(1)

    # 2. Extract CSRF token
    csrf = ""
    m_csrf = re.search(r'<meta[^>]+name="csrf_token"[^>]+value="([^"]+)"', page_html)
    if not m_csrf:
        m_csrf = re.search(r'<meta[^>]+value="([^"]+)"[^>]+name="csrf_token"', page_html)
    if not m_csrf:
        m_csrf = re.search(r'name="csrf_token"[^>]+value="([^"]+)"', page_html)
    if m_csrf:
        csrf = html.unescape(m_csrf.group(1))

    # 3. POST to /file/<upload_id>?source=game_page
    post_url = game_url.rstrip("/") + f"/file/{chosen_id}?source=game_page"
    body = urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8") if csrf else b""
    req = urllib.request.Request(
        post_url,
        data=body,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": game_url,
            "Origin": "https://" + urllib.parse.urlparse(game_url).netloc,
            "X-Requested-With": "XMLHttpRequest",
        },
        method="POST",
    )
    with opener.open(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("url", ""), ""


def download_and_extract_itch_game(
    item: dict[str, Any],
    api_key: str,
    progress_cb: Callable[[str], None],
    raw_progress_cb: Callable[[int, int, str], None] | None = None,
) -> tuple[str, bool]:
    """
    Download the latest game build into games/<slug>/, auto-extract .zip archives,
    and return (exe_path_str, is_web).
    """
    slug = _slugify(item.get("title", "game"))
    dest_dir = GAMES_DIR / slug
    dest_dir.mkdir(parents=True, exist_ok=True)

    existing_exe = find_executable_in_dir(dest_dir)
    if existing_exe:
        return str(existing_exe), False

    itch_id = item.get("itch_id")
    download_url = str(item.get("download_url") or item.get("archive_url") or "").strip()
    filename = f"{slug}.zip"

    # 1. Try official itch.io API if an API key is configured
    if not download_url and api_key.strip() and itch_id:
        try:
            raw = _http_get(f"https://itch.io/api/1/{api_key.strip()}/game/{itch_id}/uploads")
            uploads = json.loads(raw.decode("utf-8")).get("uploads", [])
            if uploads:
                chosen = uploads[0]
                filename = chosen.get("filename") or filename
                dl_meta = json.loads(
                    _http_get(f"https://itch.io/api/1/{api_key.strip()}/upload/{chosen['id']}/download").decode("utf-8")
                )
                download_url = dl_meta.get("url", "")
        except Exception:
            download_url = ""

    # 2. Keyless direct HTTP negotiation from the public itch.io game page
    if not download_url and item.get("url"):
        try:
            progress_cb(f"Fetching download for {item['title']}...")
            download_url, suggested = _fetch_keyless_itch_download_url(item["url"])
            if suggested:
                filename = suggested
        except Exception:
            download_url = ""

    # 3. If still no downloadable file, treat as web-only HTML5 game
    if not download_url:
        return "", True

    # 4. Stream download to games/<slug>/<filename> (using Content-Disposition if present)
    req = urllib.request.Request(download_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp:
        cd = resp.headers.get("Content-Disposition", "")
        m_fn = re.search(r'filename="?([^";]+)"?', cd)
        if m_fn:
            filename = Path(m_fn.group(1)).name
        else:
            url_name = Path(urllib.parse.urlparse(resp.geturl()).path).name
            if url_name and "." in url_name:
                filename = url_name

        archive_path = dest_dir / filename
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        with archive_path.open("wb") as out_f:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_f.write(chunk)
                downloaded += len(chunk)
                if raw_progress_cb is not None:
                    try:
                        raw_progress_cb(downloaded, total, "downloading")
                    except Exception:
                        pass
                if total > 0:
                    pct = int(downloaded * 100 / total)
                    progress_cb(f"Downloading {item['title']}... {pct}%")
                else:
                    mb = downloaded / (1024 * 1024)
                    progress_cb(f"Downloading {item['title']}... {mb:.1f} MB")

    # 5. Auto-extract .zip / .tar.gz / .tgz / .tar archives
    _aname = archive_path.name.lower()
    if _aname.endswith(".zip"):
        if raw_progress_cb is not None:
            try:
                raw_progress_cb(downloaded, max(total, downloaded), "extracting")
            except Exception:
                pass
        progress_cb(f"Extracting {item['title']}...")
        with zipfile.ZipFile(archive_path, "r") as zf:
            zf.extractall(dest_dir)
        archive_path.unlink(missing_ok=True)
    elif _aname.endswith((".tar.gz", ".tgz", ".tar")):
        if raw_progress_cb is not None:
            try:
                raw_progress_cb(downloaded, max(total, downloaded), "extracting")
            except Exception:
                pass
        progress_cb(f"Extracting {item['title']}...")
        import tarfile
        with tarfile.open(archive_path, "r:*") as tf:
            tf.extractall(dest_dir)
        archive_path.unlink(missing_ok=True)

    exe = None
    _entry = str(item.get("entry_script", "") or "").strip()
    if _entry:
        _direct = dest_dir / _entry
        if _direct.is_file():
            exe = _direct
        else:
            _hits = [h for h in dest_dir.rglob(Path(_entry).name) if h.is_file()]
            if _hits:
                _hits.sort(key=lambda c: len(c.parts))
                exe = _hits[0]
    if exe is None:
        exe = find_executable_in_dir(dest_dir)
    return (str(exe) if exe else ""), False


# ---------------------------------------------------------------------------
# UI Button Sprite
# ---------------------------------------------------------------------------
_SFX_HOOK: Any = None


class AnimatedButton:
    def __init__(self, image: pygame.Surface, x: float, y: float) -> None:
        self.base_image = image
        self.x = x
        self.y = y
        self.scale = 1.0
        self.scale_tween: Tween | None = None
        self.hovered = False
        self.pressed = False

    @property
    def rect(self) -> pygame.Rect:
        w = int(self.base_image.get_width() * self.scale)
        h = int(self.base_image.get_height() * self.scale)
        cx = self.x + self.base_image.get_width() / 2
        cy = self.y + self.base_image.get_height() / 2
        return pygame.Rect(int(cx - w / 2), int(cy - h / 2), w, h)

    def tween_scale(self, target: float, duration: float = 0.2, easing: str = "easeOutCubic") -> None:
        self.scale_tween = Tween(self.scale, target, duration, easing)

    def update(self, dt: float, mouse_pos: tuple[int, int], ctrl_hover: bool = False) -> None:
        if self.scale_tween:
            self.scale = self.scale_tween.update(dt)
            if self.scale_tween.finished:
                self.scale_tween = None
        now_hover = self.rect.collidepoint(mouse_pos) or ctrl_hover
        if now_hover and not self.hovered:
            self.tween_scale(0.88, 0.18, "easeOutCubic")
        elif not now_hover and self.hovered:
            self.tween_scale(1.0, 0.18, "easeOutCubic")
        self.hovered = now_hover

    def handle_event(self, event: pygame.event.Event, mouse_pos: tuple[int, int]) -> bool:
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            if self.rect.collidepoint(mouse_pos):
                self.pressed = True
                self.tween_scale(0.72, 0.12, "easeOutCubic")
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            was_pressed = self.pressed
            self.pressed = False
            if was_pressed and self.rect.collidepoint(mouse_pos):
                self.tween_scale(1.0, 0.2, "easeOutCubic")
                if _SFX_HOOK is not None:
                    _SFX_HOOK("press")
                return True
            elif was_pressed:
                self.tween_scale(1.0, 0.2, "easeOutCubic")
        return False

    def draw(self, surface: pygame.Surface) -> None:
        w = max(1, int(self.base_image.get_width() * self.scale))
        h = max(1, int(self.base_image.get_height() * self.scale))
        img = pygame.transform.smoothscale(self.base_image, (w, h))
        r = img.get_rect(center=(
            int(self.x + self.base_image.get_width() / 2),
            int(self.y + self.base_image.get_height() / 2),
        ))
        surface.blit(img, r)


# ---------------------------------------------------------------------------
# Asset Loader
# ---------------------------------------------------------------------------
class StyledFont:
    """Console font renderer applying a colored outline and colored drop shadow to all text."""

    def __init__(self, base_font: pygame.font.Font) -> None:
        self.base_font = base_font
        self._cache: dict[tuple[str, tuple[int, ...], tuple[int, ...], tuple[int, ...]], pygame.Surface] = {}

    def get_height(self) -> int:
        return self.base_font.get_height()

    def size(self, text: str) -> tuple[int, int]:
        w, h = self.base_font.size(text)
        return (w + 4, h + 4)

    def render(
        self,
        text: str,
        antialias: bool,
        color: tuple[int, ...],
        outline_color: tuple[int, ...] = (10, 34, 78),
        shadow_color: tuple[int, ...] = (0, 125, 210),
    ) -> pygame.Surface:
        txt = str(text)
        c_key = (txt, tuple(color[:3]), tuple(outline_color[:3]), tuple(shadow_color[:3]))
        cached = self._cache.get(c_key)
        if cached is not None:
            return cached

        if not txt:
            surf = pygame.Surface((2, max(2, self.base_font.get_height() + 4)), pygame.SRCALPHA)
            return surf

        fg = self.base_font.render(txt, antialias, color)
        ol = self.base_font.render(txt, antialias, outline_color)
        sh = self.base_font.render(txt, antialias, shadow_color)

        w, h = fg.get_size()
        surf = pygame.Surface((w + 4, h + 4), pygame.SRCALPHA)

        # Colored drop shadow (offset +2, +2)
        surf.blit(sh, (3, 3))
        # Colored 1px outline around glyphs
        for ox, oy in ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)):
            surf.blit(ol, (1 + ox, 1 + oy))
        # Crisp foreground text
        surf.blit(fg, (1, 1))

        if len(self._cache) >= 512:
            self._cache.clear()
        self._cache[c_key] = surf
        return surf


class Assets:
    def __init__(self) -> None:
        self.theme: str = "classic"
        self.images: dict[str, pygame.Surface] = {}
        self.fonts: dict[tuple[str, int], StyledFont] = {}
        self._thumb_cache: dict[str, pygame.Surface] = {}
        self._theme_bg_cache: pygame.Surface | None = None

    def set_theme(self, theme: str) -> None:
        t = theme if theme in ("classic", "dark", "bright", "sleek", "stylish", "emptiness", "sunset", "mint", "arcade", "dark_silver", "water", "digital", "lime_pulse", "bubblegum", "sunbeam", "lavender", "peach_sorbet", "sky_pop", "forteresso", "ungaland") else "classic"
        if t != self.theme:
            self.theme = t
            self.images.clear()
            self._theme_bg_cache = None

    def img(self, filename: str) -> pygame.Surface:
        if filename not in self.images:
            path = ASSETS_DIR / filename
            if self.theme != "classic":
                tp = ASSETS_DIR / "themes" / self.theme / filename
                if tp.exists():
                    path = tp
            if path.exists():
                self.images[filename] = pygame.image.load(str(path)).convert_alpha()
            else:
                surf = pygame.Surface((64, 64), pygame.SRCALPHA)
                surf.fill((80, 80, 100, 255))
                self.images[filename] = surf
        return self.images[filename]

    def theme_bg(self) -> pygame.Surface | None:
        if self._theme_bg_cache is not None:
            return self._theme_bg_cache
        if self.theme != "classic":
            p = ASSETS_DIR / "themes" / self.theme / "ThemeBg.png"
            if p.exists():
                try:
                    raw = pygame.image.load(str(p))
                    if raw.get_size() != (NATIVE_W, NATIVE_H):
                        raw = pygame.transform.smoothscale(raw, (NATIVE_W, NATIVE_H))
                    self._theme_bg_cache = raw.convert()
                    return self._theme_bg_cache
                except Exception:
                    pass
        return None

    def font(self, filename: str, size: int) -> StyledFont:
        # Unify all UI text on the bold X-brand console display font
        preferred = "FOT-KokinEdo Std EB.otf"
        key = (preferred, size)
        if key not in self.fonts:
            path = ASSETS_DIR / preferred
            if not path.exists():
                path = ASSETS_DIR / filename
            if path.exists():
                base = pygame.font.Font(str(path), size)
            else:
                base = pygame.font.SysFont("impact", size)
            self.fonts[key] = StyledFont(base)
        return self.fonts[key]

    def load_thumb(self, thumb_ref: str, size: tuple[int, int]) -> pygame.Surface:
        cache_key = f"{thumb_ref}|{size[0]}x{size[1]}"
        if cache_key in self._thumb_cache:
            return self._thumb_cache[cache_key]

        surf: pygame.Surface | None = None
        if thumb_ref:
            candidate = Path(thumb_ref)
            if not candidate.is_absolute():
                candidate = BASE_DIR / thumb_ref
            if candidate.exists():
                try:
                    surf = pygame.image.load(str(candidate)).convert_alpha()
                except pygame.error:
                    surf = None
            elif not str(thumb_ref).startswith(("http://", "https://")):
                alt = SHOP_IMG_DIR / candidate.name
                if alt.exists():
                    try:
                        surf = pygame.image.load(str(alt)).convert_alpha()
                    except pygame.error:
                        surf = None

        if surf is None:
            # Never permanently cache the placeholder when a real thumbnail may finish downloading
            surf = self.img("ThumbnailShopGame.png")
            return pygame.transform.smoothscale(surf, size)

        scaled = pygame.transform.smoothscale(surf, size)
        self._thumb_cache[cache_key] = scaled
        return scaled

    def invalidate_thumb_cache(self, path_ref: str) -> None:
        if not path_ref:
            return
        name = Path(path_ref).name
        stale = [k for k in self._thumb_cache if path_ref in k or (name and name in k)]
        for k in stale:
            self._thumb_cache.pop(k, None)

    def load_logo(self, logo_ref: str, max_size: tuple[int, int]) -> pygame.Surface | None:
        if not logo_ref:
            return None
        cache_key = f"__logo__|{logo_ref}|{max_size[0]}x{max_size[1]}"
        if cache_key in self._thumb_cache:
            return self._thumb_cache[cache_key]
        candidate = Path(logo_ref)
        if not candidate.is_absolute():
            candidate = BASE_DIR / logo_ref
        if not candidate.exists():
            alt = SHOP_IMG_DIR / candidate.name
            candidate = alt if alt.exists() else candidate
        if not candidate.exists():
            return None
        try:
            raw = pygame.image.load(str(candidate)).convert_alpha()
            rw, rh = raw.get_size()
            if rw <= 0 or rh <= 0:
                return None
            scale = min(max_size[0] / float(rw), max_size[1] / float(rh))
            scaled = pygame.transform.smoothscale(raw, (max(1, int(rw * scale)), max(1, int(rh * scale))))
            self._thumb_cache[cache_key] = scaled
            return scaled
        except Exception:
            return None

    def load_game_icon(self, game: dict[str, Any], size: tuple[int, int]) -> pygame.Surface:
        """Return square game icon using the transparent logo on a sleek dark backing when available."""
        logo_ref = str(game.get("logo", "")).strip()
        if not logo_ref:
            gid = _slugify(str(game.get("id") or game.get("title") or ""))
            auto_logo = SHOP_IMG_DIR / f"logo_{gid}.png"
            if auto_logo.exists():
                logo_ref = str(auto_logo)
        if logo_ref:
            cache_key = f"__icon_logo__|{logo_ref}|{size[0]}x{size[1]}"
            if cache_key in self._thumb_cache:
                return self._thumb_cache[cache_key]
            pad_w = max(8, int(size[0] * 0.90))
            pad_h = max(8, int(size[1] * 0.86))
            logo_s = self.load_logo(logo_ref, (pad_w, pad_h))
            if logo_s is not None:
                icon = pygame.Surface(size, pygame.SRCALPHA)
                pygame.draw.rect(icon, (14, 18, 28, 255), icon.get_rect(), border_radius=max(6, size[0] // 10))
                pygame.draw.rect(icon, (76, 98, 138, 160), icon.get_rect(), 2, border_radius=max(6, size[0] // 10))
                icon.blit(logo_s, logo_s.get_rect(center=(size[0] // 2, size[1] // 2)))
                self._thumb_cache[cache_key] = icon
                return icon
        return self.load_thumb(str(game.get("thumb", "")), size)




# ---------------------------------------------------------------------------
# 3D Game Icon Renderer (loads assets/game3Dicon.glb)
# ---------------------------------------------------------------------------
class Icon3DModel:
    """Real-time software 3D renderer for game3Dicon.glb with per-game thumbnail."""

    def __init__(self, glb_path: Path) -> None:
        self.border_tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = []
        self.loaded = False
        if not glb_path.exists():
            return
        try:
            data = glb_path.read_bytes()
            c0_len, _ = struct.unpack_from("<II", data, 12)
            gltf = json.loads(data[20 : 20 + c0_len].decode("utf-8"))
            c1_off = 20 + c0_len
            c1_len, _ = struct.unpack_from("<II", data, c1_off)
            bin_data = data[c1_off + 8 : c1_off + 8 + c1_len]

            prim = gltf["meshes"][0]["primitives"][0]  # Border mesh
            pos_acc = gltf["accessors"][prim["attributes"]["POSITION"]]
            pos_bv = gltf["bufferViews"][pos_acc["bufferView"]]
            pos_off = pos_bv.get("byteOffset", 0) + pos_acc.get("byteOffset", 0)
            verts_raw = [struct.unpack_from("<3f", bin_data, pos_off + i * 12) for i in range(pos_acc["count"])]
            # Stand upright (rotate -90 deg around X: (x, y, z) -> (x, -z, y - 0.12))
            verts = [(x, -z, y - 0.12) for (x, y, z) in verts_raw]

            idx_acc = gltf["accessors"][prim["indices"]]
            idx_bv = gltf["bufferViews"][idx_acc["bufferView"]]
            idx_off = idx_bv.get("byteOffset", 0) + idx_acc.get("byteOffset", 0)
            fmt = "<H" if idx_acc["componentType"] == 5123 else "<I"
            step = 2 if idx_acc["componentType"] == 5123 else 4
            indices = [struct.unpack_from(fmt, bin_data, idx_off + i * step)[0] for i in range(idx_acc["count"])]

            for i in range(0, len(indices), 3):
                v0, v1, v2 = verts[indices[i]], verts[indices[i + 1]], verts[indices[i + 2]]
                ux, uy, uz = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
                vx, vy, vz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
                nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
                nlen = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
                self.border_tris.append((v0, v1, v2, (nx / nlen, ny / nlen, nz / nlen)))
            self.loaded = True
        except Exception:
            self.loaded = False

    def render(
        self,
        thumb: pygame.Surface,
        size: int = 128,
        angle_y_deg: float = 0.0,
        tilt_x_deg: float = 0.0,
        scale: float = 1.0,
        alpha: int = 255,
    ) -> pygame.Surface:
        surf = pygame.Surface((size, size), pygame.SRCALPHA)
        if scale <= 0.02:
            return surf

        ay = math.radians(angle_y_deg)
        ax = math.radians(tilt_x_deg)
        cy, sy = math.cos(ay), math.sin(ay)
        cx, sx = math.cos(ax), math.sin(ax)
        half = size * 0.5
        focal = size * 1.95 * scale

        def project(px: float, py: float, pz: float) -> tuple[float, float, float]:
            rx = px * cy + pz * sy
            rz = -px * sy + pz * cy
            ry = py * cx - rz * sx
            rz2 = py * sx + rz * cx
            dist = 4.2 + rz2
            f = focal / max(0.5, dist)
            return half + rx * f, half - ry * f, dist

        # 1. Render metallic 3D Border mesh FIRST
        if self.loaded:
            draw_list = []
            lx, ly, lz = -0.35, 0.55, -0.75
            for v0, v1, v2, (nx, ny, nz) in self.border_tris:
                rnx = nx * cy + nz * sy
                rnz = -nx * sy + nz * cy
                rny = ny * cx - rnz * sx
                rnz2 = ny * sx + rnz * cx
                if rnz2 > 0.25:
                    continue
                p0 = project(*v0)
                p1 = project(*v1)
                p2 = project(*v2)
                avg_z = (p0[2] + p1[2] + p2[2]) / 3.0
                shade = max(0.28, min(1.0, 0.45 + 0.55 * (rnx * lx + rny * ly + rnz2 * lz)))
                col = (int(95 * shade), int(125 * shade), int(175 * shade))
                draw_list.append((avg_z, [(p0[0], p0[1]), (p1[0], p1[1]), (p2[0], p2[1])], col))

            draw_list.sort(key=lambda item: item[0], reverse=True)
            for _, pts, col in draw_list:
                pygame.draw.polygon(surf, col, pts)

        # 2. Map the game thumbnail onto the front-facing ImageGame face (in front of Border)
        # Front face normal (0, 0, -1) rotated by Y then X -> z component is -cy * cx
        if (-cy * cx) < -0.05:
            z_face = -0.13
            tl = project(-0.80, 0.80, z_face)
            tr = project(0.80, 0.80, z_face)
            bl = project(-0.80, -0.80, z_face)
            br = project(0.80, -0.80, z_face)

            tw, th = thumb.get_size()
            strips = 12
            for s in range(strips):
                u0 = s / strips
                u1 = (s + 1) / strips
                x_left = tl[0] + (tr[0] - tl[0]) * u0
                x_right = tl[0] + (tr[0] - tl[0]) * u1
                y_top = tl[1] + (tr[1] - tl[1]) * u0
                y_bot = bl[1] + (br[1] - bl[1]) * u0

                strip_w = max(1, int(math.ceil(abs(x_right - x_left))))
                strip_h = max(1, int(abs(y_bot - y_top)))
                src_x = min(tw - 1, int(u0 * tw))
                src_w = max(1, min(tw - src_x, int(math.ceil((u1 - u0) * tw))))
                sub = thumb.subsurface(pygame.Rect(src_x, 0, src_w, th))
                scaled_strip = pygame.transform.smoothscale(sub, (strip_w, strip_h))
                surf.blit(scaled_strip, (int(min(x_left, x_right)), int(min(y_top, y_bot))))

        if alpha < 255:
            surf.set_alpha(alpha)
        return surf


# ---------------------------------------------------------------------------
# Main FlipX Application
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# External Controller Auto-Detection, Mapping & Virtual Keyboard
# ---------------------------------------------------------------------------
CONTROLLER_ACTIONS: list[tuple[str, str]] = [
    ("confirm", "Confirm / Select (A)"),
    ("back", "Back / Cancel (B)"),
    ("action_x", "Shop / Secondary (X)"),
    ("action_y", "Friends / Alt (Y)"),
    ("dock_toggle", "Bottom Dock (LB/L1)"),
    ("account", "Account Menu (RB/R1)"),
    ("layout_switch", "Switch Layout (LB/L1/L)"),
    ("controller_menu", "Controller Setup (+)"),
    ("dpad_up", "Navigate Up"),
    ("dpad_down", "Navigate Down"),
    ("dpad_left", "Navigate Left"),
    ("dpad_right", "Navigate Right"),
]


def detect_controller_profile(name: str) -> str:
    n = (name or "").lower()
    if any(k in n for k in ("nintendo", "pro controller", "joy-con", "switch")):
        return "switch_pro"
    if any(k in n for k in ("xbox", "xinput", "x-box")):
        return "xbox"
    if any(k in n for k in ("dualsense", "dualshock", "playstation", "ps4", "ps5", "sony", "wireless controller")):
        return "playstation"
    return "generic"


def profile_display_name(profile: str) -> str:
    return {
        "switch_pro": "Nintendo Switch Pro",
        "xbox": "Xbox Controller",
        "playstation": "PlayStation Controller",
        "generic": "Off-Brand / Generic",
    }.get(profile, "Generic Controller")


def default_bindings_for_profile(profile: str) -> dict[str, dict[str, Any]]:
    base = {
        "dpad_up": {"type": "hat", "hat": 0, "dir": "up"},
        "dpad_down": {"type": "hat", "hat": 0, "dir": "down"},
        "dpad_left": {"type": "hat", "hat": 0, "dir": "left"},
        "dpad_right": {"type": "hat", "hat": 0, "dir": "right"},
    }
    if profile == "switch_pro":
        base.update({
            "confirm": {"type": "button", "index": 1},
            "back": {"type": "button", "index": 0},
            "action_x": {"type": "button", "index": 3},
            "action_y": {"type": "button", "index": 2},
            "dock_toggle": {"type": "button", "index": 4},
            "layout_switch": {"type": "button", "index": 4},
            "account": {"type": "button", "index": 5},
            "controller_menu": {"type": "button", "index": 6},
        })
    elif profile == "playstation":
        base.update({
            "confirm": {"type": "button", "index": 0},
            "back": {"type": "button", "index": 1},
            "action_x": {"type": "button", "index": 2},
            "action_y": {"type": "button", "index": 3},
            "dock_toggle": {"type": "button", "index": 9},
            "layout_switch": {"type": "button", "index": 9},
            "account": {"type": "button", "index": 10},
            "controller_menu": {"type": "button", "index": 6},
        })
    else:
        base.update({
            "confirm": {"type": "button", "index": 0},
            "back": {"type": "button", "index": 1},
            "action_x": {"type": "button", "index": 2},
            "action_y": {"type": "button", "index": 3},
            "dock_toggle": {"type": "button", "index": 4},
            "layout_switch": {"type": "button", "index": 4},
            "account": {"type": "button", "index": 5},
            "controller_menu": {"type": "button", "index": 7},
        })
    return base


def format_binding_label(b: dict[str, Any] | None) -> str:
    if not isinstance(b, dict):
        return "Unassigned"
    btype = b.get("type", "")
    if btype == "button":
        return f"Button {b.get('index', 0)}"
    if btype == "hat":
        return f"Hat {b.get('hat', 0)} {str(b.get('dir', '')).title()}"
    if btype == "axis":
        s = "+" if int(b.get("sign", 1)) > 0 else "-"
        return f"Axis {b.get('axis', 0)} ({s})"
    return "Unassigned"


class ControllerManager:
    def __init__(self) -> None:
        self.joysticks: list[pygame.joystick.Joystick] = []
        self.config: dict[str, Any] = load_json(CONTROLLER_CONFIG_FILE, {})
        if not isinstance(self.config, dict):
            self.config = {}
        self.last_raw_input: str = "None"
        self._stick_cooldown: dict[str, float] = {}
        self.refresh_devices(announce=False)

    def refresh_devices(self, announce: bool = True) -> str:
        self.joysticks.clear()
        for i in range(pygame.joystick.get_count()):
            try:
                js = pygame.joystick.Joystick(i)
                self.joysticks.append(js)
                self._ensure_device_config(js)
            except Exception:
                pass
        if announce and self.joysticks:
            js = self.joysticks[0]
            prof = detect_controller_profile(js.get_name())
            return f"Controller: {js.get_name()[:24]} ({profile_display_name(prof)})"
        return ""

    def active_device(self) -> pygame.joystick.Joystick | None:
        return self.joysticks[0] if self.joysticks else None

    def active_name(self) -> str:
        js = self.active_device()
        return js.get_name() if js else "No Controller Connected"

    def active_profile(self) -> str:
        js = self.active_device()
        if not js:
            return "generic"
        cfg = self.config.get(js.get_name(), {})
        return cfg.get("profile") or detect_controller_profile(js.get_name())

    def _ensure_device_config(self, js: pygame.joystick.Joystick) -> dict[str, Any]:
        name = js.get_name()
        if name not in self.config or not isinstance(self.config[name], dict):
            prof = detect_controller_profile(name)
            self.config[name] = {
                "profile": prof,
                "bindings": default_bindings_for_profile(prof),
            }
            save_json(CONTROLLER_CONFIG_FILE, self.config)
        return self.config[name]

    def get_bindings(self) -> dict[str, dict[str, Any]]:
        js = self.active_device()
        if not js:
            return default_bindings_for_profile("generic")
        cfg = self._ensure_device_config(js)
        defaults = default_bindings_for_profile(cfg.get("profile", "generic"))
        bindings = cfg.setdefault("bindings", dict(defaults))
        changed = False
        for k, v in defaults.items():
            if k not in bindings:
                bindings[k] = v
                changed = True
        if changed:
            save_json(CONTROLLER_CONFIG_FILE, self.config)
        return bindings

    def set_binding(self, action: str, binding: dict[str, Any]) -> str | None:
        js = self.active_device()
        if not js:
            return None
        cfg = self._ensure_device_config(js)
        bindings = cfg["bindings"]
        old_binding = bindings.get(action)
        swapped_with: str | None = None
        for other_act, other_bind in list(bindings.items()):
            if other_act != action and other_bind == binding:
                if old_binding is not None:
                    bindings[other_act] = old_binding
                swapped_with = other_act
                break
        bindings[action] = binding
        save_json(CONTROLLER_CONFIG_FILE, self.config)
        return swapped_with

    def apply_preset(self, profile: str) -> None:
        js = self.active_device()
        if not js:
            return
        self.config[js.get_name()] = {
            "profile": profile,
            "bindings": default_bindings_for_profile(profile),
        }
        save_json(CONTROLLER_CONFIG_FILE, self.config)

    def capture_raw_event(self, ev: pygame.event.Event) -> dict[str, Any] | None:
        if ev.type == pygame.JOYBUTTONDOWN:
            return {"type": "button", "index": int(ev.button)}
        if ev.type == pygame.JOYHATMOTION:
            hx, hy = ev.value
            if hy > 0:
                return {"type": "hat", "hat": int(ev.hat), "dir": "up"}
            if hy < 0:
                return {"type": "hat", "hat": int(ev.hat), "dir": "down"}
            if hx < 0:
                return {"type": "hat", "hat": int(ev.hat), "dir": "left"}
            if hx > 0:
                return {"type": "hat", "hat": int(ev.hat), "dir": "right"}
        if ev.type == pygame.JOYAXISMOTION and abs(ev.value) > 0.72:
            return {"type": "axis", "axis": int(ev.axis), "sign": 1 if ev.value > 0 else -1}
        return None

    def _matches(self, b: dict[str, Any], ev: pygame.event.Event) -> bool:
        btype = b.get("type")
        if btype == "button" and ev.type == pygame.JOYBUTTONDOWN:
            return int(b.get("index", -1)) == int(ev.button)
        if btype == "hat" and ev.type == pygame.JOYHATMOTION and int(b.get("hat", 0)) == int(ev.hat):
            hx, hy = ev.value
            d = b.get("dir")
            return (
                (d == "up" and hy > 0)
                or (d == "down" and hy < 0)
                or (d == "left" and hx < 0)
                or (d == "right" and hx > 0)
            )
        return False

    def poll_actions(self, events: list[pygame.event.Event], dt: float) -> tuple[set[str], str]:
        actions: set[str] = set()
        notice = ""
        for k in list(self._stick_cooldown.keys()):
            self._stick_cooldown[k] = max(0.0, self._stick_cooldown[k] - dt)

        for ev in events:
            if ev.type == pygame.JOYDEVICEADDED:
                notice = self.refresh_devices(announce=True)
            elif ev.type == pygame.JOYDEVICEREMOVED:
                self.refresh_devices(announce=False)
                notice = "Controller disconnected"

            raw = self.capture_raw_event(ev)
            if raw:
                self.last_raw_input = format_binding_label(raw)

            bindings = self.get_bindings()
            for act, b in bindings.items():
                if self._matches(b, ev):
                    actions.add(act)

        js = self.active_device()
        if js:
            bindings = self.get_bindings()
            try:
                ax0 = js.get_axis(0) if js.get_numaxes() > 0 else 0.0
                ax1 = js.get_axis(1) if js.get_numaxes() > 1 else 0.0
            except Exception:
                ax0, ax1 = 0.0, 0.0
            stick_checks = [
                ("dpad_left", ax0 < -0.6),
                ("dpad_right", ax0 > 0.6),
                ("dpad_up", ax1 < -0.6),
                ("dpad_down", ax1 > 0.6),
            ]
            for act, b in bindings.items():
                if b.get("type") == "axis":
                    try:
                        val = js.get_axis(int(b.get("axis", 0)))
                        sign = int(b.get("sign", 1))
                        stick_checks.append((act, (val * sign) > 0.65))
                    except Exception:
                        pass
            for act, active in stick_checks:
                if active and self._stick_cooldown.get(act, 0.0) <= 0.0:
                    actions.add(act)
                    self._stick_cooldown[act] = 0.22
                elif not active and act in ("dpad_left", "dpad_right", "dpad_up", "dpad_down"):
                    self._stick_cooldown[act] = 0.0

        return actions, notice


class FlipXApp:
    def __init__(self) -> None:
        ensure_directories()
        pygame.init()
        pygame.joystick.init()
        try:
            pygame.mixer.init()
        except Exception:
            pass

        self.window = pygame.display.set_mode((NATIVE_W, NATIVE_H), pygame.FULLSCREEN | pygame.SCALED)
        pygame.display.set_caption("FlipX Menu")
        self.canvas = pygame.Surface((NATIVE_W, NATIVE_H))
        self.clock = pygame.time.Clock()
        self._inactivity_sec = 0.0
        self._is_sleeping = False
        self.assets = Assets()
        self.icon_3d = Icon3DModel(ASSETS_DIR / "game3Dicon.glb")

        self.ctrl = ControllerManager()
        self._sfx: dict[str, Any] = {}
        _sfx_files = {
            "press": "0-menuButtonPress.ogg",
            "game_start": "0-menuGameStarted.ogg",
            "next": "0-menuToNextMenu.ogg",
            "prev": "0-menuToPreviousMenu.ogg",
            "select": "0-menuSelectionChange.ogg",
        }
        try:
            if pygame.mixer.get_init():
                for _k, _fn in _sfx_files.items():
                    _p = ASSETS_DIR / "sfx" / _fn
                    if _p.exists():
                        _snd = pygame.mixer.Sound(str(_p))
                        _snd.set_volume(0.5)
                        self._sfx[_k] = _snd
        except Exception:
            pass
        global _SFX_HOOK
        _SFX_HOOK = self.play_sfx
        self._pfp_cache: dict[tuple[str, int], pygame.Surface] = {}
        self._ui_scales: dict[str, float] = {}
        self._last_dt: float = 0.016
        self._last_mouse_pos: tuple[int, int] = (0, 0)
        self.sys_settings = load_json(SYSTEM_SETTINGS_FILE, {"theme": "classic", "fast_anim": False, "show_fps": False})
        self.assets.set_theme(str(self.sys_settings.get("theme", "classic")))
        self.joysticks = self.ctrl.joysticks
        self.ctrl_actions: set[str] = set()
        self.vk_active = False
        self.vk_target = ""
        self.vk_row = 1
        self.vk_col = 0
        self.vk_rows = [
            list("1234567890"),
            list("QWERTYUIOP"),
            list("ASDFGHJKL#"),
            list("ZXCVBNM_- "),
            ["SPACE", "DEL", "CLEAR", "DONE"],
        ]

        self.account: dict[str, Any] = load_json(ACCOUNT_FILE, {})
        self.installed_games: list[dict[str, Any]] = load_json(INSTALLED_GAMES_FILE, [])
        self.storefront: list[dict[str, Any]] = load_json(STOREFRONT_FILE, [])
        self.store_struct: dict[str, Any] = load_json(STORE_STRUCT_FILE, {"AccountID": 0, "GameID": "NOGAME"})

        self.active_game_downloads: dict[str, dict[str, Any]] = {}
        self._banner_timer = 0.0
        self._banner_duration = 1.90
        self._banner_max_wait = 4.50
        self._banner_skip_upd = "--skip-update-check" in sys.argv
        self._launch_wait_title = ""
        self._launch_wait_elapsed = 0.0
        self._launch_win_check_timer = 0.0
        self._launch_win_seen = False
        self._launch_fade_alpha = 255
        self._init_updater_state()
        self.scene = "LAUNCHER_BANNER"
        if not self._banner_skip_upd:
            self._start_updater_thread()
        self.status_banner = ""
        self.status_timer = 0.0
        self.launched_proc: subprocess.Popen[Any] | None = None
        self.launched_game_idx: int = -1
        self.launch_start_ts: float = 0.0
        self.launch_detect_timer = 0.0
        self.heartbeat_timer = 14.0

        self._init_home()
        self._init_account()
        self._init_shop()
        self._init_friends()
        self._init_controller()

    def _favorite_game_title(self) -> str:
        if not self.installed_games:
            return ""
        fav = max(self.installed_games, key=lambda g: int(g.get("play_count", 0)))
        return fav.get("title", "") if int(fav.get("play_count", 0)) > 0 else ""

    def _send_heartbeat(self, status: str = "online", current_game: str = "") -> None:
        if not self.account.get("created") or not self.account.get("uniqueID"):
            return
        payload = {
            "uniqueID": int(self.account["uniqueID"]),
            "status": status,
            "current_game": current_game,
            "favorite_game": self._favorite_game_title(),
        }
        threading.Thread(target=api_request, args=("POST", "/api/heartbeat", payload), daemon=True).start()

    def get_mouse_pos(self) -> tuple[int, int]:
        win_w, win_h = self.window.get_size()
        mx, my = pygame.mouse.get_pos()
        return int(mx * NATIVE_W / max(1, win_w)), int(my * NATIVE_H / max(1, win_h))

    def set_status(self, msg: str, duration: float = 3.0) -> None:
        self.status_banner = msg
        self.status_timer = duration

    # -----------------------------------------------------------------------
    # HOME Scene
    # -----------------------------------------------------------------------
    def _power_off(self) -> None:
        self._send_heartbeat("offline")
        pygame.quit()
        sys.exit(0)

    def _init_home(self) -> None:
        self.home_topbar_y = Tween(-128, 0, 0.35, "easeInSine")
        self.home_logo_y = Tween(-128, 0, 0.95, "swingTo")
        self.home_account_y = Tween(-128, 6, 0.95, "swingTo")
        self.home_settings_y = Tween(-128, 60, 0.95, "swingTo")
        self.home_power_y = Tween(-128, 70, 0.95, "swingTo")
        self.home_instruct_y = Tween(-77, 51, 0.95, "swingTo")
        self.home_debug_y = Tween(-123, 4, 0.95, "swingTo")
        self.home_userid_y = Tween(-256, 95, 0.25, "swingTo", delay=0.9)

        if self.account.get("created"):
            pfp_s = self._get_pfp_surf(str(self.account.get("pfp") or DEFAULT_PFP), 48)
            if pfp_s is not None:
                acc_home_img = pygame.Surface((56, 50), pygame.SRCALPHA)
                acc_home_img.blit(pfp_s, pfp_s.get_rect(center=(28, 25)))
            else:
                acc_home_img = pygame.transform.smoothscale(self.assets.img("AccountButton.png"), (56, 50))
        else:
            acc_home_img = pygame.transform.smoothscale(self.assets.img("AccountButton.png"), (56, 50))
        set_home_img = pygame.transform.smoothscale(self.assets.img("SettingsButton.png"), (56, 50))
        self.btn_home_power = AnimatedButton(self.assets.img("PowerButton.png"), 12, 70)
        self.btn_home_account = AnimatedButton(acc_home_img, 247, 6)
        self.btn_home_settings = AnimatedButton(set_home_img, 247, 60)
        self.btn_home_friends = AnimatedButton(self.assets.img("FriendsButton.png"), 474, 4)
        self.btn_home_shop = AnimatedButton(self.assets.img("ShopButton.png"), 552, 4)
        self.dock_focus_idx = 0  # 0=Start Game, 1=File 1, 2=File 2, 3=File 3, 4=Game Data
        self.game_data_open = False
        self.game_data_focus = 0  # 0=Close, 1=Delete Game
        self.home_focus_zone = "games"  # "games" | "top" | "dock"
        self.top_focus_idx = 3  # 0=Account, 1=Settings, 2=Friends, 3=Shop

        self.home_selected_idx = 0
        self.home_scroll_x = 0.0
        self.home_scroll_y = 0.0
        self.home_box_x = Tween(-186, -186, 0.01, "linear")
        self.home_box_y = Tween(181, 181, 0.01, "linear")
        self.home_spin_y = Tween(720.0, 0.0, 0.75, "easeOutQuad")
        self.home_icon_scale = Tween(0.01, 1.0, 0.5, "linear")
        self.home_anim_time = 0.0
        self.home_last_axis = 0
        self.dock_expanded = False
        self.dock_anim = 0.0
        self.dock_target = 0.0
        self.online_friends_cache: list[dict[str, Any]] = []
        self.save_slots_data: dict[str, Any] = load_json(SAVES_FILE, {})
        self.active_native_save_ctx: tuple[Any, ...] | None = None
        self._refresh_home_friends_bg()

    def _refresh_home_friends_bg(self) -> None:
        uid = int(self.account.get("uniqueID", 0))
        if not uid:
            return

        def _w() -> None:
            st, res = api_request("GET", f"/api/friends/{uid}")
            if st == 200:
                self.online_friends_cache = [
                    f for f in res.get("friends", []) if f.get("status") in ("online", "in-game")
                ]

        threading.Thread(target=_w, daemon=True).start()

    def _get_game_save_state(self, game_title: str) -> dict[str, Any]:
        uid = int(self.account.get("uniqueID", 0))
        uid_key = str(uid)
        user_map = self.save_slots_data.setdefault(uid_key, {})
        slug = _slugify(game_title or "game")
        state = user_map.get(game_title)
        if not isinstance(state, dict):
            state = {"selected": 1, "used": [1]}
            user_map[game_title] = state
            save_json(SAVES_FILE, self.save_slots_data)
        used = set(state.get("used", [1]))
        for s in (1, 2, 3):
            if get_game_save_file_path(slug, uid, s).exists():
                used.add(s)
        state["used"] = sorted(used)
        return state

    def _select_save_slot(self, game_title: str, slot: int) -> None:
        self.play_sfx("press")
        uid = int(self.account.get("uniqueID", 0))
        slug = _slugify(game_title or "game")
        state = self._get_game_save_state(game_title)
        state["selected"] = slot
        if slot not in state["used"]:
            state["used"].append(slot)
        save_json(SAVES_FILE, self.save_slots_data)
        is_web = any(
            g.get("title") == game_title and not g.get("exe_path") and g.get("url")
            for g in self.installed_games
        )
        ensure_save_file_json(
            game_title,
            slug,
            uid,
            slot,
            storage_type="web_storage" if is_web else "native_filesystem",
        )
        self.set_status(f"Save File {slot} selected for {game_title}", 2.0)

    def _delete_selected_game(self, idx: int) -> None:
        if not (0 <= idx < len(self.installed_games)):
            return
        game = self.installed_games.pop(idx)
        slug = _slugify(game.get("title", "game"))
        game_dir = GAMES_DIR / slug
        if game_dir.exists():
            shutil.rmtree(game_dir, ignore_errors=True)
        save_json(INSTALLED_GAMES_FILE, self.installed_games)
        self.home_selected_idx = max(0, min(self.home_selected_idx, len(self.installed_games) - 1))
        self.set_status(f"Deleted {game.get('title', 'game')}", 2.5)

    def play_sfx(self, key: str) -> None:
        snd = self._sfx.get(key)
        if snd is not None:
            try:
                snd.play()
            except Exception:
                pass

    def enter_home(self) -> None:
        prev_scene = getattr(self, "scene", "")
        if prev_scene and prev_scene != "HOME":
            self.play_sfx("prev")
        self.scene = "HOME" if self.account.get("created") else "ACCOUNT"
        self.installed_games = load_json(INSTALLED_GAMES_FILE, [])
        self.account = load_json(ACCOUNT_FILE, {})
        self._init_home()
        if not getattr(self, "_auto_game_upd_started", False):
            self._auto_game_upd_started = True
            self._start_auto_game_update()

    def _start_auto_game_update(self) -> None:
        """Background sync for installed games: pulls new thumbnails, logos, URLs, and version info."""
        def _w() -> None:
            try:
                storefront = sync_hub_storefront()
                if not storefront:
                    return
                by_id = {str(s.get("id", "")).strip(): s for s in storefront if s.get("id")}
                by_hub = {str(s.get("hub_url", "")).strip().rstrip("/"): s for s in storefront if s.get("hub_url")}
                by_url = {str(s.get("url", "")).strip().rstrip("/"): s for s in storefront if s.get("url")}
                by_slug = {_slugify(str(s.get("title", ""))): s for s in storefront if s.get("title")}

                games = load_json(INSTALLED_GAMES_FILE, [])
                if not isinstance(games, list) or not games:
                    return
                updated_count = 0
                for g in games:
                    if not isinstance(g, dict):
                        continue
                    match = (
                        by_id.get(str(g.get("id", "")).strip())
                        or by_hub.get(str(g.get("hub_url", "")).strip().rstrip("/"))
                        or by_url.get(str(g.get("url", "")).strip().rstrip("/"))
                        or by_slug.get(_slugify(str(g.get("title", ""))))
                    )
                    if not match:
                        continue
                    changed = False
                    for fld in ("title", "description", "url", "hub_url", "status", "meta", "thumb", "logo", "version", "latest_update", "screenshots"):
                        val = match.get(fld)
                        if val in (None, "", []):
                            continue
                        if g.get(fld) != val:
                            g[fld] = val
                            changed = True
                    if match.get("_thumb_updated") and match.get("thumb"):
                        self.assets.invalidate_thumb_cache(str(match["thumb"]))
                        changed = True
                    if match.get("_logo_updated") and match.get("logo"):
                        self.assets.invalidate_thumb_cache(str(match["logo"]))
                        changed = True
                    if changed:
                        updated_count += 1

                if updated_count > 0:
                    save_json(INSTALLED_GAMES_FILE, games)
                    self.installed_games = games
                    noun = "game" if updated_count == 1 else "games"
                    self.set_status(f"Updated {updated_count} installed {noun} (art & info).", 3.0)
            except Exception:
                pass
        threading.Thread(target=_w, daemon=True).start()

    def _launch_game(self, game: dict[str, Any]) -> None:
        _dl_st = self._get_game_download_state(game)
        if _dl_st is not None:
            _pct = int(max(0.0, min(1.0, float(_dl_st.get("progress", 0.0) or 0.0))) * 100)
            self.play_sfx("cancel")
            self.set_status(f"{game.get('title', 'Game')} is downloading ({_pct}%) — please wait.", 2.5)
            return
        self.play_sfx("game_start")
        slug = _slugify(game.get("title", "game"))
        exe_path = game.get("exe_path", "").strip()
        if not exe_path or not Path(exe_path).exists():
            _gdir = GAMES_DIR / slug
            _entry = str(game.get("entry_script", "") or "").strip()
            detected = None
            if _entry and _gdir.exists():
                _direct = _gdir / _entry
                if _direct.is_file():
                    detected = _direct
                else:
                    _hits = [h for h in _gdir.rglob(Path(_entry).name) if h.is_file()]
                    if _hits:
                        _hits.sort(key=lambda c: len(c.parts))
                        detected = _hits[0]
            if detected is None:
                detected = find_executable_in_dir(_gdir)
            if detected:
                exe_path = str(detected)
                game["exe_path"] = exe_path
                save_json(INSTALLED_GAMES_FILE, self.installed_games)

        game_url = game.get("url", "").strip()
        game["play_count"] = int(game.get("play_count", 0)) + 1
        save_json(INSTALLED_GAMES_FILE, self.installed_games)
        fav = max(self.installed_games, key=lambda g: int(g.get("play_count", 0)))
        uid = int(self.account.get("uniqueID", 0))
        db = self._load_accounts_db()
        for acc in db:
            if int(acc.get("uniqueID", 0)) == uid:
                acc["favorite_game"] = fav.get("title", "")
        save_json(ACCOUNTS_DB_FILE, db)

        self._send_heartbeat(status="in-game", current_game=game.get("title", ""))
        self.store_struct["GameID"] = game.get("title", "UNKNOWN")
        self.store_struct["AccountID"] = uid
        save_json(STORE_STRUCT_FILE, self.store_struct)

        save_state = self._get_game_save_state(game.get("title", ""))
        sel_slot = int(save_state.get("selected", 1))
        game_dir = GAMES_DIR / slug

        # Rise of Lyric launch routing:
        # - Windows: find & launch riseoflyric.exe from games/rise-of-lyric/ (or any games/ subfolder).
        # - Linux / Raspberry Pi: non-blocking rol.tar.gz update check & play.sh launcher.
        _is_rol = (str(game.get("id", "")) == "rise_of_lyric") or (slug == "rise-of-lyric")
        if _is_rol:
            if platform.system() == "Windows":
                ROL_INSTALL_DIR.mkdir(parents=True, exist_ok=True)
                rol_exe = _find_rol_windows_exe()
                if rol_exe is not None and rol_exe.is_file():
                    game["exe_path"] = str(rol_exe)
                    save_json(INSTALLED_GAMES_FILE, self.installed_games)
                    save_path, profile_path, pre_snap = _prepare_native_save_slot(
                        game.get("title", "Rise of Lyric"), slug, uid, sel_slot, rol_exe.parent
                    )
                    env = os.environ.copy()
                    env["FLIPX_SAVE_FILE"] = str(save_path)
                    env["STATIONX_SAVE_FILE"] = str(save_path)
                    env["XINIT_SAVE_FILE"] = str(save_path)
                    env["XINIT_SAVE_SLOT"] = str(sel_slot)
                    env["XINIT_ACCOUNT_ID"] = str(uid)
                    popen_kwargs: dict[str, Any] = {"cwd": str(rol_exe.parent), "env": env}
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = 1  # SW_SHOWNORMAL so FlipX can position it into exact 4:3 bounds
                    popen_kwargs["startupinfo"] = si
                    env["FLIPX_WIDTH"] = str(NATIVE_W)
                    env["FLIPX_HEIGHT"] = str(NATIVE_H)
                    env["FLIPX_WINDOWED"] = "1"
                    try:
                        self._fade_out_for_launch(game.get("title", "Rise of Lyric"))
                        self.launched_proc = subprocess.Popen([str(rol_exe)], **popen_kwargs)
                        _frame_win32_exe_to_flipx(self.launched_proc)
                        self.launched_game_idx = self.home_selected_idx
                        self.launch_start_ts = time.time()
                        self.launch_detect_timer = 0.0
                        self.active_native_save_ctx = (
                            game.get("title", "Rise of Lyric"), slug, uid, sel_slot, rol_exe.parent, save_path, profile_path, pre_snap
                        )
                        self.set_status(f"Launching Rise of Lyric (File {sel_slot})...", 4.0)
                    except OSError as exc:
                        self.set_status(f"Failed to launch riseoflyric.exe ({exc}); opening web version.", 4.0)
                    else:
                        return
                else:
                    self.set_status("No riseoflyric.exe found — opening web version.", 3.5)
            if getattr(self, "_rol_skip_once", False):
                self._rol_skip_once = False
            else:
                self._enter_rol_update_check(game)
                return

        if exe_path and Path(exe_path).exists():
            save_path, profile_path, pre_snap = _prepare_native_save_slot(
                game.get("title", "game"), slug, uid, sel_slot, game_dir
            )
            p = Path(exe_path)
            cmd = [sys.executable, str(p)] if p.suffix.lower() == ".py" else [str(p)]
            env = os.environ.copy()
            env["FLIPX_SAVE_FILE"] = str(save_path)
            env["STATIONX_SAVE_FILE"] = str(save_path)
            env["XINIT_SAVE_FILE"] = str(save_path)
            env["XINIT_SAVE_SLOT"] = str(sel_slot)
            env["XINIT_ACCOUNT_ID"] = str(uid)
            popen_kwargs: dict[str, Any] = {"cwd": str(p.parent), "env": env}
            if platform.system() == "Windows":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 1  # SW_SHOWNORMAL so FlipX can position it into exact 4:3 bounds
                popen_kwargs["startupinfo"] = si
                env["FLIPX_WIDTH"] = str(NATIVE_W)
                env["FLIPX_HEIGHT"] = str(NATIVE_H)
                env["FLIPX_WINDOWED"] = "1"
            try:
                self._fade_out_for_launch(game.get("title", "game"))
                self.launched_proc = subprocess.Popen(cmd, **popen_kwargs)
                if platform.system() == "Windows":
                    _frame_win32_exe_to_flipx(self.launched_proc)
                self.launched_game_idx = self.home_selected_idx
                self.launch_start_ts = time.time()
                self.launch_detect_timer = 0.0
                self.active_native_save_ctx = (
                    game.get("title", "game"), slug, uid, sel_slot, game_dir, save_path, profile_path, pre_snap
                )
                self.set_status(f"Launching {game['title']} (File {sel_slot})...", 5.0)
                return
            except OSError as exc:
                self.set_status(f"Launch failed: {exc}", 4.0)
                return

        local_web = find_local_web_entry(game_dir)
        web_target = str(local_web) if local_web else game_url
        _missing_arch = str(game.get("archive_url") or game.get("download_url") or "").strip()
        if not exe_path and not local_web and _missing_arch:
            self.set_status(f"Downloading {game.get('title', 'game')} first...", 4.0)
            self._install_or_download_game(game, bypass_view=True)
            return
        if web_target and not local_web and web_target.lower().split("?")[0].endswith((".zip", ".tar.gz", ".tgz", ".tar", ".exe")):
            _dl_item = dict(game)
            _dl_item["archive_url"] = web_target
            self.set_status(f"Downloading {game.get('title', 'game')} first...", 4.0)
            self._install_or_download_game(_dl_item, bypass_view=True)
            return
        if web_target:
            if not local_web and getattr(self, "system_update_available", False):
                self.play_sfx("cancel")
                uv = getattr(self, "system_update_version", "") or "new"
                self.set_status(f"System update v{uv} required to play web games.", 3.5)
                self.enter_updates()
                return
            save_path = ensure_save_file_json(
                game.get("title", "FlipX Web Game"), slug, uid, sel_slot, storage_type="web_storage"
            )
            profile_path = get_game_storage_profile_path(slug)
            self.active_native_save_ctx = None
            # Build live XInitiative user + friends context for game lobby/friend bridge
            social_friends: list[dict[str, Any]] = []
            try:
                raw_friends = list(getattr(self, "friends_list", None) or [])
                if uid > 0:
                    st_fr, res_fr = api_request("GET", f"/api/friends/{uid}")
                    if st_fr == 404:
                        self._ensure_account_registered_online(uid, str(self.account.get("name", "")), str(self.account.get("pfp", DEFAULT_PFP)))
                        st_fr, res_fr = api_request("GET", f"/api/friends/{uid}")
                    if st_fr == 200 and isinstance(res_fr, dict) and isinstance(res_fr.get("friends"), list):
                        raw_friends = res_fr["friends"]
                        self.friends_list = raw_friends
                if raw_friends:
                    for fr in raw_friends:
                        if isinstance(fr, dict):
                            social_friends.append({
                                "uniqueID": fr.get("uniqueID", fr.get("id", "")),
                                "username": fr.get("username", fr.get("name", "")),
                                "displayName": fr.get("displayName", fr.get("username", fr.get("name", ""))),
                                "status": fr.get("status", "offline"),
                                "current_game": fr.get("current_game", ""),
                                "system": fr.get("system", ""),
                            })
            except Exception:
                pass
            gid_for_inject = str(game.get("id") or slug)
            acct_name = str(self.account.get("username") or self.account.get("name") or "").strip()
            acct_ref = f"xinit:flipx:{uid}:{gid_for_inject}" if uid > 0 else ""
            # Record ownership for free & launched games so mutual friends match across consoles
            if uid > 0 and gid_for_inject:
                threading.Thread(
                    target=api_request,
                    args=("POST", "/api/ownership/record", {"uid": uid, "game_id": gid_for_inject}),
                    daemon=True,
                ).start()
            game_friends: list[dict[str, Any]] = []
            try:
                if uid > 0 and gid_for_inject:
                    st_gf, res_gf = api_request("GET", f"/api/game-friends/{uid}/{gid_for_inject}")
                    if st_gf == 200 and isinstance(res_gf, dict) and isinstance(res_gf.get("game_friends"), list):
                        game_friends = res_gf["game_friends"]
            except Exception:
                game_friends = []
            if not game_friends and social_friends:
                sel_title_low = str(game.get("title", "")).strip().lower()
                for fr in social_friends:
                    fr_cg = str(fr.get("current_game", "")).strip().lower()
                    if fr.get("owns_game") or (sel_title_low and fr_cg == sel_title_low):
                        fr_copy = dict(fr)
                        fr_copy["owns_game"] = True
                        game_friends.append(fr_copy)
            social_ctx = {
                "system": "FlipX",
                "game_id": gid_for_inject,
                "game_title": game.get("title", ""),
                "hub_url": str(game.get("hub_url", "")),
                "fallback_url": str(game.get("fallback_url", "")),
                "supports_save_sync": bool(game.get("supports_save_sync", True)),
                "supports_friends_bridge": bool(game.get("supports_friends_bridge", True)),
                "user": {
                    "uniqueID": uid,
                    "username": acct_name,
                    "displayName": acct_name,
                    "name": acct_name,
                    "pfp": self.account.get("pfp", "classic"),
                    "system": "FlipX",
                    "status": "in-game",
                    "current_game": game.get("title", ""),
                    "account_ref": acct_ref,
                },
                "friends": social_friends,
                "game_friends": game_friends,
                "save_slot": sel_slot,
            }
            try:
                save_json(SOCIAL_CONTEXT_FILE, social_ctx)
            except Exception:
                pass
            cmd = [
                sys.executable,
                str(Path(__file__).resolve()),
                "--web-window",
                web_target,
                "--title",
                game.get("title", "FlipX Web Game"),
                "--save-file",
                str(save_path),
                "--storage-profile",
                str(profile_path),
                "--social-context",
                str(SOCIAL_CONTEXT_FILE),
            ]
            self._fade_out_for_launch(game.get("title", "game"))
            self.launched_proc = subprocess.Popen(cmd, cwd=str(BASE_DIR))
            self.launched_game_idx = self.home_selected_idx
            self.launch_start_ts = time.time()
            self.launch_detect_timer = 0.0
            self.set_status(f"Opening {game['title']} (File {sel_slot})...", 5.0)
        else:
            self.set_status(f"No executable or URL found for {game['title']}", 3.5)

    def _layout_btn_hint(self) -> str:
        prof = self.ctrl.active_profile() if self.ctrl.active_device() else "generic"
        if prof == "playstation":
            return "L1"
        if prof == "switch_pro":
            return "L"
        return "LB"

    def _home_layout(self) -> str:
        v = str(self.sys_settings.get("home_layout", "horizontal"))
        return v if v in ("horizontal", "grid", "list") else "horizontal"

    def _shop_layout(self) -> str:
        v = str(self.sys_settings.get("shop_layout", "horizontal"))
        return v if v in ("horizontal", "grid", "list") else "horizontal"

    def _cycle_home_layout(self) -> None:
        self.play_sfx("press")
        order = ("horizontal", "grid", "list")
        cur = self._home_layout()
        nxt = order[(order.index(cur) + 1) % len(order)]
        self.sys_settings["home_layout"] = nxt
        save_json(SYSTEM_SETTINGS_FILE, self.sys_settings)
        self.home_scroll_y = 0.0
        self.set_status(f"Home Layout: {nxt.title()}", 1.8)

    def _cycle_shop_layout(self) -> None:
        self.play_sfx("press")
        order = ("horizontal", "grid", "list")
        cur = self._shop_layout()
        nxt = order[(order.index(cur) + 1) % len(order)]
        self.sys_settings["shop_layout"] = nxt
        save_json(SYSTEM_SETTINGS_FILE, self.sys_settings)
        self.shop_scroll_y = 0.0
        self.set_status(f"Shop Layout: {nxt.title()}", 1.8)

    def _home_layout_rect(self) -> pygame.Rect:
        hlay = self._home_layout()
        f = self.assets.font("Roboto-Regular.ttf", 11)
        tw = f.size(f"Layout: {hlay.title()} ({self._layout_btn_hint()})")[0]
        w = tw + 22
        return pygame.Rect(NATIVE_W - 10 - w, 132, w, 24)

    def _shop_layout_rect(self) -> pygame.Rect:
        slay = self._shop_layout()
        f = self.assets.font("Roboto-Regular.ttf", 13)
        tw = f.size(f"Layout: {slay.title()} ({self._layout_btn_hint()})")[0]
        w = tw + 22
        return pygame.Rect(NATIVE_W - 10 - w, 23, w, 28)

    def _game_data_btn_rect(self, dock_top: int) -> pygame.Rect:
        if NATIVE_W <= 640:
            return pygame.Rect(184, dock_top + 2, 34, 34)
        return pygame.Rect(380, dock_top + 2, 44, 44)

    def _game_data_modal_rects(self) -> tuple[pygame.Rect, pygame.Rect, pygame.Rect]:
        if NATIVE_W <= 640:
            box = pygame.Rect(110, 88, 420, 304)
            del_r = pygame.Rect(box.x + 28, box.bottom - 56, 174, 38)
            cls_r = pygame.Rect(box.right - 202, box.bottom - 56, 174, 38)
            return box, del_r, cls_r
        box = pygame.Rect(340, 146, 600, 428)
        del_r = pygame.Rect(box.x + 42, box.bottom - 72, 246, 48)
        cls_r = pygame.Rect(box.right - 288, box.bottom - 72, 246, 48)
        return box, del_r, cls_r

    def _draw_game_data_btn(self, surf: pygame.Surface, r: pygame.Rect, focused: bool = False) -> None:
        _bg, panel, card, accent = self._theme_colors()
        pygame.draw.rect(surf, card, r, border_radius=max(8, r.w // 4))
        border_col = (255, 225, 100) if focused else accent
        pygame.draw.rect(surf, border_col, r, 2 if focused else 1, border_radius=max(8, r.w // 4))
        # Crisp document/data-management icon inside the button
        pad_x = max(7, r.w // 4)
        pad_y = max(6, r.h // 5)
        doc_r = pygame.Rect(r.x + pad_x, r.y + pad_y, r.w - pad_x * 2, r.h - pad_y * 2)
        pygame.draw.rect(surf, (230, 240, 255), doc_r, 2, border_radius=3)
        line_w = max(2, r.h // 18)
        for idx, frac in enumerate((0.30, 0.52, 0.74)):
            ly = doc_r.y + int(doc_r.h * frac)
            lx1 = doc_r.x + max(3, doc_r.w // 5)
            lx2 = doc_r.right - max(3, doc_r.w // (5 if idx < 2 else 3))
            pygame.draw.line(surf, (230, 240, 255), (lx1, ly), (lx2, ly), line_w)

    def _draw_game_data_modal(self, surf: pygame.Surface) -> None:
        if not getattr(self, "game_data_open", False) or not self.installed_games:
            return
        is_sm = NATIVE_W <= 640
        dim = pygame.Surface((NATIVE_W, NATIVE_H), pygame.SRCALPHA)
        dim.fill((0, 0, 0, 192))
        surf.blit(dim, (0, 0))
        _bg, panel, card, accent = self._theme_colors()
        box, del_r, cls_r = self._game_data_modal_rects()
        pygame.draw.rect(surf, panel, box, border_radius=14)
        pygame.draw.rect(surf, accent, box, 2, border_radius=14)

        hf = self.assets.font("FOT-KokinEdo Std EB.otf", 20 if is_sm else 28)
        tf = self.assets.font("Roboto-Regular.ttf", 16 if is_sm else 22)
        sf = self.assets.font("Roboto-Regular.ttf", 13 if is_sm else 17)
        bf = self.assets.font("Roboto-Regular.ttf", 14 if is_sm else 18)

        sel_game = self.installed_games[self.home_selected_idx]
        title = str(sel_game.get("title", "Unknown"))
        slug = _slugify(title)
        size_str = format_size_mb(GAMES_DIR / slug, bool(sel_game.get("is_web")))
        time_str = format_playtime(float(sel_game.get("time_played_sec", 0.0)))

        self._blit_text_centered(surf, hf.render("Game Data Management", True, (255, 255, 255)), (box.centerx, box.y + (26 if is_sm else 38)))

        info_r = pygame.Rect(box.x + (24 if is_sm else 36), box.y + (50 if is_sm else 72), box.w - (48 if is_sm else 72), box.h - (124 if is_sm else 168))
        pygame.draw.rect(surf, card, info_r, border_radius=10)
        pygame.draw.rect(surf, accent, info_r, 1, border_radius=10)

        # Clean banner preview at top of info card
        bn_ref = str(sel_game.get("thumb", "")).strip()
        text_top = info_r.y + (16 if is_sm else 24)
        if bn_ref:
            bw = 180 if is_sm else 280
            bh = 90 if is_sm else 140
            bn_r = pygame.Rect(info_r.centerx - bw // 2, info_r.y + (12 if is_sm else 18), bw, bh)
            bn_s = self.assets.load_thumb(bn_ref, (bw, bh))
            surf.blit(bn_s, bn_r.topleft)
            pygame.draw.rect(surf, accent, bn_r, 1, border_radius=6)
            text_top = bn_r.bottom + (10 if is_sm else 14)

        self._blit_text_centered(surf, tf.render(title[:28], True, (255, 255, 255)), (box.centerx, text_top + (8 if is_sm else 10)))
        gap = 22 if is_sm else 28
        self._blit_text_centered(surf, sf.render(f"Size: {size_str}", True, (225, 235, 248)), (box.centerx, text_top + (30 if is_sm else 42)))
        self._blit_text_centered(surf, sf.render(f"Time Played: {time_str}", True, (225, 235, 248)), (box.centerx, text_top + (30 if is_sm else 42) + gap))

        del_foc = getattr(self, "game_data_focus", 0) == 1
        cls_foc = getattr(self, "game_data_focus", 0) == 0
        pygame.draw.rect(surf, (132, 38, 48), del_r, border_radius=9)
        pygame.draw.rect(surf, (255, 225, 100) if del_foc else (232, 108, 118), del_r, 3 if del_foc else 1, border_radius=9)
        self._blit_text_centered(surf, bf.render("Delete Game", True, (255, 255, 255)), del_r.center)

        pygame.draw.rect(surf, (52, 66, 92), cls_r, border_radius=9)
        pygame.draw.rect(surf, (255, 225, 100) if cls_foc else accent, cls_r, 3 if cls_foc else 1, border_radius=9)
        self._blit_text_centered(surf, bf.render("Close", True, (255, 255, 255)), cls_r.center)

    def update_home(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        for tw in (
            self.home_topbar_y,
            self.home_logo_y,
            self.home_account_y,
            self.home_settings_y,
            self.home_power_y,
            self.home_instruct_y,
            self.home_debug_y,
            self.home_userid_y,
            self.home_spin_y,
            self.home_icon_scale,
        ):
            tw.update(dt)

        if getattr(self, "game_data_open", False):
            if not self.installed_games:
                self.game_data_open = False
                return
            _box, del_r, cls_r = self._game_data_modal_rects()
            for ev in events:
                if ev.type == pygame.KEYDOWN:
                    if ev.key in (pygame.K_ESCAPE, pygame.K_BACKSPACE, pygame.K_b):
                        self.game_data_open = False
                        return
                    elif ev.key in (pygame.K_LEFT, pygame.K_a):
                        self.game_data_focus = 1
                    elif ev.key in (pygame.K_RIGHT, pygame.K_d):
                        self.game_data_focus = 0
                    elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if self.game_data_focus == 1:
                            self.game_data_open = False
                            self._delete_selected_game(self.home_selected_idx)
                        else:
                            self.game_data_open = False
                        return
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if del_r.collidepoint(mouse_pos):
                        self.game_data_open = False
                        self._delete_selected_game(self.home_selected_idx)
                        return
                    elif cls_r.collidepoint(mouse_pos) or not _box.collidepoint(mouse_pos):
                        self.game_data_open = False
                        return
            acts = getattr(self, "ctrl_actions", set())
            if "back" in acts:
                self.game_data_open = False
            elif "dpad_left" in acts:
                self.game_data_focus = 1
            elif "dpad_right" in acts:
                self.game_data_focus = 0
            elif "confirm" in acts:
                if self.game_data_focus == 1:
                    self.game_data_open = False
                    self._delete_selected_game(self.home_selected_idx)
                else:
                    self.game_data_open = False
            return
        self.home_anim_time += dt
        self.dock_target = 1.0 if self.dock_expanded else 0.0
        self.dock_anim += (self.dock_target - self.dock_anim) * min(1.0, dt * 12.0)

        self.btn_home_account.y = self.home_account_y.value()
        self.btn_home_settings.y = self.home_settings_y.value()
        self.btn_home_power.y = self.home_power_y.value()
        self.btn_home_friends.y = self.home_debug_y.value()
        self.btn_home_shop.y = self.home_debug_y.value()
        has_ctrl_top = (self.home_focus_zone == "top")
        self.btn_home_account.update(dt, mouse_pos, ctrl_hover=(has_ctrl_top and self.top_focus_idx == 0))
        self.btn_home_settings.update(dt, mouse_pos, ctrl_hover=(has_ctrl_top and self.top_focus_idx == 1))
        self.btn_home_friends.update(dt, mouse_pos, ctrl_hover=(has_ctrl_top and self.top_focus_idx == 2))
        self.btn_home_shop.update(dt, mouse_pos, ctrl_hover=(has_ctrl_top and self.top_focus_idx == 3))
        self.btn_home_power.update(dt, mouse_pos, ctrl_hover=(has_ctrl_top and self.top_focus_idx == 4))

        # Close menu once the launched app/web-window is confirmed running,
        # wait for it to close, and automatically reopen the menu!
        if self.launched_proc is not None:
            self.launch_detect_timer += dt
            if self.launch_detect_timer >= 0.25:
                rc = self.launched_proc.poll()
                if rc is None:
                    title = ""
                    if 0 <= self.launched_game_idx < len(self.installed_games):
                        title = str(self.installed_games[self.launched_game_idx].get("title", "game"))
                    self._launch_wait_title = title or "game"
                    self._launch_wait_elapsed = max(0.0, time.time() - self.launch_start_ts)
                    self._launch_win_check_timer = 0.0
                    self._launch_win_seen = False
                    self.scene = "GAME_LAUNCHING"
                    return
                else:
                    self.set_status(f"Game exited immediately (code {rc}).", 4.0)
                    self.launched_proc = None
                    self._send_heartbeat(status="online", current_game="")

        count = len(self.installed_games)
        kb_acts: set[str] = set()
        for ev in events:
            if self.btn_home_account.handle_event(ev, mouse_pos):
                self.enter_account()
                return
            if self.btn_home_settings.handle_event(ev, mouse_pos):
                self.enter_settings()
                return
            if self.btn_home_power.handle_event(ev, mouse_pos):
                self._power_off()
                return
            if self.btn_home_friends.handle_event(ev, mouse_pos):
                self.enter_friends()
                return
            if self.btn_home_shop.handle_event(ev, mouse_pos):
                self.enter_shop()
                return

            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_s:
                    self.enter_shop()
                    return
                elif ev.key == pygame.K_a:
                    self.enter_account()
                    return
                elif ev.key == pygame.K_f:
                    self.enter_friends()
                    return
                elif ev.key == pygame.K_c:
                    self.enter_controller()
                    return
                elif ev.key == pygame.K_l:
                    self._cycle_home_layout()
                    return
                elif ev.key == pygame.K_UP:
                    kb_acts.add("dpad_up")
                elif ev.key == pygame.K_DOWN:
                    kb_acts.add("dpad_down")
                elif ev.key == pygame.K_LEFT:
                    kb_acts.add("dpad_left")
                elif ev.key == pygame.K_RIGHT:
                    kb_acts.add("dpad_right")
                elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                    kb_acts.add("confirm")
                elif ev.key in (pygame.K_ESCAPE, pygame.K_BACKSPACE):
                    kb_acts.add("back")

            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                dock_top = int(442 - self.dock_anim * 130)
                if pygame.Rect(416, dock_top, 40, 38).collidepoint(mouse_pos):
                    self.enter_controller()
                    return
                if self._game_data_btn_rect(dock_top).collidepoint(mouse_pos) and count > 0:
                    self.game_data_open = True
                    self.game_data_focus = 0
                    return
                # Bottom dock interactions
                if mouse_pos[1] >= dock_top:
                    if not self.dock_expanded:
                        if pygame.Rect(40, dock_top, 132, 38).collidepoint(mouse_pos):
                            self.enter_friends()
                            return
                        elif pygame.Rect(232, dock_top, 176, 38).collidepoint(mouse_pos):
                            self.dock_expanded = True
                            self.home_focus_zone = "dock"
                            return
                        elif pygame.Rect(466, dock_top, 132, 38).collidepoint(mouse_pos) and count > 0:
                            self._launch_game(self.installed_games[self.home_selected_idx])
                            return
                    else:
                        if pygame.Rect(232, dock_top, 176, 34).collidepoint(mouse_pos):
                            self.dock_expanded = False
                            self.home_focus_zone = "games"
                            return
                        if pygame.Rect(40, dock_top, 132, 34).collidepoint(mouse_pos):
                            self.enter_friends()
                            return
                        if count > 0:
                            sel_game = self.installed_games[self.home_selected_idx]
                            if pygame.Rect(466, dock_top, 132, 34).collidepoint(mouse_pos):
                                self._launch_game(sel_game)
                                return
                            for slot in (1, 2, 3):
                                sy = dock_top + 48 + (slot - 1) * 35
                                if pygame.Rect(448, sy, 162, 30).collidepoint(mouse_pos):
                                    self._select_save_slot(sel_game.get("title", ""), slot)
                                    return
                    continue

                if self._home_layout_rect().collidepoint(mouse_pos):
                    self._cycle_home_layout()
                    return
                if count > 0:
                    hlay = self._home_layout()
                    for i, game in enumerate(self.installed_games):
                        if hlay == "horizontal":
                            gx = 104 + i * 168 - int(self.home_scroll_x)
                            gy = 165
                            hit_r = pygame.Rect(gx, gy, 128, 128)
                        elif hlay == "grid":
                            col = i % 3
                            row = i // 3
                            hit_r = pygame.Rect(64 + col * 180, 162 + row * 114 - int(self.home_scroll_y), 160, 102)
                        else:
                            hit_r = pygame.Rect(60, 162 + i * 58 - int(self.home_scroll_y), 520, 52)
                        if hit_r.collidepoint(mouse_pos):
                            if self.home_selected_idx == i:
                                self._launch_game(game)
                            else:
                                self.home_selected_idx = i
                                self.store_struct["GameID"] = game.get("title", "NOGAME")
                                save_json(STORE_STRUCT_FILE, self.store_struct)
                            break

        acts = self.ctrl_actions
        if "controller_menu" in acts:
            self.enter_controller()
            return
        if "action_x" in acts:
            self.enter_shop()
            return
        if "action_y" in acts:
            self.enter_friends()
            return
        if "account" in acts:
            self.enter_account()
            return
        if "layout_switch" in acts:
            self._cycle_home_layout()
            return
        if "dock_toggle" in acts:
            self.dock_expanded = not self.dock_expanded
            self.home_focus_zone = "dock" if self.dock_expanded else "games"

        if kb_acts:
            acts = set(acts) | kb_acts

        if self.dock_expanded or self.home_focus_zone == "dock":
            if "back" in acts:
                self.dock_expanded = False
                self.home_focus_zone = "games"
            elif "dpad_down" in acts:
                self.dock_focus_idx = (self.dock_focus_idx + 1) % 5
            elif "dpad_up" in acts:
                self.dock_focus_idx = (self.dock_focus_idx - 1) % 5
            elif "dpad_left" in acts:
                self.dock_focus_idx = 4
            elif "dpad_right" in acts and self.dock_focus_idx == 4:
                self.dock_focus_idx = 0
            elif "confirm" in acts and count > 0:
                sel_game = self.installed_games[self.home_selected_idx]
                if self.dock_focus_idx == 0:
                    self._launch_game(sel_game)
                    return
                elif self.dock_focus_idx in (1, 2, 3):
                    self._select_save_slot(sel_game.get("title", ""), self.dock_focus_idx)
                elif self.dock_focus_idx == 4:
                    self.game_data_open = True
                    self.game_data_focus = 0
        elif self.home_focus_zone == "top":
            if "dpad_left" in acts:
                if self.top_focus_idx == 5:
                    self.top_focus_idx = 3
                elif self.top_focus_idx == 3:
                    self.top_focus_idx = 2
                elif self.top_focus_idx == 2:
                    self.top_focus_idx = 0
                elif self.top_focus_idx in (0, 1):
                    self.top_focus_idx = 4
                else:
                    self.top_focus_idx = 5
            elif "dpad_right" in acts:
                if self.top_focus_idx == 4:
                    self.top_focus_idx = 1
                elif self.top_focus_idx in (0, 1):
                    self.top_focus_idx = 2
                elif self.top_focus_idx == 2:
                    self.top_focus_idx = 3
                elif self.top_focus_idx == 3:
                    self.top_focus_idx = 5
                else:
                    self.top_focus_idx = 4
            elif "dpad_up" in acts:
                if self.top_focus_idx in (1, 4):
                    self.top_focus_idx = 0
                elif self.top_focus_idx == 5:
                    self.top_focus_idx = 3
            elif "dpad_down" in acts:
                if self.top_focus_idx == 0:
                    self.top_focus_idx = 1
                elif self.top_focus_idx == 3:
                    self.top_focus_idx = 5
                else:
                    self.home_focus_zone = "games"
            elif "back" in acts:
                self.home_focus_zone = "games"
            elif "confirm" in acts:
                if self.top_focus_idx == 0:
                    self.enter_account()
                elif self.top_focus_idx == 1:
                    self.enter_settings()
                elif self.top_focus_idx == 2:
                    self.enter_friends()
                elif self.top_focus_idx == 3:
                    self.enter_shop()
                elif self.top_focus_idx == 5:
                    self._cycle_home_layout()
                else:
                    self._power_off()
                return
        else:
            hlay = self._home_layout()
            if "dpad_up" in acts:
                if hlay == "grid" and count > 0 and self.home_selected_idx - 3 >= 0:
                    self.home_selected_idx -= 3
                elif hlay == "list" and count > 0 and self.home_selected_idx > 0:
                    self.home_selected_idx -= 1
                else:
                    self.home_focus_zone = "top"
                    self.top_focus_idx = 3  # Shop button selected first
            elif "dpad_down" in acts:
                if hlay == "grid" and count > 0 and self.home_selected_idx + 3 < count:
                    self.home_selected_idx += 3
                elif hlay == "list" and count > 0 and self.home_selected_idx + 1 < count:
                    self.home_selected_idx += 1
                else:
                    self.dock_expanded = True
                    self.home_focus_zone = "dock"
                    self.dock_focus_idx = 0
            elif count > 0:
                if "dpad_right" in acts:
                    self.home_selected_idx = (self.home_selected_idx + 1) % count
                elif "dpad_left" in acts:
                    self.home_selected_idx = (self.home_selected_idx - 1) % count
                elif "confirm" in acts:
                    self._launch_game(self.installed_games[self.home_selected_idx])
                    return

        if count > 0:
            hlay = self._home_layout()
            if hlay == "grid":
                sel_row = self.home_selected_idx // 3
                target_sy = max(0, sel_row * 114 - 114)
                self.home_scroll_y += (target_sy - self.home_scroll_y) * min(1.0, dt * 10.0)
            elif hlay == "list":
                target_sy = max(0, self.home_selected_idx * 58 - 116)
                self.home_scroll_y += (target_sy - self.home_scroll_y) * min(1.0, dt * 10.0)
            target_scroll = max(0, (self.home_selected_idx - 1) * 168)
            self.home_scroll_x += (target_scroll - self.home_scroll_x) * min(1.0, dt * 10.0)
            sel_x = 104 + self.home_selected_idx * 168 - self.home_scroll_x
            self.home_box_x = Tween(self.home_box_x.value(), sel_x - 8, 0.12, "easeOutCubic")
            self.home_box_y = Tween(self.home_box_y.value(), 183 - 8, 0.12, "easeOutCubic")
            self.home_box_x.update(dt)
            self.home_box_y.update(dt)

    def _anim_rect(self, key: str, rect: pygame.Rect, active: bool) -> pygame.Rect:
        cur = self._ui_scales.get(key, 1.0)
        target = 0.93 if active else 1.0
        cur += (target - cur) * min(1.0, self._last_dt * 16.0)
        self._ui_scales[key] = cur
        if abs(cur - 1.0) < 0.002:
            return rect
        r = pygame.Rect(0, 0, max(1, int(rect.w * cur)), max(1, int(rect.h * cur)))
        r.center = rect.center
        return r

    def _theme_colors(self) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
        t = self.sys_settings.get("theme", "classic")
        if t == "dark":
            return (3, 4, 8), (14, 18, 28), (26, 36, 58), (48, 62, 92)
        if t == "bright":
            return (206, 216, 230), (136, 152, 176), (100, 128, 168), (165, 182, 206)
        if t == "sleek":
            return (14, 3, 5), (44, 14, 18), (92, 22, 30), (195, 58, 72)
        if t == "stylish":
            return (5, 12, 26), (14, 32, 54), (18, 68, 86), (48, 185, 195)
        if t == "emptiness":
            return (4, 2, 6), (24, 10, 34), (68, 18, 82), (195, 55, 210)
        if t == "sunset":
            return (22, 10, 18), (62, 26, 36), (146, 56, 44), (255, 168, 92)
        if t == "mint":
            return (6, 20, 20), (16, 48, 46), (32, 104, 92), (118, 232, 202)
        if t == "arcade":
            return (10, 6, 26), (30, 16, 62), (96, 24, 128), (64, 232, 255)
        if t == "dark_silver":
            return (8, 9, 12), (24, 27, 34), (48, 54, 68), (186, 198, 214)
        if t == "water":
            return (4, 24, 48), (12, 66, 108), (22, 114, 162), (96, 228, 255)
        if t == "digital":
            return (6, 12, 26), (14, 26, 52), (24, 48, 86), (64, 238, 255)
        if t == "lime_pulse":
            return (8, 22, 10), (20, 52, 22), (46, 112, 34), (172, 248, 68)
        if t == "bubblegum":
            return (28, 8, 20), (68, 20, 48), (132, 36, 88), (255, 148, 206)
        if t == "sunbeam":
            return (28, 24, 6), (62, 54, 14), (118, 100, 20), (255, 238, 92)
        if t == "lavender":
            return (16, 12, 34), (42, 34, 82), (78, 64, 148), (206, 192, 255)
        if t == "peach_sorbet":
            return (30, 14, 10), (72, 34, 24), (136, 68, 42), (255, 202, 148)
        if t == "sky_pop":
            return (8, 26, 46), (20, 62, 106), (38, 114, 182), (178, 234, 255)
        if t == "forteresso":
            return (26, 8, 4), (72, 22, 10), (146, 44, 18), (255, 168, 62)
        if t == "ungaland":
            return (18, 22, 8), (44, 52, 18), (88, 104, 28), (208, 232, 68)
        return (0, 0, 0), (24, 30, 44), (38, 52, 78), (72, 92, 128)

    def _draw_theme_bg(self, surf: pygame.Surface) -> None:
        bg_img = self.assets.theme_bg()
        if bg_img is not None:
            surf.blit(bg_img, (0, 0))
        else:
            surf.fill(self._theme_colors()[0])
        cur_t = self.sys_settings.get("theme", "classic")
        if cur_t in ("forteresso", "ungaland"):
            import math as _math
            _t = pygame.time.get_ticks() * 0.001
            _w, _h = surf.get_size()
            _fx = getattr(self, "_rol_fx_surf", None)
            if _fx is None or _fx.get_size() != (_w, _h):
                _fx = pygame.Surface((_w, _h), pygame.SRCALPHA)
                self._rol_fx_surf = _fx
            _fx.fill((0, 0, 0, 0))
            if cur_t == "forteresso":
                # Pulsing molten lava heat glow along bottom edge
                _pulse = 0.5 + 0.5 * _math.sin(_t * 2.2)
                _band_h = max(36, _h // 4)
                for _k in range(5):
                    _bh = int(_band_h * (1.0 - _k * 0.18))
                    _ba = int((18 + 14 * _pulse) * (0.45 + 0.15 * _k))
                    pygame.draw.rect(_fx, (255, 86, 16, min(70, _ba)), (0, _h - _bh, _w, _bh))
                # Rising volcanic embers & drifting ash
                for _i in range(28):
                    _seed = _i * 1.73205
                    _spd = 0.065 + (_i % 5) * 0.018
                    _prog = (_t * _spd + _seed * 0.37) % 1.0
                    _ey = int(_h * (1.04 - _prog * 1.10))
                    _ex = int(((_i * 97 + 43) % _w) + _math.sin(_t * (1.4 + (_i % 3) * 0.4) + _seed) * (10 + (_i % 4) * 5)) % _w
                    _fade = max(0.0, min(1.0, (1.0 - _prog) * 1.4)) * max(0.0, min(1.0, _prog * 5.0))
                    if _i % 4 == 0:
                        _r = 2 if _w <= 640 else 3
                        _ca = int(120 * _fade)
                        pygame.draw.circle(_fx, (38, 22, 18, _ca), (_ex, _ey), _r)
                    else:
                        _r = (1 if _i % 3 else 2) if _w <= 640 else (2 if _i % 3 else 3)
                        _gl = int(65 * _fade)
                        _ca = int(215 * _fade)
                        pygame.draw.circle(_fx, (255, 118, 22, _gl), (_ex, _ey), _r + 2)
                        _col = (255, 222, 108, _ca) if _i % 3 == 0 else (255, 146, 42, _ca)
                        pygame.draw.circle(_fx, _col, (_ex, _ey), _r)
            else:
                # Ungaland: drifting radioactive toxic haze & rising glowing spores
                _pulse = 0.5 + 0.5 * _math.sin(_t * 1.35)
                _band_h = max(40, _h // 3)
                for _k in range(4):
                    _by = int(_h * 0.62 + _k * (_band_h * 0.22) + _math.sin(_t * 0.7 + _k) * 8)
                    _ba = int((12 + 10 * _pulse) * (0.6 + 0.12 * _k))
                    pygame.draw.rect(_fx, (186, 218, 52, min(48, _ba)), (0, _by, _w, max(18, _band_h // 2)))
                for _i in range(22):
                    _seed = _i * 2.137
                    _spd = 0.038 + (_i % 4) * 0.014
                    _prog = (_t * _spd + _seed * 0.29) % 1.0
                    _ey = int(_h * (1.03 - _prog * 1.08))
                    _ex = int(((_i * 113 + 29) % _w) + _math.sin(_t * (0.9 + (_i % 3) * 0.28) + _seed) * (14 + (_i % 4) * 6)) % _w
                    _fade = max(0.0, min(1.0, (1.0 - _prog) * 1.3)) * max(0.0, min(1.0, _prog * 4.5))
                    _r = (2 if _i % 3 else 3) if _w <= 640 else (3 if _i % 3 else 5)
                    pygame.draw.circle(_fx, (198, 232, 64, int(52 * _fade)), (_ex, _ey), _r + 3)
                    pygame.draw.circle(_fx, (226, 250, 96, int(175 * _fade)), (_ex, _ey), _r)
            surf.blit(_fx, (0, 0))

    def _draw_themed_card(
        self,
        surf: pygame.Surface,
        rect: pygame.Rect,
        fill_col: tuple[int, int, int],
        border_col: tuple[int, int, int],
        border_w: int = 1,
        radius: int = 8,
        is_foc: bool = False,
    ) -> None:
        cur_t = self.sys_settings.get("theme", "classic")
        is_water = cur_t == "water"
        is_digital = cur_t == "digital"
        rad = max(radius, min(rect.h // 2, 16)) if is_water else (4 if is_digital else (6 if cur_t == "arcade" else radius))
        pygame.draw.rect(surf, fill_col, rect, border_radius=rad)
        bcol = border_col
        if is_water and rect.w > 18 and rect.h > 14:
            # Zero-allocation bubble-esque top specular arc + droplet highlight
            gloss_col = (210, 252, 255) if is_foc else (142, 232, 252)
            pygame.draw.line(surf, gloss_col, (rect.x + rad, rect.y + 3), (rect.right - rad, rect.y + 3), 2)
            pygame.draw.circle(surf, (235, 255, 255), (rect.x + max(8, rad // 2 + 4), rect.y + 6), 2)
            bcol = (155, 248, 255) if is_foc else (105, 224, 255)
        elif is_digital and rect.w > 20 and rect.h > 14:
            # Zero-allocation cyber HUD corner bracket ticks
            tk = min(10, rect.h // 3)
            tc = (145, 102, 255) if is_foc else (68, 242, 255)
            pygame.draw.line(surf, tc, (rect.x + 2, rect.y + 2), (rect.x + 2 + tk, rect.y + 2), 2)
            pygame.draw.line(surf, tc, (rect.x + 2, rect.y + 2), (rect.x + 2, rect.y + 2 + tk), 2)
            pygame.draw.line(surf, tc, (rect.right - 2 - tk, rect.bottom - 2), (rect.right - 2, rect.bottom - 2), 2)
            pygame.draw.line(surf, tc, (rect.right - 2, rect.bottom - 2 - tk), (rect.right - 2, rect.bottom - 2), 2)
            bcol = (170, 128, 255) if is_foc else (64, 238, 255)
        elif cur_t == "sunset" and rect.w > 20 and rect.h > 14:
            # Zero-allocation warm horizon glow + apricot top rim
            pygame.draw.line(surf, (255, 214, 146) if is_foc else (255, 152, 92), (rect.x + rad, rect.bottom - 3), (rect.right - rad, rect.bottom - 3), 2)
            pygame.draw.line(surf, (255, 198, 134), (rect.x + rad + 4, rect.y + 3), (rect.right - rad - 4, rect.y + 3), 1)
            bcol = (255, 206, 128) if is_foc else (255, 148, 92)
        elif cur_t == "mint" and rect.w > 18 and rect.h > 14:
            # Zero-allocation frosted seafoam sheen + jade dew dot
            pygame.draw.line(surf, (212, 255, 240) if is_foc else (126, 236, 204), (rect.x + rad, rect.y + 3), (rect.right - rad, rect.y + 3), 1)
            pygame.draw.circle(surf, (200, 255, 236), (rect.right - max(8, rad), rect.y + 6), 2)
            bcol = (182, 252, 228) if is_foc else (112, 228, 196)
        elif cur_t == "arcade" and rect.w > 20 and rect.h > 14:
            # Zero-allocation dual synthwave cyan/magenta stripes
            pygame.draw.line(surf, (82, 242, 255), (rect.x + rad, rect.y + 2), (rect.right - rad, rect.y + 2), 2)
            pygame.draw.line(surf, (238, 72, 218), (rect.x + rad, rect.bottom - 3), (rect.right - rad, rect.bottom - 3), 2)
            bcol = (255, 118, 240) if is_foc else (78, 236, 255)
        elif cur_t == "dark_silver" and rect.w > 20 and rect.h > 14:
            # Zero-allocation brushed chrome specular top & edge sheen
            pygame.draw.line(surf, (242, 248, 255) if is_foc else (188, 198, 214), (rect.x + rad, rect.y + 3), (rect.right - rad, rect.y + 3), 1)
            pygame.draw.line(surf, (132, 142, 160), (rect.x + rad + 6, rect.bottom - 3), (rect.right - rad - 6, rect.bottom - 3), 1)
            bcol = (232, 240, 252) if is_foc else (168, 180, 198)
        elif cur_t == "forteresso" and rect.w > 20 and rect.h > 14:
            import math as _math
            _p = 0.5 + 0.5 * _math.sin(pygame.time.get_ticks() * 0.004)
            _em = (255, int(148 + 68 * _p), int(48 + 46 * _p))
            pygame.draw.line(surf, _em if is_foc else (238, 108, 32), (rect.x + rad, rect.bottom - 2), (rect.right - rad, rect.bottom - 2), 2)
            pygame.draw.line(surf, (255, 198, 104), (rect.x + rad + 4, rect.y + 2), (rect.right - rad - 4, rect.y + 2), 1)
            bcol = (255, 214, 118) if is_foc else (238, 118, 42)
        elif cur_t == "ungaland" and rect.w > 20 and rect.h > 14:
            import math as _math
            _p = 0.5 + 0.5 * _math.sin(pygame.time.get_ticks() * 0.0028)
            _tx = (int(176 + 52 * _p), int(214 + 34 * _p), 64)
            pygame.draw.line(surf, _tx if is_foc else (152, 184, 52), (rect.x + rad, rect.y + 2), (rect.right - rad, rect.y + 2), 2)
            pygame.draw.line(surf, (198, 224, 72), (rect.x + rad + 4, rect.bottom - 2), (rect.right - rad - 4, rect.bottom - 2), 1)
            bcol = (224, 248, 92) if is_foc else (164, 194, 56)
        pygame.draw.rect(surf, (255, 225, 100) if is_foc else bcol, rect, border_w, border_radius=rad)

    def draw_home(self, surf: pygame.Surface) -> None:
        self._draw_theme_bg(surf)

        title_font = self.assets.font("Roboto-Regular.ttf", 18)
        dock_s_font = self.assets.font("Roboto-Regular.ttf", 12)
        dock_m_font = self.assets.font("Roboto-Regular.ttf", 13)
        dock_top = int(442 - self.dock_anim * 130)

        _hbg, _hpanel, _hcard, _hacc = self._theme_colors()
        hlay = self._home_layout()
        lp_base = self._home_layout_rect()
        lp_foc = bool(self.ctrl.active_device() and self.home_focus_zone == "top" and self.top_focus_idx == 5)
        lp_r = self._anim_rect("home_lay_pill", lp_base, lp_foc or lp_base.collidepoint(self._last_mouse_pos))
        self._draw_themed_card(surf, lp_r, _hcard, _hacc, 2 if lp_foc else 1, 8, is_foc=lp_foc)
        lp_font = self.assets.font("Roboto-Regular.ttf", 11)
        self._blit_text_centered(surf, lp_font.render(f"Layout: {hlay.title()} ({self._layout_btn_hint()})", True, (235, 242, 255)), lp_r.center)

        if not self.installed_games:
            empty_txt = title_font.render("No games installed yet", True, (170, 175, 190))
            surf.blit(empty_txt, empty_txt.get_rect(center=(NATIVE_W // 2, 260)))
        elif hlay == "horizontal":
            spin_base = self.home_spin_y.value()
            scale_base = self.home_icon_scale.value()
            for i, game in enumerate(self.installed_games):
                gx = int(104 + i * 168 - self.home_scroll_x)
                is_sel = i == self.home_selected_idx
                bob_y = int(math.sin(self.home_anim_time * 2.8) * 4) if is_sel else 0
                gy = 165 + bob_y
                thumb = self.assets.load_game_icon(game, (128, 128))
                ay = spin_base + (math.sin(self.home_anim_time * 2.1) * 14.0 if is_sel else 0.0)
                tx = (math.cos(self.home_anim_time * 1.6) * 6.0 if is_sel else 0.0)
                sc = scale_base * (1.06 if is_sel else 0.94)
                icon_3d_surf = self.icon_3d.render(
                    thumb,
                    size=128,
                    angle_y_deg=ay,
                    tilt_x_deg=tx,
                    scale=sc,
                    alpha=255 if is_sel else 175,
                )
                _dl_st = self._get_game_download_state(game)
                if _dl_st is not None:
                    icon_3d_surf = self._grey_surface(icon_3d_surf)
                surf.blit(icon_3d_surf, (gx, gy))
                if _dl_st is not None:
                    self._draw_tile_dl_bar(surf, pygame.Rect(gx + 10, gy + 132, 108, 6), _dl_st)

            box = pygame.transform.smoothscale(self.assets.img("BorderButtonUi.png"), (144, 144))
            surf.blit(box, (int(self.home_box_x.value()), int(self.home_box_y.value()) - 18))

            sel_game = self.installed_games[self.home_selected_idx]
            gt_surf = title_font.render(sel_game.get("title", "Unknown"), True, (245, 248, 255))
            surf.blit(gt_surf, gt_surf.get_rect(center=(NATIVE_W // 2, dock_top - 22)))
        elif hlay == "grid":
            g_font = self.assets.font("Roboto-Regular.ttf", 11)
            surf.set_clip(pygame.Rect(0, 158, NATIVE_W, 244))
            for i, game in enumerate(self.installed_games):
                col = i % 3
                row = i // 3
                rx = 64 + col * 180
                ry = 162 + row * 114 - int(self.home_scroll_y)
                r_base = pygame.Rect(rx, ry, 160, 102)
                is_sel = i == self.home_selected_idx
                r = self._anim_rect(f"hg_{i}", r_base, is_sel or r_base.collidepoint(self._last_mouse_pos))
                pygame.draw.rect(surf, _hcard if is_sel else _hpanel, r, border_radius=12)
                pygame.draw.rect(surf, (255, 225, 100) if is_sel else _hacc, r, 3 if is_sel else 1, border_radius=12)
                thumb = self.assets.load_game_icon(game, (72, 72))
                _dl_st = self._get_game_download_state(game)
                if _dl_st is not None:
                    thumb = self._grey_surface(thumb)
                surf.blit(thumb, thumb.get_rect(center=(r.centerx, r.y + 42)))
                if _dl_st is not None:
                    self._draw_tile_dl_bar(surf, pygame.Rect(r.x + 18, r.bottom - 28, r.w - 36, 6), _dl_st)
                gname = str(game.get("title", "Unknown"))[:22]
                self._blit_text_centered(surf, g_font.render(gname, True, (255, 255, 255)), (r.centerx, r.bottom - 14))
            surf.set_clip(None)
        else:
            l_font = self.assets.font("Roboto-Regular.ttf", 13)
            s_font = self.assets.font("Roboto-Regular.ttf", 11)
            surf.set_clip(pygame.Rect(0, 158, NATIVE_W, 244))
            for i, game in enumerate(self.installed_games):
                ry = 162 + i * 58 - int(self.home_scroll_y)
                r_base = pygame.Rect(60, ry, 520, 52)
                is_sel = i == self.home_selected_idx
                r = self._anim_rect(f"hl_{i}", r_base, is_sel or r_base.collidepoint(self._last_mouse_pos))
                pygame.draw.rect(surf, _hcard if is_sel else _hpanel, r, border_radius=10)
                pygame.draw.rect(surf, (255, 225, 100) if is_sel else _hacc, r, 3 if is_sel else 1, border_radius=10)
                thumb = self.assets.load_game_icon(game, (40, 40))
                surf.blit(thumb, thumb.get_rect(midleft=(r.x + 12, r.centery)))
                surf.blit(l_font.render(str(game.get("title", "Unknown")), True, (255, 255, 255)), (r.x + 64, r.y + 8))
                plays = int(game.get("play_count", 0))
                mins = int(float(game.get("time_played_sec", 0.0)) // 60)
                meta = s_font.render(f"Plays: {plays}   |   {mins} min played", True, (185, 205, 235))
                surf.blit(meta, (r.x + 64, r.y + 30))
            surf.set_clip(None)

        # Single unified X-brand bottom menu graphic + anchored Controller graphic
        dock_s_font = self.assets.font("Roboto-Regular.ttf", 11)
        online_cnt = len(self.online_friends_cache)

        surf.blit(self.assets.img("BottomDockPanel.png"), (0, dock_top))

        # Game Data Management button in left gap (symmetric to Controller button)
        _gd_foc = bool(self.ctrl.active_device() and self.home_focus_zone == "dock" and self.dock_focus_idx == 4)
        self._draw_game_data_btn(surf, self._game_data_btn_rect(dock_top), focused=_gd_foc)

        # Anchored controller graphic in empty space between Center & Right tabs
        ctrl_icon = self.assets.img("ControllerButton.png")
        surf.blit(ctrl_icon, (419, dock_top + 2))
        if self.ctrl.active_device():
            pygame.draw.circle(surf, (95, 225, 255), (436, dock_top + 19), 18, 1)

        # Tab labels aligned onto the 3 top tabs of BottomDockPanel.png
        f_lbl = dock_s_font.render(f"Friends Online ({online_cnt})", True, (220, 238, 255))
        self._blit_text_centered(surf, f_lbl, (106, dock_top + 21))

        mid_txt = "▼  Close Menu" if self.dock_anim >= 0.4 else "▲  Game Info"
        m_lbl = dock_s_font.render(mid_txt, True, (235, 245, 255))
        self._blit_text_centered(surf, m_lbl, (320, dock_top + 18))

        if self.dock_anim >= 0.35 and self.ctrl.active_device() and self.home_focus_zone == "dock" and self.dock_focus_idx == 0:
            pygame.draw.rect(surf, (255, 225, 100), (476, dock_top + 11, 112, 21), 2, border_radius=7)
        s_lbl = dock_s_font.render("Start Game", True, (230, 245, 255))
        self._blit_text_centered(surf, s_lbl, (532, dock_top + 21))

        if self.dock_anim >= 0.35:
            # Left column: Online friends (prioritizing those playing selected game)
            sel_title = self.installed_games[self.home_selected_idx].get("title", "") if self.installed_games else ""
            if not self.online_friends_cache:
                self._blit_text_centered(surf, dock_s_font.render("No friends online", True, (145, 160, 185)), (111, dock_top + 74))
            else:
                sorted_fr = sorted(
                    self.online_friends_cache,
                    key=lambda f: 0 if f.get("current_game") == sel_title and sel_title else 1,
                )[:4]
                for fi, fr in enumerate(sorted_fr):
                    fy = dock_top + 56 + fi * 24
                    cur_g = fr.get("current_game", "")
                    is_playing_this = bool(sel_title and cur_g == sel_title)
                    col = (95, 235, 155) if is_playing_this else (210, 222, 242)
                    tag = f" ({cur_g})" if cur_g else " (Menu)"
                    self._blit_text_centered(surf, dock_s_font.render(f"* {fr.get('name', '')}{tag}"[:22], True, col), (111, fy))

            # Center column: Clean un-dimmed game banner (info & delete live in Game Data Management)
            if self.installed_games:
                sel_game = self.installed_games[self.home_selected_idx]
                _bn_ref = str(sel_game.get('thumb', '')).strip()
                if _bn_ref:
                    _bn_r = pygame.Rect(228, dock_top + 48, 184, 96)
                    _bn_s = self.assets.load_thumb(_bn_ref, (_bn_r.w, _bn_r.h))
                    surf.blit(_bn_s, _bn_r.topleft)
                    pygame.draw.rect(surf, (92, 124, 172), _bn_r, 1, border_radius=6)

                # Right column: 3 Save Files (start game is triggered from the top tab)
                save_state = self._get_game_save_state(sel_game.get("title", ""))
                sel_slot = int(save_state.get("selected", 1))
                used_slots = set(save_state.get("used", [1]))
                for slot in (1, 2, 3):
                    sy = dock_top + 48 + (slot - 1) * 35
                    s_rect = pygame.Rect(448, sy, 162, 30)
                    is_s = slot == sel_slot
                    has_f = bool(self.ctrl.active_device() and self.dock_focus_idx == slot)
                    pygame.draw.rect(surf, (38, 66, 112) if is_s else (22, 28, 42), s_rect, border_radius=6)
                    pygame.draw.rect(surf, (255, 225, 100) if has_f else ((110, 185, 255) if is_s else (55, 70, 96)), s_rect, 2 if has_f else 1, border_radius=6)
                    tag = "Selected" if is_s else ("Switch" if slot in used_slots else "New File")
                    s_txt = dock_s_font.render(f"File {slot} - {tag}", True, (255, 255, 255) if is_s else (185, 200, 220))
                    self._blit_text_centered(surf, s_txt, s_rect.center)

        surf.blit(self.assets.img("BarTopHome.png"), (-1, int(self.home_topbar_y.value())))
        surf.blit(self.assets.img("FlipX_HeaderMenu.png"), (0, int(self.home_logo_y.value())))
        self.btn_home_power.draw(surf)
        self.btn_home_account.draw(surf)
        self.btn_home_settings.draw(surf)
        self.btn_home_friends.draw(surf)
        self.btn_home_shop.draw(surf)
        if self.home_focus_zone == "top" and self.top_focus_idx < 5:
            top_btn = (self.btn_home_account, self.btn_home_settings, self.btn_home_friends, self.btn_home_shop, self.btn_home_power)[self.top_focus_idx]
            tr = top_btn.rect
            pygame.draw.rect(surf, (255, 225, 100), tr.inflate(6, 6), 2, border_radius=12)

        uid_font = self.assets.font("Roboto-Regular.ttf", 17)
        if self.account.get("created") and self.account.get("name"):
            uid_label = f"User: {self.account['name']}"
        else:
            uid_label = "Create your Account"
        uid_surf = uid_font.render(uid_label, True, (255, 255, 255))
        self._blit_text_centered(surf, uid_surf, (146, int(self.home_userid_y.value())))
        self._draw_game_data_modal(surf)



    # -----------------------------------------------------------------------
    # ACCOUNT Scene (Sign Up / Sign In when logged out; Profile / New / Log Out when signed in)
    # -----------------------------------------------------------------------
    def _get_pfp_surf(self, pfp_key: str, size: int) -> pygame.Surface | None:
        pfp_key = (pfp_key or DEFAULT_PFP).strip() or DEFAULT_PFP
        ck = (pfp_key, size)
        if ck in self._pfp_cache:
            return self._pfp_cache[ck]
        if pfp_key == "custom" and CUSTOM_AVATAR_PNG.is_file():
            try:
                raw = pygame.image.load(str(CUSTOM_AVATAR_PNG)).convert_alpha()
                scaled = pygame.transform.smoothscale(raw, (size, size))
                self._pfp_cache[ck] = scaled
                return scaled
            except Exception:
                pass
        for key, _label, rel_path in AVAILABLE_PFPS:
            if key == pfp_key:
                raw = self.assets.img(rel_path)
                scaled = pygame.transform.smoothscale(raw, (size, size))
                self._pfp_cache[ck] = scaled
                return scaled
        return None

    def _init_account(self) -> None:
        self.acc_close_y = Tween(-86, 2, 0.25, "linear")
        self.btn_acc_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self.btn_acc_confirm = AnimatedButton(self.assets.img("Confirm.png"), 288, 402)
        self.btn_acc_cancel = AnimatedButton(self.assets.img("Cancel.png"), 210, 402)

        self.acc_logged_in = bool(self.account.get("created"))
        self.acc_mode = "profile" if self.acc_logged_in else "signup"  # "signup" | "signin" | "profile"
        self.acc_active_field = "name"  # "name" | "uid"
        self.draft_name = ""
        self.draft_uid_input = ""
        self.draft_pfp = DEFAULT_PFP
        self.acc_customize_return = "profile"
        self.generated_uid = random.randint(100000000, 999999999)
        self.acc_focus = "new_acc" if self.acc_logged_in else "name"
        self.acc_confirm_delete = False  # close|new_acc|logout|tab_signup|tab_signin|name|uid|confirm|cancel

    def enter_account(self) -> None:
        if getattr(self, "scene", "") not in ("", "ACCOUNT"):
            self.play_sfx("next")
        self.scene = "ACCOUNT"
        self._init_account()

    def _load_accounts_db(self) -> list[dict[str, Any]]:
        db = load_json(ACCOUNTS_DB_FILE, [])
        return db if isinstance(db, list) else []

    def _sign_up_account(self) -> bool:
        name = self.draft_name.strip()
        if not name:
            self.set_status("Please enter a username.", 2.5)
            return False

        uid = self.generated_uid
        chosen_pfp = (self.draft_pfp or DEFAULT_PFP).strip() or DEFAULT_PFP
        self.draft_pfp = chosen_pfp
        status, res = api_request("POST", "/api/signup", {"name": name, "uniqueID": uid, "pfp": chosen_pfp})
        if status == 409:
            uid = random.randint(100000000, 999999999)
            status, res = api_request("POST", "/api/signup", {"name": name, "uniqueID": uid, "pfp": self.draft_pfp})
        if status not in (200, 201):
            self.set_status(res.get("error", "Could not register account online."), 3.5)
            return False

        db = self._load_accounts_db()
        if not any(int(a.get("uniqueID", 0)) == uid for a in db):
            db.append({"name": name, "uniqueID": uid, "favorite_game": "None yet", "pfp": self.draft_pfp})
            save_json(ACCOUNTS_DB_FILE, db)

        self.account["name"] = name
        self.account["uniqueID"] = uid
        self.account["pfp"] = self.draft_pfp
        self.account["itch_username"] = ITCH_USERNAME
        self.account["created"] = True
        save_json(ACCOUNT_FILE, self.account)
        self.store_struct["AccountID"] = uid
        save_json(STORE_STRUCT_FILE, self.store_struct)
        self.set_status(f"Welcome, {name}!", 2.5)
        return True

    def _sign_in_account(self) -> bool:
        name = self.draft_name.strip()
        uid_str = self.draft_uid_input.strip()
        if not name or not uid_str.isdigit():
            self.set_status("Enter your username and 9-digit Unique ID.", 3.0)
            return False

        uid = int(uid_str)
        status, res = api_request("POST", "/api/signin", {"name": name, "uniqueID": uid})
        if status != 200:
            self.set_status(res.get("error", "Account not found."), 3.5)
            return False

        self.account["name"] = res["name"]
        self.account["uniqueID"] = int(res["uniqueID"])
        self.account["pfp"] = str(res.get("pfp", "")).strip() or DEFAULT_PFP
        self.account["itch_username"] = ITCH_USERNAME
        self.account["created"] = True
        save_json(ACCOUNT_FILE, self.account)
        self.store_struct["AccountID"] = int(res["uniqueID"])
        save_json(STORE_STRUCT_FILE, self.store_struct)
        self.set_status(f"Signed in as {res['name']}!", 2.5)
        return True

    def _log_out_account(self) -> None:
        if self.account.get("uniqueID"):
            threading.Thread(
                target=api_request,
                args=("POST", "/api/heartbeat", {"uniqueID": self.account["uniqueID"], "status": "offline"}),
                daemon=True,
            ).start()
        self.account["created"] = False
        self.account["name"] = ""
        self.account["uniqueID"] = 0
        self.account["pfp"] = ""
        save_json(ACCOUNT_FILE, self.account)
        self.store_struct["AccountID"] = 0
        save_json(STORE_STRUCT_FILE, self.store_struct)
        self._init_account()
        self.set_status("Logged out.", 2.5)

    def _delete_account(self) -> None:
        uid = int(self.account.get("uniqueID", 0))
        name = str(self.account.get("name", ""))
        if uid:
            status, res = api_request("POST", "/api/account/delete", {"uniqueID": uid, "name": name})
            if status not in (200, 404, 0):
                self.set_status(res.get("error", "Could not delete account."), 3.0)
                return
            db = [a for a in self._load_accounts_db() if int(a.get("uniqueID", 0)) != uid]
            save_json(ACCOUNTS_DB_FILE, db)

            uid_key = str(uid)
            if uid_key in self.save_slots_data:
                del self.save_slots_data[uid_key]
                save_json(SAVES_FILE, self.save_slots_data)
            if GAMES_DIR.exists():
                for sf in GAMES_DIR.rglob(f"save_{uid}_file_*.json"):
                    try:
                        sf.unlink()
                    except OSError:
                        pass
                for sd in GAMES_DIR.rglob(f".web_storage_save_{uid}_file_*"):
                    if sd.is_dir():
                        shutil.rmtree(sd, ignore_errors=True)

        self.account["created"] = False
        self.account["name"] = ""
        self.account["uniqueID"] = 0
        self.account["pfp"] = ""
        save_json(ACCOUNT_FILE, self.account)
        self.store_struct["AccountID"] = 0
        save_json(STORE_STRUCT_FILE, self.store_struct)
        self._init_account()
        self.set_status("Account deleted and ID freed.", 3.0)

    def _ensure_account_registered_online(self, uid: int, name: str, pfp: str = "") -> tuple[int, dict[str, Any]]:
        """Auto-register a locally logged-in account on the online server if its DB row is missing."""
        clean_name = str(name or "").strip()
        if not uid or uid < 100000000 or uid > 999999999 or not clean_name:
            return 0, {}
        chosen_pfp = str(pfp or DEFAULT_PFP).strip() or DEFAULT_PFP
        st, res = api_request("POST", "/api/signup", {"name": clean_name, "uniqueID": int(uid), "pfp": chosen_pfp})
        return st, (res if isinstance(res, dict) else {})

    def _save_customize(self) -> None:
        new_name = self.draft_name.strip()
        if not new_name:
            self.set_status("Username cannot be empty.", 2.5)
            return
        if self.acc_customize_return == "signup":
            self.acc_mode = "signup"
            self.acc_focus = "name"
            self.set_status("Updated sign-up details.", 2.0)
            return
        chosen_pfp = (self.draft_pfp or DEFAULT_PFP).strip() or DEFAULT_PFP
        self.draft_pfp = chosen_pfp
        uid = int(self.account.get("uniqueID", 0))
        status_msg = "Account customized!"
        if uid:
            status, res = api_request("POST", "/api/account/update", {"uniqueID": uid, "name": new_name, "pfp": chosen_pfp})
            if status == 404:
                self._ensure_account_registered_online(uid, new_name, chosen_pfp)
                status, res = api_request("POST", "/api/account/update", {"uniqueID": uid, "name": new_name, "pfp": chosen_pfp})
            if status == 404:
                status_msg = "Saved locally! Online sync will retry later."
            elif status not in (200, 0):
                self.set_status(res.get("error", "Could not update account online."), 3.0)
                return
        self.account["name"] = new_name
        self.account["pfp"] = chosen_pfp
        save_json(ACCOUNT_FILE, self.account)
        db = self._load_accounts_db()
        for a in db:
            if int(a.get("uniqueID", 0)) == uid:
                a["name"] = new_name
                a["pfp"] = chosen_pfp
        save_json(ACCOUNTS_DB_FILE, db)
        self.acc_mode = "profile"
        self.acc_focus = "customize"
        self.set_status(status_msg, 2.5)

    def update_account(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        acts = self.ctrl_actions
        if self.acc_mode == "profile":
            if "back" in acts and self.acc_logged_in:
                self.acc_confirm_delete = False
                if self.acc_focus == "close":
                    self.enter_home()
                    return
                self.acc_focus = "close"
            elif "dpad_up" in acts:
                self.acc_confirm_delete = False
                if self.acc_focus == "customize":
                    self.acc_focus = "new_acc"
                elif self.acc_focus == "delete_acc":
                    self.acc_focus = "logout"
                elif self.acc_logged_in:
                    self.acc_focus = "close"
            elif "dpad_down" in acts:
                self.acc_confirm_delete = False
                if self.acc_focus == "close":
                    self.acc_focus = "new_acc"
                elif self.acc_focus == "new_acc":
                    self.acc_focus = "customize"
                elif self.acc_focus == "logout":
                    self.acc_focus = "delete_acc"
            elif "dpad_left" in acts or "dpad_right" in acts:
                self.acc_confirm_delete = False
                if self.acc_focus in ("new_acc", "logout"):
                    self.acc_focus = "logout" if self.acc_focus == "new_acc" else "new_acc"
                elif self.acc_focus in ("customize", "delete_acc"):
                    self.acc_focus = "delete_acc" if self.acc_focus == "customize" else "customize"
            elif "confirm" in acts:
                if self.acc_focus == "close" and self.acc_logged_in:
                    self.enter_home()
                    return
                elif self.acc_focus == "logout":
                    self._log_out_account()
                    return
                elif self.acc_focus == "customize":
                    self.acc_customize_return = "profile"
                    self.draft_name = str(self.account.get("name", ""))
                    self.draft_pfp = str(self.account.get("pfp", ""))
                    self.acc_mode = "customize"
                    self.acc_focus = "cust_name"
                    return
                elif self.acc_focus == "delete_acc":
                    if not self.acc_confirm_delete:
                        self.acc_confirm_delete = True
                        self.set_status("Press Confirm again to permanently delete account.", 3.0)
                    else:
                        self._delete_account()
                    return
                else:
                    self.acc_logged_in = True
                    self.acc_mode = "signup"
                    self.acc_active_field = "name"
                    self.acc_focus = "name"
                    self.draft_name = ""
                    self.draft_uid_input = ""
                    self.draft_pfp = ""
                    return
        elif self.acc_mode == "customize":
            n_pfps = len(AVAILABLE_PFPS)
            valid_focus = {"cust_close", "cust_name", "cust_back", "cust_avatar", "cust_save"} | {f"pfp_{i}" for i in range(n_pfps)}
            if self.acc_focus not in valid_focus:
                self.acc_focus = "cust_name"
            if "back" in acts:
                self.acc_mode = self.acc_customize_return
                self.acc_focus = "customize" if self.acc_mode == "profile" else "name"
                return
            elif "dpad_up" in acts:
                if self.acc_focus.startswith("pfp_"):
                    idx = int(self.acc_focus.split("_")[1])
                    if idx < 3:
                        self.acc_focus = "cust_name"
                    else:
                        self.acc_focus = f"pfp_{idx - 3}"
                elif self.acc_focus == "cust_back":
                    self.acc_focus = f"pfp_{min(3, n_pfps - 1)}"
                elif self.acc_focus == "cust_avatar":
                    self.acc_focus = f"pfp_{min(4, n_pfps - 1)}"
                elif self.acc_focus == "cust_save":
                    self.acc_focus = f"pfp_{min(5, n_pfps - 1)}"
                elif self.acc_focus == "cust_name":
                    self.acc_focus = "cust_close"
            elif "dpad_down" in acts:
                if self.acc_focus == "cust_close":
                    self.acc_focus = "cust_name"
                elif self.acc_focus == "cust_name":
                    self.acc_focus = "pfp_1" if n_pfps > 1 else "pfp_0"
                elif self.acc_focus.startswith("pfp_"):
                    idx = int(self.acc_focus.split("_")[1])
                    if idx + 3 < n_pfps:
                        self.acc_focus = f"pfp_{idx + 3}"
                    else:
                        col = idx % 3
                        self.acc_focus = "cust_back" if col == 0 else ("cust_avatar" if col == 1 else "cust_save")
            elif "dpad_left" in acts:
                if self.acc_focus.startswith("pfp_"):
                    idx = int(self.acc_focus.split("_")[1])
                    row_start = (idx // 3) * 3
                    row_len = min(3, n_pfps - row_start)
                    self.acc_focus = f"pfp_{row_start + ((idx - row_start - 1) % row_len)}"
                elif self.acc_focus in ("cust_back", "cust_avatar", "cust_save"):
                    row_btns = ("cust_back", "cust_avatar", "cust_save")
                    self.acc_focus = row_btns[(row_btns.index(self.acc_focus) - 1) % len(row_btns)]
            elif "dpad_right" in acts:
                if self.acc_focus.startswith("pfp_"):
                    idx = int(self.acc_focus.split("_")[1])
                    row_start = (idx // 3) * 3
                    row_len = min(3, n_pfps - row_start)
                    self.acc_focus = f"pfp_{row_start + ((idx - row_start + 1) % row_len)}"
                elif self.acc_focus in ("cust_back", "cust_avatar", "cust_save"):
                    row_btns = ("cust_back", "cust_avatar", "cust_save")
                    self.acc_focus = row_btns[(row_btns.index(self.acc_focus) + 1) % len(row_btns)]
            elif "confirm" in acts:
                if self.acc_focus in ("cust_close", "cust_back"):
                    self.acc_mode = self.acc_customize_return
                    self.acc_focus = "customize" if self.acc_mode == "profile" else "name"
                elif self.acc_focus == "cust_name":
                    self._open_vk("acc_name")
                elif self.acc_focus.startswith("pfp_"):
                    idx = int(self.acc_focus.split("_")[1])
                    if 0 <= idx < n_pfps:
                        self.draft_pfp = AVAILABLE_PFPS[idx][0]
                elif self.acc_focus == "cust_avatar":
                    self.enter_avatar_maker()
                elif self.acc_focus == "cust_save":
                    self._save_customize()
                return
        elif self.acc_mode in ("signup", "signin"):
            order = (["close"] if self.acc_logged_in else []) + ["tab_signup", "name"]
            if self.acc_mode == "signin":
                order.append("uid")
            else:
                order.append("cust_btn")
            order.append("confirm")
            if self.acc_logged_in:
                order.append("cancel")
            if self.acc_focus not in order and self.acc_focus != "tab_signin":
                self.acc_focus = "name"

            if "back" in acts and self.acc_logged_in:
                if self.acc_focus == "close":
                    self.enter_home()
                    return
                self.acc_focus = "close"
            elif "dpad_up" in acts:
                if self.acc_focus == "tab_signin":
                    self.acc_focus = "close" if self.acc_logged_in else "tab_signin"
                elif self.acc_focus == "cancel":
                    self.acc_focus = "uid" if self.acc_mode == "signin" else "name"
                else:
                    idx = order.index(self.acc_focus)
                    self.acc_focus = order[(idx - 1) % len(order)]
            elif "dpad_down" in acts:
                if self.acc_focus == "tab_signin":
                    self.acc_focus = "name"
                elif self.acc_focus == "cancel":
                    self.acc_focus = order[0]
                else:
                    idx = order.index(self.acc_focus)
                    self.acc_focus = order[(idx + 1) % len(order)]
            elif "dpad_left" in acts or "dpad_right" in acts:
                if self.acc_focus in ("tab_signup", "tab_signin"):
                    self.acc_focus = "tab_signin" if self.acc_focus == "tab_signup" else "tab_signup"
                    self.acc_mode = "signin" if self.acc_focus == "tab_signin" else "signup"
                    self.acc_active_field = "name"
                elif self.acc_focus in ("confirm", "cancel") and self.acc_logged_in:
                    self.acc_focus = "cancel" if self.acc_focus == "confirm" else "confirm"
            elif "confirm" in acts:
                if self.acc_focus == "close" and self.acc_logged_in:
                    self.enter_home()
                    return
                elif self.acc_focus == "cancel" and self.acc_logged_in:
                    self.enter_home()
                    return
                elif self.acc_focus == "tab_signup":
                    self.acc_mode = "signup"
                    self.acc_active_field = "name"
                elif self.acc_focus == "tab_signin":
                    self.acc_mode = "signin"
                    self.acc_active_field = "name"
                elif self.acc_focus == "name":
                    self.acc_active_field = "name"
                    self._open_vk("acc_name")
                    return
                elif self.acc_focus == "uid" and self.acc_mode == "signin":
                    self.acc_active_field = "uid"
                    self._open_vk("acc_uid")
                    return
                elif self.acc_focus == "cust_btn" and self.acc_mode == "signup":
                    self.acc_customize_return = "signup"
                    self.acc_mode = "customize"
                    self.acc_focus = "cust_name"
                    return
                elif self.acc_focus == "confirm":
                    ok = self._sign_up_account() if self.acc_mode == "signup" else self._sign_in_account()
                    if ok:
                        self.enter_home()
                    return
        self.acc_close_y.update(dt)
        self.btn_acc_close.y = self.acc_close_y.value()
        has_ctrl = bool(self.ctrl.active_device())
        self.btn_acc_close.update(dt, mouse_pos, ctrl_hover=(has_ctrl and self.acc_focus in ("close", "cust_close")))
        self.btn_acc_confirm.update(dt, mouse_pos, ctrl_hover=(has_ctrl and self.acc_focus == "confirm"))
        self.btn_acc_cancel.update(dt, mouse_pos, ctrl_hover=(has_ctrl and self.acc_focus == "cancel"))

        for ev in events:
            # Close / Cancel only return to HOME if an account is already signed in
            if self.acc_logged_in:
                if self.btn_acc_close.handle_event(ev, mouse_pos) or self.btn_acc_cancel.handle_event(ev, mouse_pos):
                    self.enter_home()
                    return

            if self.acc_mode in ("signup", "signin"):
                if self.btn_acc_confirm.handle_event(ev, mouse_pos):
                    ok = self._sign_up_account() if self.acc_mode == "signup" else self._sign_in_account()
                    if ok:
                        self.enter_home()
                    return

                if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    # Sign Up / Sign In tabs
                    if pygame.Rect(160, 128, 150, 34).collidepoint(mouse_pos):
                        self.acc_mode = "signup"
                        self.acc_active_field = "name"
                    elif pygame.Rect(330, 128, 150, 34).collidepoint(mouse_pos):
                        self.acc_mode = "signin"
                        self.acc_active_field = "name"
                    elif pygame.Rect(140, 200, 360, 38).collidepoint(mouse_pos):
                        self.acc_active_field = "name"
                    elif self.acc_mode == "signin" and pygame.Rect(140, 282, 360, 38).collidepoint(mouse_pos):
                        self.acc_active_field = "uid"
                    elif self.acc_mode == "signup" and pygame.Rect(245, 344, 150, 34).collidepoint(mouse_pos):
                        self.acc_customize_return = "signup"
                        self.draft_pfp = (self.draft_pfp or DEFAULT_PFP).strip() or DEFAULT_PFP
                        self.acc_mode = "customize"
                        self.acc_focus = "cust_name"
                        return

                if ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE and self.acc_logged_in:
                        self.enter_home()
                        return
                    elif ev.key == pygame.K_TAB and self.acc_mode == "signin":
                        self.acc_active_field = "uid" if self.acc_active_field == "name" else "name"
                    elif ev.key == pygame.K_RETURN:
                        ok = self._sign_up_account() if self.acc_mode == "signup" else self._sign_in_account()
                        if ok:
                            self.enter_home()
                        return
                    elif ev.key == pygame.K_BACKSPACE:
                        if self.acc_active_field == "name":
                            self.draft_name = self.draft_name[:-1]
                        elif self.acc_active_field == "uid":
                            self.draft_uid_input = self.draft_uid_input[:-1]
                    elif ev.unicode and ev.unicode.isprintable():
                        if self.acc_active_field == "name" and len(self.draft_name) < 24:
                            self.draft_name += ev.unicode
                        elif self.acc_active_field == "uid" and ev.unicode.isdigit() and len(self.draft_uid_input) < 9:
                            self.draft_uid_input += ev.unicode

            elif self.acc_mode == "customize":
                if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if self.btn_acc_close.handle_event(ev, mouse_pos) or pygame.Rect(104, 384, 128, 42).collidepoint(mouse_pos):
                        self.acc_mode = self.acc_customize_return
                        self.acc_focus = "customize" if self.acc_mode == "profile" else "name"
                        return
                    elif pygame.Rect(246, 384, 148, 42).collidepoint(mouse_pos):
                        self.enter_avatar_maker()
                        return
                    elif pygame.Rect(408, 384, 128, 42).collidepoint(mouse_pos):
                        self._save_customize()
                        return
                    else:
                        for idx, (pk, _plabel, _rel) in enumerate(AVAILABLE_PFPS):
                            px = 140 + (idx % 3) * 124
                            py = 200 + (idx // 3) * 88
                            if pygame.Rect(px, py, 112, 78).collidepoint(mouse_pos):
                                self.draft_pfp = pk
                                self.acc_focus = f"pfp_{idx}"
                                break
                elif ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        self.acc_mode = self.acc_customize_return
                        self.acc_focus = "customize" if self.acc_mode == "profile" else "name"
                        return
                    elif ev.key == pygame.K_RETURN:
                        self._save_customize()
                        return
                    elif ev.key == pygame.K_BACKSPACE:
                        self.draft_name = self.draft_name[:-1]
                    elif ev.unicode and ev.unicode.isprintable() and len(self.draft_name) < 24:
                        self.draft_name += ev.unicode
            elif self.acc_mode == "profile":
                if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    # "Make New Account" button
                    if pygame.Rect(150, 295, 160, 44).collidepoint(mouse_pos):
                        self.acc_mode = "signup"
                        self.acc_active_field = "name"
                        self.draft_name = ""
                        self.draft_pfp = DEFAULT_PFP
                        self.generated_uid = random.randint(100000000, 999999999)
                    # "Log Out" button
                    elif pygame.Rect(330, 295, 160, 44).collidepoint(mouse_pos):
                        self._log_out_account()
                        return
                    # "Customize" button (below Make New Account)
                    elif pygame.Rect(150, 356, 160, 44).collidepoint(mouse_pos):
                        self.acc_customize_return = "profile"
                        self.draft_name = str(self.account.get("name", ""))
                        self.draft_pfp = str(self.account.get("pfp", "")).strip() or DEFAULT_PFP
                        self.acc_mode = "customize"
                        self.acc_focus = "cust_name"
                        return
                    # "Delete Account" button (below Log Out)
                    elif pygame.Rect(330, 356, 160, 44).collidepoint(mouse_pos):
                        if not self.acc_confirm_delete:
                            self.acc_confirm_delete = True
                            self.set_status("Click again to permanently delete account.", 3.0)
                        else:
                            self._delete_account()
                        return
                if ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE:
                    self.enter_home()
                    return

    @staticmethod
    def _blit_text_centered(surf: pygame.Surface, txt_surf: pygame.Surface, center: tuple[int, int]) -> None:
        br = txt_surf.get_bounding_rect()
        if br.width > 0 and br.height > 0:
            dest = br.copy()
            dest.center = center
            surf.blit(txt_surf, (dest.x - br.x, dest.y - br.y))
        else:
            surf.blit(txt_surf, txt_surf.get_rect(center=center))

    def draw_account(self, surf: pygame.Surface) -> None:
        surf.fill(self._theme_colors()[0])
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        b_font = self.assets.font("Roboto-Regular.ttf", 15)
        s_font = self.assets.font("Roboto-Regular.ttf", 13)

        if self.acc_mode == "profile":
            pfp_top = self._get_pfp_surf(str(self.account.get("pfp") or DEFAULT_PFP), 50)
        elif self.acc_mode == "customize":
            pfp_top = self._get_pfp_surf(str(self.draft_pfp or DEFAULT_PFP), 50)
        else:
            pfp_top = None
        if pfp_top is not None:
            surf.blit(pfp_top, pfp_top.get_rect(center=(NATIVE_W // 2, 44)))
        else:
            surf.blit(self.assets.img("AccountButton.png"), (NATIVE_W // 2 - 30, 18))

        if self.acc_mode == "profile":
            t_surf = h_font.render("Account Settings", True, (255, 255, 255))
            surf.blit(t_surf, t_surf.get_rect(center=(NATIVE_W // 2, 95)))

            u_lbl = b_font.render(f"Username: {self.account.get('name', '')}", True, (235, 240, 255))
            id_lbl = b_font.render(f"Unique ID (permanent): #{self.account.get('uniqueID', 0)}", True, (170, 195, 240))
            surf.blit(u_lbl, u_lbl.get_rect(center=(NATIVE_W // 2, 170)))
            surf.blit(id_lbl, id_lbl.get_rect(center=(NATIVE_W // 2, 205)))

            # Make New Account button
            is_new = bool(self.ctrl.active_device() and self.acc_focus == "new_acc")
            pygame.draw.rect(surf, (45, 70, 120), (150, 295, 160, 44), border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_new else (110, 165, 255), (150, 295, 160, 44), 3 if is_new else 2, border_radius=8)
            new_txt = b_font.render("Make New Account", True, (255, 255, 255))
            self._blit_text_centered(surf, new_txt, (230, 317))

            # Log Out button
            is_out = bool(self.ctrl.active_device() and self.acc_focus == "logout")
            pygame.draw.rect(surf, (115, 42, 48), (330, 295, 160, 44), border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_out else (230, 105, 115), (330, 295, 160, 44), 3 if is_out else 2, border_radius=8)
            out_txt = b_font.render("Log Out", True, (255, 255, 255))
            self._blit_text_centered(surf, out_txt, (410, 317))

            # Customize button (below Make New Account)
            is_cust = bool(self.ctrl.active_device() and self.acc_focus == "customize")
            pygame.draw.rect(surf, (38, 78, 108), (150, 356, 160, 44), border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_cust else (110, 205, 245), (150, 356, 160, 44), 3 if is_cust else 2, border_radius=8)
            cust_txt = b_font.render("Customize", True, (255, 255, 255))
            self._blit_text_centered(surf, cust_txt, (230, 378))

            # Delete Account button (below Log Out)
            is_del = bool(self.ctrl.active_device() and self.acc_focus == "delete_acc")
            pygame.draw.rect(surf, (140, 28, 36) if self.acc_confirm_delete else (78, 26, 32), (330, 356, 160, 44), border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_del else (235, 95, 105), (330, 356, 160, 44), 3 if is_del else 2, border_radius=8)
            del_label = "Confirm Delete?" if self.acc_confirm_delete else "Delete Account"
            del_txt = b_font.render(del_label, True, (255, 235, 235))
            self._blit_text_centered(surf, del_txt, (410, 378))

            self.btn_acc_close.draw(surf)
            if self.ctrl.active_device() and self.acc_focus == "close":
                pygame.draw.rect(surf, (255, 225, 100), self.btn_acc_close.rect.inflate(6, 6), 3, border_radius=10)
            return

        if self.acc_mode == "customize":
            t_surf = h_font.render("Customize Account", True, (255, 255, 255))
            self._blit_text_centered(surf, t_surf, (NATIVE_W // 2, 88))

            surf.blit(s_font.render("Username:", True, (200, 205, 220)), (140, 112))
            pygame.draw.rect(surf, (35, 38, 48), (140, 132, 360, 36), border_radius=6)
            cn_f = bool(self.ctrl.active_device() and self.acc_focus == "cust_name")
            pygame.draw.rect(surf, (255, 225, 100) if cn_f else (100, 160, 255), (140, 132, 360, 36), 3 if cn_f else 2, border_radius=6)
            surf.blit(b_font.render(self.draft_name or "Enter username...", True, (255, 255, 255) if self.draft_name else (120, 125, 140)), (152, 140))

            self._blit_text_centered(surf, s_font.render("Profile Picture:", True, (200, 205, 220)), (NATIVE_W // 2, 184))
            active_pfp = (self.draft_pfp or DEFAULT_PFP).strip() or DEFAULT_PFP
            for idx, (pk, plabel, _rel) in enumerate(AVAILABLE_PFPS):
                px = 140 + (idx % 3) * 124
                py = 200 + (idx // 3) * 88
                pr = pygame.Rect(px, py, 112, 78)
                is_foc = bool(self.ctrl.active_device() and self.acc_focus == f"pfp_{idx}")
                is_act = active_pfp == pk
                pygame.draw.rect(surf, (38, 56, 86) if is_act else (24, 28, 40), pr, border_radius=8)
                pygame.draw.rect(surf, (255, 225, 100) if is_foc else ((110, 215, 255) if is_act else (70, 82, 110)), pr, 3 if is_foc else (2 if is_act else 1), border_radius=8)
                psurf = self._get_pfp_surf(pk, 44)
                if psurf is not None:
                    surf.blit(psurf, psurf.get_rect(center=(px + 56, py + 29)))
                self._blit_text_centered(surf, s_font.render(plabel, True, (235, 242, 255)), (px + 56, py + 64))

            is_bk = bool(self.ctrl.active_device() and self.acc_focus == "cust_back")
            pygame.draw.rect(surf, (46, 52, 68), (104, 384, 128, 42), border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_bk else (110, 130, 165), (104, 384, 128, 42), 3 if is_bk else 2, border_radius=8)
            self._blit_text_centered(surf, b_font.render("Back", True, (255, 255, 255)), (168, 405))

            is_am = bool(self.ctrl.active_device() and self.acc_focus == "cust_avatar")
            pygame.draw.rect(surf, (62, 48, 118), (246, 384, 148, 42), border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_am else (165, 135, 255), (246, 384, 148, 42), 3 if is_am else 2, border_radius=8)
            self._blit_text_centered(surf, b_font.render("Avatar Maker", True, (255, 255, 255)), (320, 405))

            is_sv = bool(self.ctrl.active_device() and self.acc_focus == "cust_save")
            pygame.draw.rect(surf, (42, 92, 158), (408, 384, 128, 42), border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_sv else (115, 185, 255), (408, 384, 128, 42), 3 if is_sv else 2, border_radius=8)
            self._blit_text_centered(surf, b_font.render("Save", True, (255, 255, 255)), (472, 405))

            self.btn_acc_close.draw(surf)
            if self.ctrl.active_device() and self.acc_focus == "cust_close":
                pygame.draw.rect(surf, (255, 225, 100), self.btn_acc_close.rect.inflate(6, 6), 3, border_radius=10)
            return

        # Sign Up / Sign In modes
        title = "Create Your Account" if self.acc_mode == "signup" else "Sign In to FlipX"
        t_surf = h_font.render(title, True, (255, 255, 255))
        surf.blit(t_surf, t_surf.get_rect(center=(NATIVE_W // 2, 95)))

        # Mode Tabs
        su_active = self.acc_mode == "signup"
        pygame.draw.rect(surf, (55, 95, 165) if su_active else (32, 36, 46), (160, 128, 150, 34), border_radius=6)
        pygame.draw.rect(surf, (55, 95, 165) if not su_active else (32, 36, 46), (330, 128, 150, 34), border_radius=6)
        if self.ctrl.active_device():
            if self.acc_focus == "tab_signup":
                pygame.draw.rect(surf, (255, 225, 100), (160, 128, 150, 34), 3, border_radius=6)
            elif self.acc_focus == "tab_signin":
                pygame.draw.rect(surf, (255, 225, 100), (330, 128, 150, 34), 3, border_radius=6)
        self._blit_text_centered(surf, b_font.render("Sign Up", True, (255, 255, 255)), (235, 145))
        self._blit_text_centered(surf, b_font.render("Sign In", True, (255, 255, 255)), (405, 145))

        # Username field
        surf.blit(s_font.render("Username:", True, (200, 205, 220)), (140, 178))
        pygame.draw.rect(surf, (35, 38, 48), (140, 200, 360, 38), border_radius=6)
        name_f = bool(self.ctrl.active_device() and self.acc_focus == "name")
        pygame.draw.rect(surf, (255, 225, 100) if name_f else ((100, 160, 255) if self.acc_active_field == "name" else (70, 75, 90)), (140, 200, 360, 38), 3 if name_f else 2, border_radius=6)
        u_val = self.draft_name or "Enter username..."
        surf.blit(b_font.render(u_val, True, (255, 255, 255) if self.draft_name else (120, 125, 140)), (152, 209))

        # Unique ID field (locked auto-generated in Sign Up; editable 9-digit input in Sign In)
        if self.acc_mode == "signup":
            surf.blit(s_font.render("Unique ID (permanent, cannot be changed):", True, (200, 205, 220)), (140, 260))
            pygame.draw.rect(surf, (26, 30, 38), (140, 282, 360, 38), border_radius=6)
            pygame.draw.rect(surf, (60, 70, 88), (140, 282, 360, 38), 2, border_radius=6)
            surf.blit(b_font.render(f"#{self.generated_uid}", True, (170, 205, 255)), (152, 291))
            is_cb = bool(self.ctrl.active_device() and self.acc_focus == "cust_btn")
            pygame.draw.rect(surf, (38, 78, 108), (245, 344, 150, 34), border_radius=7)
            pygame.draw.rect(surf, (255, 225, 100) if is_cb else (110, 205, 245), (245, 344, 150, 34), 3 if is_cb else 2, border_radius=7)
            self._blit_text_centered(surf, s_font.render("Customize", True, (255, 255, 255)), (320, 361))
        else:
            surf.blit(s_font.render("Unique ID (9 digits):", True, (200, 205, 220)), (140, 260))
            pygame.draw.rect(surf, (35, 38, 48), (140, 282, 360, 38), border_radius=6)
            uid_f = bool(self.ctrl.active_device() and self.acc_focus == "uid")
            pygame.draw.rect(surf, (255, 225, 100) if uid_f else ((100, 160, 255) if self.acc_active_field == "uid" else (70, 75, 90)), (140, 282, 360, 38), 3 if uid_f else 2, border_radius=6)
            id_val = self.draft_uid_input or "Enter 9-digit ID..."
            surf.blit(b_font.render(id_val, True, (255, 255, 255) if self.draft_uid_input else (120, 125, 140)), (152, 291))

        self.btn_acc_confirm.draw(surf)
        if self.ctrl.active_device() and self.acc_focus == "confirm":
            pygame.draw.rect(surf, (255, 225, 100), self.btn_acc_confirm.rect.inflate(6, 6), 3, border_radius=10)
        if self.acc_logged_in:
            self.btn_acc_close.draw(surf)
            self.btn_acc_cancel.draw(surf)
            if self.ctrl.active_device() and self.acc_focus == "close":
                pygame.draw.rect(surf, (255, 225, 100), self.btn_acc_close.rect.inflate(6, 6), 3, border_radius=10)
            elif self.ctrl.active_device() and self.acc_focus == "cancel":
                pygame.draw.rect(surf, (255, 225, 100), self.btn_acc_cancel.rect.inflate(6, 6), 3, border_radius=10)

    # -----------------------------------------------------------------------
    # SHOP Scene
    # -----------------------------------------------------------------------
    def _init_shop(self) -> None:
        self.shop_close_y = Tween(-86, 2, 0.25, "linear")
        self.btn_shop_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self.shop_scroll_x = 0.0
        self.shop_scroll_y = 0.0
        self.shop_selected_idx = 0
        self.shop_cursor_x = 128.0
        self.shop_cursor_y = 128.0
        self.shop_syncing = False
        self.shop_downloading = False
        self.shop_last_axis = 0
        self.shop_close_focused = False
        self.shop_layout_focused = False
        self.shop_checkout_open = False
        self.shop_stripe_enabled = False
        self.shop_stripe_mode = "mock"
        self.shop_stripe_btn_rect = pygame.Rect(0, 0, 0, 0)
        self.shop_checkout_busy = False
        self.shop_stripe_url = ""
        self.shop_qr_surf = None
        self.shop_qr_zoomed = False
        self.shop_qr_url_cached = ""
        self.shop_qr_loading = False
        self.shop_pay_online_rect = pygame.Rect(0, 0, 0, 0)
        self.shop_last_ent_poll = 0.0
        self.shop_checkout_item: dict[str, Any] | None = None
        self.shop_checkout_card_idx = 0
        self.shop_checkout_focus = "cards"
        self.shop_checkout_msg = ""
        self.shop_checkout_msg_ok: bool | None = None
        self.owned_game_ids: set[str] = self._load_owned_games()

    def _load_owned_games(self) -> set[str]:
        uid_key = str(int(self.account.get("uniqueID", 0) or 0))
        raw = load_json(OWNED_GAMES_FILE, {})
        if isinstance(raw, dict):
            vals = raw.get(uid_key, [])
            return {str(x) for x in vals} if isinstance(vals, list) else set()
        if isinstance(raw, list):
            # Migrate legacy flat list to the current account key
            migrated = {str(x) for x in raw}
            save_json(OWNED_GAMES_FILE, {uid_key: sorted(migrated)})
            return migrated
        return set()

    def _save_owned_games(self, owned: set[str]) -> None:
        uid_key = str(int(self.account.get("uniqueID", 0) or 0))
        raw = load_json(OWNED_GAMES_FILE, {})
        if isinstance(raw, list):
            store = {uid_key: sorted(owned)}
        elif isinstance(raw, dict):
            store = dict(raw)
            store[uid_key] = sorted(owned)
        else:
            store = {uid_key: sorted(owned)}
        save_json(OWNED_GAMES_FILE, store)

    def _is_item_owned(self, item: dict[str, Any]) -> bool:
        price = int(item.get("price_cents", 0) or 0)
        if price <= 0:
            return True
        return str(item.get("id", "")) in self.owned_game_ids

    def _format_price(self, item: dict[str, Any]) -> str:
        cents = int(item.get("price_cents", 0) or 0)
        if cents <= 0:
            return "FREE"
        if self._is_item_owned(item):
            return "OWNED"
        return f"${cents / 100.0:.2f}"

    def _sync_entitlements(self) -> None:
        uid = int(self.account.get("uniqueID", 0) or 0)
        if uid <= 0:
            return
        def _w() -> None:
            st, res = store_api_request("GET", f"/api/store/entitlements/{uid}")
            if st == 200 and isinstance(res, dict) and isinstance(res.get("owned"), list):
                server_owned = {str(x) for x in res["owned"]}
                # Account-scoped union keeps verified purchases persistent even after uninstalling
                merged = self._load_owned_games() | server_owned
                self.owned_game_ids = merged
                self._save_owned_games(merged)
        threading.Thread(target=_w, daemon=True).start()

    def _fetch_qr_surface(self, url: str) -> None:
        if not False or not url or url == self.shop_qr_url_cached or self.shop_qr_loading:
            return
        self.shop_qr_loading = True
        def _w() -> None:
            try:
                surf_qr = None
                try:
                    import qrcode  # type: ignore
                    qr = qrcode.QRCode(border=2, box_size=12)
                    qr.add_data(url)
                    qr.make(fit=True)
                    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
                    raw = img.tobytes()
                    surf_qr = pygame.image.fromstring(raw, img.size, "RGB")
                except Exception:
                    try:
                        import io
                        api_u = "https://api.qrserver.com/v1/create-qr-code/?size=240x240&margin=4&data=" + urllib.parse.quote(url, safe="")
                        req = urllib.request.Request(api_u, headers={"User-Agent": USER_AGENT})
                        with urllib.request.urlopen(req, timeout=8) as resp:
                            png_bytes = resp.read()
                        surf_qr = pygame.image.load(io.BytesIO(png_bytes)).convert()
                    except Exception:
                        surf_qr = None
                if surf_qr is not None:
                    self.shop_qr_surf = surf_qr
                    self.shop_qr_url_cached = url
            finally:
                self.shop_qr_loading = False
        threading.Thread(target=_w, daemon=True).start()

    def _ensure_stripe_session_for_qr(self) -> None:
        if not False:
            return
        item = self.shop_checkout_item
        if not item or not self.shop_stripe_enabled:
            return
        gid = str(item.get("id", ""))
        if gid in self.owned_game_ids:
            return
        if self.shop_stripe_url and self.shop_qr_url_cached == self.shop_stripe_url:
            return
        uid = int(self.account.get("uniqueID", 0) or 0)
        cents = int(item.get("price_cents", 50) or 50)
        curr = str(item.get("currency", "USD")).upper()
        title = self._clean_shop_title(item) if hasattr(self, "_clean_shop_title") else str(item.get("title", gid))
        def _w() -> None:
            st, res = store_api_request("POST", "/api/store/stripe-checkout", {
                "uid": uid, "game_id": gid, "title": title, "amount_cents": cents, "currency": curr,
            })
            if st == 200 and isinstance(res, dict) and res.get("checkout_url"):
                url = str(res["checkout_url"])
                self.shop_stripe_url = url
                self._fetch_qr_surface(url)
            elif st == 409 or (isinstance(res, dict) and res.get("already_owned")):
                self.owned_game_ids.add(gid)
                self._save_owned_games(self.owned_game_ids)
                self._ensure_owned_web_game_installed(item)
                self.shop_checkout_msg = "Payment confirmed! Added to Home menu."
                self.shop_checkout_msg_ok = True
        threading.Thread(target=_w, daemon=True).start()

    def _check_stripe_config(self) -> None:
        def _w() -> None:
            if not is_remote_stripe_server():
                ensure_local_server_running()
            st, res = store_api_request("GET", "/api/store/config")
            if st == 200 and isinstance(res, dict):
                self.shop_stripe_enabled = bool(res.get("stripe_enabled", False))
                self.shop_stripe_mode = str(res.get("mode", "mock"))
                if self.shop_checkout_open and self.shop_checkout_msg_ok is None:
                    if self.shop_stripe_enabled:
                        mlbl = "Stripe Test" if self.shop_stripe_mode == "stripe_test" else "Stripe Live"
                        if False:
                            self.shop_checkout_msg = f"{mlbl} ready - scan QR or press Pay Online."
                            self._ensure_stripe_session_for_qr()
                        else:
                            self.shop_checkout_msg = f"{mlbl} ready - press Pay Online to open checkout."
                    else:
                        self.shop_checkout_msg = (
                            "Online payments offline on main server."
                            if is_remote_stripe_server()
                            else "Online payments offline - add .env STRIPE_SECRET_KEY."
                        )
            elif st == 404:
                self.shop_stripe_enabled = False
                if self.shop_checkout_open and self.shop_checkout_msg_ok is None:
                    self.shop_checkout_msg = "Outdated server on :8787 - restart system."
            elif st == 0:
                self.shop_stripe_enabled = False
                if self.shop_checkout_open and self.shop_checkout_msg_ok is None:
                    self.shop_checkout_msg = (
                        "Main payment server unreachable - check server_link.json."
                        if is_remote_stripe_server()
                        else "Local server unreachable - check connection."
                    )
        threading.Thread(target=_w, daemon=True).start()

    def _start_stripe_checkout(self) -> None:
        item = self.shop_checkout_item
        if not item or getattr(self, "shop_checkout_busy", False):
            return
        gid = str(item.get("id", ""))
        if gid in self.owned_game_ids or self.shop_checkout_msg_ok is True:
            self.play_sfx("back")
            self.shop_checkout_msg = "Already owned - no duplicate charge."
            self.shop_checkout_msg_ok = True
            return
        if not self.shop_stripe_enabled:
            if not is_remote_stripe_server():
                ensure_local_server_running()
            st_cfg, res_cfg = store_api_request("GET", "/api/store/config")
            if st_cfg == 200 and isinstance(res_cfg, dict) and res_cfg.get("stripe_enabled"):
                self.shop_stripe_enabled = True
                self.shop_stripe_mode = str(res_cfg.get("mode", "stripe_test"))
            else:
                self.play_sfx("back")
                self.shop_checkout_msg = (
                            "Online payments offline on main server."
                            if is_remote_stripe_server()
                            else "Online payments offline - add .env STRIPE_SECRET_KEY."
                        )
                self.shop_checkout_msg_ok = False
                return
        self.shop_checkout_busy = True
        uid = int(self.account.get("uniqueID", 0) or 0)
        cents = int(item.get("price_cents", 50) or 50)
        curr = str(item.get("currency", "USD")).upper()
        title = self._clean_shop_title(item) if hasattr(self, "_clean_shop_title") else str(item.get("title", gid))
        self.shop_checkout_msg = "Opening checkout window..."
        self.shop_checkout_msg_ok = None

        def _launch_win(url: str) -> None:
            try:
                cmd = [_silent_python_exe(), str(Path(__file__).resolve()), "--checkout-window", url, "--title", f"Checkout - {title}"]
                proc = subprocess.Popen(cmd, **_silent_popen_kwargs("checkout.log"))
                proc.wait()
            except Exception:
                import webbrowser
                webbrowser.open(url)
            finally:
                self._sync_entitlements()
                self.shop_checkout_busy = False

        def _w() -> None:
            url = self.shop_stripe_url
            if not url:
                st, res = store_api_request("POST", "/api/store/stripe-checkout", {
                    "uid": uid, "game_id": gid, "title": title, "amount_cents": cents, "currency": curr,
                })
                if st == 200 and isinstance(res, dict) and res.get("checkout_url"):
                    url = str(res["checkout_url"])
                    self.shop_stripe_url = url
                    if False:
                        self._fetch_qr_surface(url)
                elif st == 409 or (isinstance(res, dict) and res.get("already_owned")):
                    self.owned_game_ids.add(gid)
                    self._save_owned_games(self.owned_game_ids)
                    self._ensure_owned_web_game_installed(item)
                    self.shop_checkout_msg = "Already owned - no duplicate charge."
                    self.shop_checkout_msg_ok = True
                    self.shop_checkout_busy = False
                    return
                else:
                    err = res.get("error", "Stripe unavailable") if isinstance(res, dict) else "Server unreachable"
                    self.shop_checkout_msg = f"Pay Online error: {err}"
                    self.shop_checkout_msg_ok = False
                    self.shop_checkout_busy = False
                    return
            self.shop_checkout_msg = "Checkout window open - complete payment or close (B)."
            _launch_win(url)

        threading.Thread(target=_w, daemon=True).start()

    def _open_mock_checkout(self, item: dict[str, Any]) -> None:
        gid = str(item.get("id", ""))
        if gid and gid in self.owned_game_ids:
            self.play_sfx("back")
            self.set_status(f"You already own {item.get('title', 'this item')}!", 2.5)
            return
        self.play_sfx("next")
        self.shop_checkout_busy = False
        self.shop_checkout_open = True
        self.shop_checkout_item = item
        self.shop_checkout_card_idx = 0
        self.shop_checkout_focus = "pay"
        self.shop_checkout_msg = "Checking payment server..."
        self.shop_checkout_msg_ok = None
        self.shop_stripe_url = ""
        self.shop_qr_surf = None
        self.shop_qr_url_cached = ""
        self.shop_last_ent_poll = time.time()
        self._check_stripe_config()

    def _close_mock_checkout(self) -> None:
        self.shop_qr_zoomed = False
        self.play_sfx("back")
        self.shop_checkout_open = False
        self.shop_checkout_item = None
        self._sync_entitlements()
        self._check_stripe_config()

    def _submit_mock_checkout(self) -> None:
        # Both systems now use Pay Online (embedded pywebview Checkout window)
        self._start_stripe_checkout()

    def _revoke_mock_ownership(self, item: dict[str, Any]) -> None:
        gid = str(item.get("id", ""))
        uid = int(self.account.get("uniqueID", 0) or 0)
        self.owned_game_ids.discard(gid)
        self._save_owned_games(self.owned_game_ids)
        def _w() -> None:
            store_api_request("POST", "/api/store/entitlements/revoke", {"uid": uid, "game_id": gid})
        threading.Thread(target=_w, daemon=True).start()
        self.set_status(f"Reset ownership for {item['title']} (test mode).", 2.5)

    def _checkout_rects(self) -> tuple[pygame.Rect, list[pygame.Rect], pygame.Rect, pygame.Rect]:
        is_sm = NATIVE_W <= 640
        w, h = (560, 350) if is_sm else (900, 460)
        box = pygame.Rect((NATIVE_W - w) // 2, (NATIVE_H - h) // 2, w, h)
        bh = 44 if is_sm else 54
        by = box.bottom - (58 if is_sm else 74)
        btn_gap = 18 if is_sm else 28
        bw = (box.w - (64 if is_sm else 100) - btn_gap) // 2
        bx = box.x + (32 if is_sm else 50)
        online_r = pygame.Rect(bx, by, bw, bh)
        can_r = pygame.Rect(bx + bw + btn_gap, by, bw, bh)
        self.shop_pay_online_rect = online_r
        # Return empty card_rects since mock card list was replaced by game preview
        return box, [], online_r, can_r

    def _wrap_checkout_text(self, font: pygame.font.Font, text: str, max_w: int, max_lines: int = 3) -> list[str]:
        words = str(text or "").split()
        lines: list[str] = []
        cur = ""
        for wd in words:
            cand = f"{cur} {wd}".strip()
            if font.size(cand)[0] <= max_w:
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                cur = wd
                if len(lines) >= max_lines - 1:
                    break
        if cur and len(lines) < max_lines:
            lines.append(cur)
        return lines

    def _draw_mock_checkout(self, surf: pygame.Surface) -> None:
        item = self.shop_checkout_item
        if not item:
            return
        now_t = time.time()
        gid = str(item.get("id", ""))
        if self.shop_stripe_enabled and gid not in self.owned_game_ids and (now_t - self.shop_last_ent_poll) > 2.5:
            self.shop_last_ent_poll = now_t
            self._sync_entitlements()
        if gid in self.owned_game_ids and self.shop_checkout_msg_ok is None:
            self._ensure_owned_web_game_installed(item)
            self.shop_checkout_msg = "PAYMENT VERIFIED! Item unlocked."
            self.shop_checkout_msg_ok = True

        is_sm = NATIVE_W <= 640
        dim = pygame.Surface((NATIVE_W, NATIVE_H), pygame.SRCALPHA)
        dim.fill((0, 0, 0, 190))
        surf.blit(dim, (0, 0))
        _bg, panel, card, accent = self._theme_colors()
        box, _card_rects, online_r, can_r = self._checkout_rects()
        pygame.draw.rect(surf, panel, box, border_radius=14)
        pygame.draw.rect(surf, accent, box, 2, border_radius=14)

        hf = self.assets.font("FOT-KokinEdo Std EB.otf", 22 if is_sm else 30)
        tf = self.assets.font("Roboto-Regular.ttf", 17 if is_sm else 23)
        bf = self.assets.font("Roboto-Regular.ttf", 13 if is_sm else 17)
        sf = self.assets.font("Roboto-Regular.ttf", 11 if is_sm else 14)

        mode_tag = "Stripe Test" if (self.shop_stripe_enabled and self.shop_stripe_mode == "stripe_test") else ("Stripe Live" if self.shop_stripe_enabled else "Offline")
        price_str = f"${int(item.get('price_cents', 50)) / 100.0:.2f} {item.get('currency', 'USD')}"
        ttl_clean = self._clean_shop_title(item) if hasattr(self, "_clean_shop_title") else str(item.get("title", "Game"))
        self._blit_text_centered(surf, hf.render("Checkout", True, (255, 255, 255)), (box.centerx, box.y + (26 if is_sm else 38)))
        self._blit_text_centered(surf, sf.render(f"{mode_tag}  |  {price_str}", True, (255, 224, 128)), (box.centerx, box.y + (52 if is_sm else 72)))

        content_top = box.y + (72 if is_sm else 100)
        content_h = online_r.top - content_top - (38 if is_sm else 48)
        pad_x = 24 if is_sm else 34

        if False:
            qr_w = 196
            info_w = box.w - pad_x * 2 - qr_w - 22
        else:
            qr_w = 0
            info_w = box.w - pad_x * 2

        # Game Preview Card (Thumbnail + Title + Mock Info)
        prev_r = pygame.Rect(box.x + pad_x, content_top, info_w, content_h)
        pygame.draw.rect(surf, card, prev_r, border_radius=12)
        pygame.draw.rect(surf, accent, prev_r, 1, border_radius=12)

        tw = 176 if is_sm else 256
        th = 104 if is_sm else 144
        th = min(th, prev_r.h - 24)
        thumb = self.assets.load_thumb(item.get("thumb") or str(SHOP_IMG_DIR / f"hub_{_slugify(item.get('id') or item.get('title') or '')}.png"), (tw, th))
        th_r = thumb.get_rect(midleft=(prev_r.x + (14 if is_sm else 18), prev_r.centery))
        surf.blit(thumb, th_r.topleft)
        pygame.draw.rect(surf, accent, th_r, 1)

        tx = th_r.right + (14 if is_sm else 20)
        text_max_w = max(80, prev_r.right - tx - (14 if is_sm else 18))
        ty = th_r.y + 2
        surf.blit(tf.render(ttl_clean[:20], True, (255, 255, 255)), (tx, ty))
        ty += tf.get_height() + (4 if is_sm else 6)
        surf.blit(sf.render(price_str, True, (120, 245, 175)), (tx, ty))
        ty += sf.get_height() + (8 if is_sm else 12)
        desc = str(item.get("description", "Game download from XInitiative Store."))
        for ln in self._wrap_checkout_text(sf, desc, text_max_w, max_lines=3):
            surf.blit(sf.render(ln, True, (210, 222, 240)), (tx, ty))
            ty += sf.get_height() + 3
        meta_list = [str(m) for m in (item.get("meta") or []) if m]
        if meta_list and ty + sf.get_height() <= prev_r.bottom - 8:
            surf.blit(sf.render(" * ".join(meta_list[:2]), True, (165, 184, 214)), (tx, prev_r.bottom - sf.get_height() - 10))

        # StationX ONLY: Scannable Phone QR Card
        if False:
            qr_card = pygame.Rect(prev_r.right + 22, content_top, qr_w, content_h)
            pygame.draw.rect(surf, (250, 252, 255), qr_card, border_radius=12)
            pygame.draw.rect(surf, (99, 91, 255), qr_card, 2, border_radius=12)
            inner_sz = max(96, min(qr_card.w - 28, qr_card.h - 46))
            qr_img_r = pygame.Rect(0, 0, inner_sz, inner_sz)
            qr_img_r.midtop = (qr_card.centerx, qr_card.y + 12)
            if self.shop_qr_surf is not None:
                scaled_qr = pygame.transform.scale(self.shop_qr_surf, (inner_sz, inner_sz))
                surf.blit(scaled_qr, qr_img_r.topleft)
                cap = sf.render("Scan to Pay", True, (24, 30, 48))
                surf.blit(cap, cap.get_rect(center=(qr_card.centerx, qr_card.bottom - 16)))
            else:
                pygame.draw.rect(surf, (226, 232, 245), qr_img_r, border_radius=6)
                qmsg = "Loading QR..." if (self.shop_stripe_enabled and self.shop_qr_loading) else ("QR Ready" if self.shop_stripe_enabled else "Add .env")
                qcap = sf.render(qmsg, True, (52, 62, 84))
                surf.blit(qcap, qcap.get_rect(center=qr_img_r.center))
                cap = sf.render("Phone Pay QR", True, (52, 62, 84))
                surf.blit(cap, cap.get_rect(center=(qr_card.centerx, qr_card.bottom - 16)))

        # Status line
        msg_col = (120, 245, 175) if self.shop_checkout_msg_ok is True else ((255, 125, 125) if self.shop_checkout_msg_ok is False else (195, 212, 238))
        self._blit_text_centered(surf, sf.render(self.shop_checkout_msg[:80], True, msg_col), (box.centerx, online_r.top - (18 if is_sm else 24)))

        # Bottom 2 clean buttons: Pay Online | Cancel/Close
        is_owned_item = gid in self.owned_game_ids or self.shop_checkout_msg_ok is True
        is_busy = getattr(self, "shop_checkout_busy", False)
        pay_foc = self.shop_checkout_focus in ("pay", "cards")
        can_foc = self.shop_checkout_focus == "cancel"

        online_bg = (58, 66, 78) if (is_owned_item or is_busy or not self.shop_stripe_enabled) else (99, 91, 255)
        online_lbl = "Opening..." if is_busy else ("Owned" if is_owned_item else ("Pay Online" if self.shop_stripe_enabled else "Online Off"))
        pygame.draw.rect(surf, online_bg, online_r, border_radius=10)
        pygame.draw.rect(surf, (255, 225, 100) if pay_foc else (195, 192, 255), online_r, 3 if pay_foc else 1, border_radius=10)
        self._blit_text_centered(surf, bf.render(online_lbl, True, (255, 255, 255)), online_r.center)

        pygame.draw.rect(surf, (74, 42, 68), can_r, border_radius=10)
        pygame.draw.rect(surf, (255, 225, 100) if can_foc else (188, 128, 176), can_r, 3 if can_foc else 1, border_radius=10)
        self._blit_text_centered(surf, bf.render("Close" if self.shop_checkout_msg_ok else "Cancel", True, (255, 255, 255)), can_r.center)

    def enter_shop(self) -> None:
        if getattr(self, "system_update_available", False):
            self.play_sfx("cancel")
            uv = getattr(self, "system_update_version", "") or "new"
            self.set_status(f"System update v{uv} required before opening Shop.", 3.5)
            self.enter_updates()
            return
        self.play_sfx("next")
        self.scene = "SHOP"
        self.shop_close_focused = False
        self.shop_layout_focused = False
        self._init_shop()
        self._init_friends()
        self.installed_games = load_json(INSTALLED_GAMES_FILE, [])
        self.storefront = load_json(STOREFRONT_FILE, [])
        self._sync_entitlements()
        self._start_itch_sync()

    def _start_itch_sync(self) -> None:
        if self.shop_syncing:
            return
        self.shop_syncing = True
        self.set_status("Syncing game hubs...", 4.0)

        def _worker() -> None:
            try:
                data = sync_hub_storefront()
                self.storefront = data
                self.set_status(f"Synced {len(data)} hub game(s)!", 2.5)
            except Exception as exc:
                self.set_status(f"Hub sync error: {exc}", 4.0)
            finally:
                self.shop_syncing = False

        threading.Thread(target=_worker, daemon=True).start()

    def _open_game_view(self, item: dict[str, Any]) -> None:
        self.shop_view_open = True
        self.shop_view_item = dict(item)
        self.shop_view_focus = "download"
        # Refresh account entitlements whenever inspecting a Shop item
        self._sync_entitlements()
        self.play_sfx("next")

    def _close_game_view(self) -> None:
        self.shop_view_open = False
        self.shop_view_item = None
        self.play_sfx("back")

    def _game_view_rects(self) -> tuple[pygame.Rect, pygame.Rect, pygame.Rect]:
        is_sm = NATIVE_W <= 640
        bw = 560 if is_sm else 940
        bh = 330 if is_sm else 480
        box = pygame.Rect((NATIVE_W - bw) // 2, (NATIVE_H - bh) // 2, bw, bh)
        btn_gap = 18 if is_sm else 28
        btn_w = (bw - (48 if is_sm else 68) - btn_gap) // 2
        btn_h = 44 if is_sm else 58
        by = box.bottom - btn_h - (20 if is_sm else 30)
        bx = box.x + (24 if is_sm else 34)
        dl_r = pygame.Rect(bx, by, btn_w, btn_h)
        can_r = pygame.Rect(dl_r.right + btn_gap, by, btn_w, btn_h)
        return box, dl_r, can_r

    def _draw_game_view(self, surf: pygame.Surface) -> None:
        item = getattr(self, "shop_view_item", None)
        if not item:
            return
        is_sm = NATIVE_W <= 640
        dim = pygame.Surface((NATIVE_W, NATIVE_H), pygame.SRCALPHA)
        dim.fill((0, 0, 0, 190))
        surf.blit(dim, (0, 0))
        _bg, panel, card, accent = self._theme_colors()
        box, dl_r, can_r = self._game_view_rects()
        pygame.draw.rect(surf, panel, box, border_radius=14)
        pygame.draw.rect(surf, accent, box, 2, border_radius=14)

        hf = self.assets.font("FOT-KokinEdo Std EB.otf", 22 if is_sm else 30)
        tf = self.assets.font("Roboto-Regular.ttf", 17 if is_sm else 23)
        bf = self.assets.font("Roboto-Regular.ttf", 13 if is_sm else 17)
        sf = self.assets.font("Roboto-Regular.ttf", 11 if is_sm else 14)

        is_done = self._is_shop_item_downloaded(item)
        ttl_clean = self._clean_shop_title(item) if hasattr(self, "_clean_shop_title") else str(item.get("title", "Game"))
        self._blit_text_centered(surf, hf.render("Game Info", True, (255, 255, 255)), (box.centerx, box.y + (26 if is_sm else 38)))
        self._blit_text_centered(surf, sf.render("Installed" if is_done else "FREE GAME", True, (120, 245, 175)), (box.centerx, box.y + (52 if is_sm else 72)))

        pad_x = 24 if is_sm else 34
        content_top = box.y + (72 if is_sm else 100)
        content_h = dl_r.top - content_top - (96 if is_sm else 138)
        prev_r = pygame.Rect(box.x + pad_x, content_top, box.w - pad_x * 2, content_h)
        pygame.draw.rect(surf, card, prev_r, border_radius=12)
        pygame.draw.rect(surf, accent, prev_r, 1, border_radius=12)

        tw = 184 if is_sm else 288
        th = 104 if is_sm else 162
        th = min(th, max(48, prev_r.h - 24))
        thumb = self.assets.load_thumb(item.get("thumb") or str(SHOP_IMG_DIR / f"hub_{_slugify(item.get('id') or item.get('title') or '')}.png"), (tw, th))
        th_r = thumb.get_rect(midleft=(prev_r.x + (14 if is_sm else 22), prev_r.centery))
        surf.blit(thumb, th_r.topleft)
        pygame.draw.rect(surf, accent, th_r, 1)

        tx = th_r.right + (14 if is_sm else 24)
        text_max_w = max(80, prev_r.right - tx - (14 if is_sm else 20))
        ty = th_r.y + 2
        surf.blit(tf.render(ttl_clean[:24], True, (255, 255, 255)), (tx, ty))
        ty += tf.get_height() + (4 if is_sm else 6)
        surf.blit(sf.render("Installed" if is_done else "Free Download", True, (120, 245, 175)), (tx, ty))
        ty += sf.get_height() + (8 if is_sm else 12)
        desc = str(item.get("description") or item.get("tagline") or "Free game available from the XInitiative Store.")
        for ln in self._wrap_checkout_text(sf, desc, text_max_w, max_lines=3 if is_sm else 4):
            surf.blit(sf.render(ln, True, (210, 222, 240)), (tx, ty))
            ty += sf.get_height() + 3
        meta_list = [str(m) for m in (item.get("meta") or []) if m]
        if meta_list and ty + sf.get_height() <= prev_r.bottom - 8:
            surf.blit(sf.render(" * ".join(meta_list[:3]), True, (165, 184, 214)), (tx, prev_r.bottom - sf.get_height() - 10))

        # Screenshots section (3 uniform slots; ready for current & future games)
        ss_gap = 8 if is_sm else 14
        ss_h = 54 if is_sm else 86
        ss_top = dl_r.top - ss_h - (10 if is_sm else 16)
        ss_w = (prev_r.w - ss_gap * 2) // 3
        ss_list = [str(s) for s in (item.get("screenshots") or []) if s]
        ss_lbl = sf.render("Screenshots", True, (195, 212, 238))
        if ss_top - ss_lbl.get_height() - 3 > prev_r.y + (90 if is_sm else 120):
            surf.blit(ss_lbl, (prev_r.x, ss_top - ss_lbl.get_height() - 3))
        for si in range(3):
            sr = pygame.Rect(prev_r.x + si * (ss_w + ss_gap), ss_top, ss_w, ss_h)
            if si < len(ss_list):
                ss_surf = self.assets.load_thumb(ss_list[si], (sr.w, sr.h))
                surf.blit(ss_surf, sr.topleft)
                pygame.draw.rect(surf, accent, sr, 1, border_radius=6)
            else:
                pygame.draw.rect(surf, (18, 24, 38), sr, border_radius=6)
                pygame.draw.rect(surf, (62, 78, 108), sr, 1, border_radius=6)
                self._blit_text_centered(surf, sf.render(f"Screenshot {si + 1}", True, (120, 138, 168)), sr.center)

        # Side-by-side buttons: Blue Download | Red Cancel
        dl_foc = getattr(self, "shop_view_focus", "download") == "download"
        can_foc = getattr(self, "shop_view_focus", "download") == "cancel"
        is_busy = bool(getattr(self, "shop_downloading", False))

        _pc = int(item.get("price_cents", 0) or 0)
        _is_paid_unowned = _pc > 0 and not self._is_item_owned(item)
        _is_paid_redownload = _pc > 0 and self._is_item_owned(item) and not is_done
        dl_bg = (58, 66, 78) if (is_done or is_busy) else ((99, 91, 255) if _is_paid_unowned else ((34, 152, 112) if _is_paid_redownload else (38, 122, 238)))
        dl_lbl = "Downloading..." if is_busy else (f"Buy (${_pc / 100.0:.2f})" if _is_paid_unowned else ("Downloaded" if is_done else ("Re-download" if _is_paid_redownload else "Download")))
        pygame.draw.rect(surf, dl_bg, dl_r, border_radius=10)
        pygame.draw.rect(surf, (255, 225, 100) if dl_foc else (138, 198, 255), dl_r, 3 if dl_foc else 1, border_radius=10)
        self._blit_text_centered(surf, bf.render(dl_lbl, True, (255, 255, 255)), dl_r.center)

        pygame.draw.rect(surf, (182, 42, 54), can_r, border_radius=10)
        pygame.draw.rect(surf, (255, 225, 100) if can_foc else (246, 138, 146), can_r, 3 if can_foc else 1, border_radius=10)
        self._blit_text_centered(surf, bf.render("Cancel", True, (255, 255, 255)), can_r.center)

    def _ensure_owned_web_game_installed(self, item: dict[str, Any]) -> None:
        if not item or not item.get("is_web") or not item.get("url"):
            return
        gid = str(item.get("id", ""))
        if not gid:
            return
        installed = load_json(INSTALLED_GAMES_FILE, [])
        existing = next((g for g in installed if str(g.get("id", "")) == gid), None)
        entry_data = {
            "id": gid,
            "title": str(item.get("title", "Game")),
            "thumb": str(item.get("thumb", "")),
            "url": str(item.get("url", "")),
            "exe_path": "",
            "is_web": True,
            "source": str(item.get("source", "mock_paid")),
            "supports_save_sync": bool(item.get("supports_save_sync", True)),
            "supports_friends_bridge": bool(item.get("supports_friends_bridge", False)),
        }
        if existing is None:
            installed.append(entry_data)
        else:
            existing.update(entry_data)
        save_json(INSTALLED_GAMES_FILE, installed)
        self.installed_games = installed

    def _install_or_download_game(self, item: dict[str, Any], bypass_view: bool = False) -> None:
        if not bypass_view:
            self._open_game_view(item)
            return
        if int(item.get("price_cents", 0) or 0) > 0 and not self._is_item_owned(item):
            self._open_mock_checkout(item)
            return
        if item.get("source") == "mock_paid" and self._is_item_owned(item):
            if item.get("is_web") and item.get("url"):
                self._ensure_owned_web_game_installed(item)
                self.set_status(f"Added {item['title']} to HOME! (Press X to reset test ownership)", 3.0)
                return
            self.set_status(f"{item['title']} is OWNED! Press X to reset test ownership.", 3.0)
            return
        if self.shop_downloading:
            return
        save_json(PENDING_FILE, {"id": item["id"]})
        self.shop_downloading = True
        _dl_gid = str(item.get("id", "")).strip()
        if not hasattr(self, "active_game_downloads"):
            self.active_game_downloads = {}
        self.active_game_downloads[_dl_gid] = {"progress": 0.0, "done": 0, "total": 0, "phase": "downloading"}
        _placeholder_created = False
        _installed_now = load_json(INSTALLED_GAMES_FILE, [])
        if not any(str(g.get("id", "")) == _dl_gid for g in _installed_now):
            _placeholder_created = True
            _installed_now.append({
                "id": item["id"],
                "title": item["title"],
                "thumb": item.get("thumb", ""),
                "url": item.get("url", ""),
                "exe_path": "",
                "is_web": bool(item.get("is_web", False)),
                "source": item.get("source", ""),
            })
            save_json(INSTALLED_GAMES_FILE, _installed_now)
            self.installed_games = _installed_now
        self.set_status(f"Downloading {item['title']}... (added to HOME)", 10.0)
        api_key = self.account.get("itch_api_key", "")

        def _worker() -> None:
            _dl_ok = False
            try:
                def _raw_cb_hub(done: int, total: int, phase: str) -> None:
                    if hasattr(self, "active_game_downloads"):
                        _pct = (done / float(total)) if total > 0 else 0.0
                        self.active_game_downloads[_dl_gid] = {
                            "progress": max(0.0, min(1.0, _pct)),
                            "done": done,
                            "total": total,
                            "phase": phase,
                        }

                if item.get("source") == "hub" or item.get("hub_url"):
                    self.set_status(f"Connecting to {item['title']} hub...", 4.0)
                    _hub_dl = str(item.get("archive_url") or item.get("download_url") or "").strip()
                    if _hub_dl:
                        exe_path, is_web = download_and_extract_itch_game(
                            item, api_key, lambda msg: self.set_status(msg, 6.0), raw_progress_cb=_raw_cb_hub
                        )
                    else:
                        exe_path, is_web = "", bool(item.get("is_web", True))
                    thumb_path = _ensure_hub_thumbnail(item)
                    installed = load_json(INSTALLED_GAMES_FILE, [])
                    existing = next((g for g in installed if g.get("id") == item["id"]), None)
                    entry_data = {
                        "id": item["id"],
                        "title": item["title"],
                        "hub_url": item.get("hub_url", ""),
                        "archive_url": item.get("archive_url", ""),
                        "download_url": item.get("download_url", ""),
                        "entry_script": item.get("entry_script", ""),
                        "thumb": thumb_path,
                        "url": item.get("url", ""),
                        "exe_path": exe_path,
                        "is_web": is_web,
                        "source": "hub",
                        "supports_save_sync": bool(item.get("supports_save_sync", True)),
                        "supports_friends_bridge": bool(item.get("supports_friends_bridge", True)),
                    }
                    if existing is None:
                        installed.append(entry_data)
                    else:
                        existing.update(entry_data)
                    save_json(INSTALLED_GAMES_FILE, installed)
                    self.installed_games = installed
                    _dl_ok = True
                    self.set_status(f"Added {item['title']} from Hub to HOME!", 3.0)
                    return

                def _raw_cb(done: int, total: int, phase: str) -> None:
                    if hasattr(self, "active_game_downloads"):
                        _pct = (done / float(total)) if total > 0 else 0.0
                        self.active_game_downloads[_dl_gid] = {
                            "progress": max(0.0, min(1.0, _pct)),
                            "done": done,
                            "total": total,
                            "phase": phase,
                        }

                try:
                    exe_path, is_web = download_and_extract_itch_game(
                        item, api_key, lambda msg: self.set_status(msg, 6.0), raw_progress_cb=_raw_cb
                    )
                except Exception:
                    if item.get("source") in ("itch_single", "mock_paid") and item.get("url"):
                        exe_path, is_web = "", True
                    else:
                        raise
                installed = load_json(INSTALLED_GAMES_FILE, [])
                existing = next((g for g in installed if g.get("id") == item["id"]), None)
                if existing is None:
                    installed.append({
                        "id": item["id"],
                        "itch_id": item.get("itch_id"),
                        "title": item["title"],
                        "thumb": item.get("thumb", ""),
                        "url": item.get("url", ""),
                        "exe_path": exe_path,
                        "is_web": is_web,
                    })
                else:
                    if exe_path:
                        existing["exe_path"] = exe_path
                    existing["is_web"] = is_web
                save_json(INSTALLED_GAMES_FILE, installed)
                self.installed_games = installed
                _dl_ok = True
                self.set_status(f"Added {item['title']} to HOME!", 3.0)
            except Exception as exc:
                self.set_status(f"Download error: {exc}", 4.0)
            finally:
                if hasattr(self, "active_game_downloads"):
                    self.active_game_downloads.pop(_dl_gid, None)
                if not _dl_ok and _placeholder_created:
                    _cur = load_json(INSTALLED_GAMES_FILE, [])
                    _cur = [g for g in _cur if str(g.get("id", "")) != _dl_gid]
                    save_json(INSTALLED_GAMES_FILE, _cur)
                    self.installed_games = _cur
                self.shop_downloading = False

        threading.Thread(target=_worker, daemon=True).start()

    def update_shop(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        if getattr(self, "shop_view_open", False):
            _box, dl_r, can_r = self._game_view_rects()
            if dl_r.collidepoint(mouse_pos):
                self.shop_view_focus = "download"
            elif can_r.collidepoint(mouse_pos):
                self.shop_view_focus = "cancel"
            for ev in events:
                if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if dl_r.collidepoint(mouse_pos):
                        v_item = self.shop_view_item
                        self._close_game_view()
                        if v_item and not self._is_shop_item_downloaded(v_item):
                            self._install_or_download_game(v_item, bypass_view=True)
                        return
                    if can_r.collidepoint(mouse_pos):
                        self._close_game_view()
                        return
                elif ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        self._close_game_view()
                        return
                    elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN, pygame.K_TAB):
                        self.shop_view_focus = "cancel" if self.shop_view_focus == "download" else "download"
                        self.play_sfx("select")
                    elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if self.shop_view_focus == "cancel":
                            self._close_game_view()
                        else:
                            v_item = self.shop_view_item
                            self._close_game_view()
                            if v_item and not self._is_shop_item_downloaded(v_item):
                                self._install_or_download_game(v_item, bypass_view=True)
                        return
            acts = self.ctrl_actions
            if "back" in acts:
                self._close_game_view()
                return
            if any(a in acts for a in ("dpad_left", "dpad_right", "dpad_up", "dpad_down")):
                self.shop_view_focus = "cancel" if self.shop_view_focus == "download" else "download"
                self.play_sfx("select")
            elif "confirm" in acts:
                if self.shop_view_focus == "cancel":
                    self._close_game_view()
                else:
                    v_item = self.shop_view_item
                    self._close_game_view()
                    if v_item and not self._is_shop_item_downloaded(v_item):
                        self._install_or_download_game(v_item, bypass_view=True)
                return
            return
        if getattr(self, "shop_checkout_open", False):
            _box, _card_rects, online_r, can_r = self._checkout_rects()
            if online_r.collidepoint(mouse_pos):
                self.shop_checkout_focus = "pay"
            elif can_r.collidepoint(mouse_pos):
                self.shop_checkout_focus = "cancel"
            for ev in events:
                if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if online_r.collidepoint(mouse_pos):
                        self.shop_checkout_focus = "pay"
                        self._start_stripe_checkout()
                        return
                    if can_r.collidepoint(mouse_pos):
                        self._close_mock_checkout()
                        return
                elif ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        self._close_mock_checkout()
                        return
                    elif ev.key in (pygame.K_y, pygame.K_s):
                        self.shop_checkout_focus = "pay"
                        self._start_stripe_checkout()
                        return
                    elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN, pygame.K_TAB):
                        self.shop_checkout_focus = "cancel" if self.shop_checkout_focus == "pay" else "pay"
                        self.play_sfx("select")
                    elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if self.shop_checkout_focus == "cancel":
                            self._close_mock_checkout()
                        else:
                            self._start_stripe_checkout()
                        return
                elif ev.type == pygame.JOYBUTTONDOWN and ev.button == 3:
                    self.shop_checkout_focus = "pay"
                    self._start_stripe_checkout()
                    return
            acts = self.ctrl_actions
            if "back" in acts:
                self._close_mock_checkout()
                return
            if any(a in acts for a in ("dpad_left", "dpad_right", "dpad_up", "dpad_down")):
                self.shop_checkout_focus = "cancel" if self.shop_checkout_focus == "pay" else "pay"
                self.play_sfx("select")
            elif "confirm" in acts:
                if self.shop_checkout_focus == "cancel":
                    self._close_mock_checkout()
                else:
                    self._start_stripe_checkout()
                return
            return
        self.shop_close_y.update(dt)
        self.btn_shop_close.y = self.shop_close_y.value()
        self.btn_shop_close.update(dt, mouse_pos, ctrl_hover=bool(self.ctrl.active_device() and self.shop_close_focused))

        count = len(self.storefront)
        for ev in events:
            if self.btn_shop_close.handle_event(ev, mouse_pos):
                self.enter_home()
                return
            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.enter_home()
                    return
                elif ev.key == pygame.K_r:
                    self._start_itch_sync()
                elif ev.key == pygame.K_x and self.storefront:
                    _sel = self.storefront[self.shop_selected_idx]
                    if _sel.get("source") == "mock_paid" and self._is_item_owned(_sel):
                        self._revoke_mock_ownership(_sel)
                elif ev.key == pygame.K_l:
                    self._cycle_shop_layout()
                elif count > 0:
                    slay = self._shop_layout()
                    if ev.key == pygame.K_RIGHT:
                        self.shop_selected_idx = (self.shop_selected_idx + 1) % count
                    elif ev.key == pygame.K_LEFT:
                        self.shop_selected_idx = (self.shop_selected_idx - 1) % count
                    elif ev.key in (pygame.K_UP, pygame.K_DOWN) and slay in ("grid", "list"):
                        step = (3 if slay == "grid" else 1) * (1 if ev.key == pygame.K_DOWN else -1)
                        self.shop_selected_idx = (self.shop_selected_idx + step) % count
                    elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                        self._install_or_download_game(self.storefront[self.shop_selected_idx])

            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                if self._shop_layout_rect().collidepoint(mouse_pos):
                    self._cycle_shop_layout()
                    return
            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1 and count > 0:
                slay = self._shop_layout()
                for i, item in enumerate(self.storefront):
                    if slay == "horizontal":
                        sx = 100 + i * 284 - int(self.shop_scroll_x)
                        hit_r = pygame.Rect(sx - 10, 104, 260, 248)
                    elif slay == "grid":
                        col = i % 3
                        row = i // 3
                        hit_r = pygame.Rect(32 + col * 196, 88 + row * 162 - int(self.shop_scroll_y), 184, 148)
                    else:
                        hit_r = pygame.Rect(28, 88 + i * 72 - int(self.shop_scroll_y), 584, 64)
                    if hit_r.collidepoint(mouse_pos):
                        self.shop_selected_idx = i
                        self._install_or_download_game(item)
                        break

        acts = self.ctrl_actions
        if "back" in acts:
            if self.shop_close_focused:
                self.enter_home()
                return
            if self.shop_layout_focused:
                self.shop_layout_focused = False
                return
            self.shop_close_focused = True
            return
        if "layout_switch" in acts:
            self._cycle_shop_layout()
            return
        if "action_y" in acts:
            self._start_itch_sync()
            return
        if self.shop_close_focused:
            if "confirm" in acts:
                self.enter_home()
                return
            if "dpad_right" in acts:
                self.shop_close_focused = False
                self.shop_layout_focused = True
            elif "dpad_down" in acts or "dpad_left" in acts:
                self.shop_close_focused = False
        elif self.shop_layout_focused:
            if "confirm" in acts:
                self._cycle_shop_layout()
                return
            if "dpad_left" in acts:
                self.shop_layout_focused = False
                self.shop_close_focused = True
            elif "dpad_down" in acts:
                self.shop_layout_focused = False
        elif count > 0 and "dpad_up" in acts:
            slay = self._shop_layout()
            if slay == "grid" and self.shop_selected_idx - 3 >= 0:
                self.shop_selected_idx -= 3
            elif slay == "list" and self.shop_selected_idx > 0:
                self.shop_selected_idx -= 1
            else:
                self.shop_close_focused = True
        elif "dpad_up" in acts:
            self.shop_close_focused = True
        elif count > 0:
            slay = self._shop_layout()
            if "dpad_down" in acts:
                if slay == "grid" and self.shop_selected_idx + 3 < count:
                    self.shop_selected_idx += 3
                elif slay == "list" and self.shop_selected_idx + 1 < count:
                    self.shop_selected_idx += 1
            elif "dpad_right" in acts:
                self.shop_selected_idx = (self.shop_selected_idx + 1) % count
            elif "dpad_left" in acts:
                self.shop_selected_idx = (self.shop_selected_idx - 1) % count
            elif "confirm" in acts:
                g = self.storefront[self.shop_selected_idx]
                self._install_or_download_game(g)

        if count > 0:
            slay = self._shop_layout()
            if slay == "grid":
                target_sy = max(0, (self.shop_selected_idx // 3) * 162 - 162)
                self.shop_scroll_y += (target_sy - self.shop_scroll_y) * min(1.0, dt * 8.0)
            elif slay == "list":
                target_sy = max(0, self.shop_selected_idx * 72 - 144)
                self.shop_scroll_y += (target_sy - self.shop_scroll_y) * min(1.0, dt * 8.0)
            target_scroll = max(0, self.shop_selected_idx * 284 - 100)
            self.shop_scroll_x += (target_scroll - self.shop_scroll_x) * min(1.0, dt * 8.0)
            target_cx = 100 + self.shop_selected_idx * 284 - self.shop_scroll_x + 18
            target_cy = 292 + 44
            self.shop_cursor_x += (target_cx - self.shop_cursor_x) * min(1.0, dt * 10.0)
            self.shop_cursor_y += (target_cy - self.shop_cursor_y) * min(1.0, dt * 10.0)

    def _is_shop_item_downloaded(self, item: dict[str, Any]) -> bool:
        gid = str(item.get("id", "")).strip()
        clean_title = re.sub(r"\s*\(\$[\d.]+\)\s*$", "", str(item.get("title", ""))).strip().lower()
        for g in getattr(self, "installed_games", []) or []:
            if not isinstance(g, dict):
                continue
            g_id = str(g.get("id", "")).strip()
            g_shop_id = str(g.get("shop_id", "")).strip()
            g_title = str(g.get("title", "")).strip().lower()
            if gid and (g_id == gid or g_shop_id == gid):
                return True
            if clean_title and g_title == clean_title:
                return True
        return False

    def _clean_shop_title(self, item: dict[str, Any]) -> str:
        return re.sub(r"\s*\(\$[\d.]+\)\s*$", "", str(item.get("title", "Untitled"))).strip()

    def _draw_shop_action_btn(
        self,
        surf: pygame.Surface,
        item: dict[str, Any],
        dest_rect: pygame.Rect,
        dl_img: pygame.Surface,
        dled_img: pygame.Surface,
        buy_img: pygame.Surface,
        price_font: pygame.font.Font,
    ) -> None:
        w, h = max(1, dest_rect.w), max(1, dest_rect.h)
        is_paid = int(item.get("price_cents", 0) or 0) > 0
        is_owned = self._is_item_owned(item)
        is_done = self._is_shop_item_downloaded(item)
        if is_done:
            btn = pygame.transform.smoothscale(dled_img, (w, h)) if dled_img.get_size() != (w, h) else dled_img
            surf.blit(btn, dest_rect.topleft)
        elif is_paid and not is_owned:
            btn = pygame.transform.smoothscale(buy_img, (w, h)) if buy_img.get_size() != (w, h) else buy_img
            surf.blit(btn, dest_rect.topleft)
            p_txt = self._format_price(item)
            sh = price_font.render(p_txt, True, (10, 40, 20))
            fg = price_font.render(p_txt, True, (255, 255, 255))
            surf.blit(sh, sh.get_rect(center=(dest_rect.centerx + 1, dest_rect.centery + 1)))
            surf.blit(fg, fg.get_rect(center=dest_rect.center))
        elif is_paid and is_owned:
            btn = pygame.transform.smoothscale(buy_img, (w, h)) if buy_img.get_size() != (w, h) else buy_img
            surf.blit(btn, dest_rect.topleft)
            sh = price_font.render("Re-dl", True, (10, 40, 20))
            fg = price_font.render("Re-dl", True, (255, 255, 255))
            surf.blit(sh, sh.get_rect(center=(dest_rect.centerx + 1, dest_rect.centery + 1)))
            surf.blit(fg, fg.get_rect(center=dest_rect.center))
        else:
            btn = pygame.transform.smoothscale(buy_img, (w, h)) if buy_img.get_size() != (w, h) else buy_img
            surf.blit(btn, dest_rect.topleft)
            sh = price_font.render("View", True, (10, 40, 20))
            fg = price_font.render("View", True, (255, 255, 255))
            surf.blit(sh, sh.get_rect(center=(dest_rect.centerx + 1, dest_rect.centery + 1)))
            surf.blit(fg, fg.get_rect(center=dest_rect.center))

    def draw_shop(self, surf: pygame.Surface) -> None:
        bg, panel, card, accent = self._theme_colors()
        surf.fill((8, 10, 16) if bg == (0, 0, 0) else bg)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 24)
        t_font = self.assets.font("Roboto-Regular.ttf", 19)
        s_font = self.assets.font("Roboto-Regular.ttf", 13)

        # Outer Shop Frame & Border
        pygame.draw.rect(surf, panel, (0, 0, NATIVE_W, 74))
        pygame.draw.rect(surf, panel, (0, NATIVE_H - 42, NATIVE_W, 42))
        frame_r = pygame.Rect(10, 74, NATIVE_W - 20, NATIVE_H - 116)
        pygame.draw.rect(surf, (12, 16, 24) if bg == (0, 0, 0) else bg, frame_r, border_radius=14)
        pygame.draw.rect(surf, card, frame_r, 4, border_radius=14)
        pygame.draw.rect(surf, accent, frame_r, 2, border_radius=14)
        pygame.draw.line(surf, accent, (0, 74), (NATIVE_W, 74), 2)
        pygame.draw.line(surf, accent, (0, NATIVE_H - 42), (NATIVE_W, NATIVE_H - 42), 2)

        _shop_hdr = h_font.render("Shop", True, (255, 255, 255))
        surf.blit(_shop_hdr, _shop_hdr.get_rect(midleft=(self.btn_shop_close.rect.right + 14, 37)))
        slay = self._shop_layout()
        sp_base = self._shop_layout_rect()
        sp_foc = bool(self.ctrl.active_device() and self.shop_layout_focused)
        sp_r = self._anim_rect("shop_lay_pill", sp_base, sp_foc or sp_base.collidepoint(self._last_mouse_pos))
        pygame.draw.rect(surf, card, sp_r, border_radius=7)
        pygame.draw.rect(surf, (255, 225, 100) if sp_foc else accent, sp_r, 2 if sp_foc else 1, border_radius=7)
        self._blit_text_centered(surf, s_font.render(f"Layout: {slay.title()} ({self._layout_btn_hint()})", True, (235, 242, 255)), sp_r.center)
        if self.storefront:
            cnt_s = s_font.render(f"{len(self.storefront)} Games", True, (215, 228, 248))
            surf.blit(cnt_s, cnt_s.get_rect(midright=(sp_base.left - 12, 37)))

        if not self.storefront:
            msg = t_font.render("Loading game hubs...", True, (210, 215, 225))
            surf.blit(msg, msg.get_rect(center=(NATIVE_W // 2, 255)))
        else:
            clip_r = frame_r.inflate(-8, -8)
            surf.set_clip(clip_r)
            dl_img = self.assets.img("Download.png")
            dled_img = self.assets.img("Downloaded.png")
            buy_img = self.assets.img("Buy.png")
            p_font = self.assets.font("Roboto-Regular.ttf", 14)
            if slay == "horizontal":
                h_tfont = self.assets.font("Roboto-Regular.ttf", 17)
                for i, item in enumerate(self.storefront):
                    sx = int(100 + i * 284 - self.shop_scroll_x)
                    sy = 114
                    is_sel = i == self.shop_selected_idx
                    card_r = pygame.Rect(sx - 10, sy - 10, 260, 248)
                    pygame.draw.rect(surf, card if is_sel else panel, card_r, border_radius=12)
                    pygame.draw.rect(surf, accent if is_sel else tuple(max(20, c // 2 + 20) for c in accent), card_r, 2 if is_sel else 1, border_radius=12)
                    thumb = self.assets.load_thumb(item.get("thumb") or str(SHOP_IMG_DIR / f"hub_{_slugify(item.get('id') or item.get('title') or '')}.png"), (240, 135))
                    surf.blit(thumb, (sx, sy))
                    pygame.draw.rect(surf, accent if is_sel else card, (sx, sy, 240, 135), 2 if is_sel else 1)
                    title_surf = h_tfont.render(self._clean_shop_title(item)[:22], True, (255, 255, 255))
                    surf.blit(title_surf, (sx, sy + 144))
                    self._draw_shop_action_btn(surf, item, pygame.Rect(sx, sy + 178, 84, 42), dl_img, dled_img, buy_img, p_font)
                surf.blit(self.assets.img("ButtonCursor.png"), (int(self.shop_cursor_x), int(self.shop_cursor_y)))
            elif slay == "grid":
                g_font = self.assets.font("Roboto-Regular.ttf", 13)
                gp_font = self.assets.font("Roboto-Regular.ttf", 12)
                for i, item in enumerate(self.storefront):
                    col = i % 3
                    row = i // 3
                    rx = 32 + col * 196
                    ry = 88 + row * 162 - int(self.shop_scroll_y)
                    r_base = pygame.Rect(rx, ry, 184, 152)
                    is_sel = i == self.shop_selected_idx
                    r = self._anim_rect(f"sg_{i}", r_base, is_sel or r_base.collidepoint(self._last_mouse_pos))
                    pygame.draw.rect(surf, card if is_sel else panel, r, border_radius=12)
                    pygame.draw.rect(surf, (255, 225, 100) if is_sel else accent, r, 3 if is_sel else 1, border_radius=12)
                    tw = max(1, r.w - 20)
                    th = max(1, min(82, int(r.h * 0.52)))
                    thumb = self.assets.load_thumb(item.get("thumb") or str(SHOP_IMG_DIR / f"hub_{_slugify(item.get('id') or item.get('title') or '')}.png"), (tw, th))
                    surf.blit(thumb, (r.x + 10, r.y + 8))
                    ttl = self._clean_shop_title(item)[:20]
                    surf.blit(g_font.render(ttl, True, (255, 255, 255)), (r.x + 10, r.y + 12 + th))
                    dl_w = max(1, min(76, int(r.w * 0.42)))
                    dl_h = max(1, min(36, int(dl_w * 0.47)))
                    btn_r = pygame.Rect(r.right - dl_w - 8, r.bottom - dl_h - 6, dl_w, dl_h)
                    self._draw_shop_action_btn(surf, item, btn_r, dl_img, dled_img, buy_img, gp_font)
            else:
                l_font = self.assets.font("Roboto-Regular.ttf", 15)
                for i, item in enumerate(self.storefront):
                    ry = 88 + i * 72 - int(self.shop_scroll_y)
                    r_base = pygame.Rect(28, ry, 584, 64)
                    is_sel = i == self.shop_selected_idx
                    r = self._anim_rect(f"sl_{i}", r_base, is_sel or r_base.collidepoint(self._last_mouse_pos))
                    pygame.draw.rect(surf, card if is_sel else panel, r, border_radius=10)
                    pygame.draw.rect(surf, (255, 225, 100) if is_sel else accent, r, 3 if is_sel else 1, border_radius=10)
                    thumb = self.assets.load_thumb(item.get("thumb") or str(SHOP_IMG_DIR / f"hub_{_slugify(item.get('id') or item.get('title') or '')}.png"), (96, 54))
                    surf.blit(thumb, thumb.get_rect(midleft=(r.x + 10, r.centery)))
                    surf.blit(l_font.render(self._clean_shop_title(item)[:26], True, (255, 255, 255)), (r.x + 118, r.centery - 9))
                    btn_r = pygame.Rect(0, 0, 84, 42)
                    btn_r.midright = (r.right - 14, r.centery)
                    self._draw_shop_action_btn(surf, item, btn_r, dl_img, dled_img, buy_img, p_font)
            surf.set_clip(None)

        foot = s_font.render("Left / Right: Browse   |   A / Click: View / Buy   |   B: Close", True, (210, 220, 238))
        self._blit_text_centered(surf, foot, (NATIVE_W // 2, NATIVE_H - 21))

        self.btn_shop_close.draw(surf)
        if self.ctrl.active_device() and self.shop_close_focused:
            pygame.draw.rect(surf, (255, 225, 100), self.btn_shop_close.rect.inflate(6, 6), 3, border_radius=10)
        if getattr(self, "shop_view_open", False):
            self._draw_game_view(surf)
        if getattr(self, "shop_checkout_open", False):
            self._draw_mock_checkout(surf)

    # -----------------------------------------------------------------------
    # FRIENDS Scene (Online DB: Friends, Live Status, Requests, Strict Validation)
    # -----------------------------------------------------------------------
    def _init_friends(self) -> None:
        self.fr_close_y = Tween(-86, 2, 0.25, "linear")
        self.btn_fr_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self.btn_fr_confirm = AnimatedButton(self.assets.img("Confirm.png"), 340, 360)
        self.fr_focus = "tab_friends"  # close|tab_friends|tab_requests|add_btn|row_N|name|uid|confirm|cancel
        self.fr_req_sub = 0  # 0=Accept, 1=Decline
        self.btn_fr_cancel = AnimatedButton(self.assets.img("Cancel.png"), 236, 360)
        self.fr_tab = "friends"  # "friends" | "requests"
        self.fr_adding = False
        self.fr_active_field = "name"  # "name" | "uid"
        self.fr_draft_name = ""
        self.fr_draft_uid = ""
        self.fr_scroll = 0
        self.fr_syncing = False
        self.friends_list: list[dict[str, Any]] = []
        self.incoming_requests: list[dict[str, Any]] = []

    def enter_friends(self) -> None:
        self.play_sfx("next")
        self.scene = "FRIENDS"
        self.fr_focus = "tab_friends"
        self._init_friends()
        self._refresh_friends_online()

    def _refresh_friends_online(self) -> None:
        uid = int(self.account.get("uniqueID", 0))
        if not uid or self.fr_syncing:
            return
        self.fr_syncing = True

        def _worker() -> None:
            try:
                status, res = api_request("GET", f"/api/friends/{uid}")
                if status == 404:
                    acc_name = str(self.account.get("name", "")).strip()
                    acc_pfp = str(self.account.get("pfp", DEFAULT_PFP)).strip() or DEFAULT_PFP
                    if acc_name:
                        self._ensure_account_registered_online(uid, acc_name, acc_pfp)
                        status, res = api_request("GET", f"/api/friends/{uid}")
                if status == 200:
                    self.friends_list = res.get("friends", [])
                    self.incoming_requests = res.get("incoming_requests", [])
                elif status == 404:
                    self.friends_list = []
                    self.incoming_requests = []
                elif status != 0:
                    self.set_status(res.get("error", "Could not load friends."), 3.0)
            finally:
                self.fr_syncing = False

        threading.Thread(target=_worker, daemon=True).start()

    def _send_friend_request(self) -> None:
        name = self.fr_draft_name.strip()
        uid_str = self.fr_draft_uid.strip()
        if not name or not uid_str.isdigit():
            self.set_status("Enter friend's username and 9-digit Unique ID.", 3.0)
            return

        from_uid = int(self.account.get("uniqueID", 0))
        to_uid = int(uid_str)

        def _worker() -> None:
            status, res = api_request(
                "POST",
                "/api/friends/request",
                {"from_uid": from_uid, "to_name": name, "to_uid": to_uid},
            )
            if status in (200, 201):
                self.fr_adding = False
                self.fr_draft_name = ""
                self.fr_draft_uid = ""
                self.set_status(res.get("message", "Friend request sent!"), 3.0)
                self._refresh_friends_online()
            else:
                self.set_status(res.get("error", "User does not exist."), 3.5)

        threading.Thread(target=_worker, daemon=True).start()

    def _respond_friend_request(self, from_uid: int, accept: bool) -> None:
        uid = int(self.account.get("uniqueID", 0))

        def _worker() -> None:
            status, _ = api_request("POST", "/api/friends/respond", {"uid": uid, "from_uid": from_uid, "accept": accept})
            if status == 200:
                self.set_status("Friend added!" if accept else "Request declined.", 2.5)
                self._refresh_friends_online()

        threading.Thread(target=_worker, daemon=True).start()

    def _remove_friend(self, friend_uid: int, friend_name: str) -> None:
        uid = int(self.account.get("uniqueID", 0))

        def _worker() -> None:
            status, _ = api_request("POST", "/api/friends/remove", {"uid": uid, "friend_uid": friend_uid})
            if status == 200:
                self.set_status(f"Removed {friend_name}.", 2.5)
                self._refresh_friends_online()

        threading.Thread(target=_worker, daemon=True).start()

    def update_friends(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        acts = self.ctrl_actions
        active_items = self.friends_list if self.fr_tab == "friends" else self.incoming_requests
        if self.fr_adding:
            add_order = ["close", "name", "uid", "confirm", "cancel"]
            if self.fr_focus not in add_order:
                self.fr_focus = "name"
            if "back" in acts:
                if self.fr_focus == "close":
                    self.fr_adding = False
                    self.fr_focus = "add_btn"
                    return
                self.fr_focus = "close"
                return
            if "dpad_up" in acts:
                self.fr_focus = add_order[(add_order.index(self.fr_focus) - 1) % len(add_order)]
            elif "dpad_down" in acts:
                self.fr_focus = add_order[(add_order.index(self.fr_focus) + 1) % len(add_order)]
            elif ("dpad_left" in acts or "dpad_right" in acts) and self.fr_focus in ("confirm", "cancel"):
                self.fr_focus = "cancel" if self.fr_focus == "confirm" else "confirm"
            elif "confirm" in acts:
                if self.fr_focus in ("close", "cancel"):
                    self.fr_adding = False
                    self.fr_focus = "add_btn"
                elif self.fr_focus == "name":
                    self.fr_active_field = "name"
                    self._open_vk("fr_name")
                elif self.fr_focus == "uid":
                    self.fr_active_field = "uid"
                    self._open_vk("fr_uid")
                elif self.fr_focus == "confirm":
                    self._send_friend_request()
                return
        else:
            if "back" in acts:
                if self.fr_focus == "close":
                    self.enter_home()
                    return
                self.fr_focus = "close"
                return
            if self.fr_focus == "close":
                if "confirm" in acts:
                    self.enter_home()
                    return
                elif "dpad_down" in acts:
                    self.fr_focus = "tab_friends"
                elif "dpad_right" in acts:
                    self.fr_focus = "add_btn"
            elif self.fr_focus in ("tab_friends", "tab_requests", "add_btn"):
                top_order = ["tab_friends", "tab_requests", "add_btn"]
                if "dpad_left" in acts:
                    self.fr_focus = top_order[(top_order.index(self.fr_focus) - 1) % len(top_order)]
                elif "dpad_right" in acts:
                    self.fr_focus = top_order[(top_order.index(self.fr_focus) + 1) % len(top_order)]
                elif "dpad_up" in acts:
                    self.fr_focus = "close"
                elif "dpad_down" in acts and active_items:
                    self.fr_focus = "row_0"
                    self.fr_req_sub = 0
                elif "confirm" in acts:
                    if self.fr_focus == "tab_friends":
                        self.fr_tab = "friends"
                        self.fr_scroll = 0
                    elif self.fr_focus == "tab_requests":
                        self.fr_tab = "requests"
                        self.fr_scroll = 0
                    elif self.fr_focus == "add_btn":
                        self.fr_adding = True
                        self.fr_active_field = "name"
                        self.fr_focus = "name"
                        self.fr_draft_name = ""
                        self.fr_draft_uid = ""
                    return
            elif self.fr_focus.startswith("row_"):
                cur_row = int(self.fr_focus.split("_", 1)[1])
                if not active_items:
                    self.fr_focus = "tab_friends"
                elif "dpad_up" in acts:
                    if cur_row > 0:
                        self.fr_focus = f"row_{cur_row - 1}"
                    elif self.fr_scroll > 0:
                        self.fr_scroll -= 1
                    else:
                        self.fr_focus = "tab_friends" if self.fr_tab == "friends" else "tab_requests"
                elif "dpad_down" in acts:
                    visible_cnt = min(4, len(active_items) - self.fr_scroll)
                    if cur_row + 1 < visible_cnt:
                        self.fr_focus = f"row_{cur_row + 1}"
                    elif self.fr_scroll + 4 < len(active_items):
                        self.fr_scroll += 1
                elif ("dpad_left" in acts or "dpad_right" in acts) and self.fr_tab == "requests":
                    self.fr_req_sub = 1 - self.fr_req_sub
                elif "confirm" in acts:
                    idx = self.fr_scroll + cur_row
                    if 0 <= idx < len(active_items):
                        item = active_items[idx]
                        if self.fr_tab == "friends":
                            self._remove_friend(int(item["uniqueID"]), str(item.get("name", "friend")))
                        else:
                            self._respond_friend_request(int(item["uniqueID"]), self.fr_req_sub == 0)
                    return
        self.fr_close_y.update(dt)
        self.btn_fr_close.y = self.fr_close_y.value()
        has_ctrl = bool(self.ctrl.active_device())
        self.btn_fr_close.update(dt, mouse_pos, ctrl_hover=(has_ctrl and self.fr_focus == "close"))
        if self.fr_adding:
            self.btn_fr_confirm.update(dt, mouse_pos, ctrl_hover=(has_ctrl and self.fr_focus == "confirm"))
            self.btn_fr_cancel.update(dt, mouse_pos, ctrl_hover=(has_ctrl and self.fr_focus == "cancel"))

        active_len = len(self.friends_list) if self.fr_tab == "friends" else len(self.incoming_requests)

        for ev in events:
            if self.btn_fr_close.handle_event(ev, mouse_pos):
                self.enter_home()
                return

            if self.fr_adding:
                if self.btn_fr_cancel.handle_event(ev, mouse_pos):
                    self.fr_adding = False
                    return
                if self.btn_fr_confirm.handle_event(ev, mouse_pos):
                    self._send_friend_request()
                    return
                if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if pygame.Rect(140, 175, 360, 38).collidepoint(mouse_pos):
                        self.fr_active_field = "name"
                    elif pygame.Rect(140, 255, 360, 38).collidepoint(mouse_pos):
                        self.fr_active_field = "uid"
                if ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        self.fr_adding = False
                        return
                    elif ev.key == pygame.K_TAB:
                        self.fr_active_field = "uid" if self.fr_active_field == "name" else "name"
                    elif ev.key == pygame.K_RETURN:
                        self._send_friend_request()
                        return
                    elif ev.key == pygame.K_BACKSPACE:
                        if self.fr_active_field == "name":
                            self.fr_draft_name = self.fr_draft_name[:-1]
                        else:
                            self.fr_draft_uid = self.fr_draft_uid[:-1]
                    elif ev.unicode and ev.unicode.isprintable():
                        if self.fr_active_field == "name" and len(self.fr_draft_name) < 24:
                            self.fr_draft_name += ev.unicode
                        elif self.fr_active_field == "uid" and ev.unicode.isdigit() and len(self.fr_draft_uid) < 9:
                            self.fr_draft_uid += ev.unicode
                continue

            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.enter_home()
                    return
                elif ev.key == pygame.K_r:
                    self._refresh_friends_online()
                elif ev.key == pygame.K_DOWN and self.fr_scroll < max(0, active_len - 4):
                    self.fr_scroll += 1
                elif ev.key == pygame.K_UP and self.fr_scroll > 0:
                    self.fr_scroll -= 1
            elif ev.type == pygame.MOUSEWHEEL:
                self.fr_scroll = max(0, min(max(0, active_len - 4), self.fr_scroll - ev.y))
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                # Tabs: Friends / Requests
                if pygame.Rect(100, 68, 120, 30).collidepoint(mouse_pos):
                    self.fr_tab = "friends"
                    self.fr_scroll = 0
                    return
                if pygame.Rect(230, 68, 145, 30).collidepoint(mouse_pos):
                    self.fr_tab = "requests"
                    self.fr_scroll = 0
                    return
                # + Add Friend button
                if pygame.Rect(486, 20, 134, 36).collidepoint(mouse_pos):
                    self.fr_adding = True
                    self.fr_active_field = "name"
                    return

                if self.fr_tab == "friends":
                    visible = self.friends_list[self.fr_scroll : self.fr_scroll + 4]
                    for row_i, fr in enumerate(visible):
                        ry = 112 + row_i * 82
                        if pygame.Rect(496, ry + 18, 94, 32).collidepoint(mouse_pos):
                            self._remove_friend(int(fr["uniqueID"]), fr.get("name", "friend"))
                            break
                else:
                    visible = self.incoming_requests[self.fr_scroll : self.fr_scroll + 4]
                    for row_i, req_item in enumerate(visible):
                        ry = 112 + row_i * 82
                        if pygame.Rect(402, ry + 18, 86, 32).collidepoint(mouse_pos):
                            self._respond_friend_request(int(req_item["uniqueID"]), True)
                            break
                        if pygame.Rect(498, ry + 18, 86, 32).collidepoint(mouse_pos):
                            self._respond_friend_request(int(req_item["uniqueID"]), False)
                            break

    def draw_friends(self, surf: pygame.Surface) -> None:
        bg, panel, card, accent = self._theme_colors()
        surf.fill(bg)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        b_font = self.assets.font("Roboto-Regular.ttf", 15)
        s_font = self.assets.font("Roboto-Regular.ttf", 13)
        sub_col = tuple(min(255, max(c, 125) + 55) for c in accent)
        rm_fill = (min(255, panel[0] + 85), max(18, panel[1] // 2 + 16), max(22, panel[2] // 2 + 18))
        rm_edge = (min(255, accent[0] + 90), max(75, accent[1]), max(85, accent[2]))
        ok_fill = (max(24, panel[0] // 2 + 18), min(255, panel[1] + 85), max(40, panel[2] // 2 + 26))
        ok_edge = (max(80, accent[0]), min(255, accent[1] + 90), max(100, accent[2]))

        fr_icon = pygame.transform.smoothscale(self.assets.img("FriendsButton.png"), (46, 46))
        surf.blit(fr_icon, (100, 15))
        surf.blit(h_font.render("Friends", True, (255, 255, 255)), (158, 25))

        if self.fr_adding:
            surf.blit(s_font.render("Friend's Username:", True, (220, 225, 240)), (140, 152))
            pygame.draw.rect(surf, panel, (140, 175, 360, 38), border_radius=6)
            fn_f = bool(self.ctrl.active_device() and self.fr_focus == "name")
            pygame.draw.rect(surf, (255, 225, 100) if fn_f else (accent if self.fr_active_field == "name" else card), (140, 175, 360, 38), 3 if fn_f else 2, border_radius=6)
            surf.blit(b_font.render(self.fr_draft_name or "Enter username...", True, (255, 255, 255) if self.fr_draft_name else (175, 182, 198)), (150, 184))

            surf.blit(s_font.render("Friend's Unique ID (9 digits):", True, (220, 225, 240)), (140, 232))
            pygame.draw.rect(surf, panel, (140, 255, 360, 38), border_radius=6)
            fu_f = bool(self.ctrl.active_device() and self.fr_focus == "uid")
            pygame.draw.rect(surf, (255, 225, 100) if fu_f else (accent if self.fr_active_field == "uid" else card), (140, 255, 360, 38), 3 if fu_f else 2, border_radius=6)
            surf.blit(b_font.render(self.fr_draft_uid or "Enter 9-digit ID...", True, (255, 255, 255) if self.fr_draft_uid else (175, 182, 198)), (150, 264))

            self.btn_fr_cancel.draw(surf)
            self.btn_fr_confirm.draw(surf)
            self.btn_fr_close.draw(surf)
            if self.ctrl.active_device():
                if self.fr_focus == "confirm":
                    pygame.draw.rect(surf, (255, 225, 100), self.btn_fr_confirm.rect.inflate(6, 6), 3, border_radius=10)
                elif self.fr_focus == "cancel":
                    pygame.draw.rect(surf, (255, 225, 100), self.btn_fr_cancel.rect.inflate(6, 6), 3, border_radius=10)
                elif self.fr_focus == "close":
                    pygame.draw.rect(surf, (255, 225, 100), self.btn_fr_close.rect.inflate(6, 6), 3, border_radius=10)
            return

        # Tabs
        f_act = self.fr_tab == "friends"
        tf_base = pygame.Rect(100, 68, 120, 30)
        tr_base = pygame.Rect(230, 68, 145, 30)
        tf_foc = bool(self.ctrl.active_device() and self.fr_focus == "tab_friends")
        tr_foc = bool(self.ctrl.active_device() and self.fr_focus == "tab_requests")
        tf_rect = self._anim_rect("fr_tab_f", tf_base, tf_foc or tf_base.collidepoint(self._last_mouse_pos))
        tr_rect = self._anim_rect("fr_tab_r", tr_base, tr_foc or tr_base.collidepoint(self._last_mouse_pos))
        pygame.draw.rect(surf, card if f_act else panel, tf_rect, border_radius=6)
        pygame.draw.rect(surf, (255, 225, 100) if tf_foc else (accent if f_act else card), tf_rect, 3 if tf_foc else (2 if f_act else 1), border_radius=6)
        pygame.draw.rect(surf, card if not f_act else panel, tr_rect, border_radius=6)
        pygame.draw.rect(surf, (255, 225, 100) if tr_foc else (accent if not f_act else card), tr_rect, 3 if tr_foc else (2 if not f_act else 1), border_radius=6)
        f_lbl = s_font.render(f"Friends ({len(self.friends_list)})", True, (255, 255, 255))
        r_lbl = s_font.render(f"Requests ({len(self.incoming_requests)})", True, (255, 255, 255))
        surf.blit(f_lbl, f_lbl.get_rect(center=tf_rect.center))
        surf.blit(r_lbl, r_lbl.get_rect(center=tr_rect.center))

        # + Add Friend button
        add_base = pygame.Rect(486, 20, 134, 36)
        add_f = bool(self.ctrl.active_device() and self.fr_focus == "add_btn")
        add_rect = self._anim_rect("fr_add", add_base, add_f or add_base.collidepoint(self._last_mouse_pos))
        pygame.draw.rect(surf, card, add_rect, border_radius=7)
        pygame.draw.rect(surf, (255, 225, 100) if add_f else accent, add_rect, 3 if add_f else 2, border_radius=7)
        add_lbl = b_font.render("+ Add Friend", True, (255, 255, 255))
        surf.blit(add_lbl, add_lbl.get_rect(center=add_rect.center))

        if self.fr_tab == "friends":
            if not self.friends_list:
                empty = b_font.render("No friends yet. Click '+ Add Friend' above.", True, (215, 220, 235))
                surf.blit(empty, empty.get_rect(center=(NATIVE_W // 2, 265)))
            else:
                visible = self.friends_list[self.fr_scroll : self.fr_scroll + 4]
                for row_i, fr in enumerate(visible):
                    ry = 112 + row_i * 82
                    row_f = bool(self.ctrl.active_device() and self.fr_focus == f"row_{row_i}")
                    pygame.draw.rect(surf, card if row_f else panel, (36, ry, 568, 68), border_radius=8)
                    pygame.draw.rect(surf, (255, 225, 100) if row_f else accent, (36, ry, 568, 68), 2 if row_f else 1, border_radius=8)

                    st = fr.get("status", "offline")
                    cur = fr.get("current_game", "")
                    if st == "in-game" and cur:
                        dot_col, st_text = (85, 195, 255), f"In-Game: {cur}"
                    elif st == "online":
                        dot_col, st_text = (80, 220, 125), "Online"
                    else:
                        dot_col, st_text = (120, 125, 138), "Offline"

                    fr_pfp = self._get_pfp_surf(str(fr.get("pfp") or DEFAULT_PFP), 38)
                    tx_off = 96 if fr_pfp is not None else 68
                    dx_off = 88 if fr_pfp is not None else 56
                    if fr_pfp is not None:
                        surf.blit(fr_pfp, (44, ry + 15))
                    pygame.draw.circle(surf, dot_col, (dx_off, ry + 22), 5)
                    name_txt = b_font.render(f"{fr.get('name', 'Unknown')}  #{fr.get('uniqueID', 0)}   |   {st_text}", True, (245, 248, 255))
                    fav_txt = s_font.render(f"Favorite Game: {fr.get('favorite_game', 'None yet')}", True, sub_col)
                    surf.blit(name_txt, (tx_off, ry + 13))
                    surf.blit(fav_txt, (dx_off, ry + 39))

                    rm_base = pygame.Rect(496, ry + 18, 94, 32)
                    rm_rect = self._anim_rect(f"fr_rm_{row_i}", rm_base, row_f or rm_base.collidepoint(self._last_mouse_pos))
                    pygame.draw.rect(surf, rm_fill, rm_rect, border_radius=6)
                    pygame.draw.rect(surf, (255, 225, 100) if row_f else rm_edge, rm_rect, 2 if row_f else 1, border_radius=6)
                    rm_txt = s_font.render("Remove", True, (255, 255, 255))
                    surf.blit(rm_txt, rm_txt.get_rect(center=rm_rect.center))
        else:
            if not self.incoming_requests:
                empty = b_font.render("No incoming friend requests.", True, (215, 220, 235))
                surf.blit(empty, empty.get_rect(center=(NATIVE_W // 2, 265)))
            else:
                visible = self.incoming_requests[self.fr_scroll : self.fr_scroll + 4]
                for row_i, req_item in enumerate(visible):
                    ry = 112 + row_i * 82
                    row_f = bool(self.ctrl.active_device() and self.fr_focus == f"row_{row_i}")
                    pygame.draw.rect(surf, card if row_f else panel, (36, ry, 568, 68), border_radius=8)
                    pygame.draw.rect(surf, (255, 225, 100) if row_f else accent, (36, ry, 568, 68), 2 if row_f else 1, border_radius=8)

                    name_txt = b_font.render(f"{req_item.get('name', 'Unknown')}  #{req_item.get('uniqueID', 0)}", True, (245, 248, 255))
                    sub_txt = s_font.render("Sent you a friend request", True, sub_col)
                    surf.blit(name_txt, (54, ry + 13))
                    surf.blit(sub_txt, (54, ry + 39))

                    rf = bool(self.ctrl.active_device() and self.fr_focus == f"row_{row_i}")
                    acc_base = pygame.Rect(402, ry + 18, 86, 32)
                    acc_foc = rf and self.fr_req_sub == 0
                    acc_rect = self._anim_rect(f"fr_acc_{row_i}", acc_base, acc_foc or acc_base.collidepoint(self._last_mouse_pos))
                    pygame.draw.rect(surf, ok_fill, acc_rect, border_radius=6)
                    pygame.draw.rect(surf, (255, 225, 100) if acc_foc else ok_edge, acc_rect, 2 if acc_foc else 1, border_radius=6)
                    acc_txt = s_font.render("Accept", True, (255, 255, 255))
                    surf.blit(acc_txt, acc_txt.get_rect(center=acc_rect.center))

                    dec_base = pygame.Rect(498, ry + 18, 86, 32)
                    dec_foc = rf and self.fr_req_sub == 1
                    dec_rect = self._anim_rect(f"fr_dec_{row_i}", dec_base, dec_foc or dec_base.collidepoint(self._last_mouse_pos))
                    pygame.draw.rect(surf, rm_fill, dec_rect, border_radius=6)
                    pygame.draw.rect(surf, (255, 225, 100) if dec_foc else rm_edge, dec_rect, 2 if dec_foc else 1, border_radius=6)
                    dec_txt = s_font.render("Decline", True, (255, 255, 255))
                    surf.blit(dec_txt, dec_txt.get_rect(center=dec_rect.center))

        self.btn_fr_close.draw(surf)
        if self.ctrl.active_device() and self.fr_focus == "close":
            pygame.draw.rect(surf, (255, 225, 100), self.btn_fr_close.rect.inflate(6, 6), 3, border_radius=10)


    # -----------------------------------------------------------------------
    # Virtual On-Screen Keyboard (100% Controller Text Entry)
    # -----------------------------------------------------------------------
    def _open_vk(self, target: str) -> None:
        self.vk_active = True
        self.vk_target = target
        self.vk_row = 1
        self.vk_col = 0

    def _vk_get_text(self) -> str:
        if self.vk_target == "acc_name":
            return self.draft_name
        if self.vk_target == "acc_uid":
            return self.draft_uid_input
        if self.vk_target == "fr_name":
            return self.fr_draft_name
        if self.vk_target == "fr_uid":
            return self.fr_draft_uid
        return ""

    def _vk_set_text(self, val: str) -> None:
        if self.vk_target == "acc_name":
            self.draft_name = val[:24]
        elif self.vk_target == "acc_uid":
            self.draft_uid_input = "".join(ch for ch in val if ch.isdigit())[:9]
        elif self.vk_target == "fr_name":
            self.fr_draft_name = val[:24]
        elif self.vk_target == "fr_uid":
            self.fr_draft_uid = "".join(ch for ch in val if ch.isdigit())[:9]

    def _update_vk(self, acts: set[str]) -> bool:
        if not self.vk_active:
            return False
        if "back" in acts:
            self.vk_active = False
            return True
        if "dpad_up" in acts:
            self.vk_row = (self.vk_row - 1) % len(self.vk_rows)
            self.vk_col = min(self.vk_col, len(self.vk_rows[self.vk_row]) - 1)
        elif "dpad_down" in acts:
            self.vk_row = (self.vk_row + 1) % len(self.vk_rows)
            self.vk_col = min(self.vk_col, len(self.vk_rows[self.vk_row]) - 1)
        elif "dpad_left" in acts:
            self.vk_col = (self.vk_col - 1) % len(self.vk_rows[self.vk_row])
        elif "dpad_right" in acts:
            self.vk_col = (self.vk_col + 1) % len(self.vk_rows[self.vk_row])
        elif "action_x" in acts:
            self.play_sfx("select")
            self._vk_set_text(self._vk_get_text()[:-1])
        elif "confirm" in acts:
            self.play_sfx("select")
            key = self.vk_rows[self.vk_row][self.vk_col]
            cur = self._vk_get_text()
            if key == "DONE":
                self.vk_active = False
            elif key == "DEL":
                self._vk_set_text(cur[:-1])
            elif key == "CLEAR":
                self._vk_set_text("")
            elif key == "SPACE":
                self._vk_set_text(cur + " ")
            else:
                self._vk_set_text(cur + key)
        return True

    def _draw_vk(self, surf: pygame.Surface) -> None:
        if not self.vk_active:
            return
        overlay = pygame.Surface((NATIVE_W, NATIVE_H), pygame.SRCALPHA)
        overlay.fill((6, 9, 16, 215))
        surf.blit(overlay, (0, 0))
        box = pygame.Rect(48, 86, 544, 320)
        pygame.draw.rect(surf, (18, 24, 38), box, border_radius=12)
        pygame.draw.rect(surf, (100, 175, 255), box, 2, border_radius=12)

        f_title = self.assets.font("Roboto-Regular.ttf", 15)
        f_key = self.assets.font("Roboto-Regular.ttf", 14)
        surf.blit(f_title.render(f"On-Screen Keyboard: {self._vk_get_text()}|", True, (255, 255, 255)), (68, 102))

        for r_idx, row in enumerate(self.vk_rows):
            y = 142 + r_idx * 48
            n = len(row)
            key_w = (504 - (n - 1) * 6) // n
            for c_idx, ch in enumerate(row):
                x = 68 + c_idx * (key_w + 6)
                r = pygame.Rect(x, y, key_w, 38)
                sel = (r_idx == self.vk_row and c_idx == self.vk_col)
                pygame.draw.rect(surf, (55, 105, 185) if sel else (30, 38, 56), r, border_radius=6)
                pygame.draw.rect(surf, (255, 225, 100) if sel else (68, 84, 114), r, 2 if sel else 1, border_radius=6)
                lbl = f_key.render(ch, True, (255, 255, 255))
                surf.blit(lbl, lbl.get_rect(center=r.center))

        hint = self.assets.font("Roboto-Regular.ttf", 12).render(
            "D-Pad: Move | Confirm: Type | X: Delete | Back: Close", True, (170, 185, 215)
        )
        surf.blit(hint, hint.get_rect(center=(NATIVE_W // 2, 390)))

    # -----------------------------------------------------------------------
    # CONTROLLER Setup Scene
    # -----------------------------------------------------------------------
    def _init_controller(self) -> None:
        self.ctrl_sel_idx = 0
        self.ctrl_listening = False
        self.btn_ctrl_close = AnimatedButton(self.assets.img("Close.png"), 10, 6)

    def enter_controller(self) -> None:
        self.play_sfx("next")
        self.scene = "CONTROLLER"
        self.ctrl.refresh_devices(announce=False)
        self.ctrl_listening = False
        self.ctrl_sel_idx = 0

    def update_controller(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        self.btn_ctrl_close.update(dt, mouse_pos)
        if self.ctrl_listening:
            for ev in events:
                if ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE:
                    self.ctrl_listening = False
                    return
                raw = self.ctrl.capture_raw_event(ev)
                if raw is not None:
                    act_key, act_label = CONTROLLER_ACTIONS[self.ctrl_sel_idx]
                    swapped_key = self.ctrl.set_binding(act_key, raw)
                    self.ctrl_listening = False
                    if swapped_key:
                        swapped_label = dict(CONTROLLER_ACTIONS).get(swapped_key, swapped_key)
                        self.set_status(f"Swapped {act_label} <-> {swapped_label} ({format_binding_label(raw)})", 3.0)
                    else:
                        self.set_status(f"Assigned {act_label} -> {format_binding_label(raw)}", 2.5)
                    return
            return

        acts = self.ctrl_actions
        if "back" in acts:
            self.enter_home()
            return
        if "dpad_down" in acts:
            self.ctrl_sel_idx = (self.ctrl_sel_idx + 1) % len(CONTROLLER_ACTIONS)
        elif "dpad_up" in acts:
            self.ctrl_sel_idx = (self.ctrl_sel_idx - 1) % len(CONTROLLER_ACTIONS)
        elif "confirm" in acts and self.ctrl.active_device():
            self.ctrl_listening = True
            return
        elif "action_y" in acts and self.ctrl.active_device():
            prof = detect_controller_profile(self.ctrl.active_name())
            self.ctrl.apply_preset(prof)
            self.set_status(f"Reset to {profile_display_name(prof)} defaults", 2.5)

        for ev in events:
            if self.btn_ctrl_close.handle_event(ev, mouse_pos):
                self.enter_home()
                return
            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.enter_home()
                    return
                elif ev.key == pygame.K_DOWN:
                    self.ctrl_sel_idx = (self.ctrl_sel_idx + 1) % len(CONTROLLER_ACTIONS)
                elif ev.key == pygame.K_UP:
                    self.ctrl_sel_idx = (self.ctrl_sel_idx - 1) % len(CONTROLLER_ACTIONS)
                elif ev.key == pygame.K_RETURN and self.ctrl.active_device():
                    self.ctrl_listening = True
                    return
            if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                if pygame.Rect(468, 72, 148, 28).collidepoint(mouse_pos) and self.ctrl.active_device():
                    prof = detect_controller_profile(self.ctrl.active_name())
                    self.ctrl.apply_preset(prof)
                    self.set_status(f"Reset to {profile_display_name(prof)} defaults", 2.5)
                    return
                for i in range(len(CONTROLLER_ACTIONS)):
                    col = i // 6
                    row = i % 6
                    rx = 24 + col * 302
                    ry = 114 + row * 50
                    if pygame.Rect(rx, ry, 290, 42).collidepoint(mouse_pos):
                        self.ctrl_sel_idx = i
                        if self.ctrl.active_device():
                            self.ctrl_listening = True
                        else:
                            self.set_status("Connect a controller via USB or Bluetooth first.", 2.5)
                        return

    def draw_controller(self, surf: pygame.Surface) -> None:
        surf.fill((8, 12, 22))
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 24)
        m_font = self.assets.font("Roboto-Regular.ttf", 14)
        s_font = self.assets.font("Roboto-Regular.ttf", 12)

        surf.blit(h_font.render("Controller Setup", True, (255, 255, 255)), (80, 14))
        dev_name = self.ctrl.active_name()[:36]
        prof_name = profile_display_name(self.ctrl.active_profile())
        status_txt = f"Detected: {dev_name}  [{prof_name}]" if self.ctrl.active_device() else "No controller detected - pair Bluetooth or plug USB"
        surf.blit(m_font.render(status_txt, True, (115, 225, 165) if self.ctrl.active_device() else (235, 165, 105)), (24, 52))

        rst_r = pygame.Rect(468, 72, 148, 28)
        pygame.draw.rect(surf, (42, 62, 102), rst_r, border_radius=6)
        pygame.draw.rect(surf, (110, 175, 255), rst_r, 1, border_radius=6)
        rst_lbl = s_font.render("Auto-Detect Defaults", True, (255, 255, 255))
        surf.blit(rst_lbl, rst_lbl.get_rect(center=rst_r.center))

        bindings = self.ctrl.get_bindings()
        for i, (act_key, act_label) in enumerate(CONTROLLER_ACTIONS):
            col = i // 6
            row = i % 6
            rx = 24 + col * 302
            ry = 114 + row * 50
            rect = pygame.Rect(rx, ry, 290, 42)
            sel = (i == self.ctrl_sel_idx)
            pygame.draw.rect(surf, (38, 56, 92) if sel else (20, 26, 40), rect, border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if sel else (54, 68, 96), rect, 2 if sel else 1, border_radius=8)
            surf.blit(s_font.render(act_label, True, (230, 238, 250)), (rx + 10, ry + 13))
            b_val = "PRESS INPUT..." if (sel and self.ctrl_listening) else format_binding_label(bindings.get(act_key))
            b_surf = s_font.render(b_val, True, (255, 225, 100) if (sel and self.ctrl_listening) else (130, 200, 255))
            surf.blit(b_surf, b_surf.get_rect(midright=(rx + 280, ry + 21)))

        footer = f"Last Input: {self.ctrl.last_raw_input}  |  Confirm: Assign  |  Y: Auto-Detect  |  B: Back"
        surf.blit(s_font.render(footer, True, (165, 180, 210)), (24, 446))
        self.btn_ctrl_close.draw(surf)

    # -----------------------------------------------------------------------
    # Main Loop
    # -----------------------------------------------------------------------
    # -----------------------------------------------------------------------
    # SETTINGS Scene (System Settings)
    # -----------------------------------------------------------------------
    def _auto_sleep_label(self) -> str:
        m = int(self.sys_settings.get("auto_sleep_min", 0) or 0)
        if m == 1:
            return "1 Minute"
        if m == 5:
            return "5 Minutes"
        if m == 15:
            return "15 Minutes"
        if m == 30:
            return "30 Minutes"
        return "Off"

    def _cycle_auto_sleep(self) -> None:
        order = [0, 1, 5, 15, 30]
        cur = int(self.sys_settings.get("auto_sleep_min", 0) or 0)
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else 15
        self.sys_settings["auto_sleep_min"] = nxt
        self._inactivity_sec = 0.0
        save_json(SYSTEM_SETTINGS_FILE, self.sys_settings)
        self.set_status(f"Auto-Sleep Timer: {self._auto_sleep_label()}", 2.0)

    def _is_user_input_event(self, ev: pygame.event.Event) -> bool:
        if ev.type in (
            pygame.KEYDOWN,
            pygame.KEYUP,
            pygame.MOUSEBUTTONDOWN,
            pygame.MOUSEBUTTONUP,
            pygame.MOUSEWHEEL,
            pygame.JOYBUTTONDOWN,
            pygame.JOYHATMOTION,
        ):
            return True
        if ev.type == pygame.MOUSEMOTION:
            rx, ry = getattr(ev, "rel", (0, 0))
            return abs(rx) > 0 or abs(ry) > 0
        if ev.type == pygame.JOYAXISMOTION:
            return abs(getattr(ev, "value", 0.0)) > 0.35
        return False

    def _draw_sleep_screen(self, surf: pygame.Surface) -> None:
        import math as _math
        w, h = surf.get_size()
        surf.fill((2, 3, 6))
        t = pygame.time.get_ticks() * 0.001
        cx = int(w * 0.5 + _math.sin(t * 0.17) * (w * 0.08))
        cy = int(h * 0.5 + _math.cos(t * 0.13) * (h * 0.06))
        t_font = self.assets.font("FOT-KokinEdo Std EB.otf", 34 if w >= 1000 else 22)
        s_font = self.assets.font("Roboto-Regular.ttf", 18 if w >= 1000 else 13)
        now_s = time.strftime("%I:%M %p").lstrip("0")
        c_surf = t_font.render(now_s, True, (118, 134, 162))
        lbl = s_font.render("Sleep Mode  |  Press any button or move mouse to wake", True, (76, 88, 112))
        self._blit_text_centered(surf, c_surf, (cx, cy - (18 if w >= 1000 else 12)))
        self._blit_text_centered(surf, lbl, (cx, cy + (22 if w >= 1000 else 16)))


    # -----------------------------------------------------------------------
    # DATA MANAGEMENT Scene
    # -----------------------------------------------------------------------
    def enter_data_mgmt(self) -> None:
        self.play_sfx("next")
        self.scene = "DATA"
        self.btn_data_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self.data_focus_idx = 0
        self.data_close_focused = False
        self.data_scroll = 0
        self.data_reset_confirm = False
        self.data_reset_btn_idx = 0
        self.data_reset_focused = False

    def _perform_factory_reset(self) -> None:
        # Erase local account data, installed games, and saves ONLY.
        # Preserves server-side account, themes, system_settings.json, controller_config.json,
        # server_link.json, hub_links.json, data/hub_sites.json, update_state.json, and assets/.
        for _fp in (
            ACCOUNT_FILE,
            ACCOUNTS_DB_FILE,
            FRIENDS_FILE,
            SAVES_FILE,
            STORE_STRUCT_FILE,
            OWNED_GAMES_FILE,
            SOCIAL_CONTEXT_FILE,
            LOBBY_INVITES_FILE,
        ):
            try:
                if _fp.exists():
                    _fp.unlink()
            except Exception:
                pass
        try:
            save_json(INSTALLED_GAMES_FILE, [])
        except Exception:
            pass
        for _dp in (GAMES_DIR, HUB_SAVES_DIR):
            try:
                if _dp.exists():
                    shutil.rmtree(_dp, ignore_errors=True)
                _dp.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
        try:
            if CUSTOM_AVATAR_DIR.exists():
                for _av in list(CUSTOM_AVATAR_DIR.iterdir()):
                    if _av.is_file() and ("avatar" in _av.name.lower() or "pfp" in _av.name.lower()):
                        _av.unlink()
        except Exception:
            pass
        self.account = {}
        self.installed_games = []
        self.friends_list = []
        self.owned_game_ids = set()
        self.saves = {}
        self.store_struct = {}
        self.home_selected_idx = 0
        self.data_reset_confirm = False
        self.data_reset_btn_idx = 0
        self.data_focus_idx = 0
        self.data_scroll = 0
        self.play_sfx("cancel")
        self.set_status("Factory reset complete — themes & online settings kept.", 4.5)
        try:
            self.enter_account()
        except Exception:
            self.scene = "ACCOUNT"

    def _delete_installed_game(self, gid: str) -> None:
        installed = load_json(INSTALLED_GAMES_FILE, [])
        target = next((g for g in installed if str(g.get("id", "")) == str(gid)), None)
        title = str(target.get("title", gid)) if target else str(gid)
        new_list = [g for g in installed if str(g.get("id", "")) != str(gid)]
        save_json(INSTALLED_GAMES_FILE, new_list)
        self.installed_games = new_list
        if target and target.get("exe_path"):
            try:
                _p = Path(str(target["exe_path"])).parent
                if _p.exists() and GAMES_DIR in _p.parents:
                    shutil.rmtree(_p, ignore_errors=True)
            except Exception:
                pass
        self.data_focus_idx = max(0, min(self.data_focus_idx, max(0, len(new_list) - 1)))
        self.play_sfx("cancel")
        self.set_status(f"Removed {title} (still owned - re-download anytime in Shop)", 3.5) if str(gid) in self.owned_game_ids else self.set_status(f"Removed {title} from Home", 2.5)

    def update_data_mgmt(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        self.btn_data_close.update(dt, mouse_pos, ctrl_hover=bool(self.data_close_focused))
        if getattr(self, "data_reset_confirm", False):
            box = pygame.Rect(NATIVE_W // 2 - 220, NATIVE_H // 2 - 90, 440, 180)
            c_btn = pygame.Rect(box.centerx - 168, box.bottom - 50, 152, 34)
            r_btn = pygame.Rect(box.centerx + 16, box.bottom - 50, 152, 34)
            for ev in events:
                if ev.type == pygame.MOUSEMOTION:
                    if c_btn.collidepoint(mouse_pos):
                        self.data_reset_btn_idx = 0
                    elif r_btn.collidepoint(mouse_pos):
                        self.data_reset_btn_idx = 1
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if c_btn.collidepoint(mouse_pos):
                        self.data_reset_confirm = False
                        self.play_sfx("prev")
                        return
                    if r_btn.collidepoint(mouse_pos):
                        self._perform_factory_reset()
                        return
                elif ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        self.data_reset_confirm = False
                        self.play_sfx("prev")
                        return
                    elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_TAB):
                        self.data_reset_btn_idx = 1 - self.data_reset_btn_idx
                        self.play_sfx("select")
                    elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if self.data_reset_btn_idx == 1:
                            self._perform_factory_reset()
                        else:
                            self.data_reset_confirm = False
                            self.play_sfx("prev")
                        return
            acts = self.ctrl_actions
            if "back" in acts:
                self.data_reset_confirm = False
                self.play_sfx("prev")
            elif "dpad_left" in acts or "dpad_right" in acts:
                self.data_reset_btn_idx = 1 - self.data_reset_btn_idx
                self.play_sfx("select")
            elif "confirm" in acts:
                if self.data_reset_btn_idx == 1:
                    self._perform_factory_reset()
                else:
                    self.data_reset_confirm = False
                    self.play_sfx("prev")
            return

        games = list(getattr(self, "installed_games", []) or [])
        n = len(games)
        rst_r = pygame.Rect(NATIVE_W // 2 - 95, NATIVE_H - 46, 190, 32)
        for ev in events:
            if self.btn_data_close.handle_event(ev, mouse_pos):
                self.enter_settings()
                return
            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.enter_settings()
                    return
                elif ev.key == pygame.K_f:
                    self.data_reset_confirm = True
                    self.data_reset_btn_idx = 0
                    self.play_sfx("select")
                    return
                elif ev.key == pygame.K_UP:
                    if self.data_reset_focused:
                        self.data_reset_focused = False
                        if n > 0:
                            self.data_focus_idx = n - 1
                        else:
                            self.data_close_focused = True
                    elif n == 0 or (not self.data_close_focused and self.data_focus_idx == 0):
                        self.data_close_focused = True
                    elif not self.data_close_focused:
                        self.data_focus_idx = max(0, self.data_focus_idx - 1)
                elif ev.key == pygame.K_DOWN:
                    if self.data_close_focused:
                        self.data_close_focused = False
                        if n > 0:
                            self.data_focus_idx = 0
                        else:
                            self.data_reset_focused = True
                    elif not self.data_reset_focused and (n == 0 or self.data_focus_idx >= n - 1):
                        self.data_reset_focused = True
                    elif not self.data_reset_focused and n > 0:
                        self.data_focus_idx = min(n - 1, self.data_focus_idx + 1)
                elif ev.key in (pygame.K_RETURN, pygame.K_SPACE, pygame.K_DELETE):
                    if self.data_reset_focused:
                        self.data_reset_confirm = True
                        self.data_reset_btn_idx = 0
                        self.play_sfx("select")
                        return
                    if self.data_close_focused or n == 0:
                        self.enter_settings()
                        return
                    self._delete_installed_game(str(games[self.data_focus_idx].get("id", "")))
                    return
            elif ev.type == pygame.MOUSEWHEEL and n > 5:
                self.data_scroll = max(0, min(max(0, n - 5), self.data_scroll - ev.y))
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                if rst_r.collidepoint(mouse_pos):
                    self.data_reset_focused = True
                    self.data_reset_confirm = True
                    self.data_reset_btn_idx = 0
                    self.play_sfx("select")
                    return
                vis = games[self.data_scroll:self.data_scroll + 5]
                for i, g in enumerate(vis):
                    row_r = pygame.Rect(64, 108 + i * 54, 512, 46)
                    del_r = pygame.Rect(row_r.right - 92, row_r.y + 8, 80, 30)
                    if del_r.collidepoint(mouse_pos):
                        self._delete_installed_game(str(g.get("id", "")))
                        return
                    if row_r.collidepoint(mouse_pos):
                        self.data_close_focused = False
                        self.data_reset_focused = False
                        self.data_focus_idx = self.data_scroll + i

        acts = self.ctrl_actions
        if "back" in acts:
            self.enter_settings()
            return
        if self.data_close_focused:
            if "dpad_down" in acts:
                self.data_close_focused = False
                if n > 0:
                    self.data_focus_idx = 0
                else:
                    self.data_reset_focused = True
            elif "confirm" in acts:
                self.enter_settings()
        elif self.data_reset_focused:
            if "dpad_up" in acts:
                self.data_reset_focused = False
                if n > 0:
                    self.data_focus_idx = n - 1
                else:
                    self.data_close_focused = True
            elif "confirm" in acts:
                self.data_reset_confirm = True
                self.data_reset_btn_idx = 0
                self.play_sfx("select")
        else:
            if "dpad_up" in acts:
                if n == 0 or self.data_focus_idx == 0:
                    self.data_close_focused = True
                else:
                    self.data_focus_idx -= 1
            elif "dpad_down" in acts:
                if n == 0 or self.data_focus_idx >= n - 1:
                    self.data_reset_focused = True
                else:
                    self.data_focus_idx = min(n - 1, self.data_focus_idx + 1)
            elif "confirm" in acts and n > 0:
                self._delete_installed_game(str(games[self.data_focus_idx].get("id", "")))
        if n > 5:
            if self.data_focus_idx < self.data_scroll:
                self.data_scroll = self.data_focus_idx
            elif self.data_focus_idx >= self.data_scroll + 5:
                self.data_scroll = self.data_focus_idx - (5 - 1)
        else:
            self.data_scroll = 0

    def draw_data_mgmt(self, surf: pygame.Surface) -> None:
        bg_col, card_col, sel_col, brd_col = self._theme_colors()
        self._draw_theme_bg(surf)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        b_font = self.assets.font("Roboto-Regular.ttf", 14)
        s_font = self.assets.font("Roboto-Regular.ttf", 11)
        self._blit_text_centered(surf, h_font.render("Data Management", True, (255, 255, 255)), (NATIVE_W // 2, 46))
        self._blit_text_centered(surf, s_font.render("Manage installed games on Home (select Delete to remove)", True, (190, 208, 234)), (NATIVE_W // 2, 76))

        games = list(getattr(self, "installed_games", []) or [])
        if not games:
            empty_r = pygame.Rect(110, 160, 420, 100)
            self._draw_themed_card(surf, empty_r, card_col, brd_col, 1, 10, is_foc=False)
            self._blit_text_centered(surf, b_font.render("No games installed yet", True, (220, 232, 248)), (empty_r.centerx, empty_r.centery - 10))
            self._blit_text_centered(surf, s_font.render("Download games from the Shop to manage them here.", True, (165, 184, 214)), (empty_r.centerx, empty_r.centery + 14))
        else:
            vis = games[self.data_scroll:self.data_scroll + 5]
            for i, g in enumerate(vis):
                gi = self.data_scroll + i
                row_r = pygame.Rect(64, 108 + i * 54, 512, 46)
                is_sel = (not self.data_close_focused) and (self.data_focus_idx == gi)
                self._draw_themed_card(surf, row_r, sel_col if is_sel else card_col, brd_col, 2 if is_sel else 1, 8, is_foc=is_sel)
                title = str(g.get("title", "Game"))[:30]
                kind = "Web Game" if g.get("is_web") else "Local App"
                surf.blit(b_font.render(title, True, (250, 252, 255)), (row_r.x + 14, row_r.y + 6))
                surf.blit(s_font.render(kind, True, (170, 198, 232)), (row_r.x + 14, row_r.y + 26))
                del_r = pygame.Rect(row_r.right - 92, row_r.y + 8, 80, 30)
                pygame.draw.rect(surf, (186, 46, 56), del_r, border_radius=6)
                pygame.draw.rect(surf, (255, 225, 100) if is_sel else (246, 138, 146), del_r, 2 if is_sel else 1, border_radius=6)
                self._blit_text_centered(surf, s_font.render("Delete", True, (255, 255, 255)), del_r.center)

        rst_r = pygame.Rect(NATIVE_W // 2 - 95, NATIVE_H - 46, 190, 32)
        _rfoc = getattr(self, "data_reset_focused", False) or rst_r.collidepoint(self._last_mouse_pos)
        pygame.draw.rect(surf, (158, 34, 46) if _rfoc else (120, 28, 38), rst_r, border_radius=8)
        pygame.draw.rect(surf, (255, 225, 100) if _rfoc else (238, 128, 138), rst_r, 2 if _rfoc else 1, border_radius=8)
        self._blit_text_centered(surf, s_font.render("Factory Reset (F)", True, (255, 255, 255)), rst_r.center)

        if getattr(self, "data_reset_confirm", False):
            ov = pygame.Surface((NATIVE_W, NATIVE_H), pygame.SRCALPHA)
            ov.fill((0, 0, 0, 175))
            surf.blit(ov, (0, 0))
            box = pygame.Rect(NATIVE_W // 2 - 220, NATIVE_H // 2 - 90, 440, 180)
            self._draw_themed_card(surf, box, (34, 20, 26), (242, 118, 128), 2, 10, is_foc=True)
            self._blit_text_centered(surf, h_font.render("Factory Reset?", True, (255, 196, 196)), (box.centerx, box.y + 30))
            self._blit_text_centered(surf, s_font.render("Erases local account, all installed games & all saves.", True, (240, 236, 240)), (box.centerx, box.y + 68))
            self._blit_text_centered(surf, s_font.render("Keeps server account, themes, online & controller config.", True, (186, 218, 196)), (box.centerx, box.y + 92))
            c_btn = pygame.Rect(box.centerx - 168, box.bottom - 50, 152, 34)
            r_btn = pygame.Rect(box.centerx + 16, box.bottom - 50, 152, 34)
            c_foc = getattr(self, "data_reset_btn_idx", 0) == 0
            r_foc = not c_foc
            self._draw_themed_card(surf, c_btn, sel_col if c_foc else card_col, (255, 225, 100) if c_foc else brd_col, 2 if c_foc else 1, 8, is_foc=c_foc)
            self._blit_text_centered(surf, s_font.render("Cancel", True, (255, 255, 255)), c_btn.center)
            pygame.draw.rect(surf, (192, 42, 54) if r_foc else (136, 30, 40), r_btn, border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if r_foc else (246, 138, 146), r_btn, 2 if r_foc else 1, border_radius=8)
            self._blit_text_centered(surf, s_font.render("Reset Console", True, (255, 255, 255)), r_btn.center)

        self.btn_data_close.draw(surf)
        if self.ctrl.active_device() and self.data_close_focused:
            pygame.draw.rect(surf, (255, 225, 100), self.btn_data_close.rect.inflate(6, 6), 2, border_radius=8)

    def enter_settings(self) -> None:
        prev_s = getattr(self, "scene", "")
        self.play_sfx("prev" if prev_s in ("DATA", "THEME", "CONTROLLER", "UPDATES", "BLUETOOTH") else "next")
        self.scene = "SETTINGS"
        self.btn_set_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self.set_focus_idx = 0  # 0..6 rows
        self.set_close_focused = False

    def _activate_setting_row(self, idx: int) -> None:
        if idx == 0:
            self.enter_theme()
        elif idx == 1:
            cur = not bool(self.sys_settings.get("fast_anim", False))
            self.sys_settings["fast_anim"] = cur
            save_json(SYSTEM_SETTINGS_FILE, self.sys_settings)
            self.set_status(f"Menu Animations: {'Fast' if cur else 'Smooth'}", 2.0)
        elif idx == 2:
            self._cycle_auto_sleep()
        elif idx == 3:
            self.enter_bluetooth()
        elif idx == 4:
            self.enter_data_mgmt()
        elif idx == 5:
            self.enter_controller()
        elif idx == 6:
            self.enter_account()
        elif idx == 7:
            self.enter_updates()

    def update_settings(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        self.btn_set_close.update(dt, mouse_pos, ctrl_hover=bool(self.ctrl.active_device() and self.set_close_focused))
        for ev in events:
            if self.btn_set_close.handle_event(ev, mouse_pos):
                self.enter_home()
                return
            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.enter_home()
                    return
                elif ev.key == pygame.K_UP:
                    if not self.set_close_focused and self.set_focus_idx == 0:
                        self.set_close_focused = True
                    elif not self.set_close_focused:
                        self.set_focus_idx = max(0, self.set_focus_idx - 1)
                elif ev.key == pygame.K_DOWN:
                    if self.set_close_focused:
                        self.set_close_focused = False
                        self.set_focus_idx = 0
                    else:
                        self.set_focus_idx = min(7, self.set_focus_idx + 1)
                elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT) and not self.set_close_focused and self.set_focus_idx in (1, 2):
                    self._activate_setting_row(self.set_focus_idx)
                    return
                elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                    if self.set_close_focused:
                        self.enter_home()
                        return
                    self._activate_setting_row(self.set_focus_idx)
                    return
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                for i in range(8):
                    row_r = pygame.Rect(110, 104 + i * 40, 420, 34)
                    if row_r.collidepoint(mouse_pos):
                        self.set_close_focused = False
                        self.set_focus_idx = i
                        self._activate_setting_row(i)
                        return

        acts = self.ctrl_actions
        if "back" in acts:
            if self.set_close_focused:
                self.enter_home()
            else:
                self.set_close_focused = True
            return
        if self.set_close_focused:
            if "dpad_down" in acts:
                self.set_close_focused = False
                self.set_focus_idx = 0
            elif "confirm" in acts:
                self.enter_home()
                return
        else:
            if "dpad_up" in acts:
                if self.set_focus_idx == 0:
                    self.set_close_focused = True
                else:
                    self.set_focus_idx -= 1
            elif "dpad_down" in acts:
                self.set_focus_idx = min(7, self.set_focus_idx + 1)
            elif ("dpad_left" in acts or "dpad_right" in acts) and self.set_focus_idx in (1, 2):
                self._activate_setting_row(self.set_focus_idx)
                return
            elif "confirm" in acts:
                self._activate_setting_row(self.set_focus_idx)
                return

    def draw_settings(self, surf: pygame.Surface) -> None:
        bg_col, card_col, sel_col, brd_col = self._theme_colors()
        self._draw_theme_bg(surf)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        b_font = self.assets.font("Roboto-Regular.ttf", 14)
        s_font = self.assets.font("Roboto-Regular.ttf", 11)

        surf.blit(self.assets.img("SettingsButton.png"), (NATIVE_W // 2 - 30, 14))
        t_surf = h_font.render("System Settings", True, (255, 255, 255))
        self._blit_text_centered(surf, t_surf, (NATIVE_W // 2, 88))

        rows = [
            ("System Theme", f"{ { 'classic': 'Classic', 'dark': 'Darker', 'bright': 'Brighter', 'sleek': 'Sleek', 'stylish': 'Stylish', 'emptiness': 'Emptiness', 'sunset': 'Sunset', 'mint': 'Mint', 'arcade': 'Arcade', 'dark_silver': 'Dark Silver', 'water': 'Water', 'digital': 'Digital', 'lime_pulse': 'Lime Pulse', 'bubblegum': 'Bubblegum', 'sunbeam': 'Sunbeam', 'lavender': 'Lavender', 'peach_sorbet': 'Peach Sorbet', 'sky_pop': 'Sky Pop', 'forteresso': 'Forteresso de Beh', 'ungaland': 'Ungaland' }.get(self.sys_settings.get('theme', 'classic'), 'Classic') } ->"),
            ("Menu Animations", "Fast" if self.sys_settings.get("fast_anim") else "Smooth"),
            ("Auto-Sleep Timer", self._auto_sleep_label()),
            ("Wireless Communications", "Wi-Fi & BT ->"),
            ("Data Management", "Manage ->"),
            ("Controller Setup", "Configure ->"),
            ("Account Settings", "Manage ->"),
            ("System Updates", f"v{APP_VERSION} ->"),
        ]
        for i, (label, val) in enumerate(rows):
            ry = 104 + i * 40
            r = pygame.Rect(110, ry, 420, 34)
            is_sel = (not self.set_close_focused) and (self.set_focus_idx == i)
            self._draw_themed_card(surf, r, sel_col if is_sel else card_col, brd_col, 2 if is_sel else 1, 8, is_foc=is_sel)
            l_surf = b_font.render(label, True, (245, 248, 255))
            v_col = (150, 225, 255) if i in (1, 2) else ((130, 245, 175) if i == 7 else (220, 232, 255))
            v_surf = b_font.render(val, True, v_col)
            surf.blit(l_surf, l_surf.get_rect(midleft=(r.x + 16, r.centery)))
            surf.blit(v_surf, v_surf.get_rect(midright=(r.right - 16, r.centery)))

        _cd = self.ctrl.active_device()
        ctrl_name = _cd.get_name() if _cd is not None else "None detected"
        foot = s_font.render(f"FlipX v{APP_VERSION}   |   Controller: {ctrl_name}", True, (155, 175, 205))
        self._blit_text_centered(surf, foot, (NATIVE_W // 2, 444))

        self.btn_set_close.draw(surf)
        if self.ctrl.active_device() and self.set_close_focused:
            pygame.draw.rect(surf, (255, 225, 100), self.btn_set_close.rect.inflate(6, 6), 2, border_radius=8)





    # -----------------------------------------------------------------------
    # RISE OF LYRIC Non-Blocking Update Check & Download Prompt
    # -----------------------------------------------------------------------
    def _enter_rol_update_check(self, game: dict[str, Any]) -> None:
        self._rol_game = game
        self._rol_prev_scene = self.scene
        self._rol_phase = "checking"  # checking | prompt | downloading | extracting | error
        self._rol_info = {}
        self._rol_done = 0
        self._rol_total = 0
        self._rol_err = ""
        self._rol_btn_idx = 0
        self._rol_anim_t = 0.0
        if getattr(self, "_rol_phase", "") in ("downloading", "extracting") and getattr(self, "_rol_bg_active", False):
            self._rol_bg_active = False
            self._rol_game = game
            self._rol_prev_scene = getattr(self, "scene", "HOME") if getattr(self, "scene", "HOME") != "ROL_UPDATE" else "HOME"
            self.scene = "ROL_UPDATE"
            return
        self._rol_bg_active = False
        self._rol_pending_launch = None
        self.scene = "ROL_UPDATE"

        def _worker() -> None:
            info = _check_rol_update()
            self._rol_info = info
            if info.get("checked_ok") and not info.get("needs_update") and info.get("existing_sh"):
                self._rol_pending_launch = info["existing_sh"]
                self._rol_phase = "done_launch"
            elif (not info.get("checked_ok")) and info.get("existing_sh"):
                self._rol_pending_launch = info["existing_sh"]
                self._rol_phase = "done_launch_offline"
            elif info.get("checked_ok") and info.get("needs_update"):
                self._rol_btn_idx = 0
                self._rol_phase = "prompt"
            else:
                self._rol_err = str(info.get("error") or "Could not reach riseoflyric.com")
                self._rol_btn_idx = 0
                self._rol_phase = "error"

        threading.Thread(target=_worker, daemon=True).start()

    def _start_rol_download(self) -> None:
        if self._rol_phase in ("downloading", "extracting"):
            return
        self._rol_phase = "downloading"
        self._rol_done = 0
        self._rol_total = int(self._rol_info.get("remote_len", 0) or 0)
        if not hasattr(self, "active_game_downloads"):
            self.active_game_downloads = {}
        self.active_game_downloads["rise_of_lyric"] = {"progress": 0.0, "done": 0, "total": self._rol_total, "phase": "downloading", "title": "Rise of Lyric"}
        info_snap = dict(self._rol_info)

        def _prog(done: int, total: int, phase: str) -> None:
            self._rol_done = done
            self._rol_total = total
            if phase == "extracting":
                self._rol_phase = "extracting"
            if hasattr(self, "active_game_downloads"):
                _pct = (done / float(total)) if total > 0 else 0.0
                self.active_game_downloads["rise_of_lyric"] = {"progress": max(0.0, min(1.0, _pct)), "done": done, "total": total, "phase": phase, "title": "Rise of Lyric"}

        def _worker() -> None:
            play_sh, err = _download_and_extract_rol(progress_cb=_prog, expected_meta=info_snap)
            if hasattr(self, "active_game_downloads"):
                self.active_game_downloads.pop("rise_of_lyric", None)
            if play_sh is not None:
                self._rol_pending_launch = str(play_sh)
                if getattr(self, "_rol_bg_active", False):
                    self._rol_bg_active = False
                    self._rol_phase = "idle"
                    try:
                        g = getattr(self, "_rol_game", None)
                        if isinstance(g, dict):
                            g["exe_path"] = str(play_sh)
                            g["source"] = "rol_archive"
                            g["archive_url"] = ROL_ARCHIVE_URL
                            save_json(INSTALLED_GAMES_FILE, self.installed_games)
                    except Exception:
                        pass
                    self.play_sfx("press")
                    self.set_status("Rise of Lyric update finished! Ready to play.", 5.0)
                else:
                    self._rol_phase = "done_launch"
            else:
                self._rol_err = err or "Download failed."
                self._rol_btn_idx = 0
                if getattr(self, "_rol_bg_active", False):
                    self._rol_bg_active = False
                    self._rol_phase = "idle"
                    self.set_status(f"RoL background update failed: {self._rol_err[:36]}", 4.5)
                else:
                    self._rol_phase = "error"

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_rol_launch(self, play_sh_str: str | None, fallback_web: bool = False) -> None:
        game = self._rol_game
        self.scene = getattr(self, "_rol_prev_scene", "HOME") or "HOME"
        if game is None:
            return
        if not fallback_web and play_sh_str and Path(play_sh_str).is_file():
            rol_sh = Path(play_sh_str)
            slug = _slugify(game.get("title", "Rise of Lyric"))
            save_state = self._get_game_save_state(game.get("title", ""))
            sel_slot = int(save_state.get("selected", 1))
            uid = int(self.account.get("uniqueID", 0))
            game["exe_path"] = str(rol_sh)
            game["source"] = "rol_archive"
            game["archive_url"] = ROL_ARCHIVE_URL
            save_json(INSTALLED_GAMES_FILE, self.installed_games)
            bash_exe = _find_bash_executable()
            if bash_exe:
                env = os.environ.copy()
                env["FLIPX_SAVE_FILE"] = str(ensure_save_file_json(game.get("title", "Rise of Lyric"), slug, uid, sel_slot, storage_type="native"))
                env["STATIONX_SAVE_FILE"] = env["FLIPX_SAVE_FILE"]
                env["XINIT_SAVE_FILE"] = env["FLIPX_SAVE_FILE"]
                env["XINIT_SAVE_SLOT"] = str(sel_slot)
                env["XINIT_ACCOUNT_ID"] = str(uid)
                try:
                    _rol_log_dir = BASE_DIR / "logs"
                    _rol_log_dir.mkdir(parents=True, exist_ok=True)
                    _rol_log = (_rol_log_dir / "rol_play.log").open("a", encoding="utf-8")
                    self._fade_out_for_launch(game.get("title", "Rise of Lyric"))
                    self.launched_proc = subprocess.Popen([bash_exe, str(rol_sh)], cwd=str(rol_sh.parent), env=env, stdout=_rol_log, stderr=_rol_log)
                    self.launched_game_idx = self.home_selected_idx
                    self.launch_start_ts = time.time()
                    self.launch_detect_timer = 0.0
                    self.set_status("Launching Rise of Lyric (play.sh)...", 4.0)
                    return
                except OSError as exc:
                    self.set_status(f"play.sh failed ({exc}); opening web fallback.", 3.5)
            else:
                self.set_status("Synced! Install Git Bash for play.sh; opening web version.", 4.0)
        # Fallback to web launch skipping ROL check
        self._rol_skip_once = True
        self._launch_game(game)

    def update_rol_update(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        self._rol_anim_t = getattr(self, "_rol_anim_t", 0.0) + dt
        phase = getattr(self, "_rol_phase", "checking")
        if phase == "done_launch":
            self._finish_rol_launch(self._rol_pending_launch, fallback_web=False)
            return
        if phase == "done_launch_offline":
            self.set_status("Offline — launching local Rise of Lyric.", 3.0)
            self._finish_rol_launch(self._rol_pending_launch, fallback_web=False)
            return
        if phase not in ("prompt", "error"):
            bg_r = pygame.Rect((NATIVE_W - 460) // 2 + 135, (NATIVE_H - 216) // 2 + 168, 190, 32)
            for ev in events:
                if ev.type == pygame.KEYDOWN and ev.key in (pygame.K_ESCAPE, pygame.K_RETURN, pygame.K_SPACE):
                    if phase in ("downloading", "extracting"):
                        self._rol_bg_active = True
                        self.set_status("Rise of Lyric updating in background...", 3.0)
                    self.scene = getattr(self, "_rol_prev_scene", "HOME") or "HOME"
                    return
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1 and phase in ("downloading", "extracting") and bg_r.collidepoint(mouse_pos):
                    self._rol_bg_active = True
                    self.set_status("Rise of Lyric updating in background...", 3.0)
                    self.scene = getattr(self, "_rol_prev_scene", "HOME") or "HOME"
                    return
            if phase in ("downloading", "extracting") and any(a in self.ctrl_actions for a in ("back", "confirm")):
                self._rol_bg_active = True
                self.set_status("Rise of Lyric updating in background...", 3.0)
                self.scene = getattr(self, "_rol_prev_scene", "HOME") or "HOME"
                return
            return

        has_local = bool(self._rol_info.get("existing_sh"))
        box = pygame.Rect((NATIVE_W - 460) // 2, (NATIVE_H - 216) // 2, 460, 216)
        total_bw = 185 * 2 + 18
        b1 = pygame.Rect(box.centerx - total_bw // 2, box.bottom - 34 - 18, 185, 34)
        b2 = pygame.Rect(b1.right + 18, b1.y, 185, 34)

        def _act(idx: int) -> None:
            if phase == "prompt":
                if idx == 0:
                    self._start_rol_download()
                elif has_local:
                    self._finish_rol_launch(str(self._rol_info.get("existing_sh")), fallback_web=False)
                else:
                    self.scene = getattr(self, "_rol_prev_scene", "HOME") or "HOME"
            else:
                if idx == 0:
                    self._enter_rol_update_check(self._rol_game)
                else:
                    self._finish_rol_launch(None, fallback_web=True)

        for ev in events:
            if ev.type == pygame.MOUSEMOTION:
                if b1.collidepoint(mouse_pos):
                    self._rol_btn_idx = 0
                elif b2.collidepoint(mouse_pos):
                    self._rol_btn_idx = 1
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                if b1.collidepoint(mouse_pos):
                    _act(0)
                    return
                if b2.collidepoint(mouse_pos):
                    _act(1)
                    return
            elif ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.scene = getattr(self, "_rol_prev_scene", "HOME") or "HOME"
                    return
                elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT):
                    self._rol_btn_idx = 1 - self._rol_btn_idx
                elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                    _act(self._rol_btn_idx)
                    return

        acts = self.ctrl_actions
        if "back" in acts:
            self.scene = getattr(self, "_rol_prev_scene", "HOME") or "HOME"
            return
        if "dpad_left" in acts or "dpad_right" in acts:
            self._rol_btn_idx = 1 - self._rol_btn_idx
        elif "confirm" in acts:
            _act(self._rol_btn_idx)

    def draw_rol_update(self, surf: pygame.Surface) -> None:
        bg_col, card_col, sel_col, brd_col = self._theme_colors()
        self._draw_theme_bg(surf)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 20)
        b_font = self.assets.font("Roboto-Regular.ttf", 13)
        s_font = self.assets.font("Roboto-Regular.ttf", 11)

        box = pygame.Rect((NATIVE_W - 460) // 2, (NATIVE_H - 216) // 2, 460, 216)
        self._draw_themed_card(surf, box, card_col, brd_col, 2, 10, is_foc=True)

        phase = getattr(self, "_rol_phase", "checking")
        has_local = bool(self._rol_info.get("existing_sh"))
        dots = "." * (int(self._rol_anim_t * 3.0) % 4)

        if phase == "checking":
            self._blit_text_centered(surf, h_font.render("Rise of Lyric", True, (255, 255, 255)), (box.centerx, box.y + 48))
            self._blit_text_centered(surf, b_font.render(f"Checking for updates{dots}", True, (215, 232, 255)), (box.centerx, box.centery + 4))
            self._blit_text_centered(surf, s_font.render("riseoflyric.com/downloads/rol.tar.gz", True, (155, 180, 212)), (box.centerx, box.bottom - 32))
        elif phase == "prompt":
            title = "Update Available!" if has_local else "Download Rise of Lyric"
            sz = int(self._rol_info.get("remote_len", 0) or 0)
            sz_txt = f"  ({sz / 1048576:.1f} MB)" if sz > 0 else ""
            sub = f"A newer build of Rise of Lyric is ready{sz_txt}." if has_local else f"Ready to download and extract{sz_txt}."
            self._blit_text_centered(surf, h_font.render(title, True, (255, 232, 128)), (box.centerx, box.y + 42))
            self._blit_text_centered(surf, b_font.render(sub, True, (228, 238, 255)), (box.centerx, box.y + 88))
            self._blit_text_centered(surf, s_font.render("Download & install now before launching?", True, (175, 198, 228)), (box.centerx, box.y + 118))
            total_bw = 185 * 2 + 18
            b1 = pygame.Rect(box.centerx - total_bw // 2, box.bottom - 34 - 18, 185, 34)
            b2 = pygame.Rect(b1.right + 18, b1.y, 185, 34)
            self._draw_themed_card(surf, b1, (44, 126, 72) if self._rol_btn_idx == 0 else card_col, (128, 245, 165) if self._rol_btn_idx == 0 else brd_col, 2, 8, is_foc=(self._rol_btn_idx == 0))
            self._blit_text_centered(surf, s_font.render("Download & Install", True, (255, 255, 255)), b1.center)
            self._draw_themed_card(surf, b2, sel_col if self._rol_btn_idx == 1 else card_col, brd_col, 2 if self._rol_btn_idx == 1 else 1, 8, is_foc=(self._rol_btn_idx == 1))
            self._blit_text_centered(surf, s_font.render("Play Current" if has_local else "Cancel", True, (240, 245, 255)), b2.center)
        elif phase in ("downloading", "extracting"):
            label = f"Downloading Update{dots}" if phase == "downloading" else f"Extracting Archive{dots}"
            self._blit_text_centered(surf, h_font.render(label, True, (255, 255, 255)), (box.centerx, box.y + 44))
            bar_w = box.w - 64
            bar_r = pygame.Rect(box.centerx - bar_w // 2, box.centery - 6, bar_w, 18)
            pygame.draw.rect(surf, (18, 24, 38), bar_r, border_radius=9)
            pct = (self._rol_done / float(self._rol_total)) if self._rol_total > 0 else 0.0
            pct = max(0.0, min(1.0, pct))
            fill_w = int(bar_r.w * (1.0 if phase == "extracting" else pct))
            if fill_w > 0:
                pygame.draw.rect(surf, (88, 224, 148), pygame.Rect(bar_r.x, bar_r.y, fill_w, bar_r.h), border_radius=9)
            pygame.draw.rect(surf, brd_col, bar_r, 1, border_radius=9)
            if phase == "downloading" and self._rol_total > 0:
                ptxt = f"{self._rol_done / 1048576:.1f} / {self._rol_total / 1048576:.1f} MB  ({int(pct * 100)}%)"
            elif phase == "downloading":
                ptxt = f"{self._rol_done / 1048576:.1f} MB downloaded"
            else:
                ptxt = "Installing files and preparing play.sh..."
            self._blit_text_centered(surf, s_font.render(ptxt, True, (215, 232, 255)), (box.centerx, bar_r.bottom + 20))
            bg_r = pygame.Rect(box.x + 135, box.y + 168, 190, 32)
            self._draw_themed_card(surf, bg_r, sel_col, brd_col, 2, 8, is_foc=True)
            self._blit_text_centered(surf, s_font.render("Run in Background", True, (255, 255, 255)), bg_r.center)
        else:
            self._blit_text_centered(surf, h_font.render("Update Check Failed", True, (255, 148, 148)), (box.centerx, box.y + 42))
            err_s = str(self._rol_err or "Network error")
            if len(err_s) > 48:
                err_s = err_s[:45] + "..."
            self._blit_text_centered(surf, s_font.render(err_s, True, (228, 208, 208)), (box.centerx, box.centery - 4))
            total_bw = 185 * 2 + 18
            b1 = pygame.Rect(box.centerx - total_bw // 2, box.bottom - 34 - 18, 185, 34)
            b2 = pygame.Rect(b1.right + 18, b1.y, 185, 34)
            self._draw_themed_card(surf, b1, sel_col if self._rol_btn_idx == 0 else card_col, brd_col, 2 if self._rol_btn_idx == 0 else 1, 8, is_foc=(self._rol_btn_idx == 0))
            self._blit_text_centered(surf, s_font.render("Retry", True, (255, 255, 255)), b1.center)
            self._draw_themed_card(surf, b2, sel_col if self._rol_btn_idx == 1 else card_col, brd_col, 2 if self._rol_btn_idx == 1 else 1, 8, is_foc=(self._rol_btn_idx == 1))
            self._blit_text_centered(surf, s_font.render("Open Web Version", True, (240, 245, 255)), b2.center)

    # -----------------------------------------------------------------------
    # BLUETOOTH Menu (Built-in cross-platform Bluetooth scanner & launcher)
    # -----------------------------------------------------------------------
    def _bt_open_os_settings(self) -> None:
        try:
            if sys.platform == "win32":
                os.startfile("ms-settings:bluetooth")
                self.set_status("Opened Windows Bluetooth Settings", 2.5)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "x-apple.systempreferences:com.apple.BluetoothSettings"])
                self.set_status("Opened macOS Bluetooth Settings", 2.5)
            else:
                for cmd in (["blueman-manager"], ["gnome-control-center", "bluetooth"]):
                    try:
                        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        self.set_status("Opened Bluetooth Manager", 2.5)
                        return
                    except Exception:
                        pass
                self.set_status("Use bluetoothctl or Scan below on Linux", 2.5)
        except Exception:
            self.set_status("Could not open OS Bluetooth settings", 2.5)

    def _bt_scan_worker(self) -> None:
        devices: list[dict[str, str]] = []
        note = ""
        try:
            if sys.platform == "win32":
                kw: dict[str, Any] = {"capture_output": True, "text": True, "timeout": 10}
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                ps_cmd = (
                    "Get-PnpDevice -Class Bluetooth | "
                    "Select-Object FriendlyName,Status,InstanceId | "
                    "ConvertTo-Json -Compress"
                )
                res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], **kw)
                raw = (res.stdout or "").strip()
                if raw:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        parsed = [parsed]
                    seen: set[str] = set()
                    skip_terms = ("enumerator", "rfcomm", "avrcp transport", "protocol", "generic adapter", "radio")
                    for item in parsed:
                        name = str(item.get("FriendlyName") or "").strip()
                        if not name or name.lower() in seen:
                            continue
                        if any(st in name.lower() for st in skip_terms):
                            continue
                        seen.add(name.lower())
                        st_raw = str(item.get("Status") or "Unknown")
                        status = "Connected" if st_raw.upper() == "OK" else ("Paired" if st_raw.upper() in ("UNKNOWN", "DEGRADED") else st_raw)
                        devices.append({"name": name, "addr": str(item.get("InstanceId") or ""), "status": status})
                note = "Click OS Pairing to pair new Bluetooth controllers or audio."
            elif sys.platform == "darwin":
                res = subprocess.run(["system_profiler", "SPBluetoothDataType", "-json"], capture_output=True, text=True, timeout=10)
                data = json.loads(res.stdout or "{}")
                for block in data.get("SPBluetoothDataType", []):
                    for sec_key, st_label in (("device_connected", "Connected"), ("device_not_connected", "Paired")):
                        for entry in block.get(sec_key, []) or []:
                            if isinstance(entry, dict):
                                for dname, meta in entry.items():
                                    addr = str(meta.get("device_address", "")) if isinstance(meta, dict) else ""
                                    devices.append({"name": str(dname), "addr": addr, "status": st_label})
                note = "Click OS Pairing to add new Bluetooth devices."
            else:
                res = subprocess.run(["bluetoothctl", "devices"], capture_output=True, text=True, timeout=6)
                for line in (res.stdout or "").splitlines():
                    parts = line.strip().split(None, 2)
                    if len(parts) >= 3 and parts[0] == "Device":
                        mac, name = parts[1], parts[2]
                        info = subprocess.run(["bluetoothctl", "info", mac], capture_output=True, text=True, timeout=4)
                        connected = "Connected: yes" in (info.stdout or "")
                        devices.append({"name": name, "addr": mac, "status": "Connected" if connected else "Paired"})
                note = "Press Enter / A on a device to connect or disconnect."
        except Exception as e:
            note = f"Bluetooth scan unavailable ({type(e).__name__}). Try OS Pairing."
        devices.sort(key=lambda d: (0 if d.get("status") == "Connected" else 1, d.get("name", "").lower()))
        self._bt_devices = devices
        self._bt_note = note
        self._bt_scanning = False
        self.ctrl.refresh_devices(announce=False)

    def _bt_start_scan(self) -> None:
        if getattr(self, "_bt_scanning", False):
            return
        self._bt_scanning = True
        self._bt_note = "Scanning Bluetooth devices..."
        threading.Thread(target=self._bt_scan_worker, daemon=True).start()

    def _bt_activate_device(self, idx: int) -> None:
        devs = getattr(self, "_bt_devices", [])
        if idx < 0 or idx >= len(devs):
            return
        dev = devs[idx]
        if sys.platform.startswith("linux") and dev.get("addr"):
            action = "disconnect" if dev.get("status") == "Connected" else "connect"
            self.set_status(f"{action.title()}ing {dev['name']}...", 2.5)
            def _do() -> None:
                try:
                    subprocess.run(["bluetoothctl", action, dev["addr"]], capture_output=True, text=True, timeout=12)
                except Exception:
                    pass
                self._bt_scan_worker()
            threading.Thread(target=_do, daemon=True).start()
        else:
            self._bt_open_os_settings()

    def _wifi_open_os_settings(self) -> None:
        sys_name = platform.system()
        try:
            if sys_name == "Windows":
                os.startfile("ms-settings:network-wifi")
            elif sys_name == "Darwin":
                subprocess.Popen(["open", "x-apple.systempreferences:com.apple.Network-Settings.extension"])
            else:
                for cmd in (["nm-connection-editor"], ["gnome-control-center", "wifi"], ["lxpanelctl"]):
                    if shutil.which(cmd[0]):
                        subprocess.Popen(cmd)
                        break
            self.set_status("Opened OS Wi-Fi settings", 2.5)
        except Exception as exc:
            self.set_status(f"Open OS Wi-Fi settings manually ({exc})", 3.0)

    def _wifi_start_scan(self) -> None:
        if getattr(self, "_wifi_scanning", False):
            return
        self._wifi_scanning = True
        self._wifi_note = "Scanning for Wi-Fi networks..."

        def _w() -> None:
            nets: list[dict[str, str]] = []
            cur_ssid = ""
            note = ""
            sys_name = platform.system()
            try:
                if sys_name == "Windows":
                    r_if = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=6)
                    for ln in (r_if.stdout or "").splitlines():
                        ls = ln.strip()
                        if ls.startswith("SSID") and "BSSID" not in ls and ":" in ls:
                            cur_ssid = ls.split(":", 1)[1].strip()
                            break
                    r_net = subprocess.run(["netsh", "wlan", "show", "networks", "mode=bssid"], capture_output=True, text=True, timeout=8)
                    last = None
                    seen = set()
                    for ln in (r_net.stdout or "").splitlines():
                        ls = ln.strip()
                        if ls.startswith("SSID ") and ":" in ls:
                            s = ls.split(":", 1)[1].strip()
                            if s and s not in seen:
                                seen.add(s)
                                last = {"name": s, "status": "Connected" if s == cur_ssid else "Available", "signal": ""}
                                nets.append(last)
                        elif ls.startswith("Signal") and ":" in ls and last is not None and not last.get("signal"):
                            sig = ls.split(":", 1)[1].strip()
                            last["signal"] = sig
                            if last["status"] != "Connected":
                                last["status"] = sig
                    note = f"Connected: {cur_ssid}" if cur_ssid else (f"Found {len(nets)} network(s)" if nets else "No Wi-Fi networks found")
                elif sys_name == "Darwin":
                    r_cur = subprocess.run(["networksetup", "-getairportnetwork", "en0"], capture_output=True, text=True, timeout=6)
                    out_c = (r_cur.stdout or "").strip()
                    if ":" in out_c and "not associated" not in out_c.lower():
                        cur_ssid = out_c.split(":", 1)[1].strip()
                        nets.append({"name": cur_ssid, "status": "Connected", "signal": ""})
                    note = f"Connected: {cur_ssid}" if cur_ssid else "Use OS Wi-Fi Settings to connect."
                else:
                    if shutil.which("nmcli"):
                        r_nm = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"], capture_output=True, text=True, timeout=10)
                        seen = set()
                        for ln in (r_nm.stdout or "").splitlines():
                            parts = ln.split(":")
                            if len(parts) < 3:
                                continue
                            act, ssid, sig = parts[0], parts[1].strip(), parts[2].strip()
                            if not ssid or ssid in seen:
                                continue
                            seen.add(ssid)
                            is_c = act.lower() == "yes"
                            if is_c:
                                cur_ssid = ssid
                            nets.append({"name": ssid, "status": "Connected" if is_c else f"{sig}%"})
                        note = f"Connected: {cur_ssid}" if cur_ssid else (f"Found {len(nets)} network(s)" if nets else "No Wi-Fi networks found")
                    elif shutil.which("iwgetid"):
                        r_iw = subprocess.run(["iwgetid", "-r"], capture_output=True, text=True, timeout=5)
                        cur_ssid = (r_iw.stdout or "").strip()
                        if cur_ssid:
                            nets.append({"name": cur_ssid, "status": "Connected"})
                        note = f"Connected: {cur_ssid}" if cur_ssid else "Install NetworkManager (nmcli) for scanning."
                    else:
                        note = "Use OS Wi-Fi Settings to connect."
            except Exception as exc:
                note = f"Wi-Fi scan unavailable: {str(exc)[:34]}"
            self._wifi_current = cur_ssid
            self._wifi_networks = nets
            self._wifi_note = note
            self._wifi_scanning = False

        threading.Thread(target=_w, daemon=True).start()

    def _wifi_activate_network(self, idx: int) -> None:
        nets = getattr(self, "_wifi_networks", [])
        if not (0 <= idx < len(nets)):
            return
        ssid = str(nets[idx].get("name", "")).strip()
        if not ssid:
            return
        sys_name = platform.system()
        if sys_name == "Linux" and shutil.which("nmcli"):
            def _w() -> None:
                try:
                    res = subprocess.run(["nmcli", "dev", "wifi", "connect", ssid], capture_output=True, text=True, timeout=15)
                    if res.returncode == 0:
                        self.set_status(f"Connected to {ssid}", 2.5)
                        self._wifi_start_scan()
                    else:
                        self.set_status("Password needed — opening OS Wi-Fi settings", 3.0)
                        self._wifi_open_os_settings()
                except Exception:
                    self._wifi_open_os_settings()
            threading.Thread(target=_w, daemon=True).start()
        elif sys_name == "Windows":
            def _w() -> None:
                try:
                    res = subprocess.run(["netsh", "wlan", "connect", f"name={ssid}"], capture_output=True, text=True, timeout=10)
                    if res.returncode == 0:
                        self.set_status(f"Connecting to {ssid}...", 2.5)
                        self._wifi_start_scan()
                    else:
                        self.set_status("New network — opening OS Wi-Fi settings", 3.0)
                        self._wifi_open_os_settings()
                except Exception:
                    self._wifi_open_os_settings()
            threading.Thread(target=_w, daemon=True).start()
        else:
            self._wifi_open_os_settings()

    def enter_wireless(self, tab: str = "wifi") -> None:
        self._wireless_tab = tab if tab in ("wifi", "bt") else "wifi"
        self.enter_bluetooth()

    def enter_bluetooth(self) -> None:
        self.play_sfx("next")
        self.scene = "BLUETOOTH"
        self.btn_bt_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self._wireless_tab = getattr(self, "_wireless_tab", "wifi")
        self._wifi_networks = getattr(self, "_wifi_networks", [])
        self._wifi_note = getattr(self, "_wifi_note", "")
        self._wifi_scanning = False
        self._wifi_start_scan()
        self._bt_devices = getattr(self, "_bt_devices", [])
        self._bt_note = ""
        self._bt_scanning = False
        self.bt_focus_idx = 0
        self.bt_close_focused = False
        self.bt_scroll = 0
        self._bt_start_scan()

    def update_bluetooth(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        self.btn_bt_close.update(dt, mouse_pos, ctrl_hover=bool(self.ctrl.active_device() and self.bt_close_focused))
        w_tab = getattr(self, "_wireless_tab", "wifi")
        tab_wifi = pygame.Rect(160, 56, 150, 26)
        tab_bt = pygame.Rect(330, 56, 150, 26)
        devs = getattr(self, "_wifi_networks", []) if w_tab == "wifi" else getattr(self, "_bt_devices", [])
        n = len(devs)
        btn_scan = pygame.Rect(140, 92, 165, 30)
        btn_os = pygame.Rect(325, 92, 175, 30)
        for ev in events:
            if self.btn_bt_close.handle_event(ev, mouse_pos):
                self.enter_settings()
                return
            if ev.type == pygame.MOUSEWHEEL and n > 6:
                self.bt_scroll = max(0, min(max(0, n - 6), self.bt_scroll - ev.y))
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                if tab_wifi.collidepoint(mouse_pos):
                    self.play_sfx("select")
                    self._wireless_tab = "wifi"
                    self.bt_focus_idx = 0
                    self.bt_scroll = 0
                    return
                if tab_bt.collidepoint(mouse_pos):
                    self.play_sfx("select")
                    self._wireless_tab = "bt"
                    self.bt_focus_idx = 0
                    self.bt_scroll = 0
                    return
                if btn_scan.collidepoint(mouse_pos):
                    self.play_sfx("press")
                    if w_tab == "wifi":
                        self._wifi_start_scan()
                    else:
                        self._bt_start_scan()
                    return
                if btn_os.collidepoint(mouse_pos):
                    self.play_sfx("press")
                    if w_tab == "wifi":
                        self._wifi_open_os_settings()
                    else:
                        self._bt_open_os_settings()
                    return
                for i in range(min(6, n - self.bt_scroll)):
                    r = pygame.Rect(58, 128 + i * 48, 524, 40)
                    if r.collidepoint(mouse_pos):
                        self.bt_close_focused = False
                        self.bt_focus_idx = self.bt_scroll + i
                        (self._wifi_activate_network(self.bt_focus_idx) if getattr(self, '_wireless_tab', 'wifi') == 'wifi' else self._bt_activate_device(self.bt_focus_idx))
                        return
            elif ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.enter_settings()
                    return
                elif ev.key in (pygame.K_TAB, pygame.K_LEFT, pygame.K_RIGHT):
                    self.play_sfx("select")
                    self._wireless_tab = "bt" if w_tab == "wifi" else "wifi"
                    self.bt_focus_idx = 0
                    self.bt_scroll = 0
                    return
                elif ev.key == pygame.K_r:
                    if w_tab == "wifi":
                        self._wifi_start_scan()
                    else:
                        self._bt_start_scan()
                    return
                elif ev.key == pygame.K_o:
                    if w_tab == "wifi":
                        self._wifi_open_os_settings()
                    else:
                        self._bt_open_os_settings()
                    return
                elif ev.key == pygame.K_UP:
                    if n == 0 or (not self.bt_close_focused and self.bt_focus_idx == 0):
                        self.bt_close_focused = True
                    elif not self.bt_close_focused:
                        self.bt_focus_idx = max(0, self.bt_focus_idx - 1)
                        if self.bt_focus_idx < self.bt_scroll:
                            self.bt_scroll = self.bt_focus_idx
                elif ev.key == pygame.K_DOWN:
                    if self.bt_close_focused and n > 0:
                        self.bt_close_focused = False
                        self.bt_focus_idx = 0
                    elif n > 0:
                        self.bt_focus_idx = min(n - 1, self.bt_focus_idx + 1)
                        if self.bt_focus_idx >= self.bt_scroll + 6:
                            self.bt_scroll = self.bt_focus_idx - 5
                elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                    if self.bt_close_focused:
                        self.enter_settings()
                        return
                    if n > 0:
                        (self._wifi_activate_network(self.bt_focus_idx) if getattr(self, '_wireless_tab', 'wifi') == 'wifi' else self._bt_activate_device(self.bt_focus_idx))
                    else:
                        self._bt_open_os_settings()
                    return

        acts = self.ctrl_actions
        if "back" in acts:
            self.enter_settings()
            return
        if "dpad_left" in acts or "dpad_right" in acts or "lb" in acts or "rb" in acts:
            self.play_sfx("select")
            self._wireless_tab = "bt" if w_tab == "wifi" else "wifi"
            self.bt_focus_idx = 0
            self.bt_scroll = 0
            return
        if "action_y" in acts:
            if w_tab == "wifi":
                self._wifi_start_scan()
            else:
                self._bt_start_scan()
            return
        if self.bt_close_focused:
            if "dpad_down" in acts and n > 0:
                self.bt_close_focused = False
                self.bt_focus_idx = 0
            elif "confirm" in acts:
                self.enter_settings()
        else:
            if "dpad_up" in acts:
                if n == 0 or self.bt_focus_idx == 0:
                    self.bt_close_focused = True
                else:
                    self.bt_focus_idx -= 1
                    if self.bt_focus_idx < self.bt_scroll:
                        self.bt_scroll = self.bt_focus_idx
            elif "dpad_down" in acts and n > 0:
                self.bt_focus_idx = min(n - 1, self.bt_focus_idx + 1)
                if self.bt_focus_idx >= self.bt_scroll + 6:
                    self.bt_scroll = self.bt_focus_idx - 5
            elif "confirm" in acts:
                if n > 0:
                    (self._wifi_activate_network(self.bt_focus_idx) if getattr(self, '_wireless_tab', 'wifi') == 'wifi' else self._bt_activate_device(self.bt_focus_idx))
                else:
                    self._bt_open_os_settings()

    def draw_bluetooth(self, surf: pygame.Surface) -> None:
        bg_col, card_col, sel_col, brd_col = self._theme_colors()
        self._draw_theme_bg(surf)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        b_font = self.assets.font("Roboto-Regular.ttf", 13)
        s_font = self.assets.font("Roboto-Regular.ttf", 11)

        w_tab = getattr(self, "_wireless_tab", "wifi")
        self._blit_text_centered(surf, h_font.render("Wireless Communications", True, (255, 255, 255)), (NATIVE_W // 2, 28))
        tab_wifi = pygame.Rect(160, 56, 150, 26)
        tab_bt = pygame.Rect(330, 56, 150, 26)
        self._draw_themed_card(surf, tab_wifi, sel_col if w_tab == "wifi" else card_col, brd_col, 2 if w_tab == "wifi" else 1, 7, is_foc=(w_tab == "wifi"))
        self._blit_text_centered(surf, s_font.render("Wi-Fi", True, (255, 255, 255) if w_tab == "wifi" else (185, 200, 224)), tab_wifi.center)
        self._draw_themed_card(surf, tab_bt, sel_col if w_tab == "bt" else card_col, brd_col, 2 if w_tab == "bt" else 1, 7, is_foc=(w_tab == "bt"))
        self._blit_text_centered(surf, s_font.render("Bluetooth", True, (255, 255, 255) if w_tab == "bt" else (185, 200, 224)), tab_bt.center)

        btn_scan = pygame.Rect(140, 92, 165, 30)
        btn_os = pygame.Rect(325, 92, 175, 30)
        is_scn = getattr(self, "_wifi_scanning", False) if w_tab == "wifi" else getattr(self, "_bt_scanning", False)
        scan_lbl = "Scanning..." if is_scn else ("Scan Wi-Fi (R/Y)" if w_tab == "wifi" else "Scan Devices (R/Y)")
        os_lbl = "OS Wi-Fi (O)" if w_tab == "wifi" else "OS Pairing (O)"
        self._draw_themed_card(surf, btn_scan, sel_col if btn_scan.collidepoint(self._last_mouse_pos) else card_col, brd_col, 2, 8, is_foc=btn_scan.collidepoint(self._last_mouse_pos))
        self._blit_text_centered(surf, s_font.render(scan_lbl, True, (240, 248, 255)), btn_scan.center)
        self._draw_themed_card(surf, btn_os, sel_col if btn_os.collidepoint(self._last_mouse_pos) else card_col, brd_col, 2, 8, is_foc=btn_os.collidepoint(self._last_mouse_pos))
        self._blit_text_centered(surf, s_font.render(os_lbl, True, (240, 248, 255)), btn_os.center)

        devs = getattr(self, "_wifi_networks", []) if w_tab == "wifi" else getattr(self, "_bt_devices", [])
        if not devs:
            empty_r = pygame.Rect(78, 160, 484, 72)
            self._draw_themed_card(surf, empty_r, card_col, brd_col, 1, 10, is_foc=False)
            if w_tab == "wifi":
                msg = "Scanning for Wi-Fi networks..." if is_scn else (getattr(self, "_wifi_note", "") or "No Wi-Fi networks found.")
                sub_msg = "Use OS Wi-Fi to join a new network, then press Scan."
            else:
                msg = "Scanning for Bluetooth devices..." if is_scn else "No paired Bluetooth devices found yet."
                sub_msg = "Use OS Pairing to pair a controller, then press Scan."
            self._blit_text_centered(surf, b_font.render(msg[:46], True, (220, 232, 252)), (NATIVE_W // 2, empty_r.centery - 10))
            self._blit_text_centered(surf, s_font.render(sub_msg, True, (165, 185, 215)), (NATIVE_W // 2, empty_r.centery + 14))
        else:
            vis = devs[self.bt_scroll:self.bt_scroll + 6]
            for i, d in enumerate(vis):
                r = pygame.Rect(58, 128 + i * 48, 524, 40)
                is_sel = (not self.bt_close_focused) and (self.bt_focus_idx == self.bt_scroll + i)
                self._draw_themed_card(surf, r, sel_col if is_sel else card_col, brd_col, 2 if is_sel else 1, 8, is_foc=is_sel)
                dname = str(d.get("name", "Unknown"))
                if len(dname) > 38:
                    dname = dname[:35] + "..."
                surf.blit(b_font.render(dname, True, (245, 248, 255)), (r.x + 14, r.centery - 8))
                st = str(d.get("status", "Paired"))
                st_col = (120, 245, 168) if st == "Connected" else (180, 212, 252)
                st_s = s_font.render(st, True, st_col)
                surf.blit(st_s, st_s.get_rect(midright=(r.right - 14, r.centery)))

        _cd = self.ctrl.active_device()
        ctrl_name = _cd.get_name() if _cd is not None else "None detected"
        self._blit_text_centered(surf, s_font.render(f"Active Controller: {ctrl_name}", True, (155, 175, 205)), (NATIVE_W // 2, 444))
        self.btn_bt_close.draw(surf)
        if self.ctrl.active_device() and self.bt_close_focused:
            pygame.draw.rect(surf, (255, 225, 100), self.btn_bt_close.rect.inflate(6, 6), 2, border_radius=8)

    # -----------------------------------------------------------------------
    # THEME SWITCH Menu (Restored 4-row categorized picker)
    # -----------------------------------------------------------------------
    def _theme_groups(self) -> list[tuple[str, list[tuple[str, str, tuple[int, int, int], tuple[int, int, int]]]]]:
        return [
            ("Standard Themes", [
                ("classic", "Classic", (24, 30, 44), (72, 92, 128)),
                ("dark", "Darker", (14, 18, 28), (48, 62, 92)),
                ("bright", "Brighter", (136, 152, 176), (195, 210, 232)),
                ("sleek", "Sleek", (44, 14, 18), (195, 58, 72)),
                ("stylish", "Stylish", (14, 32, 54), (48, 185, 195)),
                ("emptiness", "Emptiness", (24, 10, 34), (195, 55, 210)),
            ]),
            ("Unique Themes", [
                ("sunset", "Sunset", (62, 26, 36), (255, 168, 92)),
                ("mint", "Mint", (16, 48, 46), (118, 232, 202)),
                ("arcade", "Arcade", (30, 16, 62), (64, 232, 255)),
                ("dark_silver", "Dark Silver", (24, 27, 34), (186, 198, 214)),
                ("water", "Water", (12, 66, 108), (96, 228, 255)),
                ("digital", "Digital", (14, 26, 52), (64, 238, 255)),
            ]),
            ("Colorful Themes", [
                ("lime_pulse", "Lime Pulse", (20, 52, 22), (172, 248, 68)),
                ("bubblegum", "Bubblegum", (68, 20, 48), (255, 148, 206)),
                ("sunbeam", "Sunbeam", (62, 54, 14), (255, 238, 92)),
                ("lavender", "Lavender", (42, 34, 82), (206, 192, 255)),
                ("peach_sorbet", "Peach Sorbet", (72, 34, 24), (255, 202, 148)),
                ("sky_pop", "Sky Pop", (20, 62, 106), (178, 234, 255)),
            ]),
            ("Rise of Lyric Themes", [
                ("forteresso", "Forteresso de Beh", (72, 22, 10), (255, 168, 62)),
                ("ungaland", "Ungaland", (44, 52, 18), (208, 232, 68)),
            ]),
        ]

    def _apply_theme_choice(self, theme_id: str, theme_label: str) -> None:
        self.sys_settings["theme"] = theme_id
        save_json(SYSTEM_SETTINGS_FILE, self.sys_settings)
        self.assets.set_theme(theme_id)
        if hasattr(self, "refresh_theme_buttons"):
            try:
                self.refresh_theme_buttons()
            except Exception:
                pass
        self.btn_theme_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self.play_sfx("confirm")
        self.set_status(f"Theme set to {theme_label}", 2.2)

    def enter_theme(self) -> None:
        self.play_sfx("next")
        self.scene = "THEME"
        self.btn_theme_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        groups = self._theme_groups()
        cur_t = str(self.sys_settings.get("theme", "classic"))
        self.theme_row_idx = 0
        self.theme_col_idx = 0
        for ri, (_, items) in enumerate(groups):
            for ci, (tid, _, _, _) in enumerate(items):
                if tid == cur_t:
                    self.theme_row_idx = ri
                    self.theme_col_idx = ci
                    break
        self.theme_close_focused = False
        self.theme_scroll = 0
        self._ensure_theme_visible()

    def _ensure_theme_visible(self) -> None:
        if not hasattr(self, "theme_scroll"):
            self.theme_scroll = 0
        row_h = 98
        top_y = 92
        view_h = NATIVE_H - top_y - 36
        max_scroll = max(0, len(self._theme_groups()) * row_h - view_h)
        ry = self.theme_row_idx * row_h
        if ry < self.theme_scroll:
            self.theme_scroll = ry
        elif ry + row_h > self.theme_scroll + view_h:
            self.theme_scroll = ry + row_h - view_h
        self.theme_scroll = max(0, min(max_scroll, self.theme_scroll))

    def _theme_card_rect(self, ri: int, ci: int, n_cols: int) -> pygame.Rect:
        cols = 3
        sub_row = ci // cols
        sub_col = ci % cols
        cw, ch = 164, 30
        gap_x, gap_y = 12, 8
        total_w = cols * cw + (cols - 1) * gap_x
        start_x = (NATIVE_W - total_w) // 2
        row_y = 92 + ri * 98 - self.theme_scroll
        return pygame.Rect(start_x + sub_col * (cw + gap_x), row_y + 24 + sub_row * (ch + gap_y), cw, ch)

    def update_theme(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        self.btn_theme_close.update(dt, mouse_pos, ctrl_hover=bool(self.ctrl.active_device() and self.theme_close_focused))
        groups = self._theme_groups()
        max_scroll = max(0, len(groups) * 98 - (NATIVE_H - 128))
        for ev in events:
            if self.btn_theme_close.handle_event(ev, mouse_pos):
                self.enter_settings()
                return
            if ev.type == pygame.MOUSEWHEEL:
                self.theme_scroll = max(0, min(max_scroll, self.theme_scroll - ev.y * 36))
            elif ev.type == pygame.MOUSEMOTION:
                for ri, (_, items) in enumerate(groups):
                    for ci, _ in enumerate(items):
                        r = self._theme_card_rect(ri, ci, len(items))
                        if r.collidepoint(mouse_pos) and r.bottom > 84 and r.top < NATIVE_H - 28:
                            self.theme_close_focused = False
                            self.theme_row_idx = ri
                            self.theme_col_idx = ci
                            break
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                for ri, (_, items) in enumerate(groups):
                    for ci, (tid, label, _, _) in enumerate(items):
                        r = self._theme_card_rect(ri, ci, len(items))
                        if r.collidepoint(mouse_pos) and r.bottom > 84 and r.top < NATIVE_H - 28:
                            self.theme_close_focused = False
                            self.theme_row_idx = ri
                            self.theme_col_idx = ci
                            self._apply_theme_choice(tid, label)
                            return
            elif ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.enter_settings()
                    return
                elif ev.key == pygame.K_UP:
                    if self.theme_close_focused:
                        continue
                    if self.theme_row_idx == 0 and self.theme_col_idx < 3:
                        self.theme_close_focused = True
                    elif self.theme_col_idx >= 3:
                        self.theme_col_idx -= 3
                    else:
                        self.theme_row_idx -= 1
                        prev_n = len(groups[self.theme_row_idx][1])
                        self.theme_col_idx = min(prev_n - 1, (self.theme_col_idx % 3) + (3 if prev_n > 3 else 0))
                    self._ensure_theme_visible()
                elif ev.key == pygame.K_DOWN:
                    if self.theme_close_focused:
                        self.theme_close_focused = False
                        self.theme_row_idx = 0
                        self.theme_col_idx = 0
                    else:
                        cur_n = len(groups[self.theme_row_idx][1])
                        if self.theme_col_idx + 3 < cur_n:
                            self.theme_col_idx += 3
                        elif self.theme_row_idx < len(groups) - 1:
                            self.theme_row_idx += 1
                            next_n = len(groups[self.theme_row_idx][1])
                            self.theme_col_idx = min(next_n - 1, self.theme_col_idx % 3)
                    self._ensure_theme_visible()
                elif ev.key == pygame.K_LEFT and not self.theme_close_focused:
                    cur_n = len(groups[self.theme_row_idx][1])
                    self.theme_col_idx = (self.theme_col_idx - 1) % cur_n
                elif ev.key == pygame.K_RIGHT and not self.theme_close_focused:
                    cur_n = len(groups[self.theme_row_idx][1])
                    self.theme_col_idx = (self.theme_col_idx + 1) % cur_n
                elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                    if self.theme_close_focused:
                        self.enter_settings()
                        return
                    tid, label, _, _ = groups[self.theme_row_idx][1][self.theme_col_idx]
                    self._apply_theme_choice(tid, label)
                    return

        acts = self.ctrl_actions
        if "back" in acts:
            self.enter_settings()
            return
        if self.theme_close_focused:
            if "dpad_down" in acts:
                self.theme_close_focused = False
                self.theme_row_idx = 0
                self.theme_col_idx = 0
                self._ensure_theme_visible()
            elif "confirm" in acts:
                self.enter_settings()
        else:
            cur_n = len(groups[self.theme_row_idx][1])
            if "dpad_up" in acts:
                if self.theme_row_idx == 0 and self.theme_col_idx < 3:
                    self.theme_close_focused = True
                elif self.theme_col_idx >= 3:
                    self.theme_col_idx -= 3
                else:
                    self.theme_row_idx -= 1
                    prev_n = len(groups[self.theme_row_idx][1])
                    self.theme_col_idx = min(prev_n - 1, (self.theme_col_idx % 3) + (3 if prev_n > 3 else 0))
                self._ensure_theme_visible()
            elif "dpad_down" in acts:
                if self.theme_col_idx + 3 < cur_n:
                    self.theme_col_idx += 3
                elif self.theme_row_idx < len(groups) - 1:
                    self.theme_row_idx += 1
                    next_n = len(groups[self.theme_row_idx][1])
                    self.theme_col_idx = min(next_n - 1, self.theme_col_idx % 3)
                self._ensure_theme_visible()
            elif "dpad_left" in acts:
                self.theme_col_idx = (self.theme_col_idx - 1) % cur_n
            elif "dpad_right" in acts:
                self.theme_col_idx = (self.theme_col_idx + 1) % cur_n
            elif "confirm" in acts:
                tid, label, _, _ = groups[self.theme_row_idx][1][self.theme_col_idx]
                self._apply_theme_choice(tid, label)

    def draw_theme(self, surf: pygame.Surface) -> None:
        bg_col, card_col, sel_col, brd_col = self._theme_colors()
        self._draw_theme_bg(surf)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        g_font = self.assets.font("Roboto-Bold.ttf", 12)
        b_font = self.assets.font("Roboto-Regular.ttf", 12)
        s_font = self.assets.font("Roboto-Regular.ttf", 10)

        t_surf = h_font.render("System Themes", True, (255, 255, 255))
        self._blit_text_centered(surf, t_surf, (NATIVE_W // 2, 42))
        sub = s_font.render("Select a theme to apply instantly  |  Scroll or D-pad to browse all rows", True, (185, 205, 232))
        self._blit_text_centered(surf, sub, (NATIVE_W // 2, 68))

        cur_t = str(self.sys_settings.get("theme", "classic"))
        groups = self._theme_groups()
        clip_r = pygame.Rect(0, 86, NATIVE_W, NATIVE_H - 118)
        prev_clip = surf.get_clip()
        surf.set_clip(clip_r)
        for ri, (gname, items) in enumerate(groups):
            gy = 92 + ri * 98 - self.theme_scroll
            lbl = g_font.render(gname, True, (215, 230, 255))
            surf.blit(lbl, (62, gy + 4))
            for ci, (tid, label, c_bg, c_acc) in enumerate(items):
                r = self._theme_card_rect(ri, ci, len(items))
                is_foc = (not self.theme_close_focused) and (self.theme_row_idx == ri) and (self.theme_col_idx == ci)
                is_active = (tid == cur_t)
                pygame.draw.rect(surf, c_bg, r, border_radius=7)
                sw_r = pygame.Rect(r.x + 6, r.y + 6, 12, r.h - 12)
                pygame.draw.rect(surf, c_acc, sw_r, border_radius=4)
                out_col = (255, 228, 110) if is_foc else ((130, 245, 175) if is_active else c_acc)
                pygame.draw.rect(surf, out_col, r, 3 if is_foc else (2 if is_active else 1), border_radius=7)
                txt_disp = label + (" ✓" if is_active else "")
                ls = b_font.render(txt_disp, True, (245, 248, 255))
                max_tw = r.w - 28
                if ls.get_width() > max_tw:
                    nh = max(8, int(ls.get_height() * (max_tw / float(ls.get_width()))))
                    ls = pygame.transform.smoothscale(ls, (max_tw, nh))
                surf.blit(ls, ls.get_rect(midleft=(r.x + 24, r.centery)))
        surf.set_clip(prev_clip)

        foot = s_font.render("Enter/A: Apply   |   Esc/B: Back to Settings", True, (155, 175, 205))
        self._blit_text_centered(surf, foot, (NATIVE_W // 2, NATIVE_H - 16))
        self.btn_theme_close.draw(surf)
        if self.ctrl.active_device() and self.theme_close_focused:
            pygame.draw.rect(surf, (255, 225, 100), self.btn_theme_close.rect.inflate(6, 6), 2, border_radius=8)

    # -----------------------------------------------------------------------
    # AVATAR MAKER Placeholder (prevents missing-method crash)
    # -----------------------------------------------------------------------
    def enter_avatar_maker(self) -> None:
        self.play_sfx("next")
        self.scene = "AVATAR"
        self.btn_avatar_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)

    def update_avatar_maker(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        self.btn_avatar_close.update(dt, mouse_pos, ctrl_hover=bool(self.ctrl.active_device()))
        for ev in events:
            if self.btn_avatar_close.handle_event(ev, mouse_pos):
                self.enter_settings()
                return
            if ev.type == pygame.KEYDOWN and ev.key in (pygame.K_ESCAPE, pygame.K_RETURN):
                self.enter_settings()
                return
        if "back" in self.ctrl_actions or "confirm" in self.ctrl_actions:
            self.enter_settings()

    def draw_avatar_maker(self, surf: pygame.Surface) -> None:
        self._draw_theme_bg(surf)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        b_font = self.assets.font("Roboto-Regular.ttf", 14)
        self._blit_text_centered(surf, h_font.render("Avatar Maker", True, (255, 255, 255)), (NATIVE_W // 2, 180))
        self._blit_text_centered(surf, b_font.render("Custom avatar maker coming back in the next update.", True, (210, 224, 245)), (NATIVE_W // 2, 226))
        self._blit_text_centered(surf, b_font.render("Press Esc / B / Close to return.", True, (165, 185, 215)), (NATIVE_W // 2, 258))
        self.btn_avatar_close.draw(surf)

    # -----------------------------------------------------------------------
    # SYSTEM UPDATES Submenu (Full-storage scanner + GitHub Repo auto-extract)
    # -----------------------------------------------------------------------
    @staticmethod
    def _parse_ver_tuple(ver: str) -> tuple[int, ...]:
        import re as _re
        s = str(ver or "").strip().lstrip("vV")
        parts = _re.findall(r"\d+", s)
        if not parts:
            return (0, 0, 0)
        major = int(parts[0])
        if len(parts) == 1:
            return (major, 0, 0)
        minor_s = parts[1].ljust(6, "0")[:6]
        minor = int(minor_s)
        patch = tuple(int(x) for x in parts[2:]) if len(parts) > 2 else (0,)
        return (major, minor) + patch

    @classmethod
    def _is_newer_ver(cls, cand_ver: str, cur_ver: str) -> bool:
        a = list(cls._parse_ver_tuple(cand_ver))
        b = list(cls._parse_ver_tuple(cur_ver))
        n = max(len(a), len(b))
        a.extend([0] * (n - len(a)))
        b.extend([0] * (n - len(b)))
        return tuple(a) > tuple(b)

    @staticmethod
    def _short_path(p: str, max_len: int = 58) -> str:
        s = str(p or "")
        if len(s) <= max_len:
            return s
        return s[:18] + "..." + s[-(max_len - 21):]

    def _verify_update_zip(
        self,
        zip_path: Path,
        source_label: str,
        expected_version: str = "",
        expected_sha: str = "",
        outer_repo_zip: str = "",
    ) -> dict | None:
        import hashlib, re as _re, zipfile
        try:
            if not zip_path.is_file():
                return None
            raw = zip_path.read_bytes()
            if not raw:
                return None
            got_sha = hashlib.sha256(raw).hexdigest()
            sha_mismatch = bool(expected_sha and got_sha.lower() != expected_sha.lower())

            with zipfile.ZipFile(zip_path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    return None
                names = [n.replace("\\", "/") for n in zf.namelist() if not n.endswith("/")]
                target_script = "flipx_menu.py".lower()
                matched_script = None
                for n in names:
                    parts = n.split("/")
                    if parts[-1].lower() == target_script and len(parts) <= 2:
                        if len(parts) == 1 or parts[0].lower() != "assets":
                            matched_script = n
                            break
                if not matched_script:
                    return None
                detected_ver = expected_version.strip()
                if not detected_ver:
                    try:
                        sc_txt = zf.read(matched_script).decode("utf-8", errors="ignore")
                        m = _re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', sc_txt, _re.MULTILINE)
                        if m:
                            detected_ver = m.group(1).strip()
                    except Exception:
                        pass
                actual_script_ver = ""
                try:
                    sc_txt = zf.read(matched_script).decode("utf-8", errors="ignore")
                    m_av = _re.search(r'^APP_VERSION\s*=\s*["\']([^"\']+)["\']', sc_txt, _re.MULTILINE)
                    if m_av:
                        actual_script_ver = m_av.group(1).strip()
                except Exception:
                    pass
                if actual_script_ver:
                    detected_ver = actual_script_ver
                if not detected_ver:
                    detected_ver = APP_VERSION
                if sha_mismatch and not (actual_script_ver and expected_version and actual_script_ver == expected_version.strip()):
                    return None

            state = load_json(UPDATE_STATE_FILE, {})
            is_newer = self._is_newer_ver(detected_ver, APP_VERSION)
            is_same_installed = (
                str(state.get("sha256", "")).lower() == got_sha.lower()
                and str(state.get("version", "")) == detected_ver
            )
            if is_newer:
                badge = "NEW UPDATE"
            elif self._parse_ver_tuple(detected_ver) == self._parse_ver_tuple(APP_VERSION):
                badge = "UP TO DATE"
            elif not is_same_installed:
                badge = "OLDER / ALT"
            else:
                badge = "INSTALLED"

            return {
                "title": f"FlipX v{detected_ver}",
                "version": detected_ver,
                "sha256": got_sha,
                "size_bytes": len(raw),
                "source": source_label,
                "zip_path": str(zip_path),
                "outer_repo_zip": outer_repo_zip,
                "is_newer": is_newer,
                "is_update": (is_newer or not is_same_installed),
                "badge": badge,
            }
        except Exception:
            return None

    def _get_storage_roots(self) -> list[Path]:
        roots: list[Path] = []
        seen: set[str] = set()
        def _add(p: Path) -> None:
            try:
                rp = str(p.resolve())
            except Exception:
                rp = str(p)
            key = rp.lower()
            if key in seen:
                return
            try:
                if p.exists() and p.is_dir():
                    seen.add(key)
                    roots.append(p)
            except Exception:
                pass

        home = Path.home()
        _add(BASE_DIR)
        _add(BASE_DIR.parent)
        _add(home / "Documents" / "GitHub")
        _add(home / "Downloads")
        _add(home / "Desktop")
        _add(home / "Documents")
        _add(home)

        if os.name == "nt":
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                _add(Path(f"{letter}:\\"))
        else:
            for base in ("/media", "/mnt", "/Volumes"):
                bp = Path(base)
                if bp.exists() and bp.is_dir():
                    try:
                        for child in bp.iterdir():
                            _add(child)
                    except Exception:
                        pass
            _add(Path("/"))
        return roots

    def _extract_verified_update(self, zip_path: Path) -> int:
        import zipfile
        install_root = Path(__file__).resolve().parent
        protected_prefixes = ("data/", "games/", "user_data/", "saves/")
        protected_names = {
            "account.json", "accounts.json", "accounts_db.json", "friends.json",
            "system_settings.json", "installed_games.json", "save_slots.json",
            "saves.json", "storestruct.json", "store_struct.json",
            "controller_config.json", "update_state.json",
        }
        count = 0
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = [n.replace("\\", "/") for n in zf.namelist() if not n.endswith("/")]
            top_dirs = {n.split("/")[0] for n in names if "/" in n}
            strip_prefix = ""
            if len(top_dirs) == 1 and all("/" in n for n in names):
                only_dir = next(iter(top_dirs))
                if only_dir.lower() != "assets":
                    strip_prefix = only_dir + "/"
            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel = member.filename.replace("\\", "/")
                if strip_prefix and rel.startswith(strip_prefix):
                    rel = rel[len(strip_prefix):]
                if not rel or rel.startswith("/") or ".." in rel.split("/"):
                    continue
                if rel.lower().startswith(protected_prefixes) or Path(rel).name.lower() in protected_names:
                    continue
                dest = install_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(zf.read(member.filename))
                count += 1
        return count

    def _launch_detached_updater(self, cand: dict, restart_after: bool) -> None:
        import subprocess, tempfile
        install_root = Path(__file__).resolve().parent
        script_path = Path(__file__).resolve()
        helper_path = Path(tempfile.gettempdir()) / f"xinit_apply_{SYSTEM_KEY}.py"
        state_path = UPDATE_STATE_FILE
        state_payload = {
            "system": SYSTEM_KEY,
            "version": cand["version"],
            "sha256": cand["sha256"],
            "installed_at": time.time(),
            "source": cand["source"],
        }
        bundled_helper = install_root / "apply_update.py"
        if bundled_helper.is_file():
            helper_path.write_text(bundled_helper.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            helper_path.write_text('import json\nimport os\nimport stat\nimport subprocess\nimport sys\nimport time\nimport traceback\nimport zipfile\nfrom pathlib import Path\n\n\ndef _log(log_path: Path, msg: str) -> None:\n    try:\n        ts = time.strftime("%Y-%m-%d %H:%M:%S")\n        with log_path.open("a", encoding="utf-8") as fh:\n            fh.write(f"[{ts}] {msg}\\n")\n    except Exception:\n        pass\n\n\ndef wait_pid_exit(pid: int, timeout_s: float = 15.0) -> None:\n    if pid <= 0:\n        return\n    if os.name == "nt":\n        try:\n            import ctypes\n            kernel32 = ctypes.windll.kernel32\n            SYNCHRONIZE = 0x00100000\n            handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))\n            if handle:\n                kernel32.WaitForSingleObject(handle, int(timeout_s * 1000))\n                kernel32.CloseHandle(handle)\n                return\n        except Exception:\n            pass\n    end = time.time() + timeout_s\n    while time.time() < end:\n        try:\n            os.kill(pid, 0)\n        except OSError:\n            return\n        time.sleep(0.15)\n\n\ndef main() -> int:\n    if len(sys.argv) < 8:\n        return 2\n    zip_path = Path(sys.argv[1])\n    install_root = Path(sys.argv[2])\n    parent_pid = int(sys.argv[3])\n    restart_after = sys.argv[4] == "1"\n    script_path = Path(sys.argv[5])\n    state_path = Path(sys.argv[6])\n    state_json = sys.argv[7]\n    log_path = install_root / "update_log.txt"\n\n    _log(log_path, f"Updater started: zip={zip_path} root={install_root} parent_pid={parent_pid} restart={restart_after}")\n    try:\n        # Wait for the running app to close and release pygame/file locks\n        time.sleep(0.4)\n        wait_pid_exit(parent_pid, timeout_s=15.0)\n        time.sleep(0.35)\n\n        if not zip_path.is_file():\n            _log(log_path, f"ERROR: Update zip not found: {zip_path}")\n            return 1\n\n        protected_prefixes = ("data/", "games/", "user_data/", "saves/")\n        protected_names = {\n            "account.json", "accounts.json", "accounts_db.json", "friends.json",\n            "system_settings.json", "installed_games.json", "save_slots.json",\n            "saves.json", "storestruct.json", "store_struct.json",\n            "controller_config.json", "update_state.json", "update_log.txt",\n        }\n\n        updated = 0\n        skipped = 0\n        failed = 0\n        bs = chr(92)\n\n        with zipfile.ZipFile(zip_path, "r") as zf:\n            names = [n.replace(bs, "/") for n in zf.namelist() if not n.endswith("/")]\n            top_dirs = {n.split("/")[0] for n in names if "/" in n}\n            strip_prefix = ""\n            if len(top_dirs) == 1 and all("/" in n for n in names):\n                only_dir = next(iter(top_dirs))\n                if only_dir.lower() != "assets":\n                    strip_prefix = only_dir + "/"\n\n            for member in zf.infolist():\n                if member.is_dir():\n                    continue\n                rel = member.filename.replace(bs, "/")\n                if strip_prefix and rel.startswith(strip_prefix):\n                    rel = rel[len(strip_prefix):]\n                if not rel or rel.startswith("/") or ".." in rel.split("/"):\n                    continue\n                if rel.lower().startswith(protected_prefixes) or Path(rel).name.lower() in protected_names:\n                    skipped += 1\n                    continue\n\n                dest = install_root / rel\n                dest.parent.mkdir(parents=True, exist_ok=True)\n                data = zf.read(member.filename)\n\n                if dest.exists():\n                    try:\n                        if dest.read_bytes() == data:\n                            skipped += 1\n                            continue\n                    except Exception:\n                        pass\n                    try:\n                        os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)\n                    except Exception:\n                        pass\n\n                ok = False\n                last_err = None\n                for attempt in range(16):\n                    try:\n                        tmp_dest = dest.with_name(dest.name + ".upd_tmp")\n                        tmp_dest.write_bytes(data)\n                        os.replace(tmp_dest, dest)\n                        ok = True\n                        break\n                    except PermissionError as exc:\n                        last_err = exc\n                        time.sleep(0.25)\n                    except OSError as exc:\n                        last_err = exc\n                        try:\n                            dest.write_bytes(data)\n                            ok = True\n                            break\n                        except Exception as exc2:\n                            last_err = exc2\n                            time.sleep(0.25)\n                if ok:\n                    updated += 1\n                else:\n                    failed += 1\n                    _log(log_path, f"WARN: Could not replace {rel}: {last_err}")\n\n        try:\n            state_path.parent.mkdir(parents=True, exist_ok=True)\n            state_path.write_text(state_json, encoding="utf-8")\n        except Exception as exc:\n            _log(log_path, f"WARN: Could not write update_state.json: {exc}")\n\n        _log(log_path, f"Install finished: updated={updated} skipped={skipped} failed={failed}")\n\n        if restart_after and script_path.exists():\n            _log(log_path, f"Relaunching: {script_path} --skip-update-check")\n            kw = {"cwd": str(install_root), "close_fds": True}\n            if os.name == "nt":\n                kw["creationflags"] = (\n                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)\n                    | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)\n                )\n            else:\n                kw["start_new_session"] = True\n            subprocess.Popen([sys.executable, str(script_path), "--skip-update-check"], **kw)\n\n        return 0 if failed == 0 else 3\n    except Exception as exc:\n        _log(log_path, f"FATAL: {exc}\\n{traceback.format_exc()}")\n        return 1\n\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n', encoding="utf-8")
        cmd = [
            sys.executable,
            str(helper_path),
            str(cand["zip_path"]),
            str(install_root),
            str(os.getpid()),
            "1" if restart_after else "0",
            str(script_path),
            str(state_path),
            json.dumps(state_payload),
        ]
        kwargs: dict = {"cwd": str(install_root), "close_fds": True}
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)

    def enter_updates(self) -> None:
        self.play_sfx("next")
        self.scene = "UPDATES"
        self.btn_upd_close = AnimatedButton(self.assets.img("Close.png"), 10, 2)
        self.upd_candidates: list[dict] = []
        if getattr(self, "system_update_cand", None):
            self.upd_candidates = [self.system_update_cand]
        self.upd_focus_zone = "top"  # "top" | "list" | "confirm"
        self.upd_top_idx = 0         # 0=Rescan Storage, 1=Check Online
        self.upd_list_idx = 0
        self.upd_scroll = 0
        self.upd_close_focused = False
        self.upd_scanning = False
        self.upd_scan_gen = getattr(self, "upd_scan_gen", 0)
        self.upd_scan_dirs = 0
        self.upd_scan_current = ""
        self.upd_sub_status = "Ready to scan storage"
        self.upd_confirm_item: dict | None = None
        self.upd_confirm_idx = 0     # 0=Install & Restart, 1=Cancel
        self.upd_installing = False
        self.upd_exit_timer = 0.0
        self._upd_stage_dir = getattr(self, "_upd_stage_dir", "")
        self._start_local_update_scan()

    def _start_local_update_scan(self) -> None:
        import tempfile, zipfile
        self.upd_scan_gen += 1
        my_gen = self.upd_scan_gen
        self.upd_scanning = True
        self.upd_scan_dirs = 0
        self.upd_scan_current = "Preparing storage scan..."
        self.upd_sub_status = "Scanning all storage for verified updates..."
        self.upd_candidates = []
        self.upd_list_idx = 0
        self.upd_scroll = 0

        stage_dir = Path(tempfile.mkdtemp(prefix="xinit_upd_"))
        self._upd_stage_dir = str(stage_dir)

        skip_dirs = {
            "windows", "program files", "program files (x86)", "programdata",
            "$recycle.bin", "system volume information", "recovery", "perflogs",
            "msocache", "proc", "sys", "dev", "run", ".git", "node_modules",
            "__pycache__", ".cache", "venv", ".venv", "site-packages",
            "winsxs", "appdata", "library",
        }
        target_zip_l = UPDATE_ZIP_NAME.lower()
        repo_zip_l = "xinitiative_github_repo.zip"

        def _worker() -> None:
            found: list[dict] = []
            seen_keys: set[str] = set()
            visited_dirs: set[str] = set()
            roots = self._get_storage_roots()

            def _add_candidate(cand: dict | None) -> None:
                if not cand:
                    return
                key = f"{cand['sha256']}|{cand.get('outer_repo_zip') or cand['zip_path']}"
                if key in seen_keys:
                    return
                seen_keys.add(key)
                found.append(cand)
                found.sort(key=lambda c: (not c["is_newer"], not c["is_update"], -c["size_bytes"]))
                if self.upd_scan_gen == my_gen:
                    self.upd_candidates = list(found)

            for root in roots:
                if self.upd_scan_gen != my_gen:
                    return
                try:
                    for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, onerror=lambda _e: None):
                        if self.upd_scan_gen != my_gen:
                            return
                        norm_dp = os.path.normcase(os.path.realpath(dirpath))
                        if norm_dp in visited_dirs:
                            dirnames[:] = []
                            continue
                        visited_dirs.add(norm_dp)

                        pruned = []
                        for d in dirnames:
                            dl = d.lower()
                            if dl in skip_dirs or dl.startswith("xinit_upd_"):
                                continue
                            pruned.append(d)
                        dirnames[:] = pruned

                        self.upd_scan_dirs += 1
                        if self.upd_scan_dirs % 25 == 1:
                            self.upd_scan_current = self._short_path(dirpath, 62)

                        for fn in filenames:
                            fnl = fn.lower()
                            if fnl != target_zip_l and fnl != repo_zip_l:
                                continue
                            full_path = Path(dirpath) / fn
                            if fnl == repo_zip_l:
                                try:
                                    with zipfile.ZipFile(full_path, "r") as rzf:
                                        rnames = rzf.namelist()
                                        ver_from_manifest = ""
                                        sha_from_manifest = ""
                                        for rn in rnames:
                                            if Path(rn.replace("\\", "/")).name.lower() == "version.json":
                                                try:
                                                    m = json.loads(rzf.read(rn).decode("utf-8"))
                                                    entry = m.get(SYSTEM_KEY, {}) if isinstance(m, dict) else {}
                                                    if isinstance(entry, dict):
                                                        ver_from_manifest = str(entry.get("version") or m.get("version") or "")
                                                        sha_from_manifest = str(entry.get("sha256") or "")
                                                except Exception:
                                                    pass
                                                break
                                        for rn in rnames:
                                            if Path(rn.replace("\\", "/")).name.lower() == target_zip_l:
                                                ext_name = f"repo_{abs(hash(str(full_path))) & 0xFFFFFF}_{UPDATE_ZIP_NAME}"
                                                ext_path = stage_dir / ext_name
                                                ext_path.write_bytes(rzf.read(rn))
                                                cand = self._verify_update_zip(
                                                    ext_path,
                                                    source_label="GitHub Repo ZIP",
                                                    expected_version=ver_from_manifest,
                                                    expected_sha=sha_from_manifest,
                                                    outer_repo_zip=str(full_path),
                                                )
                                                _add_candidate(cand)
                                                break
                                except Exception:
                                    pass
                            elif fnl == target_zip_l:
                                cand = self._verify_update_zip(
                                    full_path,
                                    source_label="Local Update ZIP",
                                )
                                _add_candidate(cand)
                except Exception:
                    continue

            if self.upd_scan_gen == my_gen:
                self.upd_scanning = False
                self.upd_scan_current = ""
                if found:
                    self.upd_sub_status = f"Found {len(found)} verified package(s) ({self.upd_scan_dirs:,} folders scanned)"
                    self.upd_focus_zone = "list"
                    self.upd_list_idx = 0
                else:
                    self.upd_sub_status = f"No verified updates found ({self.upd_scan_dirs:,} folders scanned)"

        threading.Thread(target=_worker, daemon=True).start()

    def _start_online_update_check(self) -> None:
        import tempfile
        self.upd_scan_gen += 1
        my_gen = self.upd_scan_gen
        self.upd_scanning = True
        self.upd_scan_current = f"Checking {GITHUB_REPO or SERVER_URL}..."
        self.upd_sub_status = "Checking online for updates..."

        def _worker() -> None:
            try:
                info = None
                dl_url = ""
                if GITHUB_REPO and "/" in GITHUB_REPO:
                    try:
                        gh_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
                        req = urllib.request.Request(gh_url, headers={"User-Agent": f"{APP_VERSION}-{SYSTEM_KEY}-Updater", "Accept": "application/vnd.github+json"})
                        with urllib.request.urlopen(req, timeout=8) as resp:
                            rel = json.loads(resp.read().decode("utf-8"))
                        tag = str(rel.get("tag_name") or "").lstrip("vV") or APP_VERSION
                        for asset in rel.get("assets", []):
                            if str(asset.get("name", "")).lower() == UPDATE_ZIP_NAME.lower():
                                info = {"available": True, "version": tag, "sha256": "", "size_bytes": int(asset.get("size", 0) or 0), "source": "GitHub Release"}
                                dl_url = str(asset.get("browser_download_url", ""))
                                break
                    except Exception:
                        info = None

                if info is None and GITHUB_REPO and "/" in GITHUB_REPO:
                    try:
                        raw_base = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main"
                        _cb = int(time.time())
                        req = urllib.request.Request(f"https://github.com/{GITHUB_REPO}/raw/main/version.json?_t={_cb}", headers={"User-Agent": f"{APP_VERSION}-{SYSTEM_KEY}-Updater", "Cache-Control": "no-cache", "Pragma": "no-cache"})
                        with urllib.request.urlopen(req, timeout=8) as resp:
                            m = json.loads(resp.read().decode("utf-8"))
                        entry = m.get(SYSTEM_KEY, {}) if isinstance(m, dict) else {}
                        if isinstance(entry, dict) and (entry.get("filename") or entry.get("file") or entry.get("version") or m.get("version")):
                            zname = str(entry.get("filename") or entry.get("file") or UPDATE_ZIP_NAME)
                            info = {
                                "available": True,
                                "version": str(entry.get("version") or m.get("version") or APP_VERSION),
                                "sha256": str(entry.get("sha256") or ""),
                                "size_bytes": int(entry.get("size_bytes", 0) or 0),
                                "source": "GitHub Main",
                            }
                            dl_url = f"{raw_base}/{zname}"
                    except Exception:
                        info = None

                if info is None:
                    st, srv_info = api_request("GET", f"/api/updates/{SYSTEM_KEY}/latest")
                    if st == 200 and isinstance(srv_info, dict) and srv_info.get("available"):
                        info = srv_info
                        dl_url = f"{SERVER_URL}{srv_info.get('download_url') or f'/api/updates/{SYSTEM_KEY}/download'}"

                if self.upd_scan_gen != my_gen:
                    return
                if not info or not dl_url:
                    self.upd_scanning = False
                    self.upd_scan_current = ""
                    self.upd_sub_status = "No online update reachable right now."
                    return

                self.upd_sub_status = f"Downloading v{info.get('version', APP_VERSION)} for verification..."
                _cb = int(time.time())
                _try_urls = [dl_url + (("&" if "?" in dl_url else "?") + f"_t={_cb}")]
                if "raw.githubusercontent.com/" in dl_url and "/main/" in dl_url:
                    _gh_part = dl_url.split("raw.githubusercontent.com/", 1)[1]
                    _repo_p, _rest_p = _gh_part.split("/main/", 1)
                    _try_urls.insert(0, f"https://github.com/{_repo_p}/raw/main/{_rest_p}?_t={_cb}")
                cand = None
                last_err = ""
                for _u in _try_urls:
                    try:
                        req = urllib.request.Request(_u, headers={"User-Agent": f"FlipX-Updater/{APP_VERSION}", "Cache-Control": "no-cache", "Pragma": "no-cache"})
                        with urllib.request.urlopen(req, timeout=35) as resp:
                            raw = resp.read()
                        stage_dir = Path(tempfile.mkdtemp(prefix="xinit_upd_"))
                        dl_path = stage_dir / UPDATE_ZIP_NAME
                        dl_path.write_bytes(raw)
                        cand = self._verify_update_zip(
                            dl_path,
                            source_label=str(info.get("source") or "Online"),
                            expected_version=str(info.get("version") or ""),
                            expected_sha=str(info.get("sha256") or ""),
                        )
                        if cand:
                            break
                        last_err = "SHA/version mismatch (GitHub CDN still syncing)"
                    except Exception as _e:
                        last_err = str(_e)[:40]
                self.upd_scanning = False
                self.upd_scan_current = ""
                if cand:
                    existing = [c for c in self.upd_candidates if c["sha256"] != cand["sha256"]]
                    existing.insert(0, cand)
                    self.upd_candidates = existing
                    self.upd_focus_zone = "list"
                    self.upd_list_idx = 0
                    self.upd_sub_status = f"Online update v{cand['version']} downloaded and verified!"
                else:
                    self.upd_sub_status = f"Verify failed: {last_err or 'integrity mismatch'}"
            except Exception as exc:
                if self.upd_scan_gen == my_gen:
                    self.upd_scanning = False
                    self.upd_scan_current = ""
                    self.upd_sub_status = f"Online check failed: {str(exc)[:46]}"

        threading.Thread(target=_worker, daemon=True).start()

    def _begin_install_candidate(self, cand: dict) -> None:
        self.play_sfx("press")
        self.upd_confirm_item = cand
        self.upd_confirm_idx = 0
        self.upd_focus_zone = "confirm"

    def _execute_install_and_close(self, cand: dict) -> None:
        if self.upd_installing:
            return
        self.upd_installing = True
        self.upd_sub_status = f"Closing to install FlipX v{cand['version']}..."
        try:
            self._launch_detached_updater(cand, restart_after=True)
            self.play_sfx("start")
            self.upd_exit_timer = 0.45
        except Exception as exc:
            self.upd_installing = False
            self.upd_confirm_item = None
            self.upd_focus_zone = "list"
            msg = str(exc).replace("\\", "/")[:48]
            self.upd_sub_status = f"Install failed: {msg}"
            self.set_status("Update installation failed", 2.5)

    def update_updates(self, dt: float, events: list[pygame.event.Event], mouse_pos: tuple[int, int]) -> None:
        if self.upd_exit_timer > 0:
            self.upd_exit_timer -= dt
            if self.upd_exit_timer <= 0:
                pygame.quit()
                sys.exit(0)
            return

        self.btn_upd_close.update(dt, mouse_pos, ctrl_hover=bool(self.ctrl.active_device() and self.upd_close_focused))
        btn_r0 = pygame.Rect(110, 86, 196, 32)
        btn_r1 = pygame.Rect(334, 86, 196, 32)
        max_vis = 4

        def _ensure_scroll() -> None:
            if self.upd_list_idx < self.upd_scroll:
                self.upd_scroll = self.upd_list_idx
            elif self.upd_list_idx >= self.upd_scroll + max_vis:
                self.upd_scroll = self.upd_list_idx - max_vis + 1

        for ev in events:
            if self.upd_confirm_item is not None and not self.upd_installing:
                cbox = pygame.Rect(90, 150, 460, 180)
                btn_y = cbox.bottom - 56
                btn_h = 38
                ok_r = pygame.Rect(cbox.x + 28, btn_y, 190, btn_h)
                cancel_r = pygame.Rect(cbox.right - 218, btn_y, 190, btn_h)
                if ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        self.play_sfx("prev")
                        self.upd_confirm_item = None
                        self.upd_focus_zone = "list"
                        return
                    elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT):
                        self.upd_confirm_idx = 1 - self.upd_confirm_idx
                        self.play_sfx("select")
                    elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if self.upd_confirm_idx == 0:
                            self._execute_install_and_close(self.upd_confirm_item)
                        else:
                            self.play_sfx("prev")
                            self.upd_confirm_item = None
                            self.upd_focus_zone = "list"
                        return
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if ok_r.collidepoint(mouse_pos):
                        self._execute_install_and_close(self.upd_confirm_item)
                        return
                    elif cancel_r.collidepoint(mouse_pos):
                        self.play_sfx("prev")
                        self.upd_confirm_item = None
                        self.upd_focus_zone = "list"
                        return
                continue

            if self.btn_upd_close.handle_event(ev, mouse_pos):
                self.upd_scan_gen += 1
                self.enter_settings()
                return
            if ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    self.upd_scan_gen += 1
                    self.enter_settings()
                    return
                elif ev.key == pygame.K_UP:
                    if self.upd_focus_zone == "list":
                        if self.upd_list_idx > 0:
                            self.upd_list_idx -= 1
                            _ensure_scroll()
                        else:
                            self.upd_focus_zone = "top"
                    elif self.upd_focus_zone == "top":
                        self.upd_close_focused = True
                elif ev.key == pygame.K_DOWN:
                    if self.upd_close_focused:
                        self.upd_close_focused = False
                        self.upd_focus_zone = "top"
                    elif self.upd_focus_zone == "top" and self.upd_candidates:
                        self.upd_focus_zone = "list"
                    elif self.upd_focus_zone == "list" and self.upd_list_idx < len(self.upd_candidates) - 1:
                        self.upd_list_idx += 1
                        _ensure_scroll()
                elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT) and self.upd_focus_zone == "top" and not self.upd_close_focused:
                    self.upd_top_idx = 1 - self.upd_top_idx
                elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                    if self.upd_close_focused:
                        self.upd_scan_gen += 1
                        self.enter_settings()
                        return
                    elif self.upd_focus_zone == "top":
                        if self.upd_top_idx == 0:
                            self._start_local_update_scan()
                        else:
                            self._start_online_update_check()
                        return
                    elif self.upd_focus_zone == "list" and self.upd_candidates:
                        self._begin_install_candidate(self.upd_candidates[self.upd_list_idx])
                        return
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                if btn_r0.collidepoint(mouse_pos):
                    self.upd_close_focused = False
                    self.upd_focus_zone = "top"
                    self.upd_top_idx = 0
                    self._start_local_update_scan()
                    return
                elif btn_r1.collidepoint(mouse_pos):
                    self.upd_close_focused = False
                    self.upd_focus_zone = "top"
                    self.upd_top_idx = 1
                    self._start_online_update_check()
                    return
                for vis_i in range(max_vis):
                    idx = self.upd_scroll + vis_i
                    if idx >= len(self.upd_candidates):
                        break
                    row_r = pygame.Rect(44, 166 + vis_i * (64 + 8), 552, 64)
                    if row_r.collidepoint(mouse_pos):
                        self.upd_close_focused = False
                        self.upd_focus_zone = "list"
                        self.upd_list_idx = idx
                        self._begin_install_candidate(self.upd_candidates[idx])
                        return
            elif ev.type == pygame.MOUSEWHEEL and len(self.upd_candidates) > max_vis:
                self.upd_scroll = max(0, min(len(self.upd_candidates) - max_vis, self.upd_scroll - ev.y))

        acts = self.ctrl_actions
        if self.upd_confirm_item is not None and not self.upd_installing:
            if "back" in acts:
                self.play_sfx("prev")
                self.upd_confirm_item = None
                self.upd_focus_zone = "list"
            elif "dpad_left" in acts or "dpad_right" in acts:
                self.upd_confirm_idx = 1 - self.upd_confirm_idx
            elif "confirm" in acts:
                if self.upd_confirm_idx == 0:
                    self._execute_install_and_close(self.upd_confirm_item)
                else:
                    self.play_sfx("prev")
                    self.upd_confirm_item = None
                    self.upd_focus_zone = "list"
            return

        if "back" in acts:
            if self.upd_close_focused:
                self.upd_scan_gen += 1
                self.enter_settings()
            else:
                self.upd_close_focused = True
            return
        if self.upd_close_focused:
            if "dpad_down" in acts:
                self.upd_close_focused = False
                self.upd_focus_zone = "top"
            elif "confirm" in acts:
                self.upd_scan_gen += 1
                self.enter_settings()
            return

        if self.upd_focus_zone == "top":
            if "dpad_left" in acts or "dpad_right" in acts:
                self.upd_top_idx = 1 - self.upd_top_idx
            elif "dpad_up" in acts:
                self.upd_close_focused = True
            elif "dpad_down" in acts and self.upd_candidates:
                self.upd_focus_zone = "list"
            elif "confirm" in acts:
                if self.upd_top_idx == 0:
                    self._start_local_update_scan()
                else:
                    self._start_online_update_check()
        elif self.upd_focus_zone == "list":
            if "dpad_up" in acts:
                if self.upd_list_idx > 0:
                    self.upd_list_idx -= 1
                    _ensure_scroll()
                else:
                    self.upd_focus_zone = "top"
            elif "dpad_down" in acts and self.upd_list_idx < len(self.upd_candidates) - 1:
                self.upd_list_idx += 1
                _ensure_scroll()
            elif "confirm" in acts and self.upd_candidates:
                self._begin_install_candidate(self.upd_candidates[self.upd_list_idx])

    def draw_updates(self, surf: pygame.Surface) -> None:
        bg_col, card_col, sel_col, brd_col = self._theme_colors()
        surf.fill(bg_col)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 22)
        b_font = self.assets.font("Roboto-Regular.ttf", 14)
        s_font = self.assets.font("Roboto-Regular.ttf", 11)

        ico = pygame.transform.smoothscale(self.assets.img("SettingsButton.png"), (48, 48))
        surf.blit(ico, (NATIVE_W // 2 - 24, 12))
        self._blit_text_centered(surf, h_font.render("System Updates", True, (255, 255, 255)), (NATIVE_W // 2, 66))
        self._blit_text_centered(surf, s_font.render(f"Current: FlipX v{APP_VERSION}   |   {self.upd_sub_status}", True, (195, 215, 240)), (NATIVE_W // 2, 132))

        btn_specs = [(pygame.Rect(110, 86, 196, 32), "Rescan Storage"), (pygame.Rect(334, 86, 196, 32), "Check Online")]
        for i, (br, label) in enumerate(btn_specs):
            is_foc = (not self.upd_close_focused) and (self.upd_focus_zone == "top") and (self.upd_top_idx == i)
            pygame.draw.rect(surf, sel_col if is_foc else card_col, br, border_radius=8)
            pygame.draw.rect(surf, (255, 225, 100) if is_foc else brd_col, br, 2 if is_foc else 1, border_radius=8)
            _tlbl_s = b_font.render(label, True, (255, 255, 255))
            surf.blit(_tlbl_s, _tlbl_s.get_rect(center=(br.centerx, br.centery + 1)))

        if self.upd_scanning and self.upd_scan_current:
            sc_txt = f"Scanning storage ({self.upd_scan_dirs:,} folders checked)..."
            self._blit_text_centered(surf, s_font.render(sc_txt, True, (145, 220, 255)), (NATIVE_W // 2, 150))

        max_vis = 4
        if not self.upd_candidates:
            empty_msg = f"Scanning storage for FlipX & GitHub Repo ZIPs..." if self.upd_scanning else f"Place XInitiative_GitHub_Repo.zip or {UPDATE_ZIP_NAME} anywhere & rescan."
            box = pygame.Rect(44, 166 + 30, 552, 100)
            pygame.draw.rect(surf, card_col, box, border_radius=8)
            pygame.draw.rect(surf, brd_col, box, 1, border_radius=8)
            self._blit_text_centered(surf, b_font.render("Scanning..." if self.upd_scanning else "No Updates Found", True, (235, 242, 255)), (box.centerx, box.centery - 14))
            self._blit_text_centered(surf, s_font.render(empty_msg, True, (175, 195, 220)), (box.centerx, box.centery + 14))
        else:
            for vis_i in range(max_vis):
                idx = self.upd_scroll + vis_i
                if idx >= len(self.upd_candidates):
                    break
                c = self.upd_candidates[idx]
                ry = 166 + vis_i * (64 + 8)
                r = pygame.Rect(44, ry, 552, 64)
                is_sel = (not self.upd_close_focused) and (self.upd_focus_zone == "list") and (self.upd_list_idx == idx)
                pygame.draw.rect(surf, sel_col if is_sel else card_col, r, border_radius=8)
                pygame.draw.rect(surf, (255, 225, 100) if is_sel else brd_col, r, 2 if is_sel else 1, border_radius=8)

                badge_col = (120, 245, 175) if c["is_newer"] else ((140, 215, 255) if c["is_update"] else (180, 190, 210))
                t_surf = b_font.render(c["title"], True, (255, 255, 255))
                surf.blit(t_surf, t_surf.get_rect(midleft=(r.x + 14, r.centery)))

                b_surf = s_font.render(c["badge"], True, badge_col)
                surf.blit(b_surf, b_surf.get_rect(topright=(r.right - 14, r.y + 12)))
                act_surf = s_font.render("Install & Restart ->" if is_sel else "Select", True, (255, 225, 100) if is_sel else (200, 215, 235))
                surf.blit(act_surf, act_surf.get_rect(bottomright=(r.right - 14, r.bottom - 12)))

        hint = "Select a verified package to install & restart   |   Esc / B: Back"
        self._blit_text_centered(surf, s_font.render(hint, True, (155, 175, 205)), (NATIVE_W // 2, 452))

        self.btn_upd_close.draw(surf)
        if self.ctrl.active_device() and self.upd_close_focused:
            pygame.draw.rect(surf, (255, 225, 100), self.btn_upd_close.rect.inflate(6, 6), 3, border_radius=10)

        if self.upd_confirm_item is not None:
            dim = pygame.Surface((NATIVE_W, NATIVE_H), pygame.SRCALPHA)
            dim.fill((0, 0, 0, 170))
            surf.blit(dim, (0, 0))
            cbox = pygame.Rect(90, 150, 460, 180)
            pygame.draw.rect(surf, card_col, cbox, border_radius=12)
            pygame.draw.rect(surf, (255, 225, 100), cbox, 2, border_radius=12)
            ci = self.upd_confirm_item
            self._blit_text_centered(surf, h_font.render("Install Update?", True, (255, 255, 255)), (cbox.centerx, cbox.y + 36))
            self._blit_text_centered(surf, b_font.render(f"{ci['title']} ({ci['source']})", True, (150, 235, 255)), (cbox.centerx, cbox.y + 72))
            msg = "This will close, update all files, and reopen the app." if not self.upd_installing else self.upd_sub_status
            self._blit_text_centered(surf, s_font.render(msg, True, (220, 230, 245)), (cbox.centerx, cbox.y + 98))

            if not self.upd_installing:
                btn_y = cbox.bottom - 56
                btn_h = 38
                ok_r = pygame.Rect(cbox.x + 28, btn_y, 190, btn_h)
                cancel_r = pygame.Rect(cbox.right - 218, btn_y, 190, btn_h)
                for bi, (br, blabel) in enumerate(((ok_r, "Install & Restart"), (cancel_r, "Cancel"))):
                    isel = self.upd_confirm_idx == bi
                    bg_b = (48, 128, 86) if (bi == 0 and isel) else (sel_col if isel else bg_col)
                    pygame.draw.rect(surf, bg_b, br, border_radius=8)
                    pygame.draw.rect(surf, (255, 225, 100) if isel else brd_col, br, 2 if isel else 1, border_radius=8)
                    _blbl_s = b_font.render(blabel, True, (255, 255, 255))
                    surf.blit(_blbl_s, _blbl_s.get_rect(center=(br.centerx, br.centery + 1)))

    def _init_updater_state(self) -> None:
        self.upd_status = "Checking for system updates..."
        self.upd_detail = f"FlipX v{APP_VERSION}"
        self.upd_progress = 0.08
        self.upd_done = False
        self.upd_done_timer = 0.0
        self.upd_restart_ready = False
        self.upd_anim_t = 0.0
        self.upd_prompt_item: dict | None = None
        self.system_update_available = False
        self.system_update_version = ""
        self.system_update_cand = None
        self.upd_prompt_idx = 0  # 0 = Install Update, 1 = Skip
        self.upd_installing = False

    def _find_quick_local_update(self) -> dict | None:
        import tempfile, zipfile
        repo_zip_l = "xinitiative_github_repo.zip"
        target_zip_l = UPDATE_ZIP_NAME.lower()
        skip_dirs = {
            "windows", "program files", "program files (x86)", "programdata",
            "$recycle.bin", "system volume information", "recovery", "perflogs",
            "msocache", "proc", "sys", "dev", "run", ".git", "node_modules",
            "__pycache__", ".cache", "venv", ".venv", "site-packages",
            "winsxs", "appdata", "library",
        }
        roots = self._get_storage_roots()
        stage_dir = Path(tempfile.mkdtemp(prefix="xinit_upd_"))
        visited_dirs: set[str] = set()
        candidates: list[dict] = []
        dirs_scanned = 0

        for root in roots:
            try:
                for dirpath, dirnames, filenames in os.walk(str(root), topdown=True, onerror=lambda _e: None):
                    norm_dp = os.path.normcase(os.path.realpath(dirpath))
                    if norm_dp in visited_dirs:
                        dirnames[:] = []
                        continue
                    visited_dirs.add(norm_dp)

                    dirnames[:] = [
                        d for d in dirnames
                        if d.lower() not in skip_dirs and not d.lower().startswith("xinit_upd_")
                    ]

                    dirs_scanned += 1
                    if dirs_scanned % 80 == 1:
                        self.upd_detail = f"Scanning storage ({dirs_scanned:,} folders checked)..."

                    for fn in filenames:
                        fnl = fn.lower()
                        if fnl != repo_zip_l and fnl != target_zip_l:
                            continue
                        p = Path(dirpath) / fn
                        if fnl == repo_zip_l:
                            try:
                                with zipfile.ZipFile(p, "r") as rzf:
                                    rnames = rzf.namelist()
                                    ver_m = ""
                                    sha_m = ""
                                    for rn in rnames:
                                        if Path(rn.replace(chr(92), "/")).name.lower() == "version.json":
                                            try:
                                                m = json.loads(rzf.read(rn).decode("utf-8"))
                                                entry = m.get(SYSTEM_KEY, {}) if isinstance(m, dict) else {}
                                                if isinstance(entry, dict):
                                                    ver_m = str(entry.get("version") or m.get("version") or "")
                                                    sha_m = str(entry.get("sha256") or "")
                                            except Exception:
                                                pass
                                            break
                                    for rn in rnames:
                                        if Path(rn.replace(chr(92), "/")).name.lower() == target_zip_l:
                                            ext_path = stage_dir / f"boot_{abs(hash(str(p))) & 0xFFFFFF}_{UPDATE_ZIP_NAME}"
                                            ext_path.write_bytes(rzf.read(rn))
                                            cand = self._verify_update_zip(
                                                ext_path,
                                                source_label="GitHub Repo ZIP",
                                                expected_version=ver_m,
                                                expected_sha=sha_m,
                                                outer_repo_zip=str(p),
                                            )
                                            if cand:
                                                candidates.append(cand)
                                            break
                            except Exception:
                                pass
                        elif fnl == target_zip_l:
                            cand = self._verify_update_zip(p, source_label="Local Update ZIP")
                            if cand:
                                candidates.append(cand)
            except Exception:
                continue

        newer = [c for c in candidates if c.get("is_newer")]
        if not newer:
            return None
        newer.sort(key=lambda c: (self._parse_ver_tuple(str(c.get("version", ""))), int(c.get("size_bytes", 0))), reverse=True)
        return newer[0]

    def _start_updater_thread(self) -> None:
        import tempfile, urllib.error

        def _worker() -> None:
            try:
                def _try_local_fallback() -> bool:
                    self.upd_status = "Checking for local repo update..."
                    self.upd_detail = "Looking for XInitiative_GitHub_Repo.zip"
                    self.upd_progress = 0.65
                    local_cand = self._find_quick_local_update()
                    if local_cand is not None:
                        self.upd_prompt_item = local_cand
                        self.system_update_available = True
                        self.system_update_version = str(local_cand.get("version", ""))
                        self.system_update_cand = local_cand
                        self.upd_prompt_idx = 0
                        self.upd_status = f"Verified update ready: v{local_cand['version']}"
                        self.upd_detail = f"{local_cand['source']} | SHA {local_cand['sha256'][:8]}"
                        self.upd_progress = 1.0
                        return True
                    return False

                # 1) Online check FIRST (GitHub Releases -> raw version.json -> server fallback)
                self.upd_status = "Checking online for updates..."
                self.upd_detail = f"{GITHUB_REPO or SERVER_URL}"
                self.upd_progress = 0.25
                info = None
                dl_url = ""

                if GITHUB_REPO and "/" in GITHUB_REPO:
                    try:
                        gh_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
                        req = urllib.request.Request(
                            gh_url,
                            headers={"User-Agent": f"{APP_VERSION}-{SYSTEM_KEY}-Updater", "Accept": "application/vnd.github+json"},
                        )
                        with urllib.request.urlopen(req, timeout=8) as resp:
                            rel = json.loads(resp.read().decode("utf-8"))
                        tag = str(rel.get("tag_name") or "").lstrip("vV") or APP_VERSION
                        for asset in rel.get("assets", []):
                            if str(asset.get("name", "")).lower() == UPDATE_ZIP_NAME.lower():
                                info = {
                                    "available": True,
                                    "version": tag,
                                    "sha256": "",
                                    "size_bytes": int(asset.get("size", 0) or 0),
                                    "source": "GitHub Release",
                                }
                                dl_url = str(asset.get("browser_download_url", ""))
                                break
                    except Exception:
                        info = None

                if info is None and GITHUB_REPO and "/" in GITHUB_REPO:
                    try:
                        raw_base = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main"
                        _cb = int(time.time())
                        req = urllib.request.Request(
                            f"https://github.com/{GITHUB_REPO}/raw/main/version.json?_t={_cb}",
                            headers={"User-Agent": f"{APP_VERSION}-{SYSTEM_KEY}-Updater", "Cache-Control": "no-cache", "Pragma": "no-cache"},
                        )
                        with urllib.request.urlopen(req, timeout=8) as resp:
                            m = json.loads(resp.read().decode("utf-8"))
                        entry = m.get(SYSTEM_KEY, {}) if isinstance(m, dict) else {}
                        if isinstance(entry, dict) and (entry.get("filename") or entry.get("file") or entry.get("version") or m.get("version")):
                            zname = str(entry.get("filename") or entry.get("file") or UPDATE_ZIP_NAME)
                            info = {
                                "available": True,
                                "version": str(entry.get("version") or m.get("version") or APP_VERSION),
                                "sha256": str(entry.get("sha256") or ""),
                                "size_bytes": int(entry.get("size_bytes", 0) or 0),
                                "source": "GitHub Main",
                            }
                            dl_url = f"{raw_base}/{zname}"
                    except Exception:
                        info = None

                if info is None:
                    st, srv_info = api_request("GET", f"/api/updates/{SYSTEM_KEY}/latest")
                    if st == 200 and isinstance(srv_info, dict):
                        info = srv_info
                        if srv_info.get("available"):
                            dl_url = f"{SERVER_URL}{srv_info.get('download_url') or f'/api/updates/{SYSTEM_KEY}/download'}"
                    else:
                        if _try_local_fallback():
                            return
                        self.upd_status = "No update found - starting system..."
                        self.upd_detail = f"Running FlipX v{APP_VERSION}"
                        self.upd_progress = 1.0
                        self.upd_done = True
                        return

                if not info.get("available") or not dl_url:
                    if _try_local_fallback():
                        return
                    self.upd_status = f"FlipX is up to date!"
                    self.upd_detail = f"Version v{APP_VERSION}"
                    self.upd_progress = 1.0
                    self.upd_done = True
                    return

                remote_ver = str(info.get("version") or APP_VERSION)
                remote_sha = str(info.get("sha256") or "")
                if not self._is_newer_ver(remote_ver, APP_VERSION):
                    self.upd_status = "Up to date - skipping updater..."
                    self.upd_detail = f"Version v{APP_VERSION}"
                    self.upd_progress = 1.0
                    self.upd_done = True
                    self.upd_done_timer = 0.05
                    return
                state = load_json(UPDATE_STATE_FILE, {})
                if (
                    remote_sha
                    and str(state.get("sha256", "")).lower() == remote_sha.lower()
                    and str(state.get("version", "")) == remote_ver
                ):
                    self.upd_status = f"FlipX is up to date!"
                    self.upd_detail = f"Version v{remote_ver}"
                    self.upd_progress = 1.0
                    self.upd_done = True
                    return

                # Download to staging dir and verify before prompting
                self.upd_status = f"Downloading v{remote_ver} for verification..."
                self.upd_detail = f"{info.get('source', 'Online')} | {max(1, int(info.get('size_bytes', 0)) // 1024)} KB"
                self.upd_progress = 0.72
                _dl_fetch = dl_url + (("&" if "?" in dl_url else "?") + f"_t={int(time.time())}") if "raw.githubusercontent.com" in dl_url else dl_url
                req = urllib.request.Request(_dl_fetch, headers={"User-Agent": f"FlipX-Updater/{APP_VERSION}", "Cache-Control": "no-cache", "Pragma": "no-cache"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    raw = resp.read()

                stage_dir = Path(tempfile.mkdtemp(prefix="xinit_upd_"))
                dl_path = stage_dir / UPDATE_ZIP_NAME
                dl_path.write_bytes(raw)
                cand = self._verify_update_zip(
                    dl_path,
                    source_label=str(info.get("source") or "Online"),
                    expected_version=remote_ver,
                    expected_sha=remote_sha,
                )
                if not cand:
                    self.upd_status = "Update failed verification - skipped."
                    self.upd_detail = f"Running FlipX v{APP_VERSION}"
                    self.upd_progress = 1.0
                    self.upd_done = True
                    return

                if not cand.get("is_newer"):
                    self.upd_status = f"FlipX is up to date!"
                    self.upd_detail = f"Version v{APP_VERSION}"
                    self.upd_progress = 1.0
                    self.upd_done = True
                    return

                # Prompt user instead of auto-installing
                self.upd_prompt_item = cand
                self.system_update_available = True
                self.system_update_version = str(cand.get("version", ""))
                self.system_update_cand = cand
                self.upd_prompt_idx = 0
                self.upd_status = f"Verified update ready: v{cand['version']}"
                self.upd_detail = f"{cand['source']} | SHA {cand['sha256'][:8]}"
                self.upd_progress = 1.0
            except urllib.error.HTTPError as exc:
                self.upd_status = "No online update available - starting..."
                self.upd_detail = f"Server returned HTTP {exc.code} (v{APP_VERSION})"
                self.upd_progress = 1.0
                self.upd_done = True
            except Exception as exc:
                self.upd_status = "Update check skipped - starting system..."
                self.upd_detail = str(exc).replace("\\", "/")[:56]
                self.upd_progress = 1.0
                self.upd_done = True

        threading.Thread(target=_worker, daemon=True).start()

    def _install_prompted_update(self) -> None:
        cand = self.upd_prompt_item
        if not cand or self.upd_installing:
            return
        self.upd_installing = True
        self.upd_status = f"Closing to install FlipX v{cand['version']}..."
        self.upd_detail = "Preserving user data and restarting automatically"
        self.upd_progress = 0.9
        try:
            self._launch_detached_updater(cand, restart_after=True)
            self.upd_restart_ready = True
            self.upd_done = True
            self.upd_done_timer = 0.55
        except Exception as exc:
            self.upd_installing = False
            self.upd_prompt_item = None
            self.upd_status = "Install failed - starting current version"
            self.upd_detail = str(exc).replace("\\", "/")[:56]
            self.upd_progress = 1.0
            self.upd_done = True

    def _finish_updater(self) -> None:
        if self.upd_restart_ready:
            pygame.quit()
            sys.exit(0)
        self.scene = "HOME" if self.account.get("created") else "ACCOUNT"
        if self.scene == "HOME":
            self._init_home()
        else:
            self._init_account()

    def update_updater(self, dt: float, events: list[pygame.event.Event]) -> None:
        self.upd_anim_t += dt
        mouse_pos = getattr(self, "_last_mouse_pos", (-999, -999))
        cx, cy = NATIVE_W // 2, NATIVE_H // 2
        box = pygame.Rect(cx - 520 // 2, cy - 264 // 2, 520, 264)
        btn_y = box.bottom - (78)
        ok_r = pygame.Rect(cx - 190 - 12, btn_y, 190, 38)
        skip_r = pygame.Rect(cx + 12, btn_y, 190, 38)

        if self.upd_prompt_item is not None and not self.upd_installing:
            for ev in events:
                if ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_ESCAPE:
                        self.play_sfx("prev")
                        self.upd_prompt_item = None
                        if getattr(self, "system_update_available", False):
                            self.set_status(f"Update v{self.system_update_version} skipped — required for Shop & web games.", 4.0)
                        self._finish_updater()
                        return
                    elif ev.key in (pygame.K_LEFT, pygame.K_RIGHT):
                        self.upd_prompt_idx = 1 - self.upd_prompt_idx
                        self.play_sfx("select")
                    elif ev.key in (pygame.K_RETURN, pygame.K_SPACE):
                        if self.upd_prompt_idx == 0:
                            self.play_sfx("press")
                            self._install_prompted_update()
                        else:
                            self.play_sfx("prev")
                            self.upd_prompt_item = None
                            self._finish_updater()
                        return
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if ok_r.collidepoint(mouse_pos):
                        self.play_sfx("press")
                        self._install_prompted_update()
                        return
                    elif skip_r.collidepoint(mouse_pos):
                        self.play_sfx("prev")
                        self.upd_prompt_item = None
                        if getattr(self, "system_update_available", False):
                            self.set_status(f"Update v{self.system_update_version} skipped — required for Shop & web games.", 4.0)
                        self._finish_updater()
                        return
            acts = self.ctrl_actions
            if "dpad_left" in acts or "dpad_right" in acts:
                self.upd_prompt_idx = 1 - self.upd_prompt_idx
            elif "back" in acts:
                self.play_sfx("prev")
                self.upd_prompt_item = None
                self._finish_updater()
            elif "confirm" in acts:
                if self.upd_prompt_idx == 0:
                    self.play_sfx("press")
                    self._install_prompted_update()
                else:
                    self.play_sfx("prev")
                    self.upd_prompt_item = None
                    self._finish_updater()
            return

        for ev in events:
            if ev.type == pygame.KEYDOWN and ev.key in (pygame.K_RETURN, pygame.K_SPACE, pygame.K_ESCAPE):
                if not self.upd_restart_ready and not self.upd_installing:
                    self._finish_updater()
                    return
        if self.ctrl_actions & {"confirm", "back"} and not self.upd_restart_ready and not self.upd_installing:
            self._finish_updater()
            return
        if self.upd_done:
            self.upd_done_timer += dt
            if self.upd_done_timer >= 0.9:
                self._finish_updater()

    def draw_updater(self, surf: pygame.Surface) -> None:
        bg, panel, card, accent = self._theme_colors()
        surf.fill(bg)
        h_font = self.assets.font("FOT-KokinEdo Std EB.otf", 26)
        b_font = self.assets.font("Roboto-Regular.ttf", 15)
        s_font = self.assets.font("Roboto-Regular.ttf", 12)
        cx, cy = NATIVE_W // 2, NATIVE_H // 2

        box = pygame.Rect(cx - 520 // 2, cy - 264 // 2, 520, 264)
        pygame.draw.rect(surf, panel, box, border_radius=16)
        pygame.draw.rect(surf, accent, box, 2, border_radius=16)

        self._blit_text_centered(surf, h_font.render("FlipX System Updater", True, (255, 255, 255)), (cx, box.y + 42))
        self._blit_text_centered(surf, b_font.render(self.upd_status, True, (235, 242, 255)), (cx, cy - 22))
        self._blit_text_centered(surf, s_font.render(self.upd_detail, True, (185, 205, 232)), (cx, cy + 6))

        if self.upd_prompt_item is not None and not self.upd_installing:
            btn_y = box.bottom - (78)
            ok_r = pygame.Rect(cx - 190 - 12, btn_y, 190, 38)
            skip_r = pygame.Rect(cx + 12, btn_y, 190, 38)
            for bi, (br, label) in enumerate(((ok_r, "Install Update"), (skip_r, "Skip"))):
                isel = self.upd_prompt_idx == bi
                bg_b = (48, 128, 86) if (bi == 0 and isel) else (accent if isel else card)
                pygame.draw.rect(surf, bg_b, br, border_radius=10)
                pygame.draw.rect(surf, (255, 225, 100) if isel else (220, 232, 250), br, 2 if isel else 1, border_radius=10)
                _lbl_s = b_font.render(label, True, (255, 255, 255))
                surf.blit(_lbl_s, _lbl_s.get_rect(center=(br.centerx, br.centery + 1)))
            self._blit_text_centered(surf, s_font.render("Install verified update now, or skip to launch.", True, (155, 175, 205)), (cx, box.bottom - 18))
        else:
            bar_bg = pygame.Rect(cx - 420 // 2, box.bottom - 68, 420, 18)
            pygame.draw.rect(surf, card, bar_bg, border_radius=18 // 2)
            fill_w = max(18, int(420 * max(0.05, min(1.0, self.upd_progress))))
            pygame.draw.rect(surf, accent, (bar_bg.x, bar_bg.y, fill_w, 18), border_radius=18 // 2)
            pygame.draw.rect(surf, (235, 242, 255), bar_bg, 1, border_radius=18 // 2)

            hint = "Installing..." if (self.upd_restart_ready or self.upd_installing) else "Press A / Enter / Esc to skip"
            self._blit_text_centered(surf, s_font.render(hint, True, (155, 175, 205)), (cx, box.bottom - 26))

    def _get_game_download_state(self, game: dict[str, Any]) -> dict[str, Any] | None:
        dls = getattr(self, "active_game_downloads", None)
        if not dls or not isinstance(game, dict):
            return None
        gid = str(game.get("id", "")).strip().lower()
        slug = _slugify(game.get("title", "")).lower()
        for k, st in dls.items():
            kl = str(k).strip().lower()
            if (gid and kl == gid) or (slug and kl == slug) or (kl == "rise_of_lyric" and slug == "rise-of-lyric"):
                return st
        return None

    def _grey_surface(self, src_s: pygame.Surface) -> pygame.Surface:
        out = src_s.copy()
        try:
            dim = pygame.Surface(out.get_size(), pygame.SRCALPHA)
            dim.fill((60, 66, 76, 165))
            out.blit(dim, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
            tint = pygame.Surface(out.get_size(), pygame.SRCALPHA)
            tint.fill((90, 96, 108, 120))
            out.blit(tint, (0, 0))
        except Exception:
            pass
        return out

    def _draw_tile_dl_bar(self, surf: pygame.Surface, rect: pygame.Rect, dl_st: dict[str, Any]) -> None:
        pct = max(0.0, min(1.0, float(dl_st.get("progress", 0.0) or 0.0)))
        phase = str(dl_st.get("phase", "downloading"))
        bar_h = 6 if NATIVE_W <= 640 else 8
        bar_r = pygame.Rect(rect.x, rect.y, rect.w, bar_h)
        pygame.draw.rect(surf, (18, 24, 38), bar_r, border_radius=bar_h // 2)
        fill_w = int(bar_r.w * (1.0 if phase == "extracting" else pct))
        if fill_w > 0:
            pygame.draw.rect(surf, (88, 224, 148), pygame.Rect(bar_r.x, bar_r.y, fill_w, bar_r.h), border_radius=bar_h // 2)
        pygame.draw.rect(surf, (140, 210, 255), bar_r, 1, border_radius=bar_h // 2)
        lf = self.assets.font("Roboto-Regular.ttf", 10 if NATIVE_W <= 640 else 12)
        lbl = "Extracting..." if phase == "extracting" else f"{int(pct * 100)}%"
        self._blit_text_centered(surf, lf.render(lbl, True, (220, 248, 232)), (bar_r.centerx, bar_r.bottom + (8 if NATIVE_W <= 640 else 11)))

    def _fade_out_for_launch(self, game_title: str = "", duration: float = 0.42) -> None:
        try:
            snap = self.canvas.copy()
            f_t = self.assets.font("Roboto-Regular.ttf", 16 if NATIVE_W <= 640 else 24)
            _bg, _panel, _card, accent = self._theme_colors()
            steps = max(12, int(duration * 60))
            ov = pygame.Surface((NATIVE_W, NATIVE_H), pygame.SRCALPHA)
            for i in range(1, steps + 1):
                pygame.event.pump()
                p = i / float(steps)
                alpha = int(255 * (p * p * (3.0 - 2.0 * p)))
                self.canvas.blit(snap, (0, 0))
                ov.fill((0, 0, 0, min(255, alpha)))
                self.canvas.blit(ov, (0, 0))
                if game_title and p > 0.35:
                    ta = int(255 * min(1.0, (p - 0.35) / 0.45))
                    ts = f_t.render(f"Launching {game_title}...", True, accent)
                    ts.set_alpha(ta)
                    self.canvas.blit(ts, ts.get_rect(center=(NATIVE_W // 2, NATIVE_H // 2)))
                win_w, win_h = self.window.get_size()
                if (win_w, win_h) != (NATIVE_W, NATIVE_H):
                    self.window.blit(pygame.transform.scale(self.canvas, (win_w, win_h)), (0, 0))
                else:
                    self.window.blit(self.canvas, (0, 0))
                pygame.display.flip()
                self.clock.tick(60)
        except Exception:
            pass

    def _pid_has_visible_window(self, pid: int) -> bool:
        if platform.system() != "Windows" or not pid:
            return False
        try:
            import ctypes
            from ctypes import wintypes
            found = [False]
            EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

            def _cb(hwnd: int, _lparam: int) -> bool:
                if ctypes.windll.user32.IsWindowVisible(hwnd):
                    wpid = wintypes.DWORD(0)
                    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                    if wpid.value == pid:
                        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
                        if length > 0:
                            found[0] = True
                            return False
                return True

            ctypes.windll.user32.EnumWindows(EnumWindowsProc(_cb), 0)
            return found[0]
        except Exception:
            return False

    def _finish_launched_game(self, exit_code: int | None = None) -> None:
        if getattr(self, "active_native_save_ctx", None):
            try:
                _capture_native_save_slot(*self.active_native_save_ctx)
            except Exception:
                pass
            self.active_native_save_ctx = None
        elapsed = max(0.0, time.time() - self.launch_start_ts)
        title = getattr(self, "_launch_wait_title", "Game")
        if 0 <= self.launched_game_idx < len(self.installed_games):
            g = self.installed_games[self.launched_game_idx]
            title = str(g.get("title", title))
            g["time_played_sec"] = float(g.get("time_played_sec", 0.0)) + elapsed
            save_json(INSTALLED_GAMES_FILE, self.installed_games)
        self.launched_proc = None
        self._launch_win_seen = False
        self._send_heartbeat(status="online", current_game="")
        if exit_code not in (None, 0):
            self.set_status(f"{title} exited (code {exit_code}).", 4.0)
        self.scene = "HOME"

    def _update_game_launching(self, dt: float, events: list[pygame.event.Event]) -> None:
        proc = self.launched_proc
        if proc is None:
            self.scene = "HOME"
            return
        self._launch_wait_elapsed = max(0.0, time.time() - self.launch_start_ts)
        self._launch_win_check_timer += dt

        rc = proc.poll()
        if rc is not None:
            self._finish_launched_game(rc)
            return

        # Periodically check on Windows whether the slow-starting game window has appeared yet
        if platform.system() == "Windows" and not self._launch_win_seen and self._launch_win_check_timer >= 0.5:
            self._launch_win_check_timer = 0.0
            if self._pid_has_visible_window(proc.pid):
                self._launch_win_seen = True

        # Allow manual bail-out back to menu after 3s if a game ever gets stuck
        for ev in events:
            if ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE and self._launch_wait_elapsed >= 3.0:
                self.set_status(f"Returned to menu ({self._launch_wait_title} still running).", 3.5)
                self.launched_proc = None
                self._send_heartbeat(status="online", current_game="")
                self.scene = "HOME"
                return

    def _draw_game_launching(self, surf: pygame.Surface) -> None:
        surf.fill((0, 0, 0))
        _bg, _panel, _card, accent = self._theme_colors()
        title = getattr(self, "_launch_wait_title", "Game") or "Game"
        elapsed = getattr(self, "_launch_wait_elapsed", 0.0)
        win_seen = getattr(self, "_launch_win_seen", False)

        f_title = self.assets.font("Roboto-Regular.ttf", 18 if NATIVE_W <= 640 else 28)
        f_sub = self.assets.font("Roboto-Regular.ttf", 12 if NATIVE_W <= 640 else 17)
        f_hint = self.assets.font("Roboto-Regular.ttf", 10 if NATIVE_W <= 640 else 13)

        cx, cy = NATIVE_W // 2, NATIVE_H // 2
        if win_seen:
            main_txt = f"Playing {title}..."
            sub_txt = "Close the game to return to menu"
        else:
            dots = "." * (int(elapsed * 2.0) % 4)
            main_txt = f"Launching {title}{dots}"
            sub_txt = f"Waiting for game window... {int(elapsed)}s"

        ts = f_title.render(main_txt, True, accent)
        surf.blit(ts, ts.get_rect(center=(cx, cy - (12 if NATIVE_W <= 640 else 18))))

        ss = f_sub.render(sub_txt, True, (185, 195, 215))
        surf.blit(ss, ss.get_rect(center=(cx, cy + (16 if NATIVE_W <= 640 else 24))))

        # Smooth pulsing progress bar underneath
        bw = 180 if NATIVE_W <= 640 else 300
        bh = 4 if NATIVE_W <= 640 else 6
        br = pygame.Rect(cx - bw // 2, cy + (36 if NATIVE_W <= 640 else 50), bw, bh)
        pygame.draw.rect(surf, (30, 34, 44), br, border_radius=bh // 2)
        seg_w = int(bw * 0.28)
        pos = ((elapsed * 1.1) % 1.4) - 0.2
        px = br.x + int(pos * bw)
        clip = surf.get_clip()
        surf.set_clip(br)
        pygame.draw.rect(surf, accent, pygame.Rect(px, br.y, seg_w, bh), border_radius=bh // 2)
        surf.set_clip(clip)

        if elapsed >= 3.0:
            hs = f_hint.render("Press Esc to return to menu", True, (115, 125, 145))
            surf.blit(hs, hs.get_rect(center=(cx, NATIVE_H - (22 if NATIVE_W <= 640 else 32))))

    def _update_launcher_banner(self, dt: float, events: list[pygame.event.Event]) -> None:
        self._banner_timer = getattr(self, "_banner_timer", 0.0) + dt
        skip = False
        for ev in events:
            if ev.type == pygame.KEYDOWN and ev.key in (pygame.K_RETURN, pygame.K_SPACE, pygame.K_ESCAPE):
                skip = True
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                skip = True
        min_dur = getattr(self, "_banner_duration", 1.90)
        max_wait = getattr(self, "_banner_max_wait", 4.50)
        if not skip and self._banner_timer < min_dur:
            return
        if getattr(self, "_banner_skip_upd", False):
            self.scene = "HOME" if self.account.get("created") else "ACCOUNT"
            return
        if getattr(self, "upd_done", False):
            if getattr(self, "upd_prompt_item", None) is not None:
                self.scene = "UPDATER"
            else:
                self.scene = "HOME" if self.account.get("created") else "ACCOUNT"
            return
        # Still checking in the background: stay on the themed banner until max_wait or skip
        if skip or self._banner_timer >= max_wait:
            self.scene = "UPDATER"

    def _draw_launcher_banner(self, surf: pygame.Surface) -> None:
        bg_col, panel_col, card_col, accent = self._theme_colors()
        self._draw_theme_bg(surf)
        t = getattr(self, "_banner_timer", 0.0)
        dur = max(0.5, getattr(self, "_banner_duration", 1.90))
        p = max(0.0, min(1.0, t / dur))
        # Smooth fade-in then subtle hold then gentle fade-out to updater
        if p < 0.25:
            a = p / 0.25
        elif p > 0.80:
            a = max(0.0, (1.0 - p) / 0.20)
        else:
            a = 1.0

        # Subtle themed center banner card
        bw = 420 if NATIVE_W <= 640 else 720
        bh = 190 if NATIVE_W <= 640 else 280
        br = pygame.Rect((NATIVE_W - bw) // 2, (NATIVE_H - bh) // 2, bw, bh)
        card_s = pygame.Surface((bw, bh), pygame.SRCALPHA)
        pygame.draw.rect(card_s, (*panel_col, int(228 * a)), (0, 0, bw, bh), border_radius=18)
        pygame.draw.rect(card_s, (*accent, int(245 * a)), (0, 0, bw, bh), 2 if NATIVE_W <= 640 else 3, border_radius=18)
        surf.blit(card_s, br.topleft)

        # Glowing top accent line
        line_w = int((bw - 64) * min(1.0, p * 1.45))
        if line_w > 0:
            lr = pygame.Rect(br.centerx - line_w // 2, br.y + (18 if NATIVE_W <= 640 else 26), line_w, 3)
            pygame.draw.rect(surf, accent, lr, border_radius=2)

        hf = self.assets.font("FOT-KokinEdo Std EB.otf", 34 if NATIVE_W <= 640 else 56)
        sf = self.assets.font("Roboto-Regular.ttf", 13 if NATIVE_W <= 640 else 19)
        tf = self.assets.font("Roboto-Regular.ttf", 11 if NATIVE_W <= 640 else 15)

        title_s = hf.render("FlipX", True, (255, 255, 255))
        title_s.set_alpha(int(255 * a))
        surf.blit(title_s, title_s.get_rect(center=(br.centerx, br.centery - (22 if NATIVE_W <= 640 else 34))))

        theme_lbl = str(self.sys_settings.get("theme", "classic")).replace("_", " ").title()
        sub_s = sf.render(f"XInitiative System  |  v{APP_VERSION}  |  {theme_lbl}", True, accent)
        sub_s.set_alpha(int(235 * a))
        surf.blit(sub_s, sub_s.get_rect(center=(br.centerx, br.centery + (18 if NATIVE_W <= 640 else 26))))

        # Initializing progress bar
        pw = bw - (84 if NATIVE_W <= 640 else 140)
        ph = 6 if NATIVE_W <= 640 else 9
        pr = pygame.Rect(br.centerx - pw // 2, br.bottom - (44 if NATIVE_W <= 640 else 64), pw, ph)
        pygame.draw.rect(surf, (18, 24, 38), pr, border_radius=ph // 2)
        fw = int(pr.w * min(1.0, p * 1.15))
        if fw > 0:
            pygame.draw.rect(surf, accent, pygame.Rect(pr.x, pr.y, fw, pr.h), border_radius=ph // 2)
        st_lbl = "Initializing system..." if p < 0.72 else "Checking for updates..."
        st_s = tf.render(st_lbl, True, (205, 222, 245))
        st_s.set_alpha(int(230 * a))
        surf.blit(st_s, st_s.get_rect(center=(br.centerx, pr.bottom + (16 if NATIVE_W <= 640 else 22))))

    def run(self) -> None:
        running = True
        while running:
            dt = (self.clock.tick(FPS) / 1000.0) * (1.8 if self.sys_settings.get("fast_anim") else 1.0)
            events = pygame.event.get()
            mouse_pos = self.get_mouse_pos()

            self.heartbeat_timer += dt
            if self.heartbeat_timer >= 15.0:
                self.heartbeat_timer = 0.0
                self._send_heartbeat("online")

            for ev in events:
                if ev.type == pygame.QUIT:
                    running = False

            if self.scene == "CONTROLLER" and self.ctrl_listening:
                self.ctrl_actions = set()
            else:
                self.ctrl_actions, ctrl_notice = self.ctrl.poll_actions(events, dt)
                if ctrl_notice:
                    self.set_status(ctrl_notice, 3.0)
                if self.ctrl_actions & {"dpad_up", "dpad_down", "dpad_left", "dpad_right"}:
                    self.play_sfx("select")

            _raw_dt = dt / (1.8 if self.sys_settings.get("fast_anim") else 1.0)
            _had_input = any(self._is_user_input_event(_ev) for _ev in events) or bool(self.ctrl_actions)
            if _had_input:
                self._inactivity_sec = 0.0
                if getattr(self, "_is_sleeping", False):
                    self._is_sleeping = False
                    self._send_heartbeat("online")
                    self._draw_sleep_screen(self.canvas)
                    events = []
                    self.ctrl_actions = set()
            elif getattr(self, "_is_sleeping", False):
                self._draw_sleep_screen(self.canvas)
                self._present_canvas() if hasattr(self, "_present_canvas") else None
            else:
                _sm = int(self.sys_settings.get("auto_sleep_min", 0) or 0)
                if _sm > 0 and self.scene != "UPDATER":
                    self._inactivity_sec = getattr(self, "_inactivity_sec", 0.0) + _raw_dt
                    if self._inactivity_sec >= _sm * 60.0:
                        self._is_sleeping = True
                        self._inactivity_sec = 0.0
                        self._send_heartbeat("away")
            if getattr(self, "_is_sleeping", False):
                self._draw_sleep_screen(self.canvas)
                self.window.blit(pygame.transform.smoothscale(self.canvas, self.window.get_size()), (0, 0)) if self.canvas.get_size() != self.window.get_size() else self.window.blit(self.canvas, (0, 0))
                pygame.display.flip()
                continue
            self._last_dt = dt
            self._last_mouse_pos = mouse_pos

            if self.vk_active:
                self._update_vk(self.ctrl_actions)
                if self.scene == "ACCOUNT":
                    self.draw_account(self.canvas)
                elif self.scene == "FRIENDS":
                    self.draw_friends(self.canvas)
                self._draw_vk(self.canvas)
            elif self.scene == "LAUNCHER_BANNER":
                self._update_launcher_banner(dt, events)
                self._draw_launcher_banner(self.canvas)
            elif self.scene == "GAME_LAUNCHING":
                self._update_game_launching(dt, events)
                self._draw_game_launching(self.canvas)
            elif self.scene == "UPDATER":
                self.update_updater(dt, events)
                self.draw_updater(self.canvas)
            elif self.scene == "HOME":
                self.update_home(dt, events, mouse_pos)
                self.draw_home(self.canvas)
            elif self.scene == "ACCOUNT":
                self.update_account(dt, events, mouse_pos)
                self.draw_account(self.canvas)
            elif self.scene == "SHOP":
                self.update_shop(dt, events, mouse_pos)
                self.draw_shop(self.canvas)
            elif self.scene == "FRIENDS":
                self.update_friends(dt, events, mouse_pos)
                self.draw_friends(self.canvas)
            elif self.scene == "CONTROLLER":
                self.update_controller(dt, events, mouse_pos)
                self.draw_controller(self.canvas)
            elif self.scene == "SETTINGS":
                self.update_settings(dt, events, mouse_pos)
                self.draw_settings(self.canvas)
            elif self.scene == "UPDATES":
                self.update_updates(dt, events, mouse_pos)
                self.draw_updates(self.canvas)
            elif self.scene == "AVATAR_MAKER":
                self.update_avatar_maker(dt, events, mouse_pos)
                self.draw_avatar_maker(self.canvas)
            elif self.scene == "DATA":
                self.update_data_mgmt(dt, events, mouse_pos)
                self.draw_data_mgmt(self.canvas)
            elif self.scene == "THEME":
                self.update_theme(dt, events, mouse_pos)
                self.draw_theme(self.canvas)
            elif self.scene == "BLUETOOTH":
                self.update_bluetooth(dt, events, mouse_pos)
                self.draw_bluetooth(self.canvas)
            elif self.scene == "ROL_UPDATE":
                self.update_rol_update(dt, events, mouse_pos)
                self.draw_rol_update(self.canvas)

            if self.status_timer > 0:
                self.status_timer -= dt
                st_font = self.assets.font("Roboto-Regular.ttf", 13)
                st_surf = st_font.render(self.status_banner, True, (255, 255, 255))
                bg_r = st_surf.get_rect(center=(NATIVE_W // 2, NATIVE_H - 22)).inflate(20, 10)
                pygame.draw.rect(self.canvas, (24, 30, 44), bg_r, border_radius=6)
                pygame.draw.rect(self.canvas, (90, 140, 240), bg_r, 1, border_radius=6)
                self.canvas.blit(st_surf, st_surf.get_rect(center=bg_r.center))

            if getattr(self, "_rol_bg_active", False) and getattr(self, "_rol_phase", "") in ("downloading", "extracting"):
                _pf = self.assets.font("Roboto-Regular.ttf", 11)
                _tot = int(getattr(self, "_rol_total", 0) or 0)
                _dn = int(getattr(self, "_rol_done", 0) or 0)
                _pct = max(0.0, min(1.0, (_dn / float(_tot)) if _tot > 0 else 0.0))
                _lbl = "RoL: Extracting..." if self._rol_phase == "extracting" else (f"RoL Update: {int(_pct * 100)}%" if _tot > 0 else f"RoL: {_dn / 1048576:.1f} MB")
                _pr = pygame.Rect(NATIVE_W - 156, 8, 148, 28)
                pygame.draw.rect(self.canvas, (20, 28, 44), _pr, border_radius=7)
                pygame.draw.rect(self.canvas, (88, 224, 148), _pr, 1, border_radius=7)
                _br = pygame.Rect(_pr.x + 8, _pr.bottom - 7, _pr.w - 16, 4)
                pygame.draw.rect(self.canvas, (40, 52, 72), _br, border_radius=2)
                _fw = int(_br.w * (1.0 if self._rol_phase == "extracting" else _pct))
                if _fw > 0:
                    pygame.draw.rect(self.canvas, (88, 224, 148), pygame.Rect(_br.x, _br.y, _fw, _br.h), border_radius=2)
                self._blit_text_centered(self.canvas, _pf.render(_lbl, True, (235, 248, 255)), (_pr.centerx, _pr.y + 10))

            if self.sys_settings.get("show_fps"):
                fps_f = self.assets.font("Roboto-Regular.ttf", 11)
                fps_s = fps_f.render(f"{int(self.clock.get_fps())} FPS", True, (180, 240, 190))
                self.canvas.blit(fps_s, (8, NATIVE_H - 22))

            win_w, win_h = self.window.get_size()
            if (win_w, win_h) != (NATIVE_W, NATIVE_H):
                self.window.blit(pygame.transform.scale(self.canvas, (win_w, win_h)), (0, 0))
            else:
                self.window.blit(self.canvas, (0, 0))
            pygame.display.flip()

        if getattr(self, "active_native_save_ctx", None):
            try:
                _capture_native_save_slot(*self.active_native_save_ctx)
            except Exception:
                pass
        self._send_heartbeat("offline")
        pygame.quit()



def _os_move_mouse_rel(dx: float, dy: float) -> None:
    if platform.system() == "Windows":
        try:
            import ctypes
            class _PT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
            pt = _PT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            nx = int(round(pt.x + dx))
            ny = int(round(pt.y + dy))
            sw = ctypes.windll.user32.GetSystemMetrics(0)
            sh = ctypes.windll.user32.GetSystemMetrics(1)
            nx = max(0, min(sw - 1, nx))
            ny = max(0, min(sh - 1, ny))
            ctypes.windll.user32.SetCursorPos(nx, ny)
        except Exception:
            pass


def _os_is_ibeam_cursor() -> bool:
    """Return True if the Windows OS cursor is currently an I-beam (over any text input, including Stripe iframes)."""
    if platform.system() != "Windows":
        return False
    try:
        import ctypes
        class _PT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        class _CURSORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong),
                ("flags", ctypes.c_ulong),
                ("hCursor", ctypes.c_void_p),
                ("ptScreenPos", _PT),
            ]
        ci = _CURSORINFO()
        ci.cbSize = ctypes.sizeof(_CURSORINFO)
        if not ctypes.windll.user32.GetCursorInfo(ctypes.byref(ci)):
            return False
        ibeam_h = ctypes.windll.user32.LoadCursorW(None, 32513)  # IDC_IBEAM
        return bool(ci.hCursor and ibeam_h and int(ci.hCursor) == int(ibeam_h))
    except Exception:
        return False


def _os_mouse_click() -> None:
    if platform.system() == "Windows":
        try:
            import ctypes
            ctypes.windll.user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
            time.sleep(0.025)
            ctypes.windll.user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
        except Exception:
            pass


def _os_mouse_scroll(delta: int) -> None:
    if platform.system() == "Windows":
        try:
            import ctypes
            ctypes.windll.user32.mouse_event(0x0800, 0, 0, int(delta), 0)  # WHEEL
        except Exception:
            pass


def _os_send_vk(vk: int) -> None:
    if platform.system() == "Windows":
        try:
            import ctypes
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
            time.sleep(0.01)
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # KEYUP
        except Exception:
            pass


def _os_send_unicode_char(ch: str) -> None:
    if not ch:
        return
    if platform.system() == "Windows":
        try:
            import ctypes
            KEYEVENTF_UNICODE = 0x0004
            KEYEVENTF_KEYUP = 0x0002
            class _KEYBDINPUT(ctypes.Structure):
                _fields_ = [
                    ("wVk", ctypes.c_ushort),
                    ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]
            class _INPUT_U(ctypes.Union):
                _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
            class _INPUT(ctypes.Structure):
                _fields_ = [("type", ctypes.c_ulong), ("u", _INPUT_U)]
            code = ord(ch)
            inp_dn = _INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)))
            inp_up = _INPUT(type=1, u=_INPUT_U(ki=_KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)))
            arr = (_INPUT * 2)(inp_dn, inp_up)
            ctypes.windll.user32.SendInput(2, ctypes.byref(arr), ctypes.sizeof(_INPUT))
        except Exception:
            pass


def run_osk_overlay(target_hwnd: int = 0) -> None:
    """Compact always-on-top, non-activating pygame OSK that types straight into Stripe iframes."""
    # CRITICAL: Never inherit SDL_VIDEODRIVER=dummy from --checkout-window!
    if os.environ.get("SDL_VIDEODRIVER") == "dummy":
        os.environ.pop("SDL_VIDEODRIVER", None)
    if platform.system() == "Windows":
        os.environ["SDL_VIDEODRIVER"] = "windows"
    # CRITICAL: OSK stays intentionally unfocused so Stripe keeps textbox focus;
    # without this SDL2 env flag, pygame drops all joystick/D-pad events while unfocused!
    os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
    os.environ.setdefault("SDL_VIDEO_WINDOW_POS", "center")
    pygame.init()
    pygame.joystick.init()
    is_sm = NATIVE_W <= 640
    ow, oh = (610, 210) if is_sm else (600, 250)
    surf = pygame.display.set_mode((ow, oh), pygame.NOFRAME)
    pygame.display.set_caption("XInitiative OSK")

    # Force OSK visibly ABOVE the borderless WebView2 window without stealing focus!
    osk_hwnd = None
    osk_x, osk_y = 0, 0
    _win_u32 = None
    if platform.system() == "Windows":
        try:
            import ctypes
            from ctypes import wintypes
            _win_u32 = ctypes.windll.user32
            _win_u32.GetForegroundWindow.restype = wintypes.HWND
            _win_u32.SetForegroundWindow.argtypes = [wintypes.HWND]
            _win_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            _win_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            _win_u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
            _win_u32.GetWindowLongW.restype = ctypes.c_long
            _win_u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
            if hasattr(_win_u32, "SetWindowLongPtrW"):
                _win_u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                _win_u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        except Exception:
            _win_u32 = None

    def _enforce_osk_topmost(frame_changed: bool = False) -> None:
        if _win_u32 is None or not osk_hwnd:
            return
        try:
            import ctypes
            HWND_TOPMOST = ctypes.c_void_p(-1)
            SWP_NOACTIVATE = 0x0010
            SWP_SHOWWINDOW = 0x0040
            SWP_FRAMECHANGED = 0x0020
            flags = SWP_NOACTIVATE | SWP_SHOWWINDOW | (SWP_FRAMECHANGED if frame_changed else 0)
            _win_u32.SetWindowPos(osk_hwnd, HWND_TOPMOST, osk_x, osk_y, ow, oh, flags)
        except Exception:
            pass

    def _restore_target_focus() -> None:
        if _win_u32 is None or not target_hwnd:
            return
        try:
            fg = _win_u32.GetForegroundWindow()
            if int(fg or 0) != int(target_hwnd):
                _win_u32.SetForegroundWindow(target_hwnd)
        except Exception:
            pass
        # CRITICAL: Always re-assert OSK TOPMOST AFTER SetForegroundWindow(target_hwnd)
        # so the fullscreen borderless WebView2 window never covers the OSK!
        _enforce_osk_topmost()

    if _win_u32 is not None:
        try:
            osk_hwnd = pygame.display.get_wm_info().get("window")
            if osk_hwnd:
                GWL_EXSTYLE = -20
                GWLP_HWNDPARENT = -8
                WS_EX_TOPMOST = 0x00000008
                WS_EX_NOACTIVATE = 0x08000000
                WS_EX_TOOLWINDOW = 0x00000080
                style = _win_u32.GetWindowLongW(osk_hwnd, GWL_EXSTYLE)
                _win_u32.SetWindowLongW(osk_hwnd, GWL_EXSTYLE, style | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
                # Make target_hwnd the Win32 owner of osk_hwnd so Windows DWM ALWAYS keeps
                # the OSK above the checkout window even when the checkout window is active/focused.
                if target_hwnd and int(target_hwnd) != int(osk_hwnd):
                    try:
                        if hasattr(_win_u32, "SetWindowLongPtrW"):
                            _win_u32.SetWindowLongPtrW(osk_hwnd, GWLP_HWNDPARENT, int(target_hwnd))
                        else:
                            _win_u32.SetWindowLongW(osk_hwnd, GWLP_HWNDPARENT, int(target_hwnd))
                    except Exception:
                        pass
                sw_m = int(_win_u32.GetSystemMetrics(0) or 1280)
                sh_m = int(_win_u32.GetSystemMetrics(1) or 720)
                osk_x = max(0, (sw_m - ow) // 2)
                osk_y = max(0, sh_m - oh - 24)
                _win_u32.ShowWindow(osk_hwnd, 4)  # SW_SHOWNOACTIVATE
                _enforce_osk_topmost(frame_changed=True)
                _restore_target_focus()
        except Exception:
            pass

    font_k = pygame.font.SysFont("segoeui,arial", 15 if is_sm else 18, bold=True)
    font_h = pygame.font.SysFont("segoeui,arial", 11 if is_sm else 13)
    rows = [
        ["1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "/"],
        ["q", "w", "e", "r", "t", "y", "u", "i", "o", "p", "@"],
        ["a", "s", "d", "f", "g", "h", "j", "k", "l", ".", "-"],
        ["SHIFT", "z", "x", "c", "v", "b", "n", "m", "SPACE", "BKSP"],
        ["TAB", "LEFT", "RIGHT", "ENTER", "CLOSE"],
    ]
    sel_r, sel_c = 0, 0
    shift = False
    clock = pygame.time.Clock()
    joy = pygame.joystick.Joystick(0) if pygame.joystick.get_count() > 0 else None

    def _emit_key(tok: str) -> bool:
        nonlocal shift
        if tok == "CLOSE":
            return False
        if tok == "SHIFT":
            shift = not shift
            return True
        _restore_target_focus()
        if tok == "BKSP":
            _os_send_vk(0x08)
        elif tok == "TAB":
            _os_send_vk(0x09)
        elif tok == "ENTER":
            _os_send_vk(0x0D)
        elif tok == "LEFT":
            _os_send_vk(0x25)
        elif tok == "RIGHT":
            _os_send_vk(0x27)
        elif tok == "SPACE":
            _os_send_unicode_char(" ")
        else:
            ch = tok.upper() if (shift and len(tok) == 1 and "a" <= tok <= "z") else tok
            _os_send_unicode_char(ch)
        return True

    start_time = time.time()
    last_top_enforce = 0.0
    last_nav = 0.0
    prev_joy_btn: dict[int, bool] = {}
    running = True
    while running:
        now = time.time()
        if (now - last_top_enforce) > 0.12:
            if _win_u32 is not None and target_hwnd and osk_hwnd:
                try:
                    if int(_win_u32.GetForegroundWindow() or 0) == int(osk_hwnd):
                        _win_u32.SetForegroundWindow(target_hwnd)
                except Exception:
                    pass
            _enforce_osk_topmost()
            last_top_enforce = now
        key_rects: list[tuple[int, int, pygame.Rect, str]] = []
        top_y = 26
        gap = 5
        rh = (oh - top_y - 8 - gap * (len(rows) - 1)) // len(rows)
        for ri, row in enumerate(rows):
            cw = (ow - 16 - gap * (len(row) - 1)) // len(row)
            y = top_y + ri * (rh + gap)
            for ci, tok in enumerate(row):
                x = 8 + ci * (cw + gap)
                w = cw if ci < len(row) - 1 else (ow - 8 - x)
                key_rects.append((ri, ci, pygame.Rect(x, y, w, rh), tok))

        for ev in pygame.event.get():
            if ev.type == pygame.QUIT:
                running = False
            elif ev.type == pygame.KEYDOWN:
                if ev.key == pygame.K_ESCAPE:
                    running = False
            elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                for ri, ci, r, tok in key_rects:
                    if r.collidepoint(ev.pos):
                        sel_r, sel_c = ri, ci
                        if not _emit_key(tok):
                            running = False
                        break

        # Poll gamepad directly (works even while OSK is unfocused so Stripe keeps textbox focus)
        if joy:
            def _osk_edge(bi: int) -> bool:
                try:
                    cur = bool(joy.get_numbuttons() > bi and joy.get_button(bi))
                except Exception:
                    cur = False
                hit = cur and not prev_joy_btn.get(bi, False)
                prev_joy_btn[bi] = cur
                return hit

            debounced = (now - start_time) >= 0.35
            hit_a = _osk_edge(0)
            hit_x = _osk_edge(2)
            hit_y = _osk_edge(3)
            if debounced:
                if hit_y:  # Only Y closes OSK from controller (keeps textbox safely selected)
                    running = False
                elif hit_a:  # A presses highlighted key
                    tok = rows[sel_r][min(sel_c, len(rows[sel_r]) - 1)]
                    if not _emit_key(tok):
                        running = False
                elif hit_x:  # X backspace shortcut
                    _emit_key("BKSP")

        # D-pad (hat + buttons) AND left-stick navigation inside OSK
        if joy and (now - last_nav) > 0.15:
            hx, hy = 0, 0
            try:
                if joy.get_numhats() > 0:
                    hx, hy = joy.get_hat(0)
            except Exception:
                hx, hy = 0, 0
            if hx == 0 and hy == 0:
                try:
                    if joy.get_numbuttons() > 14:
                        if joy.get_button(11): hy = 1
                        elif joy.get_button(12): hy = -1
                        if joy.get_button(13): hx = -1
                        elif joy.get_button(14): hx = 1
                except Exception:
                    pass
            if hx == 0 and hy == 0:
                try:
                    ax = joy.get_axis(0) if joy.get_numaxes() > 0 else 0.0
                    ay = joy.get_axis(1) if joy.get_numaxes() > 1 else 0.0
                    if ax < -0.55: hx = -1
                    elif ax > 0.55: hx = 1
                    if ay < -0.55: hy = 1
                    elif ay > 0.55: hy = -1
                except Exception:
                    pass
            if hy > 0:
                sel_r = (sel_r - 1) % len(rows)
                sel_c = min(sel_c, len(rows[sel_r]) - 1)
                last_nav = now
            elif hy < 0:
                sel_r = (sel_r + 1) % len(rows)
                sel_c = min(sel_c, len(rows[sel_r]) - 1)
                last_nav = now
            elif hx < 0:
                sel_c = (sel_c - 1) % len(rows[sel_r])
                last_nav = now
            elif hx > 0:
                sel_c = (sel_c + 1) % len(rows[sel_r])
                last_nav = now

        surf.fill((12, 16, 26))
        pygame.draw.rect(surf, (255, 216, 77), (0, 0, ow, oh), 3)
        hint = font_h.render("D-Pad: Move  |  A: Type  |  X: Backspace  |  Y: Hide Keyboard  (Types straight into focused Stripe box)", True, (185, 200, 228))
        surf.blit(hint, (10, 6))
        for ri, ci, r, tok in key_rects:
            is_sel = (ri == sel_r and ci == sel_c)
            if tok == "CLOSE":
                bg = (145, 48, 72)
            elif tok == "ENTER":
                bg = (36, 130, 82)
            elif tok in ("SHIFT", "BKSP", "TAB", "LEFT", "RIGHT", "SPACE"):
                bg = (46, 58, 86) if not (tok == "SHIFT" and shift) else (99, 91, 255)
            else:
                bg = (30, 38, 58)
            if is_sel:
                bg = (99, 91, 255)
            pygame.draw.rect(surf, bg, r, border_radius=6)
            pygame.draw.rect(surf, (255, 216, 77) if is_sel else (76, 92, 128), r, 2 if is_sel else 1, border_radius=6)
            lbl = tok.upper() if (shift and len(tok) == 1 and "a" <= tok <= "z") else ("SHIFT*" if (tok == "SHIFT" and shift) else tok)
            ts = font_k.render(lbl, True, (255, 255, 255))
            surf.blit(ts, ts.get_rect(center=r.center))

        pygame.display.flip()
        clock.tick(60)
    pygame.quit()


def run_checkout_window(url: str, title: str = "XInitiative Checkout") -> None:
    """Fullscreen pywebview Stripe Checkout with real OS-level left-stick mouse, A click, LB/RB scroll & toggleable OSK."""
    import webview
    state: dict[str, Any] = {"win": None, "win_bg": None, "done": False, "osk_proc": None}

    def _stop_osk() -> None:
        proc = state.get("osk_proc")
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        state["osk_proc"] = None

    def _toggle_osk() -> None:
        proc = state.get("osk_proc")
        if proc and proc.poll() is None:
            _stop_osk()
        else:
            try:
                _target_hwnd = 0
                if platform.system() == "Windows":
                    try:
                        import ctypes
                        _h = ctypes.windll.user32.FindWindowW(None, title)
                        if not _h:
                            _h = ctypes.windll.user32.GetForegroundWindow()
                        _target_hwnd = int(_h or 0)
                    except Exception:
                        _target_hwnd = 0
                _env = os.environ.copy()
                _env.pop("SDL_VIDEODRIVER", None)
                _cmd = [_silent_python_exe(), str(Path(__file__).resolve()), "--osk-overlay"]
                if _target_hwnd:
                    _cmd += ["--target-hwnd", str(_target_hwnd)]
                state["osk_proc"] = subprocess.Popen(
                    _cmd,
                    **_silent_popen_kwargs("osk.log", env=_env),
                )
            except Exception:
                pass

    def _gamepad_loop() -> None:
        try:
            os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
            os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"
            pygame.init()
            pygame.joystick.init()
        except Exception:
            return
        joy = None
        prev_btn: dict[int, bool] = {}
        while not state["done"]:
            try:
                pygame.event.pump()
                if joy is None and pygame.joystick.get_count() > 0:
                    joy = pygame.joystick.Joystick(0)
                if joy is not None:
                    # Hide OS pointer movement while OSK subprocess is actively running
                    osk_running = bool(state.get("osk_proc") and state["osk_proc"].poll() is None)
                    ax = joy.get_axis(0) if joy.get_numaxes() > 0 else 0.0
                    ay = joy.get_axis(1) if joy.get_numaxes() > 1 else 0.0
                    def _edge(bi: int) -> bool:
                        cur = bool(joy.get_numbuttons() > bi and joy.get_button(bi))
                        hit = cur and not prev_btn.get(bi, False)
                        prev_btn[bi] = cur
                        return hit

                    if not osk_running:
                        if abs(ax) > 0.16 or abs(ay) > 0.16:
                            _os_move_mouse_rel(ax * 14.0, ay * 14.0)
                        # Right stick Y or LB/RB scroll (locked while OSK is open)
                        ry = joy.get_axis(3) if joy.get_numaxes() > 3 else 0.0
                        if abs(ry) > 0.25:
                            _os_mouse_scroll(int(-ry * 40))
                        if joy.get_numbuttons() > 5:
                            if joy.get_button(4):
                                _os_mouse_scroll(45)
                            if joy.get_button(5):
                                _os_mouse_scroll(-45)

                    if _edge(3) or (not osk_running and _edge(7)):  # Only Y hides OSK; Y/Start opens it
                        _toggle_osk()
                    elif not osk_running and _edge(0):  # A clicks real OS mouse
                        over_text = _os_is_ibeam_cursor()
                        _os_mouse_click()
                        if over_text:
                            time.sleep(0.08)
                            _toggle_osk()
                    elif not osk_running and _edge(1):  # B closes checkout window
                        state["done"] = True
                        win = state.get("win")
                        if win:
                            try:
                                win.destroy()
                            except Exception:
                                pass
                        if state.get("win_bg") is not None:
                            try:
                                state["win_bg"].destroy()
                            except Exception:
                                pass
                        return
            except Exception:
                pass
            time.sleep(1.0 / 60.0)

    def _watch_url() -> None:
        while not state["done"]:
            time.sleep(0.8)
            win = state.get("win")
            if not win:
                continue
            try:
                cur = str(win.get_current_url() or "")
                if "/api/store/stripe-success" in cur:
                    time.sleep(1.6)
                    state["done"] = True
                    _stop_osk()
                    try:
                        win.destroy()
                    except Exception:
                        pass
                    if state.get("win_bg") is not None:
                        try:
                            state["win_bg"].destroy()
                        except Exception:
                            pass
                    return
                if "/api/store/stripe-cancel" in cur:
                    time.sleep(0.8)
                    state["done"] = True
                    _stop_osk()
                    try:
                        win.destroy()
                    except Exception:
                        pass
                    if state.get("win_bg") is not None:
                        try:
                            state["win_bg"].destroy()
                        except Exception:
                            pass
                    return
            except Exception:
                pass

    # Use a borderless screen-sized window instead of exclusive fullscreen=True
    # so the WS_EX_TOPMOST pygame OSK ALWAYS renders visibly on top of WebView2!
    sw, sh = NATIVE_W, NATIVE_H
    if platform.system() == "Windows":
        try:
            import ctypes
            sw = int(ctypes.windll.user32.GetSystemMetrics(0) or NATIVE_W)
            sh = int(ctypes.windll.user32.GetSystemMetrics(1) or NATIVE_H)
        except Exception:
            pass
    # FlipX pillarboxes Stripe Checkout into its centered 4:3 squareish resolution
    # with solid black bars on the left and right, matching FlipX's native display.
    cw = min(sw, int(round(sh * (NATIVE_W / NATIVE_H))))
    cx = max(0, (sw - cw) // 2)
    win_bg = None
    if cx > 0:
        win_bg = webview.create_window(
            title + " Backdrop",
            html='<!DOCTYPE html><html><body style="margin:0;padding:0;background:#000000;overflow:hidden;"></body></html>',
            x=0,
            y=0,
            width=sw,
            height=sh,
            frameless=True,
            easy_drag=False,
            fullscreen=False,
            on_top=False,
            resizable=False,
            background_color="#000000",
        )
    win = webview.create_window(
        title,
        url,
        x=cx,
        y=0,
        width=cw,
        height=sh,
        frameless=True,
        easy_drag=False,
        fullscreen=False,
        on_top=False,
        resizable=False,
        background_color="#000000",
    )
    state["win"] = win
    state["win_bg"] = win_bg

    def _fit_flipx_web() -> None:
        try:
            win.evaluate_js(
                "(function(){"
                "var st=document.getElementById('fx-fit-style');"
                "if(!st){st=document.createElement('style');st.id='fx-fit-style';"
                "st.textContent='html,body{max-width:100vw!important;overflow-x:hidden!important;box-sizing:border-box!important;}';"
                "document.head&&document.head.appendChild(st);}"
                "var z=Math.min(1,Math.max(0.62,window.innerWidth/1024));"
                "if(document.documentElement){document.documentElement.style.zoom=String(z);}"
                "})();"
            )
        except Exception:
            pass

    try:
        win.events.loaded += _fit_flipx_web
    except Exception:
        pass
    threading.Thread(target=_watch_url, daemon=True).start()
    threading.Thread(target=_gamepad_loop, daemon=True).start()
    try:
        webview.start()
    finally:
        state["done"] = True
        _stop_osk()
        if win_bg is not None:
            try:
                win_bg.destroy()
            except Exception:
                pass



def _silent_python_exe() -> str:
    """Prefer pythonw.exe on Windows so child/boot windows open with zero console flash."""
    if platform.system() == "Windows":
        try:
            cand = Path(sys.executable).with_name("pythonw.exe")
            if cand.exists():
                return str(cand)
        except Exception:
            pass
    return sys.executable


def _silent_popen_kwargs(log_name: str, env: dict[str, str] | None = None) -> dict[str, Any]:
    """Build subprocess.Popen kwargs that hide the console window on Windows while logging output."""
    kw: dict[str, Any] = {"cwd": str(BASE_DIR)}
    if env is not None:
        kw["env"] = env
    if platform.system() == "Windows":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0  # SW_HIDE
        kw["startupinfo"] = si
    try:
        log_dir = BASE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = (log_dir / log_name).open("a", encoding="utf-8", buffering=1)
        fh.write(f"\n--- Launch {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        kw["stdout"] = fh
        kw["stderr"] = fh
    except Exception:
        kw["stdout"] = subprocess.DEVNULL
        kw["stderr"] = subprocess.DEVNULL
    return kw


def _setup_silent_logging(log_name: str) -> None:
    """Redirect stdout/stderr + unhandled tracebacks to logs/<log_name> when headless/pythonw."""
    try:
        log_dir = BASE_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / log_name
        fh = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh
        elif log_name in ("checkout.log", "osk.log"):
            sys.stdout = fh
            sys.stderr = fh

        def _hook(exc_type, exc_val, exc_tb):
            try:
                import traceback
                ts = time.strftime("%Y-%m-%d %H:%M:%S")
                with log_path.open("a", encoding="utf-8") as ef:
                    ef.write(f"\n[{ts}] UNHANDLED {exc_type.__name__}: {exc_val}\n")
                    traceback.print_exception(exc_type, exc_val, exc_tb, file=ef)
            except Exception:
                pass

        sys.excepthook = _hook
    except Exception:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--web-window", default="")
    parser.add_argument("--title", default="FlipX Web Game")
    parser.add_argument("--save-file", default="")
    parser.add_argument("--storage-profile", default="")
    parser.add_argument("--social-context", default="")
    parser.add_argument("--checkout-window", default="")
    parser.add_argument("--osk-overlay", action="store_true")
    parser.add_argument("--target-hwnd", type=int, default=0)
    args, _ = parser.parse_known_args()

    if args.osk_overlay:
        _setup_silent_logging("osk.log")
        run_osk_overlay(args.target_hwnd)
    elif args.checkout_window:
        _setup_silent_logging("checkout.log")
        run_checkout_window(args.checkout_window, args.title)
    elif args.web_window:
        _setup_silent_logging("system.log")
        run_web_window(args.web_window, args.title, args.save_file, args.storage_profile, args.social_context)
    else:
        _setup_silent_logging("system.log")
        ensure_local_server_running()
        FlipXApp().run()


if __name__ == "__main__":
    main()