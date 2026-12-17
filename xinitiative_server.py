#!/usr/bin/env python3
"""
XInitiative Online Backend (FlipX & StationX)

Zero-dependency Python HTTP + SQLite server providing:
  - Account registration & sign-in validation (/api/signup, /api/signin)
  - Live online / in-game status & favorite game heartbeat (/api/heartbeat)
  - Strict friend requests (rejects nonexistent accounts), accept/decline,
    and mutual friend removal (/api/friends, /api/friends/request,
    /api/friends/respond, /api/friends/remove)

Usage:
    python xinitiative_server.py
    python xinitiative_server.py --host 0.0.0.0 --port 8787
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import hashlib
import shutil
import zipfile
from urllib.parse import parse_qs

DB_PATH = Path(__file__).resolve().parent / "xinitiative_online.db"
UPDATES_DIR = Path(__file__).resolve().parent / "updates"
VALID_SYSTEMS = ("flipx", "stationx")


def _update_dir(system: str) -> Path:
    d = UPDATES_DIR / system
    d.mkdir(parents=True, exist_ok=True)
    return d


def _store_update_bytes(system: str, raw_zip: bytes, version: str = "1.0.0", filename: str | None = None) -> dict[str, Any]:
    if system not in VALID_SYSTEMS:
        raise ValueError(f"Invalid system: {system}")
    if not raw_zip or raw_zip[:2] != b"PK":
        raise ValueError("Uploaded file is not a valid zip archive")
    fname = filename or ("FlipX_Python.zip" if system == "flipx" else "StationX_Python.zip")
    udir = _update_dir(system)
    zip_path = udir / fname
    zip_path.write_bytes(raw_zip)
    sha256 = hashlib.sha256(raw_zip).hexdigest()
    manifest = {
        "system": system,
        "version": (version or "1.0.0").strip(),
        "filename": fname,
        "sha256": sha256,
        "size_bytes": len(raw_zip),
        "uploaded_at": time.time(),
    }
    (udir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _load_update_manifest(system: str) -> dict[str, Any] | None:
    if system not in VALID_SYSTEMS:
        return None
    mpath = _update_dir(system) / "manifest.json"
    if not mpath.exists():
        return None
    try:
        m = json.loads(mpath.read_text(encoding="utf-8"))
        zpath = _update_dir(system) / str(m.get("filename", ""))
        if not zpath.exists():
            return None
        return m
    except Exception:
        return None
ONLINE_TIMEOUT_SEC = 45.0
_DB_LOCK = threading.Lock()


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    unique_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    favorite_game TEXT NOT NULL DEFAULT 'None yet',
                    pfp TEXT NOT NULL DEFAULT 'xinit',
                    status TEXT NOT NULL DEFAULT 'offline',
                    current_game TEXT NOT NULL DEFAULT '',
                    last_seen REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS friend_requests (
                    from_uid INTEGER NOT NULL,
                    to_uid INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (from_uid, to_uid),
                    FOREIGN KEY (from_uid) REFERENCES accounts(unique_id),
                    FOREIGN KEY (to_uid) REFERENCES accounts(unique_id)
                );

                CREATE TABLE IF NOT EXISTS friends (
                    uid_a INTEGER NOT NULL,
                    uid_b INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (uid_a, uid_b),
                    FOREIGN KEY (uid_a) REFERENCES accounts(unique_id),
                    FOREIGN KEY (uid_b) REFERENCES accounts(unique_id)
                );
                """
            )
            try:
                conn.execute("ALTER TABLE accounts ADD COLUMN pfp TEXT NOT NULL DEFAULT 'xinit'")
            except sqlite3.OperationalError:
                pass
            conn.commit()
        finally:
            conn.close()


def effective_status(row: sqlite3.Row) -> tuple[str, str]:
    now = time.time()
    if now - float(row["last_seen"]) > ONLINE_TIMEOUT_SEC:
        return "offline", ""
    return row["status"], row["current_game"]


