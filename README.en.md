# AULA Neos75 Screen

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0--only-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Tsukumi233/aula-neos75-screen?label=Release)](https://github.com/Tsukumi233/aula-neos75-screen/releases/latest)
[![Platform: Windows / macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-0078D6.svg)](#requirements--platform-support)
[![Electron](https://img.shields.io/badge/Desktop-Electron-47848F.svg)](app/package.json)

[中文](README.md) | **English**

Open-source desktop control app and live 480×360 web-page engine for the **AULA Neos75** mechanical keyboard:
- **Live Custom 480×360 Screen Pages**: Render any HTML/CSS/JS page (clocks, system monitors, now playing, live 24-band audio spectrum, cassette deck, nixie clock, photos, or custom pages) straight into the screen knob's cycle (**Page 7–14**), running purely in RAM with zero daily flash wear.
- **Complete Open-Source Aula Hub Replacement**: 1:1 physical Neos75 keymap editor, dual knobs (firmware + PC-side actions), 16 macro slots, 4 tap-dance advanced keys, 44 RGB effects, performance/sleep settings, automatic backup, and 4 official colorway themes.
- **Built for AI Agents**: Full-coverage `neos75ctl --json` CLI, local HTTP/SSE API, and one-click real-path Skill prompt so Claude Code, Codex, Cursor, and other agents can design, check, hot-reload custom screen pages and configure the entire keyboard.

---

## Best-Practice Quick Start (New Users)

Most users **do not need Python or Node.js**. Follow these 4 steps:

### 1. Download & Install from GitHub Releases (Recommended)

Download the latest installer from [**GitHub Releases**](https://github.com/Tsukumi233/aula-neos75-screen/releases/latest):

- **Windows 10 / 11 (x64)**: Run `Neos75Screen-Setup-<version>.exe` (per-user install, no admin required; bundles Python, `neos75d`, 14 built-in pages, and the Agent skill; renders pages with system Edge or Chrome).
- **macOS (Apple Silicon arm64)**: Open `Neos75Screen-<version>-arm64.dmg` and drag `Neos75Screen.app` into **Applications**. On first launch (ad-hoc signed), run:
  ```bash
  xattr -cr /Applications/Neos75Screen.app
  ```
- **Built-in Update Checker**: The desktop app checks GitHub Releases quietly at startup and shows a badge on **Settings** when a new release is out (or click **Check for Updates** manually anytime).

### 2. Plug In & Configure Keyboard (Zero Risk, No Firmware Change Needed)

Connect your Neos75 over **USB or 2.4G receiver** (Bluetooth does not expose VIA) and open **Neos75 Screen** to configure keys, knobs, macros, tap dance, RGB lighting, and performance settings immediately. Your first read automatically saves a full keyboard backup (`keyboard_backup.json`) for one-click restore.

### 3. Unlock Live Custom Screen Pages (One-Click Auto-Detect Screen Patch)

To display live 480×360 web pages on the screen (Page 7–14), flash the screen patch once (writes only the App region `0x08000..0x7EFFF`, leaving bootloader `0x00000..0x07FFF` and config page `0x7F000..0x7FFFF` untouched; realtime pages run in RAM only).

**Prerequisites (Windows)**: **no Git or repo clone required** (fetches and caches the flasher under `%LOCALAPPDATA%\Neos75Screen\patcher`), **Python 3.10+** (install via `winget install Python.Python.3.12` if needed), internet access on first run (to install `firmware/.venv` and the official ~250 MB Arm GNU Toolchain), keyboard connected over **USB**, and Aula Hub closed. Open PowerShell and run this single line:

```powershell
irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1 | iex
```

> If you already cloned this repository, you can also run `powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1` directly from the repo root.

The script automatically fetches the latest patcher from GitHub (preserving your cached `firmware/.venv` and SHA-256-verified official Arm GNU Toolchain), pauses `neos75d` and confirms USB release, enters DFU on the verified `FF60:61` interface (with guided Zadig WinUSB steps if needed), atomically saves and verifies a permanent backup of `bootloader`/`app`/`config` under `~/Tools/aula_neos75_backup` (isolating into a new sibling folder if an existing backup belongs to a different device/build), **auto-detects your stock build** (factory `Sep  6 2026 23:18:16` or Aula Hub cloud `Sep  6 2026 20:47:09`), builds and checks the approved release SHA-256, flashes App-only with byte-for-byte readback (attempting automatic rollback if an error occurs after erase while DFU remains reachable; if disconnected or post-reboot HELLO fails, run `--restore` manually with your saved backup), enforces a 20 s quiet boot window, and verifies `HELLO flags=127`.

Restore stock screen firmware anytime from your saved backup (no clone needed; if the flasher isolated this device's backup into a sibling folder, pass the exact `--backup "<path>"` printed by the script):
```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1))) --restore
# Or offline / with an isolated backup folder:
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Neos75Screen\patcher\tools\patch_screen.ps1" --restore --backup "<backup-dir>"
```

### 4. Customize Screen Pages & Use AI Agents

- **GUI**: Drag and reorder pages in **Screen Pages**, customize options (photos, titles, layouts), and see live updates within 1 second.
- **AI Agents**: Click **Copy Prompt** in the Screen sidebar and paste into Claude Code, Codex, or Cursor. The prompt includes the real installed paths to `SKILL.md`, `reference.md`, `API.md`, `design/custom`, and `neos75ctl`. Agents can scaffold pages (`neos75ctl new --layout strip|full|blank`), run offline CDP checks (`neos75ctl check`, no Playwright needed), live hot-reload edited HTML within ~1 s, remap knobs, and configure VIA/Vial keys, macros, lighting, and tap dances.

---

## Built-In Pages & Performance

| Page | Description |
|---|---|
| `neos_clock` / `neos_system` / `neos_player` | Clock, CPU/GPU/RAM monitor, and Now Playing on stock Page 3 / 1 / 4 artwork |
| `neos_hifi_clock` | Chrome-bezel Hi-Fi analog dial with red second hand and date window |
| `neos_hifi_meters` | Analog CPU / GPU VU meters with RAM, temp, disk, and network faders |
| `neos_hifi_player` | Now Playing + live 24-band loopback FFT audio spectrum (~13–17 FPS) |
| `neos_nixie` | Y2K segment clock glowing inside the stock Page 2 glass capsule |
| `neos_cassette` | Full-screen cassette deck with spinning chrome reels and progress-driven tape packs |
| `neos_photo?src=…` | Custom photo frame (`full=1` for full-screen display) |

By sending only modified 16×16 tiles (region frames) with a 5 ms firmware tick, pipelined receives, and an in-RAM page cache (~5 ms instant page switch): small animated regions reach **~47 FPS**, 24-band audio spectrum **~13 FPS**, and full-screen changes **~2 FPS** over 58 KB/s USB HID.

---

## Requirements & Platform Support

| Feature | Windows 10 / 11 (x64) | macOS (Apple Silicon arm64) |
|---|---|---|
| **Keyboard VIA / Vial Config** | ✅ Wired & 2.4G | ✅ Wired & 2.4G |
| **Live Screen & Custom HTML Pages** | ✅ Edge / Chrome | ✅ Chrome / Edge / Brave / Chromium |
| **System Telemetry** | ✅ CPU / GPU / RAM / Temp / Disk / Net | ✅ CPU / RAM / Disk / Net |
| **Media Session & Audio Spectrum** | ✅ Supported | ⏳ Windows only |
| **PC-Side Knob Actions** | ✅ Supported | ⏳ Windows only |
| **One-Click Screen Patcher** | ✅ `tools/patch_screen.ps1` | ⏳ Flash on Windows |

---

## Supported Firmware & Safety

> [!WARNING]
> **This repository does NOT include or distribute any vendor firmware binaries.** Always keep your read-only stock backup safe.

- **Factory pre-installed**: `V1.0.3 Sep  6 2026 23:18:16` (App SHA-256 `66679ff2cb06ab5a5e47673f679e14e68bf2082fb6401b3808ca58d7f2e1a40c`) — hardware-verified.
- **Aula Hub cloud latest (file 420)**: `V1.0.3 Sep  6 2026 20:47:09` (App SHA-256 `74f2fa47a76206526ade19dc66c398fa18dbfecf779c008b4470cf63706a726b`) — adapted and verified in Unicorn emulator (pending real-device verification).
- Unknown builds are rejected safely after read-only backup. See [`firmware/README.md`](firmware/README.md), [`docs/PROTOCOL.md`](docs/PROTOCOL.md), [`docs/DESIGN.md`](docs/DESIGN.md), and [`SECURITY.md`](SECURITY.md).

---

## Developers: Run & Build from Source

```powershell
# Windows (Python 3.10+ and Node.js LTS)
powershell -ExecutionPolicy Bypass -File setup.ps1
.\Neos75.cmd                                # real keyboard
npm --prefix app run fake                   # simulated screen & keyboard
sdk\.venv\Scripts\python tools\ci_check.py  # local CI & tests
sdk\.venv\Scripts\python tools\build_app.py # build Windows installer
```

```bash
# macOS (Apple Silicon arm64)
uv venv --python 3.12 sdk/.venv
uv pip install --python sdk/.venv/bin/python -e 'sdk[widgets,check,test]'
(cd app && npm install)
sdk/.venv/bin/python tools/ci_check.py
sdk/.venv/bin/python tools/build_app.py     # build arm64 DMG & ZIP
```

## License & Disclaimer

- Independent open-source project under **[GNU General Public License v3.0 (GPL-3.0-only)](LICENSE)**; not affiliated with or endorsed by AULA.
- See [`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md), [`CHANGELOG.md`](CHANGELOG.md), and [`design/SOURCES.md`](design/SOURCES.md).
