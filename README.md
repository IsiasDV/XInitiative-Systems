# XInitiative Systems (FlipX & StationX)

Official update repository for **FlipX** (`640×480` handheld) and **StationX** (`1920×1080` output home console (`1280×720` layout canvas)).

## Files

* `FlipX_Python.zip` — FlipX menu & assets (zipped at root).

* `StationX_Python.zip` — StationX menu & assets (zipped at root).

* `version.json` — Version and SHA-256 manifest read by the auto-updater.

* `xinitiative_server.py` — Shared SQLite online account, friends, and store server.

* `apply_update.py` — Safe in-place updater (preserves `.env`, `.env.local`, and `server_link.json`).

* `hub_links.json` — Shared list of linked developer store hub URLs pulled automatically by every console.

* `publish_update.bat` — Windows helper script to sync and publish updates to GitHub.

* `.env.example` / `server_link.example.json` — Templates for local server and remote payment linking.

## How Updates Work

Both menus automatically check `IsiasDV/XInitiative-Systems` on launch:

1. First checks **GitHub Releases** (`releases/latest`).

2. Falls back to `version.json` on the `main` branch.

3. Falls back to `xinitiative_server.py` (`/api/updates/{system}/latest`) if GitHub is unreachable.

4. Falls back to scanning local update files only when offline or when no newer online version exists.

## Developer Guide

### 1. Running on Windows, macOS, and Linux

Both systems run on **Python 3.10+** with `pygame-ce` and `pywebview`. Always install dependencies from `requirements.txt` inside the extracted console folder (`FlipX_Python/` or `StationX_Python/`).

#### Windows

```
cd path\to\FlipX_Python   # or StationX_Python
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Standard launch (shows console logs)
python flipx_menu.py       # or stationx_menu.py

# Silent launch (no terminal window; writes logs to logs/)
pythonw Launch_FlipX.pyw   # or Launch_StationX.pyw


```

* **Tip**: `pywebview` uses Microsoft Edge WebView2 on Windows 10/11 (pre-installed on most systems). If a web game or Shop checkout window fails to open, install the **Edge WebView2 Evergreen Runtime**.

#### macOS

```
cd /path/to/FlipX_Python   # or StationX_Python
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python3 flipx_menu.py      # or stationx_menu.py


```

* **Notes**:

  * `Launch_*.pyw` and Windows-only Win32 calls (such as `GWLP_HWNDPARENT` window parenting and `CREATE_NO_WINDOW`) are Windows-specific; launch directly with `python3 flipx_menu.py` or `python3 stationx_menu.py`.

  * macOS uses the built-in Cocoa WebKit backend for `pywebview`.

  * If you run from Terminal and a game or controller isn't detected, check **System Settings → Privacy & Security** for Input Monitoring / Accessibility permissions.

#### Linux

```
# Install system libraries needed by pygame-ce / SDL2 and pywebview (Ubuntu/Debian example)
sudo apt update
sudo apt install -y python3-venv python3-pip libsdl2-2.0-0 libsdl2-mixer-2.0-0 \
  python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1

cd /path/to/FlipX_Python   # or StationX_Python
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python3 flipx_menu.py      # or stationx_menu.py


```

* **Notes**:

  * On Fedora/Arch, install the equivalent `webkit2gtk4.1` and `gtk3` + `python-gobject` packages.

  * On Wayland sessions, if window positioning or gamepad focus behaves oddly, try running with `SDL_VIDEODRIVER=x11 python3 flipx_menu.py`.

  * `Launch_*.pyw` is Windows-only; use `python3` directly on Linux.

### 2. Local Online Server & Remote Store Linking

* **Hosting your own test server**: Copy `.env.example` to `.env`, configure any required environment variables locally, and run `python3 xinitiative_server.py`. Never commit `.env` or any API/Stripe secret keys to git.

* **Connecting a console to a remote store server**: Copy `server_link.example.json` to `server_link.json` inside your console folder and point it to the live server URL (or set `STRIPE_SERVER_URL` in your environment). Both files are listed in `apply_update.py`'s protected list so auto-updates won't overwrite your local config.

### 3. Tips for Second-Party & Indie Developers

#### Packaging a Game Hub (`game.json` & `updates.json`)

Both FlipX and StationX run an automatic background game check once per boot (`_start_auto_game_update()`). They read your game's hub `game.json` and `updates.json`, download changed assets using **SHA-256 diffing**, and refresh the live cache automatically.

Recommended `game.json` fields:

```
{
  "id": "your_game_slug",
  "title": "Your Game Title",
  "description": "Short description shown in the Shop Game Info view.",
  "url": "https://your-game.example.com/",
  "hub_url": "https://hub.your-game.example.com",
  "version": "1.0.0",
  "status": "Live",
  "is_web": true,
  "supports_save_sync": true,
  "supports_friends_bridge": true,
  "thumb": "https://hub.your-game.example.com/assets/banner.png",
  "logo": "https://hub.your-game.example.com/assets/logo.png",
  "screenshots": [
    "https://hub.your-game.example.com/assets/shot1.png",
    "https://hub.your-game.example.com/assets/shot2.png",
    "https://hub.your-game.example.com/assets/shot3.png"
  ],
  "meta": ["Action", "Singleplayer", "Controller Ready"]
}


```

