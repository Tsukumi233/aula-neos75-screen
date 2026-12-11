# AGENTS.md

Guidance for coding agents (Claude Code, Codex, Cursor and others) working in this repository.
`CLAUDE.md` is a symlink to this file.

Open-source project (GPL-3.0-only): drive the 480×360 screen of an AULA Neos75 keyboard from the PC (live HTML pages in the screen
knob's cycle, after the 6 stock pages), customize both knobs, and replace the vendor's Aula Hub for the keyboard
itself. Docs and UI text are Chinese; reply to the user in Chinese.

## Commands (Windows, from the repo root)

```bash
# Local CI check (hygiene, syntax, Markdown links, and SDK tests; no GitHub Actions workflow)
sdk/.venv/Scripts/python tools/ci_check.py
sdk/.venv/Scripts/python tools/ci_check.py --fast                            # static/hygiene only

# SDK / service tests (sdk/.venv; setup.ps1 creates it, or: pip install -e "sdk[widgets,check,test]")
sdk/.venv/Scripts/python -m pytest -q sdk/tests
sdk/.venv/Scripts/python -m pytest -q sdk/tests/test_via.py::test_reads      # one test

# Firmware: build the patch, then the Unicorn-emulator tests (firmware/.venv; slow, xdist on all cores)
firmware/.venv/Scripts/python -B firmware/make_patch.py
firmware/.venv/Scripts/python -B -m pytest -c firmware/pytest.ini firmware/tests -q
firmware/.venv/Scripts/python -B -m pytest -c firmware/pytest.ini firmware/tests/test_knob_runtime.py -n 0   # debug one file

# SDK against the real patched firmware code (emulated); needs firmware/.venv with the SDK installed in it
firmware/.venv/Scripts/python -m pytest -q tests/integration

# Desktop app (Electron, app/)
cd app && npm start           # real device
cd app && npm run fake        # fake screen, no keyboard
cd app && npm run shots       # GUI screenshots into app/screenshots

# Installer -> app/dist/Neos75Screen-Setup-<version>-{x64,arm64}.exe + latest.yml (bundles Python, SDK and pages)
sdk/.venv/Scripts/python tools/build_app.py
sdk/.venv/Scripts/python tools/build_app.py --arch x64            # single arch only

# Release & pre-release workflow (use -beta.N so electron-updater graduates cleanly to stable; publish previews by default)
sdk/.venv/Scripts/python tools/release.py status
sdk/.venv/Scripts/python tools/release.py bump beta --minor       # 1.7.5 -> 1.8.0-beta.1 (or next beta.N)
sdk/.venv/Scripts/python tools/release.py bump promote            # 1.8.0-beta.N -> 1.8.0
sdk/.venv/Scripts/python tools/release.py check --check-dist
sdk/.venv/Scripts/python tools/release.py publish --execute       # enforces --prerelease for beta, --latest for stable; add --upload-only on 2nd OS

# The running service (always --json for agents; exit 3 = service not running)
sdk/.venv/Scripts/neos75ctl status --json
```

## Commands (Apple Silicon macOS, from the repo root)

```sh
./setup.sh --skip-device                    # SDK, native helper, app and fonts; no hardware check
./setup.sh --skip-app --skip-device         # SDK and native helper only (also fetches page artwork)
npm --prefix app run fake                   # simulate keyboard and screen
npm --prefix app run typecheck
sdk/.venv/bin/python tools/ci_check.py --fast
sdk/.venv/bin/neos75ctl status --json
sdk/.venv/bin/python tools/build_app.py --prebuilt-dir /path/to/prebuilt
sdk/.venv/bin/python tools/release.py check --platform darwin
```

The default `./setup.sh` includes a read-only connection check. Xcode Command Line Tools build the helper.
Packaging uses uv and produces arm64 + x64 DMG and ZIP on macOS (pass `--arch` for one arch). Windows produces x64 + arm64 NSIS installers with unified `latest.yml`/`beta.yml` for electron-updater.

`firmware/make_patch.py` needs the stock-firmware backup (`NEOS75_BACKUP`, default `~/Tools/aula_neos75_backup`)
and the Arm GCC in `firmware/toolchain/`. See `firmware/README.md`. There is no linter configured.

## Multi-Machine CI Workers (Symmetric Local + SSH)

Every machine (including the local Mac or Windows workstation) is modeled as a peer worker in `tools/ci_workers.py`.
Personal machine inventory lives outside the repo at `~/.config/neos75screen/ci_workers.json` (mode `0600` on POSIX;
never commit personal hostnames, usernames, or local paths). See `tools/ci_workers.example.json` for the schema.

```sh
# Discover configured workers, resolved transport (local/ssh), git HEAD and capabilities (always --json for agents)
sdk/.venv/bin/python tools/ci_workers.py status --json     # Windows: sdk/.venv/Scripts/python

# Run standard jobs across all matching workers in parallel (remote SSH workers sync uncommitted changes into an isolated temp git worktree)
sdk/.venv/bin/python tools/ci_workers.py run ci            # full CI across all default workers (e.g. local macOS + remote Windows)
sdk/.venv/bin/python tools/ci_workers.py run ci --local    # local worker only
sdk/.venv/bin/python tools/ci_workers.py run ci-fast       # fast static/hygiene/syntax across all default workers
sdk/.venv/bin/python tools/ci_workers.py run nsis-smoke    # auto-routed to workers with `nsis-smoke` capability (Windows NSIS build + x64 guard test)
sdk/.venv/bin/python tools/ci_workers.py run ci --worker win-x64
sdk/.venv/bin/python tools/ci_workers.py exec --worker win-x64 -- node -v
sdk/.venv/bin/python tools/ci_workers.py config --check
```

- When changes touch cross-platform logic, Windows packaging/NSIS (`app/installer.nsh`), or before a release, proactively run `tools/ci_workers.py status --json` and dispatch the relevant jobs (`ci`, `nsis-smoke`, etc.) via `tools/ci_workers.py` without waiting for the user to remind you to SSH.
- Remote verification jobs always sync the delta from the worker's `HEAD` to the local working tree into a disposable `git worktree` (reusing the worker's `.venv` and `node_modules` via junctions/symlinks) and clean up afterward, leaving the remote repo and any running desktop app untouched. Release build jobs (`build-mac*`, `build-win*`) require synced commits (or `--allow-dirty`) and write artifacts in place to `<repo_dir>/app/dist/`.

