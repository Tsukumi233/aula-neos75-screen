# Néos theme

Live widgets drawn on the official Neos75 page artwork, in MiSans like the stock firmware. The artwork is not
in git: run `python tools/ui_pack.py` once to download the official screen UI pack (Aula Hub file 419) and
unpack its 96 JPEGs into `design/official/jpg` (page backgrounds, the page 1 / page 6 animations, the boot
ring sequence, the default wallpaper). Official artwork stays out of git.

| widget | stock page used | live content |
|---|---|---|
| `neos_clock.html` | Page 3 (timer) | weekday, date, ISO week; HH:MM:SS in the lower panel; "Timer Mode" pill replaced by "Clock" |
| `neos_system.html` | Page 1 | CPU, GPU, memory with chrome hairlines; GPU temperature, disk, download |
| `neos_player.html` | Page 4 | 默认为半出黑胶，可切换到精装方封或原版（`cover=vinyl\|card\|off`）。保留键盘状态栏，显示曲目信息和播放进度 |

Use `sdk/.venv/Scripts/python -m neos75screen.cli widgets --pages neos_clock,neos_system,neos_player` to try these
three pages for one session. Without `--pages`, the runner uses your saved selection or the
[default rotation](../../README.en.md#built-in-pages). Each widget follows the stock pages in the screen knob's cycle.
On older firmware they share one slot and a press switches between them.

All three keep the stock status bar alive (`status.js`): keyboard battery percent, a green dot while charging
and a red dot under the active connection (Bluetooth / wired / 2.4G), at the stock positions and colours. The
values come from `Screen.keyboard()` (firmware with HELLO flags bit 1, PROTOCOL.md 5.3b), polled every 5 s;
previews take `?kb_battery=57&kb_charging=1&kb_link=5` (`kb_battery=none`: not reported, all dots grey).

## Pages are web pages

Any 480x360 HTML page is a page of the screen knob's cycle: put it in `design/neos` (or `design/widgets`,
or `--folder`) and select it. Pages read live data from `../widgets/data.js` (`window.neos75Update`), may use
`neos.css`, the official artwork, and `status.js` (page number pill; keyboard status where the background
has the status bar; `<body data-status="off">` for pages without it), or none of them.

- `neos75 pages --list`: the library; `neos75 pages a b c`: select (at most 8, Page 7 onwards); a running
  `neos75 widgets` follows the change within a second, no restart, no flashing.
- Options per entry as a query string, e.g. `neos_photo?src=D:/pictures/a.jpg&full=1`.
- Live HTML pages start at 12 fps by default. The runner adjusts the rate up or down based on rendering
  and frame acknowledgement times. The software limit follows the firmware's 15 ms redraw interval.
  The LCD refresh rate is unmeasured.
- Optional `<body>` attributes `data-fps` and `data-max-fps` set the starting rate and ceiling. Set both
  to the same value for a fixed target. After 2 s without sustained motion the runner polls less often,
  with extra samples to detect an animation starting again.
- Advance animation by `DATA.frame.dt_ms` only when `DATA.frame?.active`. The first frame on entry or resume
  has zero elapsed time. Cache updates are inactive. Previews and option redraws may have a null frame.
- With `<body data-knob-input>`, the active page receives `{knob, gesture}` events in `DATA.frame.inputs`
  only for gestures the user maps to `page_input`. Keep page navigation available and leave bindings to the user.
- `<body data-audio>`: the page reads `spec` / `lvl_l` / `lvl_r`; the audio loopback capture runs only while
  such a page is on the screen.

| page | layout | content |
|---|---|---|
| `neos_hifi_clock` | left strip (stock page 5) | chrome-bezel dial, red second hand, date window |
| `neos_hifi_meters` | stock page 6 | CPU/GPU VU meters, memory/temp/disk/net faders |
| `neos_hifi_player` | left strip | 84×84 封面替换左侧圆环（`cover=0` 关闭），右侧保留完整的曲目信息区、24 段实时频谱、进度与播放控制 |
| `neos_nixie` | stock page 2 | millennium segment clock in the glass capsule, silver-blue glow |
| `neos_cassette` | whole screen, no pill | 显示封面与封面取色默认都开启。`cover=0` 隐藏贴纸，`tint=0` 保留原色，两项可以组合 |
| `neos_cover` | whole screen, page pill | 居中的 252×252 大封套或黑胶唱盘（`style=stage\|platter`），暂停时显示时间读数。仅大封套播放时显示 16 段迷你频谱 |
| `neos_photo` | left strip or `full=1` | your picture (`src=`), like the stock custom-image page |

四个音乐页通过 `music.js` 复用当前封面。用 `?artwork=none` 预览缺图状态时，正在播放、Hi-Fi 播放器和磁带会收起封面，恢复原版布局。沉浸封面会显示一张没有贴标的黑胶唱片。

正在播放的黑胶露出约 42% 的直径，中心孔藏在封套内。封套和圆形唱片标签使用同一张图片。标签随播放转动，暂停时定格，继续播放时从原来的角度转动。
