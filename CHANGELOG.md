# 更新日志（Changelog）

本文件记录项目的关键版本变更。版本号以桌面应用 `app/package.json` 为准。

## [1.7.3] - 2026-12-09

### 安装包无损瘦身 32%（217 MB → 147 MB），移除 numpy / OpenBLAS 与重复字体资源
- **音频实时频谱零依赖重构（移除 `numpy` / OpenBLAS / `soundcard` / `cffi`）**：
  - 新增纯标准库频谱引擎（`sdk/src/neos75screen/live/_spectrum.py`）：使用纯 Python 基 4 / 基 2 实数 FFT（2048 点约 `0.55 ms/帧`，与 NumPy 精度误差 `< 1e-10`）与原生 `ctypes` COM Windows WASAPI Loopback，完整保留 24 段实时频谱与左右声道峰值电平表。
  - 原生兼容 Windows 设备 `GetMixFormat()`（支持 `f32`/`f64`/`s16`/`s24`/`s32`、单/双/多声道及 44.1 / 48 / 96 / 192 kHz 高采样率自动抽取），并支持切换默认播放设备时自动重连；服务运行期间不再加载 OpenBLAS，内存占用与启动开销同步降低。
- **单套可变字重 MiSansVF + Electron 语言包与打包资源深度去重**：
  - 字体同步脚本（`tools/sync_fonts.py`）改为仅保留单套可变字重 `MiSansVF`（`font-weight: 150 700`，`4.51 MiB`），通过轻量 `@import` 垫片保持旧自定义页面 CSS 100% 兼容，并在 `app.asar` 中排除冗余 `node_modules/misans` 副本。
  - Electron 打包配置新增 `electronLanguages: ["zh-CN", "en-US"]`，去除 50+ 个未使用的 Chromium 语言 `.pak` 文件。
- **固件工具与 Python 依赖精简及自动化防回退校验**：
  - `firmware/make_patch.py` 用 13 行纯 Python ARMv7-M Thumb-2 `B.W`/`BL` 编码器替换 `keystone-engine`（编译产物与原版本逐字节一致），移除闲置 `pycaw`/`comtypes` 依赖，并清理 `site-packages` 中的编译/测试/字节码冗余文件。
  - `tools/build_app.py` 新增 `verify_slim_bundle()` 打包门禁校验，确保语言包裁剪、单套 MiSansVF 与零重型依赖回归；Windows NSIS 安装包由 `217.1 MB` 降至 `147.5 MB`（`-32.1%`），解包目录由 `528.4 MiB` 降至 `369.5 MiB`（`-30.1%`）。

## [1.7.2] - 2026-12-09

### 排障引导全面增强、新增「常见 Q&A」页面与原厂固件状态修复
- **彻底消除「出错 ZG06_2.31_V2.0」误解，分场景呈现中文排障引导**：
  - 后端服务（`engine.py`）修正原厂固件状态语义：检测到原厂屏幕固件时不再误把设备标为 `error`，而是正确识别为 `已连接（原厂固件）` 并附带结构化错误码（`STOCK_FIRMWARE`、`DEVICE_ABSENT`、`DEVICE_LOST`、`SCREEN_BOOTING`、`BROWSER_MISSING`、`BROWSER_FAILED`、`SCREEN_TIMEOUT`、`SCREEN_PROTOCOL`、`PAGE_CONFIG`、`UNKNOWN`），将 PC 端浏览器渲染异常与屏幕硬件通信异常明确分离，同时消除 3 秒重试闪烁与日志刷屏。
  - 「屏幕页面」与 CLI 状态行明确标注 `型号 ZG06_2.31_V2.0`，不再把硬件型号紧挨“出错”引发误判；屏幕页面顶部升级为情境化排障卡片，按具体故障给出中文原因、有序排查步骤、快捷动作按钮（「去一键刷入 →」「重启显示」「查看常见 Q&A」「复制诊断信息」）与可折叠技术详情。
  - 修复「屏幕固件」页原厂固件检测 Bug（此前因判断依赖 `device.state === "connected"` 导致原厂固件误显示为“未检测到有线屏幕”），并同步优化键盘未连接空态与「设备与备份」页排障指引。
