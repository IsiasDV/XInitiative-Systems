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
import os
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



def _load_local_env() -> None:
    env_p = Path(__file__).resolve().parent / ".env"
    if not env_p.exists():
        return
    try:
        for raw_line in env_p.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


_load_local_env()


def _stripe_secret_key() -> str:
    return os.environ.get("STRIPE_SECRET_KEY", "").strip()


def _stripe_webhook_secret() -> str:
    return os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()


def _stripe_mode() -> str:
    sk = _stripe_secret_key()
    if sk.startswith("sk_live_") or sk.startswith("rk_live_"):
        return "stripe_live"
    if sk.startswith("sk_test_") or sk.startswith("rk_test_"):
        return "stripe_test"
    return "mock"


_ACTIVE_STRIPE_SESSIONS: dict[tuple[int, str], dict[str, Any]] = {}
_CHECKOUT_LOCK = threading.Lock()


def _user_owns_game(uid: int, game_id: str) -> dict[str, Any] | None:
    if not game_id:
        return None
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT game_id, receipt_id, mode, created_at FROM entitlements WHERE unique_id = ? AND game_id = ?",
                (uid, game_id),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def _stripe_api_request(
    method: str,
    endpoint: str,
    form_data: dict[str, str] | None = None,
    idempotency_key: str | None = None,
) -> tuple[int, dict[str, Any]]:
    import base64 as _b64, urllib.request as _ur, urllib.parse as _up, urllib.error as _ue
    sk = _stripe_secret_key()
    if not sk:
        return 503, {"error": {"message": "STRIPE_SECRET_KEY is not configured on the server."}}
    auth = _b64.b64encode(f"{sk}:".encode("utf-8")).decode("ascii")
    url = f"https://api.stripe.com{endpoint}"
    body = _up.urlencode(form_data).encode("utf-8") if form_data is not None else None
    req = _ur.Request(url, data=body, method=method)
    req.add_header("Authorization", f"Basic {auth}")
    if idempotency_key:
        req.add_header("Idempotency-Key", idempotency_key)
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with _ur.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except _ue.HTTPError as exc:
        try:
            err_body = json.loads(exc.read().decode("utf-8"))
        except Exception:
            err_body = {"error": {"message": f"Stripe HTTP {exc.code}"}}
        return exc.code, err_body
    except Exception as exc:
        return 502, {"error": {"message": str(exc)}}


def _verify_stripe_signature(payload_bytes: bytes, sig_header: str, secret: str) -> bool:
    import hmac as _hmac, hashlib as _hl
    if not secret or not sig_header:
        return False
    parts = {}
    for item in sig_header.split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            parts.setdefault(k.strip(), []).append(v.strip())
    ts_list = parts.get("t")
    v1_list = parts.get("v1")
    if not ts_list or not v1_list:
        return False
    signed = ts_list[0].encode("utf-8") + b"." + payload_bytes
    expected = _hmac.new(secret.encode("utf-8"), signed, _hl.sha256).hexdigest()
    return any(_hmac.compare_digest(expected, cand) for cand in v1_list)


