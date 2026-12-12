# neos75d HTTP API

`neos75d` (`python -m neos75screen.service`) is the single owner of the keyboard screen. It listens on
`127.0.0.1:47575` (`--port`), never on other interfaces, and writes `%APPDATA%\neos75screen\service.json`:

```json
{"port": 47575, "token": "…", "pid": 1234, "fake": false, "api": 1}
```

Every call except `GET /api/health` needs the token: header `X-Neos75-Token: <token>` or `?token=<token>`
(for `<img>` and `EventSource`). The power and now-playing endpoints require the header. Requests with a `Host` other than `127.0.0.1`/`localhost` are refused.
JSON in and out (UTF-8). Errors: `{"error": "...", "status": 400}` with that HTTP status (400 bad input,
401 token, 404 unknown route/widget/no frame, 409 needs the fake device or a running runner, 500).

桌面版使用 Electron 内置离屏渲染器（`render_backend: "electron"`）。独立服务可以通过
`NEOS75_RENDER_BRIDGE_URL` 和 `NEOS75_RENDER_BRIDGE_TOKEN` 指定回环地址及凭据。未注册或启动渲染时健康检查失败，
服务使用系统 Chromium（`render_backend: "cdp"`）。渲染凭据与服务 API 凭据独立。

The screen is opened only while the runner runs; `stop` releases it for other tools.

