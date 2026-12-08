# AULA Neos75 Screen

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0--only-blue.svg)](LICENSE)
[![Platform: Windows / macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-0078D6.svg)](#requirements--compatibility)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](sdk/pyproject.toml)
[![Electron](https://img.shields.io/badge/Desktop-Electron-47848F.svg)](app/package.json)

[中文](README.md) | **English**

Drive the 480×360 display on an **AULA Neos75** mechanical keyboard directly from your PC with live HTML pages (clocks, system monitors, now playing, real-time audio spectrum, cassette deck, Nixie clock, photos, or any custom web page), and replace the vendor's Aula Hub with an open-source desktop app for configuring keys, both knobs, macros, tap dance, lighting, and performance settings.

Turn the screen knob to cycle seamlessly from the 6 stock pages into your live host pages (Page 7–14). All live frames and page caches live exclusively in the screen MCU's RAM — zero flash wear during daily use.

> <!-- TODO: Drag & drop screenshots into the GitHub editor and replace this placeholder with the generated URLs -->
> **Screenshot Placeholder**: Upload desktop UI screenshots on GitHub and replace this block (locally you can run `cd app && npm run shots` in fake mode to generate UI screenshots into `app/screenshots/`).

## Highlights

- **Live 480×360 HTML Pages**: Every screen page is a standard 480×360 HTML/CSS/JS document rendered offscreen via system Chrome/Edge. Only changed 16×16 tiles (region frames) are streamed over USB HID (~58 KB/s max), achieving 13–47 FPS for spectrum analyzers, VU meters, and animated widgets.
- **Native Knob Cycle (Page 7–14)**: With the patched screen firmware, up to 8 live pages appear right after the 6 stock pages. Reorder, add, remove, or tweak page options in the app and see changes on the screen in ~1 second without restarting or reflashing.
- **Open-Source Aula Hub Replacement**: Configure the keyboard MCU directly over VIA 12 / Vial 6 (wired and 2.4 GHz dongle supported) — 3-layer keymap, both encoders, 16 macros with live recording, 4 Vial Tap Dance slots, 44 RGB effects, performance & sleep settings, plus automatic first-read backup & one-click restore.
- **PC-Side Dual-Knob Customization**: Remap all 5 gestures (CW, CCW, press, hold+CW, hold+CCW) on both the screen knob and volume knob to launch apps/URLs, trigger shortcuts, scroll, zoom, control media, or flip screen pages. Defaults stay 100% stock.
- **Built for AI Agents & Automation**: Powered by a single-owner local daemon (`neos75d`), JSON-first CLI (`neos75ctl`), localhost HTTP API, and a ready-to-use agent skill (`.claude/skills/neos75-screen/`). The desktop app includes a one-click "Copy Agent Prompt" button for Codex, Cursor, Claude Code, etc.
- **Defense-in-Depth Safety**: Every outgoing screen HID report passes the allow-list in [`guard.py`](sdk/src/neos75screen/guard.py), and every keyboard packet passes `SafeApi` in [`via.py`](sdk/src/neos75screen/via.py) — blocking factory resets, bootloader jumps, EEPROM erases, and hazardous keycodes.

## Requirements & Compatibility

| Component | Details |
|---|---|
| **OS** | Windows 10 / 11 (64-bit), Apple Silicon macOS (arm64) |
| **Hardware** | AULA Neos75 keyboard (Screen HID `5542:0001`; Keyboard wired `1EA7:4884` / 2.4G dongle `6D66:8572`; Bluetooth does not expose VIA HID) |
| **Browser** | System Google Chrome or Microsoft Edge (used via CDP for offscreen rendering; no Playwright required at runtime) |
| **Stock Screen Firmware** | Desktop app, full keyboard configuration (keys, macros, RGB, performance), and PC-side knob remapping work out of the box; live screen pages require the patched screen firmware |
| **Patched Screen Firmware** | Currently targets stock screen build `V1.0.3 Sep  6 2026 23:18:16` only (see [Firmware & Flashing](#firmware--flashing)) |

On Apple Silicon, open the DMG and drag Neos75Screen into Applications. Install Chrome, Edge, Brave or Chromium for live pages. CPU, memory, disk and network widgets work on macOS. Host-side knob remapping, Windows media sessions and audio loopback are Windows-only. See the [macOS build instructions](README.md#3-在-apple-silicon-mac-上运行与打包).

## Quick Start

### 1. Run from Source

Prerequisites: **Python 3.10+** and **Node.js LTS**.

1. **One-time setup**: Right-click [`setup.ps1`](setup.ps1) → **Run with PowerShell** (or run `powershell -ExecutionPolicy Bypass -File setup.ps1`).
   - Everything is installed strictly inside this repository (`sdk\.venv`, widget dependencies, `app\node_modules`, local MiSans fonts, and optional official screen UI artwork unpacked locally into `design\official` via [`tools/ui_pack.py`](tools/ui_pack.py)).
   - Safe to re-run to repair dependencies; never modifies system-wide settings or flashes firmware.
2. **Launch the desktop app**: Double-click [`Neos75.cmd`](Neos75.cmd).
3. **Demo / Fake Mode (No Hardware Required)**:

```powershell
cd app
npm run fake
```

### 2. Build a Standalone Windows Installer

```powershell
sdk\.venv\Scripts\python tools\build_app.py
```

Produces a per-user NSIS installer at `app\dist\Neos75Screen-Setup-<version>.exe` bundling an embeddable Python runtime, the SDK, and pages (no admin privileges required). See [`app/README.md`](app/README.md) for details.

## Built-in Pages & Custom Widgets

| Page | Description |
|---|---|
| `neos_clock` / `neos_system` / `neos_player` | Clock, CPU/GPU/RAM monitor, and Now Playing built on stock Page 3 / 1 / 4 backgrounds |
| `neos_hifi_clock` | Chrome-bezel Hi-Fi analog dial with red second hand and date window |
| `neos_hifi_meters` | Analog CPU / GPU VU meters with RAM, temperature, disk, and network faders |
| `neos_hifi_player` | Now Playing + live 24-band loopback FFT audio spectrum (~13–17 FPS) |
| `neos_nixie` | Y2K segment clock glowing silver-blue inside the stock Page 2 glass capsule |
| `neos_cassette` | Gunmetal cassette deck with spinning chrome reels and progress-driven tape packs |
| `neos_photo?src=…` | Custom photo frame (`full=1` for full-screen display) |

Create your own 480×360 HTML page in [`design/custom/`](design/custom/README.md) or scaffold one with `neos75ctl new my_page --title "My Page"`. See [`design/neos/README.md`](design/neos/README.md) and [`.claude/skills/neos75-screen/reference.md`](.claude/skills/neos75-screen/reference.md).

## CLI, Local API & AI Agents

- **Desktop App**: Click **Copy Prompt** in the sidebar to copy the full skill instructions with your local paths for any AI coding agent.
- **CLI (`--json`)**: `sdk\.venv\Scripts\neos75ctl status --json`
- **Local HTTP API**: Bound to `127.0.0.1` with a random token in `%APPDATA%\neos75screen\service.json`. Spec: [`sdk/src/neos75screen/service/API.md`](sdk/src/neos75screen/service/API.md).
- **Python SDK**: See [`sdk/README.md`](sdk/README.md).

## Performance

USB HID on the screen MCU is capped at 64 bytes/ms (~58 KB/s measured). By encoding only modified 16×16 tiles (region frames) alongside the patched firmware's 5 ms tick, pipelined frame reception, and in-RAM page cache:

| Workload | Frame Size | Measured FPS |
|---|---|---|
| Small region (level meters) | ~0.7 KB | ~47 FPS |
| 24-band audio spectrum | ~3.5 KB | ~13 FPS (end-to-end) |
| Full-screen update | ~23 KB | ~2 FPS |

## Firmware & Flashing

> [!WARNING]
> **This repository does NOT include or distribute any vendor firmware binaries.** Flashing custom firmware carries hardware risk. Always create and verify a full read-only backup of your own device before making any changes.

- **Supported Stock Builds (auto-detected)**:
  - Factory pre-installed: `V1.0.3 Sep  6 2026 23:18:16` (App SHA-256 `66679ff2cb06ab5a5e47673f679e14e68bf2082fb6401b3808ca58d7f2e1a40c`)
  - Aula Hub cloud latest (file 420): `V1.0.3 Sep  6 2026 20:47:09` (App SHA-256 `74f2fa47a76206526ade19dc66c398fa18dbfecf779c008b4470cf63706a726b`)
  - Unknown builds are strictly rejected after read-only backup.
- **One-Click Guided Flashing (Windows)**:
  Connect the keyboard via USB and run this single command from the repository root in PowerShell:
  ```powershell
  powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1
  ```
  The script automatically sets up `firmware/.venv` and the official Arm GNU Toolchain (SHA-256 verified), releases `neos75d`, enters DFU (with guided Zadig WinUSB prompt if needed), backs up `bootloader`/`app`/`config` permanently to `~/Tools/aula_neos75_backup`, auto-detects your stock build, compiles the matching release patch, flashes App-only with full readback verification (auto-restoring stock on any error), waits 20 s quietly, and verifies HELLO (`flags=127`).
  Restore stock firmware anytime with:
  ```powershell
  powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --restore
  ```

Full protocol and firmware documentation (in Chinese): [`docs/PROTOCOL.md`](docs/PROTOCOL.md), [`docs/DESIGN.md`](docs/DESIGN.md), [`docs/FIRMWARE.md`](docs/FIRMWARE.md), [`docs/HWTEST.md`](docs/HWTEST.md).

## Repository Layout

| Path | Description |
|---|---|
| `app/` | Electron desktop app (keyboard configuration, screen page manager, tray & settings) |
| `sdk/` | Python SDK, `neos75d` daemon, `neos75` / `neos75ctl` CLIs, offscreen CDP renderer |
| `design/neos/` | Official Néos-styled 480×360 live pages |
| `design/widgets/` | General Hi-Fi / retro pages and shared `data.js` bridge |
| `design/custom/` | User-created custom pages |
| `firmware/` | Patch generator, freestanding Thumb-2 C runtime (`runtime.c`), and Unicorn emulator tests |
| `hwtest/` | Hardware verification and guarded flashing scripts |
| `tools/` | Offline DFU probe/flash/restore, local UI asset unpacker, installer builder, local CI script, Ghidra scripts |
| `tests/` | Integration and stress tests running the real SDK against emulated patched firmware |
| `docs/` | Protocol spec, firmware architecture, hardware test logs |

## Contributing, Security & Changelog

- See [`CONTRIBUTING.md`](CONTRIBUTING.md) for local setup, testing, and contribution guidelines.
- See [`SECURITY.md`](SECURITY.md) for our safety model and vulnerability reporting.
- See [`CHANGELOG.md`](CHANGELOG.md) for release history.

## Disclaimer

- This is an independent community open-source project and is **not affiliated with, endorsed by, or supported by AULA**.
- No proprietary vendor firmware binaries or official UI artwork are distributed in this repository.
- Flashing modified firmware is done entirely at your own risk.

## License

- Source code is licensed under **[GNU General Public License v3.0 (GPL-3.0-only)](LICENSE)**.
- Third-party library and design attributions are documented in [`design/SOURCES.md`](design/SOURCES.md) and [`sdk/pyproject.toml`](sdk/pyproject.toml).