def _record_entitlement(uid: int, game_id: str, amount_cents: int, currency: str, receipt_id: str, mode: str) -> None:
    now = time.time()
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO payment_transactions (receipt_id, unique_id, game_id, amount_cents, currency, card_last4, status, reason, mode, created_at) VALUES (?, ?, ?, ?, ?, '', 'approved', 'Verified Stripe checkout', ?, ?)",
                (receipt_id, uid, game_id, amount_cents, currency, mode, now),
            )
            conn.execute(
                "INSERT OR REPLACE INTO entitlements (unique_id, game_id, amount_cents, currency, receipt_id, mode, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, game_id, amount_cents, currency, receipt_id, mode, now),
            )
            conn.commit()
        finally:
            conn.close()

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

                CREATE TABLE IF NOT EXISTS entitlements (
                    unique_id INTEGER NOT NULL,
                    game_id TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    receipt_id TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'mock',
                    created_at REAL NOT NULL,
                    PRIMARY KEY (unique_id, game_id)
                );

                CREATE TABLE IF NOT EXISTS payment_transactions (
                    receipt_id TEXT PRIMARY KEY,
                    unique_id INTEGER NOT NULL,
                    game_id TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL DEFAULT 0,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    card_last4 TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'mock',
                    created_at REAL NOT NULL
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


def _detect_lan_ip() -> str:
    try:
        import socket as _sock
        s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return ""


def _reconcile_pending_stripe_sessions(uid: int, only_game_id: str | None = None) -> bool:
    """Check cached Stripe Checkout sessions for uid directly against Stripe API.
    Unlocks ownership in SQLite immediately if paid (fixes phone redirect localhost/firewall failures)."""
    if not _stripe_secret_key():
        return False
    to_check: list[tuple[tuple[int, str], dict]] = []
    with _CHECKOUT_LOCK:
        for key, info in list(_ACTIVE_STRIPE_SESSIONS.items()):
            k_uid, k_gid = key
            if int(k_uid) != int(uid):
                continue
            if only_game_id and k_gid != only_game_id:
                continue
            sid = str(info.get("session_id", "")).strip()
            if sid:
                to_check.append((key, dict(info)))
    unlocked_any = False
    for key, info in to_check:
        k_uid, k_gid = key
        sid = str(info.get("session_id", "")).strip()
        try:
            st_c, sess = _stripe_api_request("GET", f"/v1/checkout/sessions/{sid}")
            if st_c == 200 and isinstance(sess, dict) and sess.get("payment_status") == "paid":
                amt = int(sess.get("amount_total") or info.get("amount_cents") or 50)
                curr = str(sess.get("currency") or info.get("currency") or "usd").upper()
                mode = str(info.get("mode") or _stripe_mode())
                now_iso = datetime.now(timezone.utc).isoformat()
                with _DB_LOCK:
                    conn = get_conn()
                    try:
                        conn.execute(
                            "INSERT OR REPLACE INTO entitlements (unique_id, game_id, amount_cents, currency, receipt_id, mode, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (int(k_uid), str(k_gid), amt, curr, sid, mode, now_iso),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                with _CHECKOUT_LOCK:
                    _ACTIVE_STRIPE_SESSIONS.pop(key, None)
                unlocked_any = True
        except Exception:
            pass
    return unlocked_any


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
            self._send_json(200, {"ok": True, "time": time.time(), "server_version": "1.9.5", "capabilities": ["account_update", "updates", "store_mock", "store_stripe"]})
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

        if path.startswith("/api/game-friends/"):
            parts = [p for p in path.split("/") if p]
            if len(parts) != 4 or not parts[2].isdigit():
                self._send_json(400, {"error": "Expected /api/game-friends/<uid>/<game_id>"})
                return
            uid = int(parts[2])
            game_id = parts[3].strip()
            with _DB_LOCK:
                conn = get_conn()
                try:
                    me = conn.execute("SELECT unique_id FROM accounts WHERE unique_id = ?", (uid,)).fetchone()
                    if not me:
                        self._send_json(404, {"error": "Account not registered"})
                        return
                    my_ent = conn.execute(
                        "SELECT 1 FROM entitlements WHERE unique_id = ? AND game_id = ?",
                        (uid, game_id),
                    ).fetchone()
                    if not my_ent:
                        self._send_json(200, {"game_id": game_id, "owner": False, "game_friends": []})
                        return
                    rows = conn.execute(
                        """
                        SELECT a.* FROM accounts a
                        JOIN friends f ON (
                            (f.uid_a = ? AND f.uid_b = a.unique_id)
                            OR (f.uid_b = ? AND f.uid_a = a.unique_id)
                        )
                        JOIN entitlements e ON (
                            e.unique_id = a.unique_id AND e.game_id = ?
                        )
                        ORDER BY a.name COLLATE NOCASE
                        """,
                        (uid, uid, game_id),
                    ).fetchall()
                    game_friends = []
                    for r in rows:
                        st, cur_game = effective_status(r)
                        game_friends.append({
                            "name": r["name"],
                            "username": r["name"],
                            "displayName": r["name"],
                            "uniqueID": r["unique_id"],
                            "favorite_game": r["favorite_game"] or "None yet",
                            "status": st,
                            "current_game": cur_game,
                            "pfp": r["pfp"] if "pfp" in r.keys() else "",
                            "owns_game": True,
                        })
                finally:
                    conn.close()
            self._send_json(200, {"game_id": game_id, "owner": True, "game_friends": game_friends})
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

        if path == "/api/store/config":
            mode = _stripe_mode()
            self._send_json(200, {"stripe_enabled": mode != "mock", "mode": mode})
            return

        if path == "/api/store/stripe-success":
            from urllib.parse import parse_qs as _pqs
            qs = _pqs(parsed.query)
            session_id = (qs.get("session_id") or [""])[0].strip()
            uid = int((qs.get("uid") or ["0"])[0] or 0)
            game_id = (qs.get("game_id") or [""])[0].strip()
            ok = False
            msg = "Payment could not be verified."
            if session_id and _stripe_secret_key():
                st_c, sess = _stripe_api_request("GET", f"/v1/checkout/sessions/{session_id}")
                if st_c == 200 and sess.get("payment_status") == "paid":
                    meta = sess.get("metadata") or {}
                    m_uid = int(meta.get("uid", uid) or uid)
                    m_gid = str(meta.get("game_id", game_id) or game_id)
                    amt = int(sess.get("amount_total", 50) or 50)
                    curr = str(sess.get("currency", "usd")).upper()
                    _record_entitlement(m_uid, m_gid, amt, curr, session_id, _stripe_mode())
                    ok = True
                    msg = f"Payment verified! {m_gid} is now unlocked on your account."
            html = (
                "<!doctype html><html><body style='background:#080b12;color:#eef3fb;"
                "font-family:Segoe UI,Arial,sans-serif;text-align:center;padding:80px;'>"
                f"<h1>{'Payment Complete!' if ok else 'Verification Pending'}</h1>"
                f"<p>{msg}</p><p style='color:#9eb0cb;'>You can close this window and return to FlipX / StationX.</p>"
                "</body></html>"
            ).encode("utf-8")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if path == "/api/store/stripe-cancel":
            html = (
                "<!doctype html><html><body style='background:#080b12;color:#eef3fb;"
                "font-family:Segoe UI,Arial,sans-serif;text-align:center;padding:80px;'>"
                "<h1>Checkout Canceled</h1>"
                "<p style='color:#9eb0cb;'>No charge was made. You can close this window and return to FlipX / StationX.</p>"
                "</body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return

        if path.startswith("/api/store/entitlements/"):
            uid_s = path.rsplit("/", 1)[-1].strip()
            try:
                uid = int(uid_s)
            except ValueError:
                self._send_json(400, {"error": "Invalid user ID"})
                return
            _reconcile_pending_stripe_sessions(uid)
            with _DB_LOCK:
                conn = get_conn()
                try:
                    rows = conn.execute(
                        "SELECT game_id, amount_cents, currency, receipt_id, mode, created_at FROM entitlements WHERE unique_id = ?",
                        (uid,),
                    ).fetchall()
                finally:
                    conn.close()
            owned = [r["game_id"] for r in rows]
            receipts = [
                {
                    "game_id": r["game_id"],
                    "amount_cents": r["amount_cents"],
                    "currency": r["currency"],
                    "receipt_id": r["receipt_id"],
                    "mode": r["mode"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
            self._send_json(200, {"owned": owned, "receipts": receipts})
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
        if path == "/api/store/stripe-webhook":
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw_body = self.rfile.read(length) if length > 0 else b""
            wh_sec = _stripe_webhook_secret()
            if wh_sec:
                sig = self.headers.get("Stripe-Signature", "")
                if not _verify_stripe_signature(raw_body, sig, wh_sec):
                    self._send_json(400, {"error": "Invalid signature"})
                    return
            try:
                evt = json.loads(raw_body.decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            if evt.get("type") == "checkout.session.completed":
                sess = (evt.get("data") or {}).get("object") or {}
                meta = sess.get("metadata") or {}
                uid = int(meta.get("uid", 0) or 0)
                gid = str(meta.get("game_id", "")).strip()
                amt = int(sess.get("amount_total", 50) or 50)
                curr = str(sess.get("currency", "usd")).upper()
                rid = str(sess.get("id", "")).strip()
                if gid and rid and sess.get("payment_status") == "paid":
                    _record_entitlement(uid, gid, amt, curr, rid, _stripe_mode())
            self._send_json(200, {"received": True})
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
                        if not new_name:
                            self._send_json(404, {"error": "Account not found."})
                            return
                        now = time.time()
                        final_pfp = str(new_pfp).strip() if new_pfp is not None else "xinit"
                        conn.execute(
                            """
                            INSERT INTO accounts (unique_id, name, favorite_game, pfp, status, current_game, last_seen, created_at)
                            VALUES (?, ?, 'None yet', ?, 'online', '', ?, ?)
                            """,
                            (uid, new_name, final_pfp, now, now),
                        )
                        conn.commit()
                        self._send_json(200, {
                            "name": new_name,
                            "uniqueID": uid,
                            "favorite_game": "None yet",
                            "pfp": final_pfp,
                            "auto_registered": True,
                        })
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

        if path == "/api/store/mock-checkout":
            import uuid as _uuid, re as _re
            uid = int(data.get("uid", 0) or 0)
            game_id = str(data.get("game_id", "")).strip()
            amount_cents = int(data.get("amount_cents", 50) or 50)
            currency = str(data.get("currency", "USD")).strip().upper()
            raw_card = _re.sub(r"\D", "", str(data.get("card_number", "")))
            if not game_id:
                self._send_json(400, {"ok": False, "status": "invalid", "error": "Missing game_id"})
                return
            if len(raw_card) < 12 or len(raw_card) > 19:
                self._send_json(400, {"ok": False, "status": "invalid", "error": "Enter a valid test card number (12-19 digits)."})
                return
            _reconcile_pending_stripe_sessions(uid, only_game_id=game_id)
            owned_row = _user_owns_game(uid, game_id)
            if owned_row:
                self._send_json(409, {
                    "ok": False,
                    "already_owned": True,
                    "status": "already_owned",
                    "receipt_id": owned_row.get("receipt_id", ""),
                    "error": "Already owned — no duplicate charge was made.",
                })
                return
            last4 = raw_card[-4:]
            now = time.time()
            receipt_id = f"mock_{_uuid.uuid4().hex[:10]}"
            if last4 == "0002":
                status_val, reason = "declined", "Mock bank declined card (test decline 0002)."
            elif last4 == "0069":
                status_val, reason = "declined", "Test card is expired (0069)."
            elif last4 == "4242":
                status_val, reason = "approved", "Mock payment approved (no real charge)."
            else:
                status_val, reason = "declined", "Use test card ending in 4242 (approve), 0002 (decline), or 0069 (expired)."
            with _DB_LOCK:
                conn = get_conn()
                try:
                    conn.execute(
                        "INSERT INTO payment_transactions (receipt_id, unique_id, game_id, amount_cents, currency, card_last4, status, reason, mode, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'mock', ?)",
                        (receipt_id, uid, game_id, amount_cents, currency, last4, status_val, reason, now),
                    )
                    if status_val == "approved":
                        conn.execute(
                            "INSERT OR REPLACE INTO entitlements (unique_id, game_id, amount_cents, currency, receipt_id, mode, created_at) VALUES (?, ?, ?, ?, ?, 'mock', ?)",
                            (uid, game_id, amount_cents, currency, receipt_id, now),
                        )
                    conn.commit()
                finally:
                    conn.close()
            if status_val == "approved":
                self._send_json(200, {
                    "ok": True,
                    "status": "approved",
                    "receipt_id": receipt_id,
                    "game_id": game_id,
                    "amount_cents": amount_cents,
                    "currency": currency,
                    "card_last4": last4,
                    "message": reason,
                })
            else:
                self._send_json(402, {
                    "ok": False,
                    "status": "declined",
                    "receipt_id": receipt_id,
                    "card_last4": last4,
                    "error": reason,
                })
            return

        if path == "/api/ownership/record":
            uid = int(data.get("uid", 0) or 0)
            game_id = str(data.get("game_id", "")).strip()
            if uid <= 0 or not game_id:
                self._send_json(400, {"ok": False, "error": "Missing uid or game_id"})
                return
            with _DB_LOCK:
                conn = get_conn()
                try:
                    me = conn.execute("SELECT unique_id FROM accounts WHERE unique_id = ?", (uid,)).fetchone()
                    if not me:
                        self._send_json(404, {"ok": False, "error": "Account not registered"})
                        return
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO entitlements (unique_id, game_id, amount_cents, currency, receipt_id, mode, created_at)
                        VALUES (?, ?, 0, 'USD', '', 'library', ?)
                        """,
                        (uid, game_id, time.time()),
                    )
                    conn.commit()
                finally:
                    conn.close()
            self._send_json(200, {"ok": True, "uid": uid, "game_id": game_id})
            return

        if path == "/api/store/entitlements/revoke":
            uid = int(data.get("uid", 0) or 0)
            game_id = str(data.get("game_id", "")).strip()
            with _DB_LOCK:
                conn = get_conn()
                try:
                    conn.execute("DELETE FROM entitlements WHERE unique_id = ? AND game_id = ?", (uid, game_id))
                    conn.commit()
                finally:
                    conn.close()
            with _CHECKOUT_LOCK:
                _ACTIVE_STRIPE_SESSIONS.pop((uid, game_id), None)
            self._send_json(200, {"ok": True, "game_id": game_id})
            return

        if path == "/api/store/stripe-checkout":
            uid = int(data.get("uid", 0) or 0)
            game_id = str(data.get("game_id", "")).strip()
            title = str(data.get("title", game_id)).strip() or "XInitiative Game"
            amount_cents = max(50, int(data.get("amount_cents", 50) or 50))
            currency = str(data.get("currency", "usd")).strip().lower()
            if not _stripe_secret_key():
                self._send_json(503, {"ok": False, "error": "STRIPE_SECRET_KEY not set on server."})
                return
            if not game_id:
                self._send_json(400, {"ok": False, "error": "Missing game_id"})
                return
            host_hdr = self.headers.get("Host", "127.0.0.1:8787")
            scheme = "https" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else "http"
            base_url = os.environ.get("XINIT_PUBLIC_URL", f"{scheme}://{host_hdr}").rstrip("/")
            if ("127.0.0.1" in base_url or "localhost" in base_url) and not os.environ.get("XINIT_PUBLIC_URL"):
                _lan = _detect_lan_ip()
                if _lan:
                    base_url = base_url.replace("127.0.0.1", _lan).replace("localhost", _lan)
            form = {
                "mode": "payment",
                "client_reference_id": f"{uid}:{game_id}",
                "metadata[uid]": str(uid),
                "metadata[game_id]": game_id,
                "line_items[0][quantity]": "1",
                "line_items[0][price_data][currency]": currency,
                "line_items[0][price_data][unit_amount]": str(amount_cents),
                "line_items[0][price_data][product_data][name]": title,
                "success_url": f"{base_url}/api/store/stripe-success?session_id={{CHECKOUT_SESSION_ID}}&uid={uid}&game_id={game_id}",
                "cancel_url": f"{base_url}/api/store/stripe-cancel",
            }
            owned_row = _user_owns_game(uid, game_id)
            if owned_row:
                self._send_json(409, {
                    "ok": False,
                    "already_owned": True,
                    "receipt_id": owned_row.get("receipt_id", ""),
                    "error": "Already owned — no duplicate charge was made.",
                })
                return
            now_ts = time.time()
            sess_key = (uid, game_id)
            with _CHECKOUT_LOCK:
                cached = _ACTIVE_STRIPE_SESSIONS.get(sess_key)
                if cached and (now_ts - float(cached.get("ts", 0))) < 300 and cached.get("checkout_url"):
                    self._send_json(200, {
                        "ok": True,
                        "reused": True,
                        "session_id": cached.get("session_id", ""),
                        "checkout_url": cached.get("checkout_url", ""),
                        "mode": cached.get("mode", _stripe_mode()),
                    })
                    return
                bucket = int(now_ts // 300)
                idem_key = f"xinit-checkout-{uid}-{game_id}-{bucket}"
                st_c, sess = _stripe_api_request("POST", "/v1/checkout/sessions", form, idempotency_key=idem_key)
                if st_c in (200, 201) and sess.get("url"):
                    _ACTIVE_STRIPE_SESSIONS[sess_key] = {
                        "ts": now_ts,
                        "session_id": sess.get("id", ""),
                        "checkout_url": sess.get("url", ""),
                        "mode": _stripe_mode(),
                        "amount_cents": amount_cents,
                        "currency": currency.upper(),
                    }
            if st_c in (200, 201) and sess.get("url"):
                self._send_json(200, {
                    "ok": True,
                    "session_id": sess.get("id", ""),
                    "checkout_url": sess.get("url", ""),
                    "mode": _stripe_mode(),
                })
            else:
                err_msg = (sess.get("error") or {}).get("message", "Could not create Stripe Checkout session.")
                self._send_json(502, {"ok": False, "error": err_msg})
            return

        if path == "/api/lobby/invite":
            self._send_json(200, {"ok": True})
            return

        self._send_json(404, {"error": "Not found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="XInitiative Online Account & Friends Server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (0.0.0.0 allows phones on LAN/Wi-Fi)")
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