| method & path | body | returns |
|---|---|---|
| `GET /api/health` | | `{ok, api, pid, fake}` (no token) |
| `GET /api/status` | | `{api, render_backend, service, device, keyboard, runner, providers, pages, settings, paths}` (below) |
| `POST /api/media/now-playing` | `{title, artist, album, playing, pos, dur, rate?, artwork?, app, source}` | 上报当前曲目（可选 `artwork`: `data:image/...;base64,...` 封面），返回 `{ok}` |
| `DELETE /api/media/now-playing` | | 清除外部曲目，立即恢复原生媒体源，返回 `{ok}` |
| `GET /api/media/system` | | macOS 系统媒体信息（可选，读取所有播放器）：`{supported, available, installed, healthy, version, installed_at, checked_at, path}` |
| `POST /api/media/system` | `{source?}` | 把内置适配器装到用户数据目录并自检，返回同一状态；缺少组件或系统拒绝时 409 |
| `DELETE /api/media/system` | | 卸载系统媒体信息，媒体源回退 Apple Music / Spotify，返回同一状态 |
| `POST /api/render/bridge` | `{url, token, capabilities?}` | 注册桌面离屏渲染器，返回 `{ok}` |
| `DELETE /api/render/bridge` | | 注销离屏渲染器，切回 CDP，返回 `{ok}` |
| `GET /api/widgets` | | library `[{name, title, description, group, options, variants, fps, adaptive, max_fps?, status_bar, quality, path, mtime}]` |
| `GET /api/pages` | | selection: `[{entry, name, options, label, position, title, known, variant_label}]` |
| `PUT /api/pages` | `{pages: [entry, ...]}` | new selection (1..8 entries, validated, saved atomically) |
| `POST /api/pages/add` | `{entry, position?}` | new selection (`position` 0-based, default end) |
| `POST /api/pages/remove` | `{index}` | new selection |
| `POST /api/pages/move` | `{from, to}` | new selection (`to` is the index after removal) |
| `POST /api/pages/replace` | `{index, entry}` | new selection (e.g. changed options) |
| `GET /api/preview?entry=&label=&width=&fresh=1` | | PNG of the entry with sample data (cached on disk) |
| `GET /api/screen.jpg` | | the frame the screen shows now (as rendered) |
| `POST /api/screen/page5` (alias `/api/screen/gif`) | `{path, fit?, quality?, max_frames?, speed?, max_fps?, start_s?, max_duration_s?}` | persistently save an image, animated image (GIF/WebP/APNG/TIFF), SVG or short video (MP4/WebM/MOV/...) onto stock Page 5 in external flash (`B0` static or `FC` 2–256 frame `UB` animation). Stops and resumes the live runner automatically; returns `{ok, mode, kind, frames, width, height, duration_ms, quality, bytes, space, clipped, extractor}` |
| `POST /api/system/power` | `{"event":"suspend"}` 或 `{"event":"resume"}`，使用 `X-Neos75-Token` | `{ok, event, action}`，action 为 `stopped`、`started` 或 `ignored` |
| `POST /api/runner/start` · `/stop` · `/restart` | | `{ok, runner}` |
| `GET /api/settings` · `PUT /api/settings` | changes | `{run_on_start, interval, quality, extra_dirs}` |
| `GET /api/log` | | `[{time, message}]` (last 300) |
| `GET /api/events` | | server-sent events, see below |
| `GET /api/keyboard/via` | | the keyboard itself over VIA (not the screen): `connection` (wired / 2.4g), `protocol`, `layers`, `rows`, `cols`, `keymap[layer][row][col]`, `encoders[layer][encoder]` = `{cw, ccw, press}` (encoder 0 volume knob, 1 screen knob), `lighting`, `system` (item → value), `battery` `{percent, charging}`, `names` (code → label/name), `layout` (key rectangles with matrix positions, from the official definition; null without it), `macros` (16 action lists, see PUT below), `macro_space` `{count, size, used}`, `tap_dances` (`[{index, tap, hold, double_tap, tap_hold, term}]`), `labels` `{macros, tap_dances}` (index → name), `backup`, `backup_time`, `simulated` (the `--fake` keyboard). `macros`/`tap_dances` are null when the keyboard does not answer them. 409 when no keyboard is connected. The first read saves `keyboard_backup.json` |
| `GET /api/keyboard/via/catalog` | | keycode groups for a picker, lighting effects, system items and options, knobs |
| `PUT /api/keyboard/via/key` | `{layer, row, col, keycode}` | write a key into the keyboard (reboot/erase keycodes are refused, 400) |
| `GET /api/keyboard/via/knob-enhance` | 可选 `?live=1` | 默认仅读取本地事务。返回 `active`、`status`（inactive / pending / active / conflict）、`layer`、`include_press`、`created_at`、`via_keys`、`simulated` 和 `slots`。每项含 `slot`、`label`、`original`、`sentinel` 及其 `_desc`。实时查询另外返回 `current`、`current_desc`、`matches_sentinel`、`conflict` |
| `POST /api/keyboard/via/knob-enhance/enable` | `{"layer":0,"include_press":false}`（均可省略） | 真机启用需要 macOS 和 Neos75Helper。先备份并检查所有层的矩阵和编码器，从 F13 至 F20 依次选择未被其他位置占用的键码，分配给指定层的音量旋钮顺、逆时针及可选按压。可用键不足时返回占用位置。逐槽回读，失败即尝试回滚。重复启用会核对现值，同层切换按压选项只改按压槽。换层前需还原 |
| `POST /api/keyboard/via/knob-enhance/restore` | `{"force":false}`（默认） | 核对设备序列号，缺少序列号时参考其余键位指纹及增强槽位现值。设备不匹配时保留事务。恢复保存的原值，返回状态及 `conflicts` 槽名列表。保留手动修改和对应事务记录，`force:true` 才覆盖冲突。全部还原后清除事务。断电或回读失败留下的 pending 事务可重试还原 |
| `PUT /api/keyboard/via/knob` | `{layer, encoder, gesture: cw/ccw/press, keycode}` | write a knob turn or press into the keyboard |
| `PUT /api/keyboard/via/lighting` | `{brightness?, effect?, speed?, hue?, saturation?}` | lighting, saved in the keyboard |
| `PUT /api/keyboard/via/system` | `{item, value}` | a system setting (see catalog) |
| `PUT /api/keyboard/via/macros` | `{macros: [[action…] ×≤16]}` | write all macros (whole buffer; actions `{type: tap/down/up, code ≤ 0xFF}`, `{type: delay, ms}`, `{type: text, text}` ASCII) → `{macros, macro_space}` |
| `PUT /api/keyboard/via/tapdance` | `{index, tap, hold, double_tap, tap_hold, term}` | write an advanced key (Vial tap dance; keycode 0x5700 + index) → the entry read back, plus `names` |
| `PUT /api/keyboard/via/label` | `{kind: macros/tap_dances, index, name}` | our own name for a macro or advanced key (kept on this PC, `keyboard_names.json`); empty name removes it |
| `POST /api/keyboard/via/restore` | | write the backup back (keys, knobs, lighting, settings, macros, advanced keys) |
| `GET /api/keyboard/via/battery` | | `{battery: {percent, charging} \| null}` from the keyboard |
| `GET /api/knobs` | | what the two knobs do: `config` (`enabled`, optional `suppress_media`, `screen`/`volume` → gesture → `{action, keys?, target?}`), `catalog` (knobs, gestures, actions, what `default` does), `status` (`hook`, `hook_error`, `hook_error_code`, `capabilities`, `via_enhanced`, `via_enhanced_keys`, `suppress_media`, `takeover`, `firmware_takeover`, `connected`, `held`) |
| `PUT /api/knobs` | `{config}` | change it (validated, 400 for an unknown action or key; saved in `knobs.json`; applies at once) |
| `POST /api/permissions/refresh` | `{pane?}` | 权限变更后热恢复失败的本机旋钮监听 / 快捷键发送（`accessibility` / `input_monitoring`）或因 `permission_denied` 停止的系统音频频谱采集（`audio_capture`）；返回 `{ok, retried, knobs, providers}` |
| `POST /api/knob` | `{direction: -1/0/1}` | turn the screen knob one step, as a person would (the keyboard needs `device.capabilities.test_knob`); press (0) only on the fake device |
| `POST /api/fake/keyboard` | `{battery, charging, link}` | fake device only |
| `POST /api/shutdown` | | stops the runner (releases the device) and the service |

