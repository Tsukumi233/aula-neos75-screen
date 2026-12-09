# 参与贡献（Contributing）

感谢你关注并为 **AULA Neos75 Screen** 做出贡献！无论是新增一块 480×360 屏幕页面、完善桌面端与 SDK，还是协助适配新的屏幕固件构建，都非常欢迎。

## 必须遵守的仓库红线

1. **严禁提交厂商受版权保护的文件或二进制产物**
   - 切勿提交任何原厂固件 dump（`*.bin`、`*.hex`、`*.dfu`）、反编译产物（`firmware/analysis/`）、官方屏幕 UI 素材（`design/official/`）、本地构建产物（`app/dist/`、`firmware/build/`）。
   - 如果你在 Issue 中讨论固件版本，请**仅贴出版本字符串与 SHA-256 哈希**，不要上传固件二进制附件。
2. **严禁绕过硬件通信安全白名单**
   - 所有发往屏幕 MCU 的 HID 报文必须经过 [`sdk/src/neos75screen/guard.py`](sdk/src/neos75screen/guard.py)。
   - 所有发往键盘 MCU 的 VIA/Vial 报文必须经过 [`sdk/src/neos75screen/via.py`](sdk/src/neos75screen/via.py) 的 `SafeApi`，禁止引入 Bootloader 跳转、EEPROM/键位重置或危险键码（`keycodes.FORBIDDEN`）写入。
3. **第三方素材与代码许可合规**
   - 本项目代码遵循 **GPL-3.0-only**。如借鉴外部开源 CSS/JS/图标素材，必须在 [`design/SOURCES.md`](design/SOURCES.md) 登记来源、作者与许可证（须与 GPL-3.0 兼容），且不要把非自由许可的资源直接提交进仓库。

## 开发环境搭建

### SDK 与桌面端（日常开发）

```powershell
# 1. 初始化 Python 虚拟环境、依赖与前端依赖
powershell -ExecutionPolicy Bypass -File setup.ps1

# 2. 在无硬件的模拟模式下启动桌面应用
cd app
npm run fake
```

### 贡献新的 480×360 屏幕页面

1. 使用脚手架在 `design/custom/` 或 `design/neos/` 创建页面：
   ```powershell
   sdk\.venv\Scripts\neos75ctl new my_page --title "我的页面" --description "一句话介绍"
   ```
2. 页面规范与可用实时数据字段详见 [`design/neos/README.md`](design/neos/README.md) 与 [`.claude/skills/neos75-screen/reference.md`](.claude/skills/neos75-screen/reference.md)。
3. 使用内置校验器检查是否有脚本错误、资源加载失败或越界滚动，并输出预览图：
   ```powershell
   sdk\.venv\Scripts\neos75ctl check my_page -o preview.png --json
   ```

### 固件补丁开发（可选）

需要本机有自己的原厂备份（`NEOS75_BACKUP`）以及 Arm GNU Toolchain，详见 [`firmware/README.md`](firmware/README.md)：

```powershell
firmware/.venv/Scripts/python -B firmware/make_patch.py
firmware/.venv/Scripts/python -B -m pytest -c firmware/pytest.ini firmware/tests -q
firmware/.venv/Scripts/python -m pytest -q tests/integration
```

## 提交前本地检查

为节省托管 CI 额度，本仓库使用本地校验脚本 [`tools/ci_check.py`](tools/ci_check.py) 代替云端自动 Action。提交 PR 前请务必在仓库根目录运行：

```powershell
sdk\.venv\Scripts\python tools\ci_check.py
```

它会依次执行：
- 仓库合规检查（确保未追踪厂商二进制、官方素材、`app/dist` 或本地绝对路径）；
- 关键 JSON 与 Python / JS 语法检查；
- 文档内相对链接有效性检查；
- `sdk/tests` 全量单元测试。

## Pull Request 规范

- 保持 PR 聚焦在单一主题（例如一个新页面、一个 Bug 修复或一项功能增强）。
- 遵循仓库换行符规范（默认 LF，仅 `*.cmd` / `*.bat` / `*.ps1` / `*.nsh` 为 CRLF；详见 `.gitattributes` 与 `.editorconfig`）。
- 涉及 SDK、协议或桌面端逻辑的改动，请同步补充或更新 `sdk/tests/` 单元测试。
- 在 PR 描述中简要说明改动动机、验证方式（含 `tools/ci_check.py` 结果），如果是视觉或 UI 改动，建议附带截图。
