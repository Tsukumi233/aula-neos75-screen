# AULA Neos75 Screen

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0--only-blue.svg)](LICENSE)
[![Platform: Windows / macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-0078D6.svg)](#环境要求与兼容性)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](sdk/pyproject.toml)
[![Electron](https://img.shields.io/badge/Desktop-Electron-47848F.svg)](app/package.json)

**中文** | [English](README.en.md)

让 **AULA Neos75** 键盘右侧那块 480×360 屏幕实时显示电脑渲染的任意网页（时钟、系统监控、正在播放、真实音频频谱、磁带、辉光管、自定义图片或你自己的 HTML 页面），同时提供开源桌面端替代官方 Aula Hub 管理整把键盘（按键、双旋钮、宏、高级键、灯光与性能）。

转动屏幕旋钮时，自定义实时页面直接排在原厂 6 页之后（Page 7–14），体验与原厂页面一致；所有实时画面与页缓存仅在屏幕 RAM 中运行，不擦写闪存。

> <!-- TODO: 将截图拖拽到 GitHub 编辑器生成图片链接后，替换此处占位说明 -->
> **界面预览占位**：待在 GitHub 上传桌面端截图后替换链接（本地可运行 `cd app && npm run shots` 在模拟模式下生成完整界面截图到 `app/screenshots/`）。

## 核心特性

- **实时 480×360 网页上屏**：每个页面都是普通 480×360 HTML/CSS/JS，经由系统 Chrome / Edge 离屏渲染，仅发送变化的 16×16 区域块（区域帧）与页缓存，突破 USB HID 58 KB/s 带宽限制，频谱/表头等局部动效可达 13–47 FPS。
- **原生旋钮循环（Page 7–14）**：配合屏幕补丁固件，最多挂载 8 个实时页面并入屏幕旋钮循环；支持拖动排序、热更新（约 1 秒生效），无需重启或重新刷写。
- **替代 Aula Hub 管理键盘**：通过 VIA 12 / Vial 6 协议直接读写键盘本体（有线与 2.4G 接收器均支持）——改键（三层）、双旋钮、16 组宏（支持录制）、4 组高级键（Tap Dance）、44 种灯效、性能与休眠参数，并在首次读取时自动备份配置。
- **电脑端双旋钮自定义**：屏幕旋钮与音量旋钮各支持 5 种手势（顺时针、逆时针、按下、按住顺时针、按住逆时针），可映射为打开程序/网址、任意快捷键、滚动、缩放、媒体控制或翻页；默认保持原厂行为，不拦截任何输入。
- **面向 AI Agent 与自动化**：内置本地守护进程 `neos75d`、JSON 输出 CLI `neos75ctl`、本地 HTTP API 与 Agent 技能文档，桌面端支持一键复制技能提示词给 Codex、Cursor、Claude Code 等智能体，界面与智能体操作实时同步。
- **安全护栏与寿命保护**：所有发往屏幕与键盘的 USB HID 报文均经由白名单守卫（[`guard.py`](sdk/src/neos75screen/guard.py) 与 [`via.py`](sdk/src/neos75screen/via.py) 的 `SafeApi`），拦截出厂重置、Bootloader 跳转与危险键码写入；实时显示全程零闪存写入。

## 环境要求与兼容性

| 项目 | 说明 |
|---|---|
| **操作系统** | Windows 10 / 11（64 位）、macOS（Apple Silicon arm64） |
| **硬件** | AULA Neos75 键盘（屏幕 HID `5542:0001`；键盘有线 `1EA7:4884` / 2.4G 接收器 `6D66:8572`，蓝牙不支持 VIA 配置） |
| **浏览器** | 系统已安装 Chrome 或 Edge（用于离屏渲染页面，无需安装 Playwright） |
| **原厂屏幕固件** | 桌面端、键盘本体配置（按键/宏/灯光/性能）及电脑端按键/音量旋钮映射**均可直接使用**；实时屏幕页面需要补丁固件 |
| **补丁屏幕固件** | 同时适配出厂版 `V1.0.3 Sep  6 2026 23:18:16` 与 Aula Hub 云端版 `V1.0.3 Sep  6 2026 20:47:09`，刷写脚本自动识别（见下文[固件与刷写](#固件与刷写)） |

## 快速开始

### 1. 从源码安装与运行

前提：已安装 **Python 3.10+** 与 **Node.js LTS**。

1. **一次性初始化环境**：右键 [`setup.ps1`](setup.ps1) →「使用 PowerShell 运行」（或在终端执行 `powershell -ExecutionPolicy Bypass -File setup.ps1`）。
   - 脚本仅在当前仓库目录内安装 `sdk\.venv`、小组件依赖、桌面端 `app\node_modules`、本地 MiSans 字体，并按需通过 [`tools/ui_pack.py`](tools/ui_pack.py) 从官方源本地解包屏幕底图到 `design\official`（该目录不进 git）。
   - 可随时重复运行以修复依赖；不修改系统全局设置，也不刷写固件。
2. **启动桌面应用**：双击 [`Neos75.cmd`](Neos75.cmd)。
   - 应用会自动拉起本地屏幕服务 `neos75d` 并连接键盘。可在左侧「应用设置」中开启开机自启与关闭到托盘。
3. **无键盘体验（模拟模式）**：没有接入键盘时也可先试用完整界面与协议模拟：

```powershell
cd app
npm run fake
```

### 2. 本地构建 Windows 安装包

```powershell
sdk\.venv\Scripts\python tools\build_app.py
```

脚本会在 `app\dist\Neos75Screen-Setup-<版本>.exe` 生成当前用户级 NSIS 安装包（无需管理员权限），内置独立 Python 运行时、SDK 与页面，支持开始菜单/桌面快捷方式及标准卸载。详见 [`app/README.md`](app/README.md#安装包)。

> 注意：打包出的安装包会包含本机通过 `tools/ui_pack.py` 解包的官方屏幕底图与 VIA 布局文件，仅用于本机安装或明确接受官方素材风险的分发场景；`app/dist/` 已在 `.gitignore` 中排除。

### 3. 在 Apple Silicon Mac 上运行与打包

打开 DMG，将 Neos75Screen 拖入「应用程序」。安装版内置 Python 和 SDK，页面渲染需要本机有 Chrome、Edge、Brave 或 Chromium。设置和日志保存在 `~/Library/Application Support/neos75screen`，预览缓存在 `~/Library/Caches/neos75screen/previews`。系统监控可显示 CPU、内存、磁盘和下载速度。电脑端旋钮动作、Windows 媒体会话和系统音频频谱仅在 Windows 上可用。

从源码开发时，在仓库根目录运行：

```bash
uv venv --python 3.12 sdk/.venv
uv pip install --python sdk/.venv/bin/python -e 'sdk[widgets,check,test]'
(cd app && npm install)
sdk/.venv/bin/python tools/ci_check.py
(cd app && npm run fake)
```

构建前准备好本地素材 `design/official/jpg` 和 `design/vendor/misans/Normal`，将 VIA 布局文件放入 `design/official`。运行 `sdk/.venv/bin/python tools/build_app.py` 后，DMG 和 ZIP 位于 `app/dist`。首次构建时 uv 下载独立的 arm64 Python。默认使用本机临时签名（ad hoc），未做 Apple 公证。

## 内置页面与自定义开发

页面库中的每个页面都是 480×360 的网页，在桌面端或命令行中选入（最多 8 页，Page 7–14）即可在旋钮循环中切换：

| 页面 | 说明 |
|---|---|
| `neos_clock` / `neos_system` / `neos_player` | 沿用原厂第 3 / 1 / 4 页底图的时钟、CPU/GPU/内存监控、正在播放 |
| `neos_hifi_clock` | 铬圈 Hi-Fi 表盘、红色秒针与日期窗 |
| `neos_hifi_meters` | CPU / GPU 指针 VU 表，内存、温度、磁盘与网速推子 |
| `neos_hifi_player` | 正在播放 + 真实 24 段系统音频环回 FFT 频谱（约 13–17 FPS） |
| `neos_nixie` | 千禧年风格段码时钟，在原厂第 2 页玻璃胶囊中呈银蓝色辉光 |
| `neos_cassette` | 枪灰色磁带，原厂铬环作卷轴，播放时转动且带量随进度变化 |
| `neos_photo?src=…` | 自定义图片页（`full=1` 为全屏模式） |

所有带状态栏底图的页面会自动保留原厂电量、充电指示与连接模式状态栏。

常用命令行示例：

```powershell
# 查看页面库
sdk\.venv\Scripts\neos75 pages --list

# 选择旋钮循环页面（实时生效）
sdk\.venv\Scripts\neos75 pages neos_clock neos_hifi_player "neos_photo?src=D:/pictures/a.jpg&full=1"
```

创建你自己的页面：放到 [`design/custom/`](design/custom/README.md)，或直接执行 `neos75ctl new my_page --title "我的页面"` 生成脚手架；页面规范与数据字段见 [`design/neos/README.md`](design/neos/README.md) 与 [`.claude/skills/neos75-screen/reference.md`](.claude/skills/neos75-screen/reference.md)。

## AI Agent、CLI 与 API

- **桌面端一键复制提示词**：左侧「给智能体 → 复制提示词」会生成包含本机路径与命令行入口的完整技能说明，直接粘贴给 Codex、Cursor、Claude Code 等智能体即可控制屏幕、编写并预览新页面、调整旋钮映射。
- **仓库内置 Agent 技能**：[`.claude/skills/neos75-screen/SKILL.md`](.claude/skills/neos75-screen/SKILL.md)。
- **服务命令行（JSON 输出）**：`sdk\.venv\Scripts\neos75ctl status --json`。
- **本地 HTTP API**：仅监听 `127.0.0.1`，使用随机 Token 鉴权（`%APPDATA%\neos75screen\service.json`），完整接口见 [`sdk/src/neos75screen/service/API.md`](sdk/src/neos75screen/service/API.md)。
- **Python SDK**：详见 [`sdk/README.md`](sdk/README.md)。

## 流畅度与传输机制

屏幕与电脑之间为全速 USB HID（每毫秒最多 64 字节，实测约 58 KB/s）。为突破带宽瓶颈，渲染器仅编码并发送画面中发生变化的 16×16 瓦片（区域帧），结合补丁固件的 5 ms 节拍、流水线收帧与内存页缓存：

| 场景 | 单帧体积 | 实测帧率 |
|---|---|---|
| 小区域动效（电平条等） | ~0.7 KB | ~47 FPS |
| 24 段音频频谱 | ~3.5 KB | ~13 FPS（运行器端到端） |
| 整屏变化 | ~23 KB | ~2 FPS |

页缓存会将各实时页首帧保存在屏幕 RAM 中，转动旋钮切页时即时解码上屏（约 5 ms），随后由电脑继续推送实时更新。

## 固件与刷写

> [!WARNING]
> **本仓库不包含也不分发任何厂商原厂固件二进制。** 刷写固件存在硬件变砖风险，请务必先完整备份自己键盘的原厂固件并妥善保存。

### 支持范围（刷写脚本全自动识别）

| 来源 | 原厂构建串 | App 区完整 SHA-256（`0x8000..0x7EFFF`） | 状态 |
|---|---|---|---|
| **出厂预装版** | `V1.0.3 Sep  6 2026 23:18:16` | `66679ff2cb06ab5a5e47673f679e14e68bf2082fb6401b3808ca58d7f2e1a40c` | ✅ 真机验收通过 |
| **Aula Hub 云端最新版**（ID 420） | `V1.0.3 Sep  6 2026 20:47:09` | `74f2fa47a76206526ade19dc66c398fa18dbfecf779c008b4470cf63706a726b` | ✅ 已适配并经 Unicorn 全链路校验 |

- 补丁生成器与刷写工具会严格校验原厂备份的完整 SHA-256 与全部钩子原字节；若你的键盘是其他未适配版本，脚本会先只读备份后**安全拒绝写入**（欢迎提交 [新固件适配 Issue](.github/ISSUE_TEMPLATE/firmware_support.md)）。

### 保姆式一键刷写（推荐，Windows）

用 USB 数据线直连 Neos75 键盘，在仓库根目录打开 PowerShell，**复制执行下面这一条命令即可**：

```powershell
powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1
```

脚本会自动完成全部流程，无需手动准备工具链或区分版本：
1. 自动创建隔离环境 `firmware/.venv`、下载并校验官方 Arm GNU Toolchain（`14.3.Rel1`，SHA-256 校验，仅首次需要）；
2. 自动暂停本地 `neos75d` 释放屏幕 USB，引导进入 DFU（首次刷机若尚未给 DFU 设备 `5542:1000` 绑定 WinUSB，会给出 4 步 Zadig 引导并支持原位回车重试）；
3. 全量只读备份 `bootloader` / `app` / `config` 到 `~/Tools/aula_neos75_backup`（永不覆盖已有原厂备份）；
4. **自动识别键盘内固件版本**（出厂版或 Aula Hub 云端版，或从已有原厂备份原地升级旧版补丁），本地编译对应的 Release 补丁；
5. 仅擦写 App 区（不动 Bootloader 和 Config）、全量回读逐字节校验、异常自动回刷原厂备份；
6. 严格静默等待 20 秒重启后自动验收实时协议（`flags=127`），并恢复桌面端显示。

常用附加参数：
```powershell
# 随时无损恢复原厂屏幕固件
powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --restore

# 离线干跑测试（仅识别与编译，不连接或改写设备）
powershell -ExecutionPolicy Bypass -File tools/patch_screen.ps1 --dry-run
```

> 进阶开发或分步手动验证可参阅 [`firmware/README.md`](firmware/README.md) 与 [`hwtest/run_v3l.py`](hwtest/run_v3l.py)。

补丁版本演进（均已在真机验收通过）：

| 版本 | 特性 |
|---|---|
| `1d4c029f` | 实时页面、旋钮集成、键盘状态上报、主机多分页（Page 7–14）、区域帧 |
| `04f09a6d` | 5 ms 节拍、收帧流水线、RAM 页缓存 |
| `1cb11444` | 帧页号标签（快速转旋钮不再闪回上一页） |
| `2710bdd4` | Release 试运行确认（开机 60 s 后确认）+ 主机主动翻页命令 |
| `209be02c` | **当前主线**：新增旋钮接管模式（支持自定义屏幕旋钮转动动作） |

更多技术规格见 [`docs/PROTOCOL.md`](docs/PROTOCOL.md)、[`docs/DESIGN.md`](docs/DESIGN.md)、[`docs/FIRMWARE.md`](docs/FIRMWARE.md) 与 [`docs/HWTEST.md`](docs/HWTEST.md)。

## 寿命与安全

- **零闪存磨损（日常使用）**：实时页面、页缓存与帧数据全部留在屏幕 RAM 中，旋钮切入自定义页面也不会触发原厂页号写闪存逻辑。
- **白名单协议守卫**：屏幕端每个 HID 报必经 [`sdk/src/neos75screen/guard.py`](sdk/src/neos75screen/guard.py)；键盘端所有 VIA/Vial 操作必经 [`sdk/src/neos75screen/via.py`](sdk/src/neos75screen/via.py) 的 `SafeApi`，拒绝发送 Bootloader 跳转、EEPROM 清除、重置或危险键码。
- 更多安全设计详见 [`SECURITY.md`](SECURITY.md)。

## 仓库目录结构

| 目录 / 文件 | 说明 |
|---|---|
| `app/` | Electron 桌面应用（键盘配置、屏幕页面编排、托盘与设置） |
| `sdk/` | Python SDK、屏幕守护服务 `neos75d`、CLI `neos75` / `neos75ctl`、离屏网页渲染器 |
| `design/neos/` | 官方 Néos 视觉风格的内置 480×360 页面 |
| `design/widgets/` | 通用 Hi-Fi / 复古风格页面及共享数据脚本 `data.js` |
| `design/custom/` | 用户自定义页面目录 |
| `firmware/` | 屏幕补丁生成器、Thumb-2 C 运行时（`runtime.c`）与 Unicorn 模拟器测试 |
| `hwtest/` | 真机安全刷写、回归验证与诊断脚本 |
| `tools/` | 离线 DFU 探测/刷写/恢复、官方素材本地解包、安装包构建、本地 CI 检查与 Ghidra 脚本 |
| `tests/` | SDK 对接真实补丁固件机器码（Unicorn）的集成与压力测试 |
| `docs/` | 实时协议、固件架构、硬件测试记录与早期产品规划 |

## 参与贡献与变更记录

- 贡献指南与本地测试说明请查看 [`CONTRIBUTING.md`](CONTRIBUTING.md)。
- 版本变更历史请查看 [`CHANGELOG.md`](CHANGELOG.md)。

## 免责声明

- 本项目为社区独立开源项目，与 **AULA（狼蛛）** 或任何硬件厂商无隶属、合作或官方背书关系。
- 仓库不包含、不分发任何厂商原厂固件二进制或官方 UI 素材；涉及官方底图与键盘 VIA 定义文件由用户通过脚本按需在本地获取。
- 刷写非官方固件存在导致设备异常或变砖的固有风险，请充分理解流程并做好完整备份后再操作；使用本软件产生的一切风险由使用者自行承担。

## 许可证

- 本项目源代码采用 **[GNU General Public License v3.0 (GPL-3.0-only)](LICENSE)** 许可证开源。
- 第三方依赖库及网页组件参考素材的出处与许可证请参见 [`design/SOURCES.md`](design/SOURCES.md) 与 [`sdk/pyproject.toml`](sdk/pyproject.toml)。