- **新增「常见 Q&A」独立页面与一键复制诊断信息**：
  - 侧边栏新增 **「常见 Q&A」**（`app/renderer/troubleshoot.js`），内置 12 条覆盖 ZG06 型号说明、原厂/实时固件、有线/2.4G/蓝牙区别、Aula Hub 冲突、Zadig DFU 驱动、20 秒开机静默、无头浏览器依赖、Page 5 离线 vs 实时页、闪存寿命、旋钮与 macOS 说明的排障条目，支持关键词实时搜索、分类筛选以及与当前设备异常状态联动一键定位展开。
  - 新增带主窗口来源校验的 `copy-text` IPC，在排障卡片、Q&A 页与日志页均可一键复制含版本号、平台、硬件型号、错误码与最近日志的结构化诊断报告，便于快速定位反馈。

## [1.7.1] - 2026-12-09

### 屏幕页面媒体与自定义 HTML 交互重构（所见即所得直拖、双目的地清晰分流）
- **一级快捷入口 + 原生本地文件拖放直达旋钮循环与离线 Page 5**：
  - 「旋钮循环」顶栏新增 **`+ 图片 / 动图 / 视频…`** 一级按钮，空槽升级为 **`+ 拖入页面或图片/动图/视频`**，选完素材即可在吸底抽屉同屏选择 **「添加到旋钮（Page N 实时播放）」** 或 **「存入 Page 5（离线）」**。
  - 基于 Electron `webUtils.getPathForFile()` 支持直接从系统文件管理器拖放本地图片 / 动图 / 视频到旋钮循环（支持批量添加与指定插槽位置），拖放到原厂 **Page 5** 缩略图直接预填打开离线写入弹窗，拖放 `.html` 文件自动安全导入自定义页面目录；同时全局拦截窗口误放跳转。
- **消除媒体模板空壳陷阱与重复卡片负担**：
  - 统一页面库媒体卡片为置顶的 **「图片 / 动图 / 视频」**，自动隐藏重复的旧「图片」(`neos_photo`) 卡片（已有配置与 CLI/API 100% 向后兼容）；媒体卡片按钮改为 **「选择文件」**，点击、拖拽或空路径提交均先引导选文件，不再塞入空壳占位页。
  - 旋钮槽位直接显示媒体真实文件名并采用保尾省略（长文件名完整保留 `.gif`/`.mp4` 等后缀），抽屉路径框自动滚尾显示文件名且主操作栏吸底免滚动。
- **新增「导入 HTML…」一等入口**：
  - 页面库顶栏与「我的页面」空态新增 **`导入 HTML…`** 按钮及 `import-html` IPC，自动清洗文件名、防同名覆盖（自动加 `_2`/`_3` 后缀），导入后立即刷新页面库并打开预览抽屉。

## [1.7.0] - 2026-12-09

### 动图/视频泛化支持（PC 内存流畅实时页 + 键盘 Page 5 离线持久化）与自动更新全面重构
- **新增「动图 / 视频」实时页面 (`neos_media`) 与 PC 内存预解码快路径**：
  - 支持 GIF、动态 WebP、APNG / 动态 PNG、多页 TIFF、MP4、WebM、MOV、M4V、MKV、AVI、OGV 及常见静图（JPG/PNG/BMP/SVG），提供全屏/左侧装饰条、裁切/完整缩放、0.5×–2× 倍速、10–30 fps 帧率上限与页码开关。
  - 本地动图与静图由 `live/media_source.py` 在 PC 内存直接预解码合成 480×360 并走 16×16 区域差量推送与有界 LRU 编码缓存，跳过无头 Chrome 截屏，循环播放几乎零编码开销、跳帧零残影；视频文件在页内通过 `<video>` 原生流畅播放。
