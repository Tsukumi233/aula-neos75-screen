#!/bin/sh
# 从源码安装或更新 Neos75 屏幕。可重复运行。
set -eu
cd "$(dirname "$0")"

skip_app=false
skip_device=false
for arg in "$@"; do
    case "$arg" in
        --skip-app) skip_app=true ;;
        --skip-device) skip_device=true ;;
        -h|--help) echo "用法：./setup.sh [--skip-app] [--skip-device]"; exit 0 ;;
        *) echo "未知参数：$arg" >&2; exit 2 ;;
    esac
done

py=sdk/.venv/bin/python
echo "安装 Python 环境与 SDK…"
if command -v uv >/dev/null 2>&1; then
    [ -x "$py" ] || uv venv --python 3.12 sdk/.venv
    uv pip install --python "$py" -e 'sdk[widgets,check,test]' -r tools/requirements-flash.txt
else
    if [ ! -x "$py" ]; then
        for base in python3.12 python3.11 python3; do
            if command -v "$base" >/dev/null 2>&1; then
                "$base" -m venv sdk/.venv
                break
            fi
        done
        [ -x "$py" ] || { echo "请先安装 uv 或 Python 3.10 以上版本。" >&2; exit 1; }
    fi
    "$py" -m ensurepip --upgrade
    "$py" -m pip install -e 'sdk[widgets,check,test]' -r tools/requirements-flash.txt
fi

[ -f design/official/jpg/page1_bg.jpg ] || "$py" tools/ui_pack.py
if [ "$(uname -s)" = Darwin ]; then
    if xcode-select -p >/dev/null 2>&1 && xcrun --find swiftc >/dev/null 2>&1; then
        "$py" tools/build_mac_helper.py
        "$py" tools/build_media_remote.py
    else
        echo "未找到 Xcode 命令行工具，已跳过原生 Helper。运行 xcode-select --install 后可重新执行本脚本。" >&2
    fi
fi

if [ "$skip_app" = false ]; then
    command -v npm >/dev/null 2>&1 || { echo "请先安装 Node.js LTS 和 npm。" >&2; exit 1; }
    (cd app && npm install --no-fund --no-audit)
    "$py" tools/sync_fonts.py
fi

if [ "$skip_device" = false ]; then
    # A running service owns HID. Use its cached status in that case.
    if status=$(sdk/.venv/bin/neos75ctl status --json) &&
        printf '%s\n' "$status" | "$py" -c 'import json, sys; raise SystemExit(json.load(sys.stdin)["service"] is None)'; then
        printf '%s\n' "$status"
    elif "$py" -c 'from tools.dfu_ops import direct_probe_allowed; raise SystemExit(not direct_probe_allowed())'; then
        sdk/.venv/bin/neos75 hello || echo "未读到屏幕。连接键盘后可重试 neos75 hello。" >&2
    else
        echo "服务或刷写保护仍在生效，或状态文件无法读取，已跳过直接访问屏幕 HID。" >&2
    fi
fi
echo "初始化完成。"
