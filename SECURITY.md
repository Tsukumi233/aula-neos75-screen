# 安全策略（Security Policy）

## 安全边界设计

本项目涉及本地 HTTP 守护进程、系统级键鼠钩子（Windows）以及两颗 USB HID 芯片通信，设计上遵循以下安全边界：

1. **本地服务鉴权与监听范围**
   - 屏幕服务 `neos75d` 仅绑定回环地址 `127.0.0.1`，不向局域网或公网暴露端口。
   - 除只读健康检查 `GET /api/health` 外，所有接口均要求携带随机生成的令牌（存于当前用户的 `%APPDATA%\neos75screen\service.json`，通过 `X-Neos75-Token` 请求头或 `?token=` 查询参数校验，并使用常量时间比较）。
2. **USB HID 白名单护栏**
   - 屏幕主控（`5542:0001`）：所有发送报文均经过 [`sdk/src/neos75screen/guard.py`](sdk/src/neos75screen/guard.py) 白名单校验，拦截出厂重置、升级模式命令及未授权的闪存擦写。
   - 键盘主控（`1EA7:4884` / `6D66:8572`）：所有 VIA/Vial 通信均经过 [`sdk/src/neos75screen/via.py`](sdk/src/neos75screen/via.py) 的 `SafeApi` 白名单校验，拒绝 Bootloader 跳转、EEPROM 擦除、出厂重置及危险键码写入。
3. **固件刷写隔离**
   - 桌面应用与本地 HTTP API **不提供**固件刷写或进入 DFU 的入口，AI Agent 与外部脚本无法触发刷写操作。
   - 固件刷写仅通过独立离线脚本执行，且强制核对原厂备份与目标镜像的完整 SHA-256 摘要。

## 报告安全漏洞

如果你发现了安全漏洞（例如本地 API 鉴权绕过、权限提升、HID 白名单绕过或恶意输入导致危险硬件写入）：

- **请勿直接在公开 Issue 中披露可被利用的细节**。
- 推荐通过 GitHub 仓库的 **Security → Report a vulnerability（Private Vulnerability Reporting）** 功能私密提交报告；若该入口未启用，可先提交一个不含利用细节的 Issue 请求私下联系渠道。
- 请在报告中尽量附带复现步骤、影响范围与可能的修复建议。
