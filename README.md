# XInitiative Systems (FlipX & StationX)

Official update repository for **FlipX** (`640x480` handheld) and **StationX** (`1280x720` home console).

## Files
- `FlipX_Python.zip` — FlipX menu & assets (zipped at root).
- `StationX_Python.zip` — StationX menu & assets (zipped at root).
- `version.json` — Version and SHA-256 manifest read by the auto-updater.
- `xinitiative_server.py` — Shared SQLite online account & friends server.

## How Updates Work
Both menus automatically check `IsiasDV/XInitiative-Systems` on launch:
1. First checks **GitHub Releases** (`releases/latest`).
2. Falls back to `version.json` on the `main` branch.
3. Falls back to `xinitiative_server.py` if GitHub is unreachable.
