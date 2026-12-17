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

## Windows Testing
Extract either `FlipX_Python.zip` or `StationX_Python.zip` into separate folders.
Open command prompt in either system root folder.
Type the command, or paste from here.
`pip install -r requirements.txt`

From there, simply run either `flipx_menu.py` or `stationx_menu.py`
The auto-updater will check for updates, and ask you to install any new updates.
You can manually update the system in the system settings.
Controllers are supported, and controls are bindable.