`GET /api/knobs` 的 `status.capabilities` 返回平台标识 `platform` 和布尔值。
`screen_turn` 表示可使用固件接管，当前设备是否支持见 `firmware_takeover`。
`screen_press`、`volume_turns`、`volume_press` 表示有对应的输入后端，`post_shortcut` 表示有快捷键发送后端。
`helper_ready` 表示 macOS helper 已安装或 Windows 内置后端可用。
`suppress_media` 表示支持媒体拦截，`via_enhanced` 表示已启用 VIA 增强。
能力查询不触发权限提示。运行时错误见 `hook_error_code` 和 `hook_error`，固件上报的屏幕旋钮转动可独立工作。

macOS 默认以非独占方式读取设备，原厂按键仍会到达系统。
VIA 增强模式在所选层改用专用 F 键，监听需要输入监控，拦截和快捷键发送还需要辅助功能。
可在旋钮配置中显式设置 `suppress_media: true` 开启实验性媒体键拦截。
`status.via_enhanced` 提供离线事务详情，`via_enhanced_keys` 列出当前专用键。

休眠会停止显示并等待屏幕句柄释放。唤醒会为休眠前启用的显示创建新会话，从全帧开始。
手动停止会取消待恢复的显示。重复电源通知幂等。刷写期间忽略休眠，存在 `flashing.lock` 时唤醒跳过启动；
锁移除且 1.5 秒去重窗口结束后，新唤醒通知可以重试。真机恢复复用设备重连流程，等待约 20 秒的开机静默期后重新握手。

Entries: a widget name plus options as a query string, `neos_photo?src=D:/a.jpg&full=1` (spaces as `%20`).
Labels: index 0 is "Page 7" (the stock pages are 1-6).

页面可在 `neos75:options` 中分别声明独立开关，再用 `neos75:variants` 指定组合预设。
选项的 `aliases` 可将旧值映射为一组选项。已保存的 `entry` 保持原样，`options` 和 `variant_label` 反映展开后的设置。
显式指定的其他选项优先于旧值映射。

`GET /api/widgets` 返回起始帧率 `fps`，布尔值 `adaptive` 表示是否自动调节帧率。HTML 页面默认从 12 fps 开始，
根据实测的渲染耗时和传输确认耗时自动调节。软件按固件的 15 ms 重绘周期限速，LCD 实际刷新率未经测量。
页面可用 `data-fps` 和 `data-max-fps` 分别指定初值和上限，两者相同即可固定目标帧率。
仅当 `adaptive` 为真且页面设置的上限低于软件上限时，响应才包含 `max_fps`。