#### Art & Asset Guidelines (Respect Console Quality Differences)

Keep separate art sizing for handheld **FlipX** vs. home-console **StationX** so assets stay sharp without bloating downloads:

| Asset | Where It Appears | FlipX (`640×480`) | StationX (`1280×720` HQ) | 
| ----- | ----- | ----- | ----- | 
| **Game Logo** (`logo`) | Home icons (Horizontal, Grid, List) on a dark rounded backing | `512×256` RGBA PNG, transparent bg, tight-cropped & centered | `1024×512` RGBA PNG, transparent bg, tight-cropped & centered | 
| **Game Banner** (`thumb`) | Expanded bottom dock & Shop `Game Info` card | `640×320` PNG/JPG | `1024×512` PNG/JPG (HQ) | 
| **Screenshots** (`screenshots`) | Shop `Game Info` 3-slot row (up to 4 URLs synced, first 3 shown) | `16:9` or `2:1` PNG/JPG | `16:9` or `2:1` PNG/JPG (HQ) | 

#### Design & Integration Best Practices

* **Always use transparent logos with even padding**: Crop dead margins on all four sides and center the artwork before exporting so logos scale uniformly inside square Home icons.

* **Keep banners clean at the center**: Both consoles display your `thumb` banner cleanly inside the expanded bottom dock (`184×96` on FlipX, `348×128` on StationX) and in the Shop `Game Info` view—no text overlay is placed over it anymore.

* **Version bumps trigger updates**: Bump `"version"` in `game.json` and update image files cleanly; the SHA-256 diffing updater skips unchanged assets and automatically invalidates cached thumbnails when an image changes.

* **Support 3 save slots & JSON storage**: Both consoles surface `File 1`–`File 3` in the expanded bottom dock and report storage type (`web JSON` or `local JSON`) inside the **Game Data Management** modal.

* **Controller-first navigation**: Test menus and games with D-pad/left stick, `A`/Confirm, `B`/Back, and `LB`/`RB` layout switching—both consoles keep mouse and controller focus in sync.

* **Never ship secrets in client zips**: Any paid-store credentials or Stripe keys belong strictly in environment variables / `.env` on the host `xinitiative_server.py`.

* **Release checklist**: When shipping a console menu update, increment `APP_VERSION` in both `flipx_menu.py` and `stationx_menu.py`, zip both folders at root, update `version.json` with exact `sha256` and `size_bytes`, and keep `publish_update.bat`, `.env.example`, `.gitignore`, and `server_link.example.json` in the repo root.

### 4. Adding Developer Store Links (Multi-Hub Support)

Other developers do **not** need to fork the console menus or overwrite your store hub. Every FlipX and StationX console automatically loads **all** store links listed in `hub_links.json` from the repo (alongside your default games) and merges them into the Shop without being limited to one hub at a time:

```
{
  "hubs": [
    "https://home.riseoflyric.com",
    "https://hub.another-indie-studio.com"
  ]
}

```

* Add one URL per developer hub to `"hubs"` in `hub_links.json`—every console fetches it automatically during Shop sync and displays all linked games side by side.

* Each hub URL can serve a single game via `/game.json` **or** multiple games via `/catalog.json` (`{"games": [...]}`).

* For local testing before adding a link to the shared repo, drop URLs or game entries into `hub_sites.json` (or a local `hub_links.json`) inside your console folder.

### 5. Account & Mutual Friends Injector (Online Games)

When launching a web game inside FlipX or StationX (such as **Rise of Lyric** or other online games with their own account system), the console automatically injects `window.XInitiativeAccountInjector` so both the player's **online account** and **mutual in-game friends** (only friends who **also own** the game) are available right away:

```js
// Read injected account & mutual game-owning friends immediately or on ready
window.XInitiativeAccountInjector.onReady((payload) => {
  const account = payload.user;              // { uniqueID, username, displayName, pfp, system, account_ref }
  const mutualFriends = payload.game_friends; // Only friends who also own this game (owns_game: true)
});
```

* Also available via `localStorage` (`xinit_user`, `xinit_account_ref`, `xinit_game_friends`, `xinit_friends`), `window.XInitiativeBridge.getGameFriends()`, and `window.postMessage` (`type: "xinit:account-inject"`) for embedded iframes.
* Both consoles automatically call `POST /api/ownership/record` on launch and query `GET /api/game-friends/<uid>/<game_id>` on `xinitiative_server.py`, so both free and paid games track mutual ownership across FlipX and StationX.
