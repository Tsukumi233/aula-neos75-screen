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

- **Windows 10 / 11 (x64)**: Run `Neos75Screen-Setup-<version>.exe` (per-user install, no admin required; bundles Python, `neos75d`, 14 built-in pages, and the Agent skill; includes the Electron offscreen renderer).
- **macOS (Apple Silicon arm64)**: Open `Neos75Screen-<version>-arm64.dmg` and drag `Neos75Screen.app` into **Applications**. On first launch (ad-hoc signed), run:
  ```bash
  xattr -cr /Applications/Neos75Screen.app
  ```
  The desktop renderer is built in. Standalone CLI/service rendering can use Chrome, Edge, Brave or Chromium. Ad-hoc builds check GitHub Releases and offer the new DMG for manual replacement.
  Open **应用设置 → macOS 系统能力与权限** to check optional permissions and provider status. Live pages, VIA and native USB DFU require no privacy grants.
- **One-Click In-App Auto-Update & Pre-release Channel**: The desktop app checks GitHub Releases quietly at startup and shows an update indicator when a newer release is out. On Windows, click **One-Click Update & Restart** in **Settings** to delta-download via `electron-updater` (`.blockmap`), verify SHA-512, cleanly stop `neos75d`, silently upgrade in place, and relaunch automatically. To try upcoming features or verify fixes early, switch **Settings → Update Channel** to **Beta (Pre-release)** (`vX.Y.Z-beta.N`); once the stable release ships, beta builds graduate seamlessly, and switching back to **Stable** never forces an unsafe downgrade.

### 2. Plug In & Configure Keyboard (Zero Risk, No Firmware Change Needed)

Connect your Neos75 over **USB or 2.4G receiver** (Bluetooth does not expose VIA) and open **Neos75 Screen** to configure keys, knobs, macros, tap dance, RGB lighting, and performance settings immediately. Your first read automatically saves a full keyboard backup (`keyboard_backup.json`) for one-click restore.

On macOS, the default non-exclusive knob listener leaves native volume active. Under **旋钮 → VIA 增强旋钮模式**, map the selected layer’s volume turns to F13/F14 and optionally its press to F15. Those keys travel with the keyboard. Safe restore on the original Mac preserves any slots edited since enabling the mode and asks before overwriting them.

### 3. Unlock Live Custom Screen Pages (One-Click Built-In GUI Flasher)

To display live 480×360 web pages on the screen (Page 7–14), flash the screen patch once (writes only the App region `0x08000..0x7EFFF`, leaving bootloader `0x00000..0x07FFF` and config page `0x7F000..0x7FFFF` untouched; realtime pages run in RAM only).

- **In the Desktop App (Recommended — Windows and Apple Silicon macOS, zero terminal / zero Python / zero Git)**:
  1. Connect your Neos75 over **USB** and close Aula Hub;
  2. Open **Screen Firmware** in the left sidebar (or click the prompt banner in **Screen Pages**);
  3. Click **One-Click Flash Realtime Firmware** — macOS uses native driver-free USB DFU. Both installers include offline patches (the Windows installer bundles prebuilt ~12 KB pure open-source runtime patches with zero vendor firmware code plus an EV-signed offline Zadig 2.9 pre-configured for WinUSB and List All Devices, eliminating the ~250 MB Arm GCC download and external driver downloads). The flasher atomically saves and verifies a permanent backup of `bootloader`/`app`/`config` under `~/Tools/aula_neos75_backup` (isolating conflicts into a sibling folder), **auto-detects your stock build** (factory `Sep  6 2026 23:18:16` or Aula Hub cloud `Sep  6 2026 20:47:09`), applies and verifies the exact approved release SHA-256, asks for final confirmation before erasing App-only with byte-for-byte readback (attempting automatic rollback on post-erase failure), waits 20 s quietly, and verifies `HELLO flags=127`.
  4. **One-Click Lossless Stock Restore**: Click **One-Click Restore Stock Firmware** in the same **Screen Firmware** view anytime. It automatically matches a verified local backup (or lets you pick a custom folder), and **even on another PC with no local backup**, it losslessly strips the 12 patch slots directly from flash, verifies the exact full official stock SHA-256, and writes only the minimal ~69 sectors needed for a byte-clean stock image. Direct stock overwrite via official Aula Hub (after exiting this app) is also compatible.

- **Optional PowerShell One-Liner (no Git / no repo clone, requires Python 3.10+)**:

```powershell
irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1 | iex
# Restore stock anytime:
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1))) --restore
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
| **Live Screen & Custom HTML Pages** | Built-in Electron renderer | Built-in Electron renderer |
| **System Telemetry** | ✅ CPU / GPU / RAM / Temp / Disk / Net | CPU / GPU / RAM / disk / network, thermal state and available temperature sensors |
| **Media Session & Audio Spectrum** | ✅ Supported | Apple Music / Spotify, local `POST /api/media/now-playing`, 24-band Core Audio Tap spectrum on macOS 14.2+ |
| **PC-Side Knob Actions** | ✅ Supported | Firmware turns, local mappings and reversible VIA enhanced mode |
| **One-Click Screen Patcher** | ✅ `tools/patch_screen.ps1` | Native USB DFU, verified backup-free lossless restore for supported patches (simulated device tests) |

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
./setup.sh --skip-device   # SDK, native helper and desktop dependencies, without checking USB
npm --prefix app start     # real keyboard
npm --prefix app run fake  # simulated devices
sdk/.venv/bin/neos75ctl status --json
sdk/.venv/bin/python tools/ci_check.py
sdk/.venv/bin/python tools/build_app.py --prebuilt-dir /path/to/prebuilt
```

By default `./setup.sh` performs a read-only connection check. Use `--skip-app` to skip npm and fonts. The helper requires Xcode Command Line Tools. Packaging requires uv and the prebuilt patches for both supported builds from a package’s `resources/flasher/prebuilt/`, or Arm GNU 14.3.Rel1 to compile them locally.

## License & Disclaimer

- Independent open-source project under **[GNU General Public License v3.0 (GPL-3.0-only)](LICENSE)**; not affiliated with or endorsed by AULA.
- See [`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md), [`CHANGELOG.md`](CHANGELOG.md), and [`design/SOURCES.md`](design/SOURCES.md).