- **支持将动图、短视频与图片持久写入键盘原厂 Page 5（外置闪存，脱机/无线流畅播放）**：
  - 统一媒体封装管道 `media.py`：单帧静图走原厂静图分区 `B0`，2–256 帧动图/短视频自动封装为 320×320 原厂 `UB` 多帧 JPEG 容器走 `FC`（超 256 帧按总时长等距抽帧、超容自动降画质/抽帧适配；短视频优先调用本机 `ffmpeg`，未安装时自动回退内置 Chrome/Edge CDP 抽帧，零额外安装包体积）。
  - 完整适配原厂 `0x31A6C` 在流总长恰为 4096 整数倍时不发末块 ACK 的边界行为；`guard.py` 强制要求显式 `persistent=True`；上传期间自动检测 `flashing.lock`、暂停并独占 HID 后恢复实时推流（原厂固件与补丁固件均可用）。
  - 桌面端提供双入口（原厂 Page 1–6 条上的 Page 5 入口 + `动图 / 视频` 与 `图片` 抽屉内吸底主操作区「持久保存到 Page 5…」），原生 `<dialog>` 弹窗支持参数配置、视频截取区间与 SSE 实时进度条；同步新增 `POST /api/screen/page5`（别名 `/api/screen/gif`）与 `neos75ctl page5` 命令。
- **自动更新迁移至 `electron-updater` 并新增显眼提示与自动检测开关**：
  - 桌面端更新引擎重构为成熟的 `electron-updater`（支持 `latest.yml` SHA-512 校验、`.blockmap` 差量下载、取消重试与 GitHub Releases 降级兜底），并加固 `flashing.lock` 互斥、预览缓存清理与升级后自动恢复保护。
  - 顶栏新增高对比度「发现新版本 vX.Y.Z」显眼胶囊（点击跳转并高亮更新区），侧边栏同步展示版本徽标；「应用设置」新增「自动检查新版本」开关（默认开启，可手动关闭）。
  - Windows NSIS 升级自动将用户自定义页面持久化迁移至 `%APPDATA%\neos75screen\design\custom`，彻底避免覆盖安装丢失自定义页面。

## [1.6.1] - 2026-12-09

### 修复 Windows 应用内自动更新无法覆盖安装/重启，新增安装包 SHA-256 缓存复用
- **修复 Windows 静默更新助手未执行导致退出后未升级、未自动重启的 Bug**：
  - 修复 `app/main.js` 中 `spawnUpdateHelper()` 使用 Node `detached: true` 直接启动 PowerShell 5.1 时，因 `DETACHED_PROCESS` 剥离控制台导致 `powershell.exe` 以退出码 `0` 静默空退出、完全不执行 `apply-update.ps1` 的问题。
  - 改为通过同步启动器调用 `Start-Process -WindowStyle Hidden -PassThru` 拉起独立隐藏控制台的更新助手并校验获得真实 PID 后再退出主进程（完整支持含空格与中文的安装/临时路径）；`apply-update.ps1` 外层补充 `try / catch` 日志兜底并显式以 `Normal` 窗口样式重启新版应用。
- **新增更新安装包本地 SHA-256 缓存复用**：
  - `downloadVerifiedAsset()` 下载前先检查 `%TEMP%\neos75screen-update\<安装包>` 是否已存在且字节数、SHA-256 完全匹配，命中后直接复用（零重复下载）；若缓存文件损坏则自动清理并重新下载。
- **补齐真实父进程退出 E2E 自动化测试**：
  - `tests/check-updates.test.js` 新增“真实子进程调 `spawnUpdateHelper()` 后立即退出、验证更新助手独立完成安装并重启应用”以及“有效缓存零网络复用 / 坏缓存自动重下”回归用例。

## [1.6.0] - 2026-12-09

