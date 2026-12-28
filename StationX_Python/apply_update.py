import json
import os
import stat
import subprocess
import sys
import time
import traceback
import zipfile
from pathlib import Path


def _log(log_path: Path, msg: str) -> None:
    try:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def wait_pid_exit(pid: int, timeout_s: float = 15.0) -> None:
    if pid <= 0:
        return
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if handle:
                kernel32.WaitForSingleObject(handle, int(timeout_s * 1000))
                kernel32.CloseHandle(handle)
                return
        except Exception:
            pass
    end = time.time() + timeout_s
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.15)


def main() -> int:
    if len(sys.argv) < 8:
        return 2
    zip_path = Path(sys.argv[1])
    install_root = Path(sys.argv[2])
    parent_pid = int(sys.argv[3])
    restart_after = sys.argv[4] == "1"
    script_path = Path(sys.argv[5])
    state_path = Path(sys.argv[6])
    state_json = sys.argv[7]
    log_path = install_root / "update_log.txt"

    _log(log_path, f"Updater started: zip={zip_path} root={install_root} parent_pid={parent_pid} restart={restart_after}")
    try:
        # Wait for the running app to close and release pygame/file locks
        time.sleep(0.4)
        wait_pid_exit(parent_pid, timeout_s=15.0)
        time.sleep(0.35)

        if not zip_path.is_file():
            _log(log_path, f"ERROR: Update zip not found: {zip_path}")
            return 1

        protected_prefixes = ("data/", "games/", "user_data/", "saves/")
        protected_names = {
            ".env", ".env.local", "server_link.json", "account.json", "accounts.json", "accounts_db.json", "friends.json",
            "system_settings.json", "installed_games.json", "save_slots.json",
            "saves.json", "storestruct.json", "store_struct.json",
            "controller_config.json", "update_state.json", "update_log.txt",
        }

        updated = 0
        skipped = 0
        failed = 0
        bs = chr(92)

        with zipfile.ZipFile(zip_path, "r") as zf:
            names = [n.replace(bs, "/") for n in zf.namelist() if not n.endswith("/")]
            top_dirs = {n.split("/")[0] for n in names if "/" in n}
            strip_prefix = ""
            if len(top_dirs) == 1 and all("/" in n for n in names):
                only_dir = next(iter(top_dirs))
                if only_dir.lower() != "assets":
                    strip_prefix = only_dir + "/"

            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel = member.filename.replace(bs, "/")
                if strip_prefix and rel.startswith(strip_prefix):
                    rel = rel[len(strip_prefix):]
                if not rel or rel.startswith("/") or ".." in rel.split("/"):
                    continue
                if rel.lower().startswith(protected_prefixes) or Path(rel).name.lower() in protected_names:
                    skipped += 1
                    continue

                dest = install_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                data = zf.read(member.filename)

                if dest.exists():
                    try:
                        if dest.read_bytes() == data:
                            skipped += 1
                            continue
                    except Exception:
                        pass
                    try:
                        os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
                    except Exception:
                        pass

                ok = False
                last_err = None
                for attempt in range(16):
                    try:
                        tmp_dest = dest.with_name(dest.name + ".upd_tmp")
                        tmp_dest.write_bytes(data)
                        os.replace(tmp_dest, dest)
                        ok = True
                        break
                    except PermissionError as exc:
                        last_err = exc
                        time.sleep(0.25)
                    except OSError as exc:
                        last_err = exc
                        try:
                            dest.write_bytes(data)
                            ok = True
                            break
                        except Exception as exc2:
                            last_err = exc2
                            time.sleep(0.25)
                if ok:
                    updated += 1
                else:
                    failed += 1
                    _log(log_path, f"WARN: Could not replace {rel}: {last_err}")

        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(state_json, encoding="utf-8")
        except Exception as exc:
            _log(log_path, f"WARN: Could not write update_state.json: {exc}")

        _log(log_path, f"Install finished: updated={updated} skipped={skipped} failed={failed}")

        if restart_after and script_path.exists():
            _log(log_path, f"Relaunching: {script_path} --skip-update-check")
            kw = {"cwd": str(install_root), "close_fds": True}
            if os.name == "nt":
                kw["creationflags"] = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                    | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                )
            else:
                kw["start_new_session"] = True
            subprocess.Popen([sys.executable, str(script_path), "--skip-update-check"], **kw)

        return 0 if failed == 0 else 3
    except Exception as exc:
        _log(log_path, f"FATAL: {exc}\n{traceback.format_exc()}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