class XInitHandler(BaseHTTPRequestHandler):
    server_version = "XInitiative-Server/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Compact console logging
        print(f"[{self.address_string()}] {fmt % args}")

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        if path == "/api/health":
            self._send_json(200, {"ok": True, "time": time.time(), "capabilities": ["account_update", "updates"]})
            return

        if path.startswith("/api/updates/"):
            parts = path.split("/")
            if len(parts) == 5 and parts[3] in VALID_SYSTEMS:
                sys_key, action = parts[3], parts[4]
                manifest = _load_update_manifest(sys_key)
                if action == "latest":
                    if not manifest:
                        self._send_json(200, {"ok": True, "available": False, "system": sys_key})
                        return
                    out = dict(manifest)
                    out["ok"] = True
                    out["available"] = True
                    out["download_url"] = f"/api/updates/{sys_key}/download"
                    self._send_json(200, out)
                    return
                if action == "download":
                    if not manifest:
                        self._send_json(404, {"error": "No update stored for system"})
                        return
                    zpath = _update_dir(sys_key) / str(manifest["filename"])
                    raw = zpath.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", f'attachment; filename="{manifest["filename"]}"')
                    self.send_header("X-Update-Version", str(manifest.get("version", "")))
                    self.send_header("X-Update-SHA256", str(manifest.get("sha256", "")))
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
            self._send_json(404, {"error": "Not found"})
            return

        if path.startswith("/api/friends/"):
            uid_str = path.split("/")[-1]
            if not uid_str.isdigit():
                self._send_json(400, {"error": "Invalid Unique ID"})
                return
            uid = int(uid_str)
            with _DB_LOCK:
                conn = get_conn()
                try:
                    me = conn.execute("SELECT unique_id FROM accounts WHERE unique_id = ?", (uid,)).fetchone()
                    if not me:
                        self._send_json(404, {"error": "Account not registered"})
                        return

                    friend_rows = conn.execute(
                        """
                        SELECT a.* FROM accounts a
                        JOIN friends f ON (
                            (f.uid_a = ? AND f.uid_b = a.unique_id)
                            OR (f.uid_b = ? AND f.uid_a = a.unique_id)
                        )
                        ORDER BY a.name COLLATE NOCASE
                        """,
                        (uid, uid),
                    ).fetchall()

                    friends = []
                    for r in friend_rows:
                        st, cur_game = effective_status(r)
                        friends.append({
                            "name": r["name"],
                            "uniqueID": r["unique_id"],
                            "favorite_game": r["favorite_game"] or "None yet",
                            "status": st,
                            "current_game": cur_game,
                            "pfp": r["pfp"] if "pfp" in r.keys() else "",
                        })

                    inc_rows = conn.execute(
                        """
                        SELECT a.name, a.unique_id, a.favorite_game, a.pfp, fr.created_at
                        FROM friend_requests fr
                        JOIN accounts a ON a.unique_id = fr.from_uid
                        WHERE fr.to_uid = ?
                        ORDER BY fr.created_at DESC
                        """,
                        (uid,),
                    ).fetchall()
                    incoming = [
                        {
                            "name": r["name"],
                            "uniqueID": r["unique_id"],
                            "favorite_game": r["favorite_game"] or "None yet",
                            "pfp": r["pfp"] if "pfp" in r.keys() else "",
                        }
                        for r in inc_rows
                    ]

                    self._send_json(200, {"friends": friends, "incoming_requests": incoming})
                finally:
                    conn.close()
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        if path.startswith("/api/updates/") and path.endswith("/upload"):
            parts = path.split("/")
            if len(parts) == 5 and parts[3] in VALID_SYSTEMS:
                sys_key = parts[3]
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length <= 0:
                    self._send_json(400, {"error": "Empty upload body"})
                    return
                qs = parse_qs(parsed.query)
                version = (self.headers.get("X-Update-Version") or (qs.get("version", ["1.0.0"])[0])).strip()
                raw = self.rfile.read(length)
                try:
                    manifest = _store_update_bytes(sys_key, raw, version=version)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, {"ok": True, **manifest})
                return
            self._send_json(404, {"error": "Invalid update target"})
            return
        try:
            data = self._read_json()
        except json.JSONDecodeError:
            self._send_json(400, {"error": "Invalid JSON"})
            return

        if path == "/api/signup":
            name = str(data.get("name", "")).strip()
            uid = int(data.get("uniqueID", 0) or 0)
            pfp = str(data.get("pfp", "")).strip() or "xinit"
            if not name or uid < 100000000 or uid > 999999999:
                self._send_json(400, {"error": "Valid username and 9-digit Unique ID required."})
                return
            now = time.time()
            with _DB_LOCK:
                conn = get_conn()
                try:
                    if conn.execute("SELECT 1 FROM accounts WHERE unique_id = ?", (uid,)).fetchone():
                        self._send_json(409, {"error": "Unique ID already exists."})
                        return
                    conn.execute(
                        """
                        INSERT INTO accounts (unique_id, name, favorite_game, pfp, status, current_game, last_seen, created_at)
                        VALUES (?, ?, 'None yet', ?, 'online', '', ?, ?)
                        """,
                        (uid, name, pfp, now, now),
                    )
                    conn.commit()
                finally:
                    conn.close()
            self._send_json(201, {"name": name, "uniqueID": uid, "favorite_game": "None yet", "pfp": pfp})
            return

        if path == "/api/account/update":
            uid = int(data.get("uniqueID", 0) or 0)
            new_name = str(data.get("name", "")).strip()
            new_pfp = data.get("pfp", None)
            if uid < 100000000 or uid > 999999999:
                self._send_json(400, {"error": "Invalid Unique ID."})
                return
            with _DB_LOCK:
                conn = get_conn()
                try:
                    row = conn.execute("SELECT * FROM accounts WHERE unique_id = ?", (uid,)).fetchone()
                    if not row:
                        self._send_json(404, {"error": "Account not found."})
                        return
                    final_name = new_name if new_name else row["name"]
                    final_pfp = str(new_pfp).strip() if new_pfp is not None else (row["pfp"] if "pfp" in row.keys() else "")
                    conn.execute(
                        "UPDATE accounts SET name = ?, pfp = ? WHERE unique_id = ?",
                        (final_name, final_pfp, uid),
                    )
                    conn.commit()
                    self._send_json(200, {
                        "name": final_name,
                        "uniqueID": uid,
                        "favorite_game": row["favorite_game"],
                        "pfp": final_pfp,
                    })
                finally:
                    conn.close()
            return

        if path == "/api/account/delete":
            name = str(data.get("name", "")).strip()
            uid = int(data.get("uniqueID", 0) or 0)
            if uid < 100000000 or uid > 999999999:
                self._send_json(400, {"error": "Invalid Unique ID."})
                return
            with _DB_LOCK:
                conn = get_conn()
                try:
                    row = conn.execute(
                        "SELECT unique_id FROM accounts WHERE unique_id = ? AND LOWER(name) = LOWER(?)",
                        (uid, name),
                    ).fetchone()
                    if not row:
                        self._send_json(404, {"error": "Account not found."})
                        return
                    conn.execute("DELETE FROM friend_requests WHERE from_uid = ? OR to_uid = ?", (uid, uid))
                    conn.execute("DELETE FROM friends WHERE uid_a = ? OR uid_b = ?", (uid, uid))
                    conn.execute("DELETE FROM accounts WHERE unique_id = ?", (uid,))
                    conn.commit()
                finally:
                    conn.close()
            self._send_json(200, {"deleted": True, "uniqueID": uid})
            return

        if path == "/api/signin":
            name = str(data.get("name", "")).strip()
            uid = int(data.get("uniqueID", 0) or 0)
            with _DB_LOCK:
                conn = get_conn()
                try:
                    row = conn.execute(
                        "SELECT * FROM accounts WHERE unique_id = ? AND LOWER(name) = LOWER(?)",
                        (uid, name),
                    ).fetchone()
                    if not row:
                        self._send_json(401, {"error": "Account not found. Check username & Unique ID."})
                        return
                    conn.execute(
                        "UPDATE accounts SET status = 'online', current_game = '', last_seen = ? WHERE unique_id = ?",
                        (time.time(), uid),
                    )
                    conn.commit()
                    self._send_json(200, {
                        "name": row["name"],
                        "uniqueID": row["unique_id"],
                        "favorite_game": row["favorite_game"],
                        "pfp": row["pfp"] if "pfp" in row.keys() else "",
                    })
                finally:
                    conn.close()
            return

        if path == "/api/heartbeat":
            uid = int(data.get("uniqueID", 0) or 0)
            status = str(data.get("status", "online"))
            if status not in ("online", "in-game", "offline"):
                status = "online"
            current_game = str(data.get("current_game", "")).strip()
            fav_game = str(data.get("favorite_game", "")).strip()
            now = 0.0 if status == "offline" else time.time()
            with _DB_LOCK:
                conn = get_conn()
                try:
                    if fav_game:
                        conn.execute(
                            "UPDATE accounts SET status = ?, current_game = ?, favorite_game = ?, last_seen = ? WHERE unique_id = ?",
                            (status, current_game, fav_game, now, uid),
                        )
                    else:
                        conn.execute(
                            "UPDATE accounts SET status = ?, current_game = ?, last_seen = ? WHERE unique_id = ?",
                            (status, current_game, now, uid),
                        )
                    conn.commit()
                finally:
                    conn.close()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/friends/request":
            from_uid = int(data.get("from_uid", 0) or 0)
            to_name = str(data.get("to_name", "")).strip()
            to_uid = int(data.get("to_uid", 0) or 0)
            if from_uid == to_uid:
                self._send_json(400, {"error": "You can't add yourself."})
                return
            with _DB_LOCK:
                conn = get_conn()
                try:
                    sender = conn.execute("SELECT unique_id FROM accounts WHERE unique_id = ?", (from_uid,)).fetchone()
                    target = conn.execute(
                        "SELECT * FROM accounts WHERE unique_id = ? AND LOWER(name) = LOWER(?)",
                        (to_uid, to_name),
                    ).fetchone()
                    if not sender or not target:
                        self._send_json(404, {"error": "User does not exist. Check username & Unique ID."})
                        return

                    a, b = min(from_uid, to_uid), max(from_uid, to_uid)
                    if conn.execute("SELECT 1 FROM friends WHERE uid_a = ? AND uid_b = ?", (a, b)).fetchone():
                        self._send_json(409, {"error": f"{target['name']} is already your friend."})
                        return

                    # If target already sent us a request, auto-accept!
                    reverse = conn.execute(
                        "SELECT 1 FROM friend_requests WHERE from_uid = ? AND to_uid = ?",
                        (to_uid, from_uid),
                    ).fetchone()
                    now = time.time()
                    if reverse:
                        conn.execute("DELETE FROM friend_requests WHERE from_uid = ? AND to_uid = ?", (to_uid, from_uid))
                        conn.execute("INSERT OR IGNORE INTO friends (uid_a, uid_b, created_at) VALUES (?, ?, ?)", (a, b, now))
                        conn.commit()
                        self._send_json(200, {"status": "accepted", "message": f"You and {target['name']} are now friends!"})
                        return

                    if conn.execute(
                        "SELECT 1 FROM friend_requests WHERE from_uid = ? AND to_uid = ?",
                        (from_uid, to_uid),
                    ).fetchone():
                        self._send_json(409, {"error": f"Friend request already sent to {target['name']}."})
                        return

                    conn.execute(
                        "INSERT INTO friend_requests (from_uid, to_uid, created_at) VALUES (?, ?, ?)",
                        (from_uid, to_uid, now),
                    )
                    conn.commit()
                    self._send_json(201, {"status": "sent", "message": f"Friend request sent to {target['name']}!"})
                finally:
                    conn.close()
            return

        if path == "/api/friends/respond":
            uid = int(data.get("uid", 0) or 0)
            from_uid = int(data.get("from_uid", 0) or 0)
            accept = bool(data.get("accept", False))
            with _DB_LOCK:
                conn = get_conn()
                try:
                    conn.execute("DELETE FROM friend_requests WHERE from_uid = ? AND to_uid = ?", (from_uid, uid))
                    if accept:
                        a, b = min(uid, from_uid), max(uid, from_uid)
                        conn.execute("INSERT OR IGNORE INTO friends (uid_a, uid_b, created_at) VALUES (?, ?, ?)", (a, b, time.time()))
                    conn.commit()
                finally:
                    conn.close()
            self._send_json(200, {"ok": True})
            return

        if path == "/api/friends/remove":
            uid = int(data.get("uid", 0) or 0)
            friend_uid = int(data.get("friend_uid", 0) or 0)
            a, b = min(uid, friend_uid), max(uid, friend_uid)
            with _DB_LOCK:
                conn = get_conn()
                try:
                    conn.execute("DELETE FROM friends WHERE uid_a = ? AND uid_b = ?", (a, b))
                    conn.commit()
                finally:
                    conn.close()
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"error": "Not found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="XInitiative Online Account & Friends Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (use 0.0.0.0 for LAN/public)")
    parser.add_argument("--port", type=int, default=8787, help="Port (default: 8787)")
    parser.add_argument("--upload-flipx", default="", help="Store a FlipX_Python.zip update and exit")
    parser.add_argument("--upload-stationx", default="", help="Store a StationX_Python.zip update and exit")
    parser.add_argument("--update-version", default="1.0.0", help="Version tag for --upload-*")
    args = parser.parse_args()

    init_db()
    if args.upload_flipx or args.upload_stationx:
        if args.upload_flipx:
            p = Path(args.upload_flipx)
            m = _store_update_bytes("flipx", p.read_bytes(), version=args.update_version)
            print("Stored FlipX update:", json.dumps(m))
        if args.upload_stationx:
            p = Path(args.upload_stationx)
            m = _store_update_bytes("stationx", p.read_bytes(), version=args.update_version)
            print("Stored StationX update:", json.dumps(m))
        return
    server = ThreadingHTTPServer((args.host, args.port), XInitHandler)
    print(f"XInitiative Online Server running at http://{args.host}:{args.port} (DB: {DB_PATH})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")


if __name__ == "__main__":
    main()