### 刷机流程全程离线一站式整合（零额外下载）与第 1 步占用报错修复
- **彻底告别首次刷机 250 MB 工具链下载（内置约 12 KB 纯开源预编译实时补丁）**：
  - `firmware/make_patch.py` 新增 `compile_runtime()` / `build_prebuilt_bundle()` / `load_prebuilt()` / `apply_prebuilt()`，打包 Release 时仅预编译纯开源 `runtime.c + trampolines.S`（出厂版 `23:18:16` 与云端版 `20:47:09` 各 5,704 字节，含校验清单合计约 18 KB，**0 厂商原厂固件代码**）。
  - 刷机时从设备读出原厂固件后直接纯 Python 毫秒级生成补丁并逐字节核验 `approved_release_sha256`（与现场 GCC 编译逐字节一致），无需下载/解压 250 MB Arm GNU Toolchain，彻底避免外网超时与杀软扫描锁文件；开发态与 `--allow-unapproved-build` 仍保留 Arm GCC 源码编译路径。
- **内置官方 EV 签名离线 Zadig 2.9 + 预配置 `zadig.ini`（首次绑 WinUSB 免下载、自动继续）**：
  - Windows 安装包内嵌经 SHA-256 校验的官方 EV 签名 `zadig-2.9.exe`（`pbatard/libwdi v1.5.1`）及预配置 `zadig.ini`（已默认开启 `list_all = true`、预选 `WinUSB`、安装成功自动退出）。
  - 首次进入 DFU 缺 WinUSB 时，一键即可本地启动内置 Zadig；安装完成 Zadig 自动关闭后，软件自动重试短暂 PnP 切换并继续刷写（取消 UAC 不会误继续）。
- **修复刷机第 1 步 `WinError 32` 假性“C 盘文件被占用”与下载清理边界**：
  - 修复 `tools/patch_screen.py` 在工具链联网建连失败时 `mkstemp()` 文件句柄未关闭就被 `unlink()` 导致 Windows 报 `[WinError 32] 另一个程序正在使用此文件` 并掩盖原始网络错误的 Bug；补充 Windows 文件占用短暂退避重试与 `old_backup` 完整回滚保护。
  - 将 `_acquire_flash_lock()` 纳入 `pause_service()` 之后的 `try/finally`，异常退出时确保 `neos75d` 自动恢复显示。
- **新增发版前「干净离线环境」自动化冒烟验收**：
  - `tools/build_app.py` 升级 `smoke()`（支持 `--smoke-only`），在隔离的空 `NEOS75_HOME` + 断网代理 + 无工具链沙盒里，对打包产物自动验收 `neos75d` 冷启动/API/优雅退出、内置预编译补丁与 Zadig 探测、刷机第 1 步离线通过及降级断网不触发 `WinError 32`。

## [1.5.0] - 2026-12-09

### 应用内一键自动下载升级并重启
- **一键热升级闭环（Windows `.exe` / macOS `.zip`）**：
  - 「应用设置 → 软件版本与更新」新增 **「一键更新并重启」** 按钮与实时下载进度条（支持中途取消下载，同时保留「浏览器下载」与「查看说明」兜底入口）。
  - 主进程基于白名单 HTTPS 流式下载 GitHub Releases 安装包，强制核验服务端 SHA-256 摘要（支持 API 原生 `digest` 与发布说明校验块）及字节长度，未通过校验立即丢弃临时文件，且避免浏览器下载标记触发的 SmartScreen 拦截弹窗。
  - 校验通过并确认未处于屏幕固件刷写/静默保护期（`flashing.lock`）后，自动向 `neos75d` 发送关停请求释放屏幕 HID、执行无弹窗静默覆盖安装（完整保留用户数据、自定义页面与原安装路径）并自动重新启动新版应用。
- **安装脚本与退出钩子优化**：Windows NSIS 安装钩子仅在目标目录存在运行进程时发送 `--quit`，并为静默模式消息框补充默认确认行为，避免无谓拉起进程与阻塞。

## [1.4.1] - 2026-12-09

- 修复键盘 VIA 命令包装器持有底层句柄的问题。每次请求结束时，在打开设备的线程立即释放句柄。
- 磁带停转后保留现有文字和卷轴样式；时钟、仪表与播放器也只更新变化的内容。细小变化分散在多个位置时，优先合并为最多四块局部图像，保留单像素变化。
- 内置主题完整离线分发 MiSans、八个 Fontsource 字族及 Digitalism。中文磁带恢复龙藏体，日文使用 Yomogi 或 Zen Kurenaido，复古读数恢复 DotGothic16。实时页面与缩略图等待本地字形就绪。
- 固定两种磁带的标题、歌手和机械窗位置，修复视窗内阴影被卷盘遮住的问题。固定推子轨道、系统监控列和播放器时间栏，增加 14 个内置页面的断网跨状态布局回归。
- 关闭媒体后清空曲目、播放时间和卷盘进度。页面检查新增无媒体状态检查，并提示使用外部字体的页面。
- 屏幕重新枚举后等待启动，握手未就绪时退避重试并释放本轮句柄。

## [1.4.0] - 2026-12-08

### 内置免备份一键无损还原原厂固件与 Aula Hub 覆盖兼容
- **免本机备份的一键无损还原原厂固件**：
  - `firmware/make_patch.py` 新增 `unpatch_to_stock()`：直接从设备 DFU 闪存快照中精确剥离 12 处 4 字节挂钩并清零追加区，仅在重建后的完整 `0x77000` 字节 App 镜像 SHA-256 **100% 匹配官方原厂摘要**（出厂版 / 云端 ID 420）时放行，仓库仍不含任何厂商二进制。
  - `tools/patch_screen.py --restore` 新增 `--restore-source auto|backup|unpatch`（默认 `auto`）：自动优先匹配本机原厂备份（含隔离的同级备份目录），换电脑或误删备份时自动降级为闪存无损剥离并原子归档一份已校验原厂备份，确认后二次从磁盘校验再写入。
  - 还原写入范围裁剪为覆盖 `content_end` 及设备全部非 `0xFF` 尾扇区的最小对齐切片（常规补丁从 119 扇区降至 **69 扇区** `0x08000..0x4CFFF`），减少闪存磨损并保证还原后整块 App 区与原厂逐字节一致。
- **桌面端「屏幕固件」还原交互升级**：
  - 即使本机尚无备份，**「一键还原原厂固件」** 按钮亦可直接使用；新增「还原原厂来源」选择器（自动选择 / 指定本机备份 / 自定义备份目录浏览 / 强制从闪存无损剥离）与实时说明，最终确认卡与完成卡完整展示还原来源、尾部残留状态、实际擦写扇区数及完整原厂 SHA-256。
- **兼容官方 Aula Hub 直接覆盖刷回原厂后的尾部残留**：
  - 识别并安全处理 `stock_with_tail` 状态（例如使用官方 Aula Hub 覆盖刷回原厂后、`0x4B000..0x4CFFF` 遗留的旧补丁死字节），支持再次一键清理还原或直接重新刷入实时屏幕补丁。

## [1.3.0] - 2026-12-08

### 桌面端内置图形化一键刷机与无损恢复（零命令行、零 Python/Git 依赖）
- **「屏幕固件」图形化刷写与恢复界面**：
  - 侧边栏新增「屏幕固件」视图（「屏幕页面」检测到原厂固件时自动弹出引导条，「设备与备份」新增直达入口），面向所有 Neos75 普通用户提供零命令行的一键刷入实时屏幕固件与无损恢复原厂体验。
  - 完整复用底层 `tools/patch_screen.py` / `tools/flash.py` 全部安全机制：6 步可视化进度条、实时下载与扇区写入进度、Aula Hub 冲突引导、首次刷机 Zadig WinUSB 4 步图文向导（带一键打开官网）、写入前安全核验确认卡、写入与 20 秒静默期间窗口防误关保护以及可折叠详细日志。
