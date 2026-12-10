# AULA Neos75 Screen

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0--only-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Tsukumi233/aula-neos75-screen?label=Release)](https://github.com/Tsukumi233/aula-neos75-screen/releases/latest)
[![Platform: Windows / macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-0078D6.svg)](#环境要求与平台差异)
[![Electron](https://img.shields.io/badge/Desktop-Electron-47848F.svg)](app/package.json)

**中文** | [English](README.en.md)

开源的 **AULA Neos75** 桌面控制软件与实时屏幕引擎：
- **自定义 480×360 实时屏幕页面**：把任意 HTML/CSS/JS 网页（时钟、系统监控、音乐播放与 24 段真实音频频谱、磁带、辉光管、图片或 AI 现写的任意页面）直接挂到屏幕旋钮的 **Page 7–14**，纯 RAM 运行，日常使用零闪存写入。
- **完整替代官方 Aula Hub**：1:1 实物布局改键、双旋钮（固件端 + Windows / macOS 本机动作）、16 组宏、4 组高级键（Tap Dance）、44 种 RGB 灯效、性能休眠参数、自动备份与四款官方实机配色主题。
- **原生面向 AI Agent**：内置本地服务、全功能 `neos75ctl --json` CLI 与真实路径技能提示词，一句话就能让 Claude Code / Codex / Cursor 等智能体帮你写屏幕页面、调旋钮、改键写宏。

---

## 新用户最佳实践：从下载到上手

绝大多数用户**不需要安装 Python 或 Node.js**，按下面 4 步即可获得完整体验：

### 第 1 步：下载并安装桌面端（推荐从 Release 安装）

前往 [**GitHub Releases 最新版**](https://github.com/Tsukumi233/aula-neos75-screen/releases/latest) 下载对应安装包：

- **Windows 10 / 11（64 位）**：下载 `Neos75Screen-Setup-<版本>.exe` 直接运行安装。
  - 按当前用户安装，无需管理员权限；内置独立 Python 运行时、本地服务、14 套内置页面与 Agent 技能文档。
  - 桌面端使用内置 Electron 离屏渲染。单独运行命令行或后台服务时可使用 Edge 或 Chrome。
  - 首次运行若 SmartScreen 提示「未知发布者」（无商业代码签名），点「更多信息 → 仍要运行」。
- **macOS（Apple Silicon arm64）**：下载 `Neos75Screen-<版本>-arm64.dmg`，将 `Neos75Screen.app` 拖入「应用程序」。
  - 首次打开若提示「无法验证开发者 / 已损坏」（本机 ad-hoc 签名），在终端执行一次：
    ```bash
    xattr -cr /Applications/Neos75Screen.app
    ```
  - 桌面端内置 Electron 离屏渲染。独立运行 CLI 或服务可使用 Chrome、Edge、Brave 或 Chromium。ad-hoc 版通过 GitHub Releases 检查更新，下载新 DMG 替换应用。
  - 实时屏幕、VIA 改键及原生 USB DFU 免隐私授权。在「应用设置 → macOS 系统能力与权限」可查看频谱、媒体和旋钮的授权与运行状态。

> **应用内一键自动更新与测试版通道**：桌面端启动后会自动静默检查 GitHub Releases；发现新版本时顶栏和侧边栏「应用设置」会显示更新提醒，Windows 安装版在「应用设置 → 软件版本与更新」点击 **「一键更新并重启」** 即可通过 `electron-updater` 差量下载（`.blockmap`）、校验 SHA-512、自动释放屏幕服务、静默覆盖升级并自动重启到新版本（完整保留全部用户设置与自定义页面）。如需提前体验新功能或协助验证修复，可在 **「应用设置 → 更新通道」** 切换为 **「测试版」**（Pre-release，如 `vX.Y.Z-beta.N`），正式版发布后会自动无缝升级回正式版；随时切回「正式版」通道也不会强行降级。

### 第 2 步：插线即可使用（零风险，无需改固件）

用 **USB 数据线或 2.4G 接收器** 连接 Neos75（蓝牙不开放 VIA 协议），打开 **Neos75 屏幕** 即可直接管理整把键盘：
- **按键 / 旋钮 / 宏 / 高级键 / 灯光 / 性能**：改动直接写入键盘，首次读取会自动保存备份到应用数据目录的 `keyboard_backup.json`，随时一键还原。
- **标题栏右上角四色圆点**：一键切换四款 Neos75 官方配色主题（哈迪斯黑 / 塞勒涅灰 / 维纳斯银 / 雅典娜白 / 跟随系统）。
- **电脑端双旋钮动作**（Windows / macOS）：可给屏幕旋钮和音量旋钮的 5 种手势（顺时针、逆时针、按下、按住顺/逆时针）绑定任意快捷键、媒体控制、滚动缩放或启动程序。
  - macOS 默认非独占监听，原生音量可能同时变化。「旋钮 → VIA 增强旋钮模式」可将所选层的音量转动写为 F13/F14，按下可选 F15。键码随键盘生效，本机可按记录安全还原；手动修改的槽位会保留，覆盖前需再次确认。

### 第 3 步：解锁实时自定义屏幕页面（软件内一键刷入）

> 若只想替代 Aula Hub 改键/调灯，可跳过此步；如需在键盘屏幕上显示 14 套实时页面或自定义 HTML 网页，只需给屏幕芯片刷入一次本项目的实时补丁固件（写入范围严格限定在 App 区 `0x08000..0x7EFFF`，不触碰 Bootloader `0x00000..0x07FFF` 与 Config 配置页 `0x7F000..0x7FFFF`；运行时实时协议仅在 RAM 中工作，不修改原厂 Page 1–6）。

#### 方式 A：直接在桌面端界面一键刷入（推荐，无需任何命令行）

1. 用 **USB 数据线直连**键盘（确保已退出 Aula Hub），打开 **Neos75 屏幕**；
2. 点击左侧菜单 **「屏幕固件」**（若检测到原厂固件，「屏幕页面」顶部也会显示一键引导条）；
3. 点击 **「一键刷入实时屏幕固件」**，按界面提示操作即可——**全程离线一站式完成，无需安装 Python、无需 Git、无需额外下载工具链或驱动工具**：
   - 安装包已内置纯开源预编译实时补丁（支持出厂预装版 & Aula Hub 云端版，约 12 KB，不含任何厂商原厂固件代码），免下载 250 MB Arm 编译工具链；
   - 自动暂停本地 `neos75d` 并进入 DFU（Windows 首次刷机若尚未绑定 WinUSB，直接一键打开内置官方签名版离线 Zadig 2.9——已预选 WinUSB 与显示全部设备，安装完成后自动关闭并继续刷写）；
   - **强制先做全量只读备份**（`bootloader` / `app` / `config` 与校验清单原子保存至 `~/Tools/aula_neos75_backup`；若目录已有其他设备/构建备份，自动隔离到独立子目录，绝不覆盖）；
   - **自动识别键盘内固件版本**（同时兼容出厂预装版 `23:18:16` 与 Aula Hub 云端最新版 `20:47:09`；未知版本安全拒绝写入），生成补丁并逐字节核对已验收 Release SHA-256 摘要；
   - 经界面弹窗二次确认后仅擦写 App 区并全量逐字节回读校验（若已开始擦除且写入/回读异常、设备仍在 DFU 可达，会核验设备身份后尝试自动回刷原厂备份），最后静默等待 20 秒并自动验收实时协议（`flags=127`）；
   - **随时一键无损还原原厂固件**：在同一页面点击 **「一键还原原厂固件」** 即可还原——有本机原厂备份时自动匹配（也支持下拉选择或手动浏览任意备份目录）；**换电脑或删了备份也无需担心**，软件会自动从键盘闪存无损剥离 12 处补丁并校验官方完整 SHA-256，仅擦写必要扇区（约 69 扇区）彻底还原至出厂洁净状态；同时亦兼容先退出本软件后直接用官方 Aula Hub 覆盖刷回原厂。

#### 方式 B：命令行一行刷入（无需克隆仓库，适合无安装版或手动恢复）

在任意 PowerShell 窗口复制执行（需已安装 Python 3.10+）：

```powershell
irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1 | iex
```

命令行无损恢复原厂（若备份在隔离目录，按提示附加 `--backup`）：
```powershell
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/Tsukumi233/aula-neos75-screen/main/tools/bootstrap_patch.ps1))) --restore
```

> 若已克隆本仓库源码，也可直接在仓库根目录运行 `powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1`（或附加 `--restore`）。

### 第 4 步：玩转自定义屏幕页面与 AI Agent

1. **桌面端直接编排**：在左侧「屏幕页面」中拖动排序，或从「页面库」拖入 Page 7–14（最多 8 页），改动 1 秒内热更新上屏，无需重启。
2. **让 AI Agent 帮你做任意自定义屏幕页面 / 配置键盘**：
   - 在左侧「屏幕页面 → 给智能体」点击 **「复制提示词」**，直接粘贴给 **Claude Code、Codex、Cursor、Antigravity** 等智能体即可。
   - 提示词会自动带上当前安装目录内真实的 `SKILL.md`、`reference.md`、`API.md`、`design/custom` 路径与内置 Python CLI 命令，AI 可以直接完成：
     - **新建 / 编辑 / 自检 / 预览 / 删除自定义 480×360 HTML 页面**（`neos75ctl new --layout strip|full|blank`、`neos75ctl check` 离线检查页面脚本、资源与布局，编辑已选中的 HTML 文件后约 1 秒**自动热重载上屏**）；
     - **管理旋钮页面与电脑端旋钮动作**（`neos75ctl pages`、`neos75ctl knobs`）；
     - **配置键盘本体全部参数**（`neos75ctl kb key|knob|lighting|system|macros|tapdance|label|restore`）。

---

## 内置页面与流畅度机制

| 页面 | 说明 |
|---|---|
| `neos_clock` / `neos_system` / `neos_player` | 沿用原厂第 3 / 1 / 4 页底图的时钟、CPU/GPU/内存监控、正在播放 |
| `neos_hifi_clock` | 镀铬表圈 Hi-Fi 指针表盘，红色秒针与日期窗 |
| `neos_hifi_meters` | CPU / GPU 指针 VU 表，内存、温度、磁盘与网速推子 |
| `neos_hifi_player` | 正在播放 + 24 段真实系统音频环回 FFT 频谱（约 13–17 FPS） |
| `neos_nixie` | 原厂第 2 页玻璃胶囊中的千禧年段码辉光时钟 |
| `neos_cassette` | 全屏磁带播放器，手写曲名/歌手，带轴随播放转动，带卷随进度变化 |
| `neos_photo?src=…` | 自定义图片页，支持全屏与填充模式切换 |

屏幕芯片为全速 USB HID（实测约 58 KB/s）。渲染器仅编码发送发生变化的 16×16 区域块（区域帧），配合补丁固件 5 ms 节拍、流水线收帧与 RAM 页缓存（切页约 5 ms 即时显示）：

| 场景 | 单帧体积 | 实测帧率 |
|---|---|---|
| 小区域动效（电平条、指针等） | ~0.7 KB | ~47 FPS |
| 24 段音频频谱 | ~3.5 KB | ~13 FPS（运行器端到端） |
| 整屏变化 | ~23 KB | ~2 FPS |

---

## 环境要求与平台差异

| 项目 | Windows 10 / 11（64 位） | macOS（Apple Silicon arm64） |
|---|---|---|
| **键盘配置（VIA / Vial）** | ✅ 完整支持（有线 / 2.4G） | ✅ 完整支持（有线 / 2.4G） |
| **实时屏幕页面 & 自定义 HTML** | ✅ 桌面端内置渲染 | ✅ 桌面端内置渲染 |
| **系统监控数据** | ✅ CPU / GPU / 内存 / 温度 / 磁盘 / 网速 | ✅ CPU / GPU / 内存 / 磁盘 / 网速、热状态和设备公开的温度 |
| **媒体会话 & 音频频谱** | ✅ 支持 | Apple Music / Spotify、本机 `POST /api/media/now-playing`；macOS 14.2+ Core Audio Tap 24 段频谱 |
| **电脑端双旋钮映射** | ✅ 支持 | 固件转动、本机手势映射及可还原 VIA 增强模式 |
| **一键刷屏幕固件** | ✅ `tools/patch_screen.ps1` | 桌面端或 `python3 -B tools/patch_screen.py`（原生 USB DFU，已用模拟设备验证） |

---

## 固件支持矩阵与安全设计

> [!WARNING]
> **本仓库不包含也不分发任何厂商原厂固件二进制。** 刷写固件存在硬件风险，务必先保留完整只读备份。

| 来源 | 原厂构建串 | App 区完整 SHA-256（`0x8000..0x7EFFF`） | 状态 |
|---|---|---|---|
| **出厂预装版** | `V1.0.3 Sep  6 2026 23:18:16` | `66679ff2cb06ab5a5e47673f679e14e68bf2082fb6401b3808ca58d7f2e1a40c` | ✅ 真机验收通过 |
| **Aula Hub 云端最新版**（ID 420） | `V1.0.3 Sep  6 2026 20:47:09` | `74f2fa47a76206526ade19dc66c398fa18dbfecf779c008b4470cf63706a726b` | ✅ 已适配并通过 Unicorn 模拟校验（待云端真机验证） |

- **零闪存日常磨损**：所有实时画面、页缓存与旋钮自定义页切换均在屏幕 RAM 中完成，不触发原厂写闪存逻辑。
- **白名单协议守卫**：屏幕 HID 必经 [`sdk/src/neos75screen/guard.py`](sdk/src/neos75screen/guard.py)；键盘 VIA/Vial 必经 [`sdk/src/neos75screen/via.py`](sdk/src/neos75screen/via.py) 的 `SafeApi`，拦截 Bootloader 跳转、EEPROM 清除、重置及危险键码。
- **离线验证与恢复**：随时可用 `powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --dry-run` 离线干跑，或 `--restore` 恢复原厂；若遇未适配构建，欢迎提交 [新固件适配 Issue](.github/ISSUE_TEMPLATE/firmware_support.md)。更多技术细节见 [`firmware/README.md`](firmware/README.md)、[`docs/PROTOCOL.md`](docs/PROTOCOL.md)、[`docs/DESIGN.md`](docs/DESIGN.md) 与 [`docs/FIRMWARE.md`](docs/FIRMWARE.md)。

---

## 开发者：从源码运行与本地打包

### Windows（Python 3.10+ & Node.js LTS）

```powershell
# 1. 一次性初始化环境（创建 sdk/.venv、安装依赖、本地解包官方底图与 MiSans 字体）
powershell -ExecutionPolicy Bypass -File setup.ps1

# 2. 启动桌面端（真机 / 无键盘模拟模式）
.\Neos75.cmd
npm --prefix app run fake

# 3. 本地 CI 检查（卫生、语法、Markdown 链接与全部 SDK 测试）
sdk\.venv\Scripts\python tools\ci_check.py

# 4. 构建 Windows 安装包 -> app/dist/Neos75Screen-Setup-<版本>.exe
sdk\.venv\Scripts\python tools\build_app.py
```

### macOS（Apple Silicon arm64）

```bash
./setup.sh --skip-device   # 安装 SDK、原生 Helper 和桌面依赖，跳过 USB 检查
npm --prefix app start     # 连接键盘
npm --prefix app run fake  # 模拟设备
sdk/.venv/bin/neos75ctl status --json
sdk/.venv/bin/python tools/ci_check.py
sdk/.venv/bin/python tools/build_app.py --prebuilt-dir /path/to/prebuilt
```

`./setup.sh` 默认做只读连接检查。`--skip-app` 跳过 npm 和字体。构建 Helper 需要 Xcode 命令行工具；打包独立 Python 需要 uv。

预编译目录可从 Windows 或 macOS 构建产物的 `resources/flasher/prebuilt/` 取得，须包含两个受支持构建的完整补丁。也可安装 Arm GNU 14.3.Rel1，省略 `--prebuilt-dir` 以在本机编译。

### CLI 与本地 HTTP API
- **服务 CLI（`--json`）**：`sdk/.venv/Scripts/neos75ctl status --json`（完整指令与自定义页面写作参考见 [`.claude/skills/neos75-screen/SKILL.md`](.claude/skills/neos75-screen/SKILL.md) 与 [`reference.md`](.claude/skills/neos75-screen/reference.md)）。
- **本地 HTTP / SSE API**：仅监听 `127.0.0.1:47575`（Token 存于 Windows 的 `%APPDATA%\neos75screen\service.json` 或 macOS 的 `~/Library/Application Support/neos75screen/service.json`），详见 [`sdk/src/neos75screen/service/API.md`](sdk/src/neos75screen/service/API.md) 与 [`sdk/README.md`](sdk/README.md)。

---

## 仓库目录结构

| 目录 / 文件 | 说明 |
|---|---|
| `app/` | Electron 桌面应用（键盘配置、屏幕编排、四款主题、内置更新检测与安装包配置） |
| `sdk/` | Python SDK、本地服务 `neos75d`、全功能 CLI `neos75ctl`、离屏 CDP 网页渲染器与热重载 |
| `design/` | 内置 Néos / 经典页面（`neos/`、`widgets/`）及用户自定义页面目录（`custom/`） |
| `firmware/` | 双版本屏幕补丁生成器、Thumb-2 C 运行时（`runtime.c`）与 Unicorn 模拟器测试 |
| `tools/` | 一键刷写（`patch_screen.ps1` / `patch_screen.py`）、DFU 工具、安装包构建与本地 CI |
| `hwtest/` | 真机分阶段验收、回归验证与诊断脚本 |
| `docs/` | 实时协议、固件架构、硬件验收记录与设计文档 |

## 参与贡献、安全与许可证

- 贡献指南：[`CONTRIBUTING.md`](CONTRIBUTING.md) · 安全说明：[`SECURITY.md`](SECURITY.md) · 更新日志：[`CHANGELOG.md`](CHANGELOG.md)
- 本项目为社区独立开源项目，与 **AULA（狼蛛）** 无隶属或官方背书关系；仓库不包含也不分发厂商固件二进制或官方 UI 素材。
- 源代码采用 **[GNU General Public License v3.0 (GPL-3.0-only)](LICENSE)** 许可证开源；第三方依赖与参考素材出处见 [`design/SOURCES.md`](design/SOURCES.md) 与 [`sdk/pyproject.toml`](sdk/pyproject.toml)。
