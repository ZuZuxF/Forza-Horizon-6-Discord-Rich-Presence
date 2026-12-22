# Forza Horizon 6 — Discord Rich Presence

A lightweight, dark-themed Windows app that reads Forza Horizon 6's official **Data Out** UDP telemetry (324-byte packet format) and displays your live driving status on Discord—with **no game file edits or memory reading**.

## Features

- **704 Built-In FH6 Cars:** Bundled `cars.json` maps `CarOrdinal` IDs to car names out of the box (plus a **Quick Save Unknown Car** bar for newly added Festival Playlist or DLC cars).
- **Forza Wiki Renders + High-Res FH6 Background:** Automatically fetches official in-game Forza Horizon 6 car PNG renders for the circular badge (`small_image`) and high-resolution Forza Horizon 6 key art for the main image (`large_image`), cached locally in `image_cache.json`.
- **Discord + Discord Phoenix Support:** Uses `pypresence` with a built-in Windows named-pipe fallback (`DirectDiscordIPC`) that handles `ERROR_PIPE_BUSY` so it works with both standard Discord and **Discord Phoenix**.
- **Rich Driving & Event States:** Detects `In Event` (with race position, lap, and live race timer), `Drifting`, `Airborne!`, `Smashing Objects` (via FH6's `SmashableMass` / `SmashableVelDiff` telemetry), `Off-Roading`, `Splashing Through Puddles`, `Reversing`, `Speeding`, `Top-Speed Run`, and `Cruising`.
- **Menu / Car Select Status:** Live dropdown (`Selecting a Car`, `In Garage / Festival`, `Tuning / Upgrading`, `Photo Mode`, `In Menus / Paused`) accessible from both the window and the system tray. *(FH6 pauses UDP output in menus, so menu sub-states are switched manually.)*
- **Session Peak Speed & Boost:** Tracks top speed for the current session and shows turbo boost (`PSI`) on hover.
- **Clickable Discord Button:** Links automatically to the current car's Forza Wiki page, or to any custom `https://` convoy/invite URL.
- **System Tray & Auto-Clear:** Hides cleanly to a custom **FH6** tray icon, and automatically clears your Discord status when Forza Horizon 6 closes.
- **UDP Forwarding:** Optional `--forward` / `host:port` pass-through for running alongside SimHub, Moza, or other telemetry tools.

## Quick Start (Standalone Windows `.exe`)

1. Download **`FH6DiscordRPC.exe`** from the **Releases** page (no Python required).
2. Open the [Discord Developer Portal](https://discord.com/developers/applications), create a **New Application** (e.g. `Forza Horizon 6`), and copy its **Application ID**.
3. Run **`FH6DiscordRPC.exe`**, paste the **Application ID** into **Discord Application Client ID**, and click **Start**.
4. Make sure the **Discord desktop app** (or Discord Phoenix) is open with **User Settings → Activity Privacy → Share your detected activities with others** enabled.

## Forza Horizon 6 Setup

In-game, open **Settings → HUD and Gameplay → Data Out**:

| Setting | Value |
| --- | --- |
| **Data Out** | `On` |
| **Data Out IP Address** | `127.0.0.1` *(or your PC's local IP if playing on console)* |
| **Data Out IP Port** | `20440` *(avoid ports `5200`–`5300`)* |

> **Note:** Forza Horizon 6 only sends UDP packets while you are actively driving (not during menus, pauses, replays, or rewinds). If you play via the **Microsoft Store / Xbox App** on Windows and packets don't arrive, add a one-time Windows Loopback Exemption for the game package.

## Customizing Map Zones (`zones.json`)

Click **Edit zones.json** inside the app to define custom map regions (circle or bounding box) with optional regional `"image"` URLs/asset keys:

```json
{
  "zones": [
    {
      "name": "Your Region Name",
      "x": 0.0,
      "z": 0.0,
      "radius": 250.0,
      "image": ""
    }
  ]
}
```

## Running or Building from Source

Requires **Python 3.10+**:

- **Run GUI:** Double-click `run_gui.bat` (or run `pip install -r requirements.txt && python gui_app.py`).
- **Build `.exe` locally:** Double-click `build_exe.bat` → outputs `dist\FH6DiscordRPC.exe` with `cars.json` and `fh6_icon.ico` embedded.
- **Automated Cloud Build:** Pushing to `main` triggers `.github/workflows/build-windows.yml`, which compiles `FH6DiscordRPC.exe` on GitHub's Windows runner and uploads it under **Actions → Artifacts**.

## CLI Mode (Optional)

```bash
python fh6_discord_rpc.py --test --dry-run
python fh6_discord_rpc.py --client-id YOUR_APP_ID --unit kmh
```