## Architecture

Two chips, two protocols:

- **Screen MCU** (USB HID `5542:0001`, usage page FF60, 64-byte reports). We run a **patched stock firmware**:
  `firmware/make_patch.py` hooks 7 stock functions with trampolines into `firmware/runtime.c`, a freestanding
  Thumb-2 runtime placed after the stock code. It runs in RAM only and doesn't write config flash. The runtime
  speaks the realtime protocol (`A5 3B …`: HELLO/capabilities, JPEG/RGB565 frames, region frames of changed
  16×16 tiles, a page cache, host pages 7–14 in the knob cycle, knob events and knob takeover). Spec:
  `docs/PROTOCOL.md`, `docs/DESIGN.md`, `docs/FIRMWARE.md`. `firmware/tests/emulator.py` runs the built
  machine code in Unicorn (GUI/JPEG/USB are stubs).
- **Keyboard MCU** (wired `1EA7:4884`, 2.4G dongle `6D66:8572`; raw HID FF60/61, 32 bytes). A vendor QMK fork
  speaking VIA protocol 12 and Vial 6. `sdk/src/neos75screen/via.py` builds on `qmk-via-api`. Our part is
  `SafeApi`, an allow-list proxy, plus the vendor-specific bits (system settings on custom channel 0, battery via
  `0x51`, macros written as a whole buffer with `0x0F`, advanced keys = Vial tap dance via raw `FE 0D` packets).
  The layout comes from the official VIA definition (`design/official/AULA-Neos75_via_v3.json`), parsed with
  `pykle-serial`.

Python package `sdk/src/neos75screen`:
- `transport.py` → `guard.py` → device. **Every** outgoing screen report passes the allow-list in `guard.py`.
  `protocol.py` handles encoding and decoding. `screen.py` (`Screen`) is the high-level API: HELLO, frames,
  streaming, events.
- `service/`: `neos75d` is the single owner of the screen's HID device. `engine.py` runs the widget runner
  thread, the knob mapper and `KeyboardControl` (`service/keyboard.py`). `server.py` is a localhost HTTP API
  (`service/API.md`); its port and token are in `%APPDATA%\neos75screen\service.json` on Windows or
  `~/Library/Application Support/neos75screen/service.json` on macOS. The token is sent in the
  `X-Neos75-Token` header. `cli.py` is `neos75ctl`.
- `live/`: `runner.py` uses the desktop's built-in Electron offscreen renderer or the standalone
  `cdp.py` DevTools client. It feeds data via `window.neos75Update(data)` and pushes changed regions
  on a separate sender thread. `library.py` resolves the page folders.
- `knobmap.py` and `knobpress.py` remap the knobs on the PC. Screen-knob turns arrive as firmware takeover
  events. Presses and the volume knob are caught by a `WH_KEYBOARD_LL` hook that is filtered by device via
  Raw Input on Windows. Actions are sent with `SendInput`. On macOS, `Neos75Helper` uses non-exclusive HID
  input and Quartz. Optional VIA enhanced mode journals the selected layer's volume F13/F14 and optional F15
  in the service. Use its enable/restore API to preserve manual edits and recover pending writes.

The macOS settings panel combines a prompt-free helper probe with cached service provider status.
Core Audio Tap (14.2+) supplies the spectrum, Apple Music / Spotify or the local now-playing API supply track data,
and Apple Silicon telemetry includes GPU and thermal readings when available. Native USB DFU uses the same
verified patch and backup-free restore paths as Windows without WinUSB or Zadig.

