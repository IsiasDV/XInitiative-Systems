# XInitiative Systems (FlipX & StationX)

This repository hosts the release packages for **FlipX** (`640x480` handheld) and **StationX** (`1280x720` home console), along with the shared `xinitiative_server.py` backend.

## Included Files
- `FlipX_Python.zip` — Complete FlipX menu & assets (zipped at root).
- `StationX_Python.zip` — Complete StationX menu & assets (zipped at root).
- `xinitiative_server.py` — Shared SQLite online account, friends, and update server.
- `version.json` — Release version and SHA-256 manifest.

## Setting Up the GitHub Auto-Updater
1. Create a public GitHub repository (for example, `IsaiahDew/XInitiative-Systems`).
2. Upload the contents of this zip to the repository.
3. Create a **GitHub Release** (tag `v1.0.0`) and attach `FlipX_Python.zip` and `StationX_Python.zip` as release assets.
4. In `flipx_menu.py` and `stationx_menu.py`, set:
   ```python
   GITHUB_REPO = "YOUR_USERNAME/YOUR_REPO"
   ```
   (or set the `XINIT_GITHUB_REPO` environment variable).
5. Whenever you publish a newer release tag (e.g. `v1.1.0`) with updated zips attached, both menus will automatically detect, download, verify, extract (preserving user saves/accounts/settings), and restart into the new version on launch.
