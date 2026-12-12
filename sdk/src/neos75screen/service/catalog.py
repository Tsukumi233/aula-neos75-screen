"""The page library as clients see it: every widget with a title, a description, its group and the options
it takes (`?key=value` in a selection entry).

A page describes itself with meta tags in its <head> (the skill teaches agents to add them):

    <meta name="neos75:title" content="天气">
    <meta name="neos75:description" content="今天的天气和气温">
    <meta name="neos75:options" content='[{"key": "city", "type": "text", "label": "城市", "default": "上海"}]'>

Option types: `text`, `number`, `file` (a local file path; `accept` lists extensions), `select` (`choices`:
[[value, label], ...]), `bool` (`on` / `off`: the values written for checked / unchecked; "" leaves the key
out). Pages written before these tags get their description from `BUILTIN` below.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode

from ..live import library
from ..live.pacing import MAX_FPS, page_rates

_PHOTO_EXT = ["jpg", "jpeg", "png", "webp", "gif", "svg", "bmp"]
_MEDIA_EXT = ["gif", "webp", "apng", "png", "mp4", "webm", "mov", "m4v", "mkv", "avi", "ogv", "jpg", "jpeg", "bmp", "svg"]

BUILTIN: dict[str, dict] = {
    "neos_clock": {"title": "时钟", "description": "星期、日期、周数，下方大字时间（原厂 Page 3 计时器底图）"},
    "neos_system": {"title": "系统监控", "description": "CPU、GPU、内存、GPU 温度、磁盘与下载速度（原厂 Page 1 底图）"},
    "neos_player": {
        "title": "正在播放",
        "description": "保留键盘状态栏，显示曲目信息、旋转的黑胶和播放进度",
        "options": [
            {"key": "cover", "type": "select", "label": "封面样式", "quick": True, "default": "vinyl",
             "choices": [["vinyl", "半出黑胶"], ["card", "精装方封"], ["off", "原版"]]},
        ],
    },
    "neos_hifi_clock": {"title": "Hi-Fi 表盘", "description": "镀铬表圈指针时钟，红色秒针与日期窗"},
    "neos_hifi_meters": {"title": "Hi-Fi 电平表", "description": "CPU/GPU 指针 VU 表，内存、温度、磁盘、网络推子"},
    "neos_hifi_player": {
        "title": "Hi-Fi 播放器",
        "description": "专辑封面、曲目信息与 24 段实时频谱",
        "options": [
            {"key": "cover", "type": "bool", "label": "显示封面", "quick": True, "on": "", "off": "0", "default": True},
        ],
        "variants": [
            {"label": "显示封面", "options": {"cover": ""}},
            {"label": "原版", "options": {"cover": "0"}},
        ],
    },
    "neos_nixie": {"title": "数码管时钟", "description": "玻璃舱里的段码时钟，银蓝色辉光"},
    "neos_cover": {
        "title": "沉浸封面",
        "description": "大封套或黑胶唱盘居中展示，背景随专辑封面变色",
        "options": [
            {"key": "style", "type": "select", "label": "唱机样式", "quick": True, "default": "stage",
             "choices": [["stage", "大封套"], ["platter", "黑胶唱盘"]]},
        ],
    },
    "neos_photo": {
        "title": "图片", "description": "你的图片，像原厂自定义图片页；可选全屏",
        "options": [
            {"key": "src", "type": "file", "label": "图片", "accept": _PHOTO_EXT},
            {"key": "full", "type": "bool", "label": "全屏（不显示左侧装饰条）", "on": "1", "off": "", "default": False},
            {"key": "fit", "type": "select", "label": "缩放", "default": "cover",
             "choices": [["cover", "填满裁切"], ["contain", "完整显示"]]},
            {"key": "pill", "type": "bool", "label": "显示页码", "on": "", "off": "0", "default": True},
        ],
    },
    "neos_media": {
        "title": "图片 / 动图 / 视频",
        "description": "支持静图、GIF / WebP / APNG 动图与 MP4 / WebM / MOV 短视频；本地素材内存直推流畅播放，也可一键持久存入键盘 Page 5 离线显示",
        "options": [
            {"key": "src", "type": "file", "label": "图片 / 动图 / 视频", "accept": _MEDIA_EXT},
            {"key": "full", "type": "bool", "label": "全屏（不显示左侧装饰条）", "on": "1", "off": "", "default": False},
            {"key": "fit", "type": "select", "label": "缩放", "default": "cover",
             "choices": [["cover", "填满裁切"], ["contain", "完整显示"]]},
            {"key": "speed", "type": "select", "label": "播放倍速", "default": "1",
             "choices": [["0.5", "0.5×"], ["1", "1×"], ["1.5", "1.5×"], ["2", "2×"]]},
            {"key": "fps", "type": "select", "label": "帧率上限", "default": "20",
             "choices": [["10", "10 fps"], ["15", "15 fps"], ["20", "20 fps"], ["30", "30 fps"]]},
            {"key": "pill", "type": "bool", "label": "显示页码", "on": "", "off": "0", "default": True},
        ],
    },
    "hifi_clock": {"title": "经典 · Hi-Fi 时钟", "description": "Braun 风格表盘"},
    "hifi_system": {"title": "经典 · Hi-Fi 系统", "description": "VU 表与推子"},
    "hifi_player": {"title": "经典 · Webamp", "description": "Webamp 播放器与皮肤",
                    "options": [{"key": "skin", "type": "text", "label": "皮肤（.wsz 路径或 URL）"}]},
    "retro_clock": {"title": "经典 · 辉光管座钟", "description": "复古辉光管时钟"},
}

_META = re.compile(r"<meta\s+name=[\"']neos75:(title|description|options|variants)[\"']\s+content=(\"[^\"]*\"|'[^']*')", re.I)
_FPS_VALUE = r"""\s*=\s*["']?([0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?=["'\s>])"""
_FPS = re.compile(r"<body\b[^>]*\sdata-fps" + _FPS_VALUE, re.I)
_MAX_FPS = re.compile(r"<body\b[^>]*\sdata-max-fps" + _FPS_VALUE, re.I)
_QUALITY = re.compile(r"<body[^>]*\bdata-quality=[\"']?([0-9]+)", re.I)
_STATUS_OFF = re.compile(r"<body[^>]*\bdata-status=[\"']?off", re.I)
_TITLE = re.compile(r"<title>([^<]+)</title>", re.I)
_INFERRED_QUICK_KEYS = frozenset({"style", "variant", "theme", "mode", "layout", "cover"})


def _normalize_variants(raw_variants: object) -> list[dict]:
    if not isinstance(raw_variants, list):
        return []
    out: list[dict] = []
    for item in raw_variants:
        if not isinstance(item, dict):
            continue
        label = item.get("label")
        opts = item.get("options")
        if not isinstance(label, str) or not label.strip() or not isinstance(opts, dict) or not opts:
            continue
        clean_opts: dict[str, str] = {}
        for k, v in opts.items():
            if not isinstance(k, str) or not k:
                continue
            clean_opts[k] = "" if v is None else str(v)
        if clean_opts:
            out.append({"label": label.strip(), "options": clean_opts})
    return out if len(out) >= 2 else []


def _variants_from_option(opt: dict) -> list[dict]:
    key = opt.get("key")
    if not isinstance(key, str) or not key:
        return []
    kind = opt.get("type")
    if kind == "select":
        choices = opt.get("choices") or []
        out = []
        for choice in choices:
            if isinstance(choice, (list, tuple)) and len(choice) >= 2:
                val, lbl = str(choice[0]), str(choice[1]).strip()
                if lbl:
                    out.append({"label": lbl, "options": {key: val}})
        return out if len(out) >= 2 else []
    if kind == "bool":
        on_val = str(opt.get("on", "1"))
        off_val = str(opt.get("off", ""))
        on_lbl = str(opt.get("on_label") or opt.get("label") or key).strip()
        off_lbl = str(opt.get("off_label") or "关闭").strip()
        return [{"label": on_lbl, "options": {key: on_val}}, {"label": off_lbl, "options": {key: off_val}}]
    return []


def resolve_variants(options: Sequence[dict], raw_variants: object = None) -> list[dict]:
    """Derive quick-switch style variants from explicit `neos75:variants`, `quick: true`, or clean defaults."""
    explicit = _normalize_variants(raw_variants)
    if explicit:
        return explicit
    for opt in options:
        if opt.get("quick") is True:
            derived = _variants_from_option(opt)
            if 2 <= len(derived) <= 6:
                return derived
    # Zero-config inference for custom pages that define a style/theme/mode select without `quick: true`.
    for opt in options:
        if opt.get("quick") is False:
            continue
        if opt.get("type") == "select" and str(opt.get("key", "")).lower() in _INFERRED_QUICK_KEYS:
            derived = _variants_from_option(opt)
            if 2 <= len(derived) <= 4:
                return derived
    if len(options) == 1 and options[0].get("quick") is not False:
        derived = _variants_from_option(options[0])
        if 2 <= len(derived) <= 4:
            return derived
    return []


def _option_default(opt: dict) -> str:
    kind = opt.get("type")
    if kind == "bool":
        on_val = str(opt.get("on", "1"))
        off_val = str(opt.get("off", ""))
        if on_val == "":
            return on_val
        if off_val == "":
            return off_val
        return on_val if opt.get("default") else off_val
    if "default" in opt and opt["default"] is not None:
        return str(opt["default"])
    if kind == "select" and opt.get("choices"):
        first = opt["choices"][0]
        if isinstance(first, (list, tuple)) and first:
            return str(first[0])
    return ""


def _effective_option(key: str, current: dict[str, str], opt_by_key: dict[str, dict]) -> str:
    if key in current and current[key] not in ("", None):
        return str(current[key])
    opt = opt_by_key.get(key)
    return _option_default(opt) if opt is not None else ""


def _expand_aliases(options: dict[str, str], widget_info: dict) -> dict[str, str]:
    """Expand old option values declared by a page. Explicit sibling options take precedence."""
    expanded = dict(options)
    for opt in widget_info.get("options") or []:
        aliases = opt.get("aliases")
        key = opt.get("key")
        if not isinstance(aliases, dict) or key not in options:
            continue
        alias = aliases.get(options[key])
        if isinstance(alias, dict):
            for k, value in alias.items():
                if k == key or k not in options:
                    expanded[k] = str(value)
    return expanded


def active_variant_index(options: dict[str, str], widget_info: dict) -> int | None:
    """Index of the matching variant for `options`, or None if custom options don't match any preset."""
    variants = widget_info.get("variants") or []
    if not variants:
        return None
    options = _expand_aliases(options, widget_info)
    opt_by_key = {o["key"]: o for o in (widget_info.get("options") or []) if isinstance(o, dict) and "key" in o}
    for idx, variant in enumerate(variants):
        vopts = variant.get("options") or {}
        if vopts and all(_effective_option(k, options, opt_by_key) == _effective_option(k, vopts, opt_by_key)
                         for k in vopts):
            return idx
    return None


def active_variant_label(options: dict[str, str], widget_info: dict) -> str | None:
    idx = active_variant_index(options, widget_info)
    if idx is None:
        return None
    return str(widget_info["variants"][idx]["label"])


def apply_variant(entry: str, variant: dict, widget_info: dict) -> str:
    """Merge a variant's options into `entry`, omitting default values to keep entries canonical."""
    name, current = split(entry)
    merged = _expand_aliases(current, widget_info)
    opt_by_key = {o["key"]: o for o in (widget_info.get("options") or []) if isinstance(o, dict) and "key" in o}
    for key, value in (variant.get("options") or {}).items():
        val = "" if value is None else str(value)
        opt = opt_by_key.get(key)
        default_val = _option_default(opt) if opt is not None else ""
        if val == default_val or val == "":
            merged.pop(key, None)
        else:
            merged[key] = val
    return join(name, merged)


def cycle_entry_variant(entry: str, dirs: Sequence[Path] = (), step: int = 1) -> tuple[str, str] | None:
    """Advance `entry` to the next declared quick-switch variant, returning `(new_entry, label)` or None."""
    name, options = split(entry)
    path = library.widgets(dirs).get(name)
    if path is None:
        return None
    info = describe(name, path, dirs)
    variants = info.get("variants") or []
    if len(variants) < 2:
        return None
    current = active_variant_index(options, info)
    next_idx = 0 if current is None else (current + step) % len(variants)
    chosen = variants[next_idx]
    return apply_variant(entry, chosen, info), str(chosen["label"])


_DESCRIBE_CACHE: dict[str, tuple[int, int, dict]] = {}
_GROUPS_CACHE: tuple[Path, Path, tuple[tuple[str, str], ...]] | None = None


def _norm(p: Path) -> str:
    return os.path.normcase(os.path.abspath(p))


def _group(path: Path, dirs: Sequence[Path]) -> str:
    global _GROUPS_CACHE
    roots = (library.ROOT, library.CUSTOM_DIR)
    if _GROUPS_CACHE is None or _GROUPS_CACHE[:2] != roots:
        _GROUPS_CACHE = (
            roots[0],
            roots[1],
            (
                ("neos", _norm(roots[0] / "design" / "neos")),
                ("classic", _norm(roots[0] / "design" / "widgets")),
                ("custom", _norm(roots[1])),
            ),
        )
    parent = _norm(path.parent)
    for key, folder in _GROUPS_CACHE[2]:
        if parent == folder:
            return key
    return "extra"


def describe(name: str, path: Path, dirs: Sequence[Path] = ()) -> dict:
    """Library entry of one widget: name, title, description, group, options, fps, status bar, file."""
    cache_key = _norm(path)
    try:
        st = path.stat()
    except OSError:
        st = None
    if st is not None:
        cached = _DESCRIBE_CACHE.get(cache_key)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size and cached[2]["name"] == name:
            out = dict(cached[2])
            out["path"] = str(path)
            out["group"] = _group(path, dirs)
            return out
    info = dict(BUILTIN.get(name, {}))
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(16384)
    except OSError:
        head = ""
    for key, raw in _META.findall(head):
        value = raw[1:-1]
        kl = key.lower()
        if kl == "options":
            try:
                options = json.loads(value.replace("&quot;", '"'))
            except ValueError:
                continue
            if isinstance(options, list):
                info["options"] = [o for o in options if isinstance(o, dict) and isinstance(o.get("key"), str)]
        elif kl == "variants":
            try:
                variants = json.loads(value.replace("&quot;", '"'))
            except ValueError:
                continue
            if isinstance(variants, list):
                info["variants"] = variants
        else:
            info[kl] = value
    if "title" not in info:
        match = _TITLE.search(head)
        info["title"] = match.group(1).strip() if match else name
    fps, maximum = _FPS.search(head), _MAX_FPS.search(head)
    start, limit = page_rates(float(fps.group(1)) if fps else 0, float(maximum.group(1)) if maximum else 0)
    options_list = info.get("options", [])
    variants_list = resolve_variants(options_list, info.get("variants"))
    entry = {
        "name": name,
        "title": info["title"],
        "description": info.get("description", ""),
        "group": _group(path, dirs),
        "options": options_list,
        "variants": variants_list,
        "fps": start,
        "adaptive": start < limit,
        "status_bar": not _STATUS_OFF.search(head),
        "quality": int(q.group(1)) if (q := _QUALITY.search(head)) else None,
        "path": str(path),
        "mtime": st.st_mtime if st is not None else 0,
    }
    if start < limit < MAX_FPS:
        entry["max_fps"] = limit
    if st is not None:
        _DESCRIBE_CACHE[cache_key] = (st.st_mtime_ns, st.st_size, dict(entry))
    return entry


def widgets(dirs: Sequence[Path] = ()) -> list[dict]:
    order = {"neos": 0, "custom": 1, "classic": 2, "extra": 3}
    entries = [describe(name, path, dirs) for name, path in library.widgets(dirs).items()]
    return sorted(entries, key=lambda e: (order[e["group"]], e["name"]))


def split(entry: str) -> tuple[str, dict[str, str]]:
    """`neos_photo?src=a.jpg&full=1` -> ("neos_photo", {"src": "a.jpg", "full": "1"})."""
    name, _, query = entry.partition("?")
    return name, dict(parse_qsl(query, keep_blank_values=True))


def join(name: str, options: dict[str, str] | None = None) -> str:
    """The inverse of `split`; empty values are left out. Paths keep their slashes and colons readable;
    spaces become %20, not '+' (the runner hands the query to the page as it is, and a '+' would reach the
    page as a literal plus once the runner escapes it)."""
    options = {k: v for k, v in (options or {}).items() if v not in ("", None)}
    return name + ("?" + urlencode(options, safe=":/\\,", quote_via=quote) if options else "")


def selection(entries: Sequence[str], dirs: Sequence[Path] = ()) -> list[dict]:
    """The selected pages with their knob position label and title."""
    library_ = library.widgets(dirs)
    out = []
    for i, entry in enumerate(entries):
        name, options = split(entry)
        path = library_.get(name)
        info = describe(name, path, dirs) if path else None
        title = info["title"] if info else name
        variant_label = active_variant_label(options, info) if info else None
        if info:
            options = _expand_aliases(options, info)
        out.append({"entry": entry, "name": name, "options": options, "label": library.page_label(i),
                    "position": library.STOCK_PAGES + 1 + i, "title": title, "known": path is not None,
                    "variant_label": variant_label})
    return out