- **安装包完整内嵌刷写运行时**：
  - Windows 安装包内嵌 `pyusb`、`libusb-package`、`keystone-engine` 与刷写源码（不含任何厂商固件二进制），首次刷写时由软件自动下载并严格校验 SHA-256 官方 Arm GNU Toolchain 到用户数据目录并永久复用，无需安装 Python 或克隆仓库。
- **免克隆云端一行刷写脚本**：新增 `tools/bootstrap_patch.ps1`，命令行用户亦无需克隆仓库即可一键运行或恢复。

## [1.2.0] - 2026-12-08

### 桌面端内置更新检测、双固件一键自动刷写与新用户最佳实践文档
- **桌面端内置更新检测**：
  - 主进程独立于本地服务 `neos75d` 自动静默查询 GitHub Releases 最新版（截图模式自动跳过，支持 10 分钟缓存与手动「检查更新」），严格按 SemVer 2.0.0 校验版本号与平台安装包资产（Windows `.exe` / macOS `.dmg`）。
  - 发现新版本时侧边栏「应用设置」显示「新」徽章，在「应用设置 → 软件版本与更新」中展示更新摘要、提供「下载新版本」与「查看说明」按钮，所有外链均由主进程白名单严格校验。
- **双版本原厂屏幕固件适配与一键刷写工具**：
  - 固件构建器 `firmware/make_patch.py` 与 `firmware/runtime.c` 同时支持**出厂预装版**（`V1.0.3 Sep  6 2026 23:18:16`）与 **Aula Hub 云端最新版**（ID 420，`V1.0.3 Sep  6 2026 20:47:09`，已通过 Unicorn 模拟校验，待云端真机验证），隔离单次编译工作目录并完整发布 `.su` 栈报告。
  - 新增 Windows 保姆式一键刷写与恢复脚本 `tools/patch_screen.ps1` / `tools/patch_screen.py`：跨进程加锁自动准备环境与 Arm GNU Toolchain、确认 `neos75d` 释放 USB、绑定 `FF60:61` 接口安全进入 DFU、原子保存与隔离多设备原厂备份、核验 Bootloader（兼容 `0x7F00..0x7F0F` 试运行标志行）与已验收 Release SHA-256、仅在真正触达擦除边界且未完成回读时触发原设备安全回滚，并在全部退出路径统一强制 20 秒重启静默期。
- **重整新用户最佳实践文档**：重写 [`README.md`](README.md) 与 [`README.en.md`](README.en.md)，以「下载安装包 → 插线改键 → 一键刷屏幕补丁 → 自定义屏幕页面与 AI Agent」的新手最佳实践为主线，明确列出刷写前置条件、App 写入范围与恢复边界。

## [1.1.0] - 2026-12-08

### AI Agent 全能力覆盖与自定义屏幕页面增强
- **「复制提示词」使用真实 Skill 路径**：安装版不再读取构建机 `build-info.json` 里的源码仓库路径，始终指向当前安装目录内真实的 `resources/skill/SKILL.md`、`reference.md`、`API.md`、`resources/design/custom` 与自带 Python 运行时；打包同时内嵌 `API.md`，且设置页「关于」也展示真实本机路径。
- **自定义屏幕页面全生命周期支持**：
  - `neos75ctl check` 脱离 Playwright，改为直接基于内置 `live/cdp.py` 驱动系统 Chrome / Edge，**Release 安装版可直接运行离线自检**，并新增破损图片检测、`neos75:options` JSON 校验以及 `--data` 边界数据注入测试。
  - 实时渲染器（`WidgetRunner`）支持 **HTML 文件热重载**：修改已在旋钮循环中的自定义页面文件后，约 1 秒内自动重载并推送到键盘屏幕，无需重启服务。
  - `neos75ctl new` 新增 3 套官方布局模板（`--layout strip|full|blank`）及 `--fps` / `--audio` 参数；新增 `neos75ctl custom`（`dir` / `list` / `new` / `delete` / `dirs`）与 `neos75ctl pages replace`；`status --json` 直接返回 `paths`（`root` / `custom_dir` / `data_dir`）。
- **CLI 与 Skill 全覆盖**：补齐全部 VIA / Vial 键盘控制命令 `neos75ctl kb`（`status` / `catalog` / `battery` / `key` / `knob` / `lighting` / `system` / `macros` / `tapdance` / `label` / `restore`）、键码名称/组合键解析（如 `Esc`、`Mute`、`LCD+`、`Ctrl+C`、`M1`、`TD1`）以及 `neos75ctl shutdown`，并重写 `SKILL.md` 与 `reference.md` 提供完整的自定义屏幕页面制作与全功能操控指引。

## [1.0.0] - 2026-12-08

### 首个正式开源版本
- **四款 AULA Neos75 官方配色主题**：根据官网实机配色新增「哈迪斯 · 黑（电泳黑）」「塞勒涅 · 灰（阳极枪灰）」「维纳斯 · 银（阳极银）」「雅典娜 · 白（电泳白）」及「跟随系统」主题，支持标题栏四色圆点一键切换与设置页持久化，联动原生窗口控制栏与改键键盘外观。
- **Neos75 实物布局改键页面**：重写改键键盘视图，还原左侧 75% 主键区（84 键）、右侧 45° 双旋钮斜桥、3 颗圆形多媒体键、同心圆功能键、磁吸 `NÉOS` 铭牌与 4:3 实体屏幕实时镜像框，不再依赖外部 KLE 布局文件。
- **开源仓库与文档整理**：清理未使用的早期设计探索资源与本地硬件测试指针文件；重写中文 [`README.md`](README.md) 并新增英文 [`README.en.md`](README.en.md)；补全 [`CONTRIBUTING.md`](CONTRIBUTING.md)、[`SECURITY.md`](SECURITY.md)、`CHANGELOG.md`、Issue/PR 模板、`.gitattributes` 与本地检验脚本 [`tools/ci_check.py`](tools/ci_check.py)。
- **构建与测试修复**：修复 `sdk/pyproject.toml` 在新版 `setuptools` 下的 PEP 639 许可证 classifier 冲突；修复 `sdk/tests/test_screen.py` 在 Windows 时钟粒度下的偶发计时断言失败。

## [0.3.3] - 2026-12-02

### 优化
- 优化本地服务与 Electron 桌面应用的内存占用、渲染管线与启动速度。
- 改进离屏页面渲染、预览浏览器空闲自动回收以及键盘/设备状态轮询效率。

## [0.3.2] - 2026-11-12

### 修复
- 修复键盘断开重连后屏幕服务 HID 句柄失效的问题：检测断开后自动结束当前渲染会话并周期性重连，重新枚举后延迟等待设备启动完成再恢复显示。

## [0.3.1] - 2026-11-11

### 新增与改进
- 桌面端「给智能体 → 复制提示词」改为直接复制完整 Agent 技能说明与本机路径，适配 Codex、Cursor、Claude Code 等智能体。
- 键盘休眠时间支持 1–60 分钟配置，名称与 Aula Hub 对齐。
- 统一根目录 `AGENTS.md`（`CLAUDE.md` 软链接指向它）以支持各类编码智能体。

## [0.3.0] - 2026-11-10

### 初始提交
- 发布基于 **GPL-3.0-only** 的 Neos75 屏幕主控 Python SDK、本地守护服务 `neos75d`、CLI `neos75` / `neos75ctl` 与离屏 CDP 网页渲染器。
- 发布屏幕固件补丁生成器、Thumb-2 C 运行时（区域帧、5 ms 节拍、RAM 页缓存、Page 7–14 主机分页、旋钮接管）与 Unicorn 离线模拟器测试套件。
- 发布 Electron 桌面应用（屏幕页面编排 + 基于 VIA 12 / Vial 6 替代 Aula Hub 的按键、双旋钮、宏、高级键、灯光、性能管理 + NSIS 安装包构建脚本）。