前台页面仅在 `DATA.frame?.active` 为真时按 `dt_ms` 推进动画，首帧和恢复首帧的间隔为 0。
切出页面时，服务保留键盘最后确认的完整画面作为翻页预览，包含已完成的局部更新。
服务优先发送新页首帧，再上传离页快照。停留在原厂页期间会推迟上传。
切歌、封面变化或页面修改会使相关快照失效。需要后台渲染预览时 `active` 为假，预览或选项重绘时 `DATA.frame` 可为 `null`。
只有声明 `<body data-knob-input>` 且用户将手势映射为 `page_input`（交给当前页面）时，
`DATA.frame.inputs` 才会收到对应的 `{knob, gesture}` 事件。页面不会自动改绑旋钮，请保留翻页手势。

外部播放器或浏览器扩展应在切歌、暂停、拖动进度时上报，并在活跃期间至少每 15 秒内刷新一次。
`title`、`artist` 至少提供一个，其余字段可省略。`pos` 和 `dur` 为非负秒数，时长未知时使用 0；`rate` 为可选播放倍速（默认 1）。
`playing` 为布尔值，默认暂停。播放时服务按单调时钟与倍速推进进度。上报仅保存在内存里，
15 秒到期或主动删除后，小组件恢复显示 Windows SMTC 或 macOS Apple Music / Spotify 的最新状态。
macOS 服务凭据位于 `~/Library/Application Support/neos75screen/service.json`。

## Status

`providers.audio` 包含 `backend`、`state`、`error`、`signal_active`。频谱页面可见时启动采集。
`providers.media` 包含当前 `source`、`state` 及独立的 `native_state`（如 `not_running` 或 `permission_denied`）。
`providers.mac_helper_ready` 表示能找到可执行 helper，其他平台为 null。读取状态仅使用缓存和文件检查。

```json
{
  "service":  {"pid": 1, "port": 47575, "fake": false, "uptime": 12, "clients": 1},
  "device":   {"state": "idle|connecting|connected|absent|error", "error": null, "error_code": null, "fake": false,
               "model": "ZG06_2.31_V2.0", "capabilities": {"proto_version": 2, "host_pages": true, ...}},
  "keyboard": {"reported": true, "live": true, "battery": 76, "charging": false, "link": 4, "connection": "2.4g"},
  "runner":   {"state": "stopped|starting|running|waiting|stopping|error", "error": null, "error_code": null, "fps": 1.0,
               "frames": 31, "regions": 0, "paged": true, "page_index": 1, "page": "neos_system",
               "label": "Page 8", "visible": true, "since": 1762560000.0},
  "pages": [...], "settings": {...},
  "paths": {"root": "...", "custom_dir": "...", "data_dir": "..."}
}
```

`runner.fps`: screen updates per second (full or region frames) over the last 3 s. `visible` false: the
knob is on a stock page (nothing is sent then).

## Events (`GET /api/events`)

`data: {json}` lines; the first event is `{"type": "status", ...status}`. Then:

| type | fields |
|---|---|
| `page` | `index`, `count`, `label`: the knob moved to another of our pages |
| `visibility` | `visible`, `reason`: our slot shown / the knob left for a stock page |
| `knob` | `direction` (1, -1, 0 = press), `knob`, `taken` (the firmware took the turn over: no page moved) |
| `knob_action` | `knob`, `gesture` (cw, ccw, press, hold_cw, hold_ccw), `action`: a mapped knob action ran |
| `knobs` | `config`: the knob actions changed; VIA enable/restore also includes `via_enhanced` |
| `keyboard` | as `status.keyboard` |
| `frame` | `frame_version` after each successful screen update. Fetch the latest `/api/screen.jpg` once if several events arrive during a fetch. |
| `tick` | `fps`, `frames`, `page_index`, `visible`, `frame_version` (sent when one changes, ≤ 1/s) |
| `selection` | `pages` (also when the selection file was edited by someone else) |
| `runner`, `device` | `state`, `error`, `error_code` (`STOCK_FIRMWARE`, `DEVICE_ABSENT`, `DEVICE_LOST`, `SCREEN_BOOTING`, `BROWSER_MISSING`, `BROWSER_FAILED`, `SCREEN_TIMEOUT`, `SCREEN_PROTOCOL`, `PAGE_CONFIG`, `UNKNOWN`) (+ `info` for device) |
| `settings` | `settings` |
| `media_upload` | `state` (`preparing`/`uploading`/`done`/`error`), `percent`, `sent?`, `total?`, `message`, `result?`, `error?` |
| `log` | `message` |

A `: ping` comment every 15 s keeps idle connections open.