The app (`app/main.js`) finds or spawns the service (`python -m neos75screen.service`; when installed, the bundled
`resources/python`) and talks to it over the HTTP API. `app/renderer/` is plain JS: a sidebar of views; `keyboard.js`
holds the keyboard views (keys, knobs incl. PC-side knob actions, macros, advanced keys, lighting, performance,
device), `app.js` the router, screen page, settings and log. `--fake` also simulates the keyboard
(`FakeVia` in `sdk/tests/fake_device.py`). `keyboard.js` must load before
`app.js`. Pages are 480×360 HTML in `design/neos` (official Néos style), `design/widgets`, and user pages in
`design/custom`. They're written against the official artwork and MiSans. See `design/neos/README.md` and the
skill `.claude/skills/neos75-screen/`.

Tests: `sdk/tests/fake_device.py` is a protocol-level fake screen (also the app's `--fake` mode). `test_via.py`
fakes the qmk-via-api object.

## Rules that are not obvious

- Never send to the screen: `34 xx`, `13 xx` (except the dedicated DFU-entry command `13 02` inside `tools/enter_dfu.py` / `tools/patch_screen.py`), `FE`, the stock wallpaper upload, or anything `guard.py`
  rejects. Avoid stock `A5 39` in tests. After a screen reboot, wait about 20 s before any HID traffic.
- Keyboard: only what `via.SafeApi` allows. Never send bootloader jump, EEPROM/keymap/macro reset, keymap
  buffer writes, other Vial commands (unlock, QMK settings; only `FE 0D` tap dance count/get/set), vendor `0x53`,
  or `0x1D`. Never write reboot/erase keycodes (`keycodes.FORBIDDEN`: QK_BOOT
  `0x7C00–0x7C03`, LCD reset `0x7E22`), except when restoring the keyboard's own backup. Aula Hub's
  post-keycode `15 01 00…` is a bug: it writes encoder 0 ccw on layer 1. Don't copy it.
- Only one process may hold the screen device. Go through the service (`neos75ctl`) instead of opening HID
  directly while it runs.
- Flashing goes only through `tools/patch_screen.py` (`tools/patch_screen.ps1`) or the `hwtest/run_v3*.py` scripts,
  all of which go through `tools/flash.py`'s `Gate` to check, back up, write, verify and restore.
  Batch firmware changes so the screen is flashed rarely; each flash erases flash once.
- Never commit vendor firmware, dumps, decompiled output (`firmware/analysis`, `*.bin`), the official assets
  (`design/official`, from `tools/ui_pack.py`) or `app/dist`. All of these are git-ignored. The GitHub repo is
  public. Release installers include the official artwork; the owner accepts that.
- Prefer maintained open-source libraries over hand-rolled code: qmk-via-api, pykle-serial, websocket-client,
  `binascii.crc_hqx`. Keep our own front end and visual style.
- Line endings follow `.gitattributes` / `.editorconfig`: LF by default across the repo, CRLF only for Windows scripts (`*.cmd`, `*.bat`, `*.ps1`, `*.nsh`).
- **Exploit obvious parallelism and CPU cores**: When a task spans independent hosts or targets (e.g., building/testing Windows over SSH and macOS locally, or building multiple CPU architectures), launch the remote/independent jobs concurrently in the background rather than waiting serially. Keep local build, compile, verification, and CI steps multi-threaded so all available cores stay utilized.

## UI / UX Design Principles

Applies to the desktop app (`app/renderer/`), the official website (`tools/cf-mirror/`), and built-in screen pages (`design/neos/`):

- **Restraint over completeness**: Do not cram README paragraphs, technical jargon, parenthetical disclaimers, or developer metadata (file paths, API routes, FPS internals, SHA-256 tables) into primary views. Avoid the "AI-generated" look of dense micro-copy, redundant chips/badges, and multi-column card walls.
- **One clear focus per view**: Lead with the real artifact (the live 480×360 screen or the 1:1 physical keyboard) and generous breathing room. Let the UI speak through layout and hierarchy rather than instructional walls of text.
- **Keep copy short and human**: View subtitles and setting descriptions should be one concise Chinese sentence (no nested parentheticals or manual-style explanations). Never repeat the same status in multiple places (e.g., connection/battery already in the titlebar, or a duplicate mini-screen when already on the screen view).
- **Progressive disclosure**: Keep primary screens focused on common actions. Group settings cleanly by priority, and fold low-frequency, platform-specific, or technical details (advanced rendering params, local paths, firmware target matrices, optional macOS modes, changelogs) behind `<details>` disclosures.
- **Stay faithful to Neos75 hardware aesthetics**: Use the four official hardware colorway tokens (`hades`, `selene`, `venus`, `athena`), metallic chrome hairline pills (`.pill.primary`), anodized screen bezels, and real `design/neos/` pages. On public web pages, replace vendor official backgrounds only with clean geometric placeholders rather than redesigning the pages.
- **Verify visually**: After meaningful UI changes to `app/renderer/`, run `npm --prefix app run shots` and inspect the screenshots in `app/screenshots/` rather than relying on code alone.
