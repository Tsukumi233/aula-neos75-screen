#!/usr/bin/env python3
"""Upload release installers to an OpenList-mounted cloud drive (e.g. Baidu Netdisk) over SSH.

Streams files directly over SSH stdin to the remote host's loopback OpenList `/api/fs/put`
endpoint so no temporary archive is written to the VPS disk. By default, each release is
placed inside its own version folder (`<dest_dir>/vX.Y.Z/`).

Personal connection settings live outside the repository in:
    ~/.config/neos75screen/pan_upload.json  (mode 0600)

Example config:
    {
      "ssh_host": "my-vps",
      "dest_dir": "/baidu/GitHub/release-folder",
      "openlist_url": "http://127.0.0.1:5244",
      "admin_file": "/root/openlist-admin.txt",
      "repo": "Tsukumi233/aula-neos75-screen"
    }

Usage:
    python3 tools/upload_pan.py                      # sync latest GitHub Release into <dest_dir>/vX.Y.Z/
    python3 tools/upload_pan.py --tag v1.8.0         # sync a specific GitHub Release tag into <dest_dir>/v1.8.0/
    python3 tools/upload_pan.py --organize-root      # move loose root installers into <dest_dir>/vX.Y.Z/ folders
    python3 tools/upload_pan.py --files a.exe b.dmg  # upload specific local files (auto-grouped by version)
    python3 tools/upload_pan.py --list               # list remote root and version folders
    python3 tools/upload_pan.py --dry-run            # preview actions without transferring
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "neos75screen" / "pan_upload.json"
DEFAULT_REPO = "Tsukumi233/aula-neos75-screen"
INSTALLER_EXTS = (".exe", ".dmg")
INSTALLER_VER_RE = re.compile(
    r"^Neos75Screen(?:-Setup)?-"
    r"(\d+\.\d+\.\d+(?:-(?!(?:x64|arm64|amd64|aarch64|universal)(?:\.|$))[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?)"
    r"(?:-(?:x64|arm64|amd64|aarch64|universal))?\.(?:exe|dmg|zip|blockmap)$",
    re.IGNORECASE,
)
_PRINT_LOCK = threading.Lock()

REMOTE_HELPER_PY = r"""
import json, re, subprocess, sys, urllib.parse, urllib.request

mode = sys.argv[1]
base_url = sys.argv[2].rstrip("/")
admin_file = sys.argv[3]

txt = open(admin_file, "r", encoding="utf-8", errors="ignore").read()
user, pwd = "admin", None
for line in txt.splitlines():
    s = line.strip()
    if not s:
        continue
    m_u = re.match(r"^(?:user(?:name)?|账号)\s*[:=：]\s*(\S+)", s, re.I)
    m_p = re.match(r"^(?:pass(?:word)?|密码)\s*[:=：]\s*(\S+)", s, re.I)
    if m_u:
        user = m_u.group(1)
    elif m_p:
        pwd = m_p.group(1)
if not pwd:
    lines = [l.strip() for l in txt.splitlines() if l.strip()]
    if len(lines) == 1:
        pwd = lines[0]
    elif len(lines) >= 2:
        user, pwd = lines[0].split()[-1], lines[1].split()[-1]

login_req = urllib.request.Request(
    f"{base_url}/api/auth/login",
    data=json.dumps({"username": user, "password": pwd}).encode(),
    headers={"Content-Type": "application/json"},
)
login_res = json.loads(urllib.request.urlopen(login_req, timeout=15).read().decode())
if login_res.get("code") != 200:
    sys.stderr.write(f"OpenList login failed: code={login_res.get('code')} msg={login_res.get('message')}\n")
    sys.exit(2)
token = login_res["data"]["token"]

def api_post(endpoint, payload, timeout=30):
    req = urllib.request.Request(
        f"{base_url}{endpoint}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": token},
    )
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8"))

if mode == "list":
    dest_dir = sys.argv[4]
    allow_missing = len(sys.argv) > 5 and sys.argv[5] == "1"
    res = api_post("/api/fs/list", {"path": dest_dir, "refresh": True})
    if res.get("code") != 200:
        msg = str(res.get("message") or "")
        if allow_missing and ("not found" in msg.lower() or "no such" in msg.lower() or res.get("code") == 500):
            print(json.dumps({"exists": False, "items": []}, ensure_ascii=False))
            sys.exit(0)
        sys.stderr.write(f"OpenList list failed: code={res.get('code')} msg={msg}\n")
        sys.exit(3)
    items = [
        {"name": x["name"], "size": int(x.get("size") or 0), "is_dir": bool(x.get("is_dir"))}
        for x in (res.get("data", {}).get("content") or [])
    ]
    print(json.dumps({"exists": True, "items": items}, ensure_ascii=False))
elif mode == "mkdir":
    target_dir = sys.argv[4]
    res = api_post("/api/fs/mkdir", {"path": target_dir})
    msg = str(res.get("message") or "")
    if res.get("code") != 200 and "exist" not in msg.lower():
        sys.stderr.write(f"OpenList mkdir failed: code={res.get('code')} msg={msg}\n")
        sys.exit(5)
    print(json.dumps(res, ensure_ascii=False))
elif mode == "move":
    src_dir = sys.argv[4]
    dst_dir = sys.argv[5]
    names = json.loads(sys.argv[6])
    res = api_post("/api/fs/move", {"src_dir": src_dir, "dst_dir": dst_dir, "names": names}, timeout=60)
    if res.get("code") != 200:
        sys.stderr.write(f"OpenList move failed: code={res.get('code')} msg={res.get('message')}\n")
        sys.exit(6)
    print(json.dumps(res, ensure_ascii=False))
elif mode == "remove":
    remote_dir = sys.argv[4]
    names = json.loads(sys.argv[5])
    res = api_post("/api/fs/remove", {"dir": remote_dir, "names": names}, timeout=60)
    if res.get("code") != 200:
        sys.stderr.write(f"OpenList remove failed: code={res.get('code')} msg={res.get('message')}\n")
        sys.exit(7)
    print(json.dumps(res, ensure_ascii=False))
elif mode == "put":
    remote_path = sys.argv[4]
    size = sys.argv[5]
    encoded = urllib.parse.quote(remote_path)
    p = subprocess.run(
        [
            "curl", "-sS", "-X", "PUT", f"{base_url}/api/fs/put",
            "-H", f"Authorization: {token}",
            "-H", f"File-Path: {encoded}",
            "-H", "Content-Type: application/octet-stream",
            "-H", f"Content-Length: {size}",
            "-H", "As-Task: false",
            "-T", "-",
        ],
        stdin=sys.stdin.buffer,
        capture_output=True,
    )
    if p.returncode != 0:
        sys.stderr.write(p.stderr.decode("utf-8", "ignore")[:500] + "\n")
        sys.exit(p.returncode)
    out = p.stdout.decode("utf-8", "ignore").strip()
    print(out)
    try:
        data = json.loads(out)
        if data.get("code") != 200:
            sys.exit(4)
    except Exception:
        sys.exit(4)
else:
    sys.stderr.write(f"Unknown mode: {mode}\n")
    sys.exit(1)
"""


def _log(msg: str) -> None:
    with _PRINT_LOCK:
        print(msg, flush=True)


def extract_installer_version(filename: str) -> str | None:
    """Extract normalized version (without leading `v`) from a Neos75 installer filename."""
    m = INSTALLER_VER_RE.match(filename.strip())
    return m.group(1) if m else None


def normalize_version_folder(version_or_tag: str) -> str:
    cleaned = version_or_tag.strip().strip("/")
    if not cleaned:
        raise ValueError("empty version folder name")
    return cleaned if cleaned.startswith(("v", "V")) else f"v{cleaned}"


def resolve_target_dir(
    root_dest: str,
    *,
    tag: str | None = None,
    subdir: str | None = None,
    flat: bool = False,
    filenames: list[str] | None = None,
) -> str:
    """Resolve the remote OpenList target directory (defaulting to `<root_dest>/vX.Y.Z`)."""
    base = root_dest.rstrip("/")
    if flat:
        return base
    if subdir is not None:
        cleaned = subdir.strip("/")
        return f"{base}/{cleaned}" if cleaned else base
    if tag:
        return f"{base}/{normalize_version_folder(tag)}"
    if filenames:
        versions = {v for name in filenames if (v := extract_installer_version(name))}
        if len(versions) == 1:
            return f"{base}/{normalize_version_folder(next(iter(versions)))}"
    return base


def plan_root_organization(entries: list[dict]) -> dict[str, list[str]]:
    """Group loose root installer files into `vX.Y.Z` target folders."""
    groups: dict[str, list[str]] = {}
    for item in entries:
        if item.get("is_dir"):
            continue
        name = str(item.get("name") or "")
        ver = extract_installer_version(name)
        if not ver:
            continue
        folder = normalize_version_folder(ver)
        groups.setdefault(folder, []).append(name)
    for names in groups.values():
        names.sort()
    return dict(sorted(groups.items()))


def load_config(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {k: str(v) for k, v in raw.items() if v is not None} if isinstance(raw, dict) else {}
    except Exception as exc:
        raise SystemExit(f"Failed to read config {path}: {exc}") from exc


def resolve_settings(args: argparse.Namespace) -> dict[str, str]:
    cfg = load_config(Path(args.config).expanduser())
    ssh_host = args.ssh_host or os.environ.get("NEOS75_PAN_SSH_HOST") or cfg.get("ssh_host", "")
    dest_dir = args.dest or os.environ.get("NEOS75_PAN_DEST") or cfg.get("dest_dir", "")
    openlist_url = (
        args.openlist_url
        or os.environ.get("NEOS75_PAN_OPENLIST_URL")
        or cfg.get("openlist_url", "http://127.0.0.1:5244")
    )
    admin_file = (
        args.admin_file
        or os.environ.get("NEOS75_PAN_ADMIN_FILE")
        or cfg.get("admin_file", "/root/openlist-admin.txt")
    )
    repo = args.repo or os.environ.get("NEOS75_GITHUB_REPO") or cfg.get("repo", DEFAULT_REPO)
    if not ssh_host or not dest_dir:
        raise SystemExit(
            f"Missing ssh_host or dest_dir. Pass --ssh-host / --dest, set NEOS75_PAN_* env vars, "
            f"or create {DEFAULT_CONFIG_PATH}."
        )
    return {
        "ssh_host": ssh_host,
        "dest_dir": dest_dir.rstrip("/"),
        "openlist_url": openlist_url.rstrip("/"),
        "admin_file": admin_file,
        "repo": repo,
    }


def _remote_cmd(args: list[str]) -> str:
    quoted = " ".join(shlex.quote(a) for a in args)
    return f"python3 -c {shlex.quote(REMOTE_HELPER_PY)} {quoted}"


def list_remote_entries(settings: dict[str, str], remote_dir: str | None = None, *, allow_missing: bool = False) -> tuple[bool, list[dict]]:
    target = (remote_dir or settings["dest_dir"]).rstrip("/")
    cmd = [
        "ssh",
        settings["ssh_host"],
        _remote_cmd(["list", settings["openlist_url"], settings["admin_file"], target, "1" if allow_missing else "0"]),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Remote list failed for {target} ({proc.returncode}): {proc.stderr.strip()}")
    payload = json.loads(proc.stdout)
    return bool(payload.get("exists")), list(payload.get("items") or [])


def list_remote(settings: dict[str, str], remote_dir: str | None = None, *, allow_missing: bool = False) -> dict[str, int]:
    _, items = list_remote_entries(settings, remote_dir, allow_missing=allow_missing)
    return {item["name"]: int(item["size"]) for item in items if not item.get("is_dir")}


def ensure_remote_dir(settings: dict[str, str], remote_dir: str) -> None:
    target = remote_dir.rstrip("/")
    exists, _ = list_remote_entries(settings, target, allow_missing=True)
    if exists:
        return
    cmd = [
        "ssh",
        settings["ssh_host"],
        _remote_cmd(["mkdir", settings["openlist_url"], settings["admin_file"], target]),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Remote mkdir failed for {target} ({proc.returncode}): {proc.stderr.strip()}")
    _log(f"Created remote folder: {target}")


def move_remote_files(settings: dict[str, str], src_dir: str, dst_dir: str, names: list[str]) -> None:
    cmd = [
        "ssh",
        settings["ssh_host"],
        _remote_cmd(["move", settings["openlist_url"], settings["admin_file"], src_dir.rstrip("/"), dst_dir.rstrip("/"), json.dumps(names, ensure_ascii=False)]),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Remote move failed ({proc.returncode}): {proc.stderr.strip()}")


def remove_remote_files(settings: dict[str, str], remote_dir: str, names: list[str]) -> None:
    cmd = [
        "ssh",
        settings["ssh_host"],
        _remote_cmd(["remove", settings["openlist_url"], settings["admin_file"], remote_dir.rstrip("/"), json.dumps(names, ensure_ascii=False)]),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Remote remove failed ({proc.returncode}): {proc.stderr.strip()}")


def stream_upload(settings: dict[str, str], local_file: Path, target_dir: str, remote_name: str | None = None) -> None:
    name = remote_name or local_file.name
    size = local_file.stat().st_size
    remote_path = f"{target_dir.rstrip('/')}/{name}"
    cmd = [
        "ssh",
        settings["ssh_host"],
        _remote_cmd(["put", settings["openlist_url"], settings["admin_file"], remote_path, str(size)]),
    ]
    _log(f"Uploading {name} ({size / (1024 * 1024):.1f} MiB) -> {settings['ssh_host']}:{remote_path} ...")
    with local_file.open("rb") as fh:
        proc = subprocess.run(cmd, stdin=fh, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise SystemExit(f"Upload failed for {name} (exit {proc.returncode}): {detail}")
    _log(f"  OK: {name}")


def fetch_release(repo: str, tag: str | None) -> dict:
    if tag and tag != "latest":
        url = f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}"
    else:
        url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {"User-Agent": "Neos75Screen-PanUpload/1.0", "Accept": "application/vnd.github+json"}
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def local_dist_candidates(version: str | None = None, extra_dirs: list[Path] | None = None) -> dict[str, Path]:
    dirs: list[Path] = [ROOT / "app" / "dist"]
    if extra_dirs:
        dirs.extend(extra_dirs)
    want_ver = version.lstrip("vV") if version else None
    found: dict[str, Path] = {}
    for directory in dirs:
        if not directory.is_dir():
            continue
        for p in sorted(directory.iterdir()):
            if not p.is_file() or p.suffix.lower() not in INSTALLER_EXTS:
                continue
            if want_ver:
                file_ver = extract_installer_version(p.name)
                if file_ver != want_ver:
                    continue
            found.setdefault(p.name, p)
    return found


def download_asset(url: str, dest: Path, expected_size: int | None) -> None:
    _log(f"Downloading {dest.name} from GitHub Releases ...")
    proc = subprocess.run(["curl", "-fL", "--max-time", "600", url, "-o", str(dest)], check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Failed to download {url} (curl exit {proc.returncode})")
    actual = dest.stat().st_size
    if expected_size and actual != expected_size:
        raise SystemExit(f"Size mismatch for {dest.name}: expected {expected_size}, got {actual}")


def print_remote_tree(settings: dict[str, str], target_dir: str | None = None) -> None:
    root_dir = (target_dir or settings["dest_dir"]).rstrip("/")
    exists, items = list_remote_entries(settings, root_dir, allow_missing=True)
    if not exists:
        print(f"Remote folder {root_dir} does not exist.")
        return
    dirs = sorted((x for x in items if x.get("is_dir")), key=lambda x: x["name"])
    files = sorted((x for x in items if not x.get("is_dir")), key=lambda x: x["name"])
    print(f"Remote folder {root_dir} ({len(dirs)} folders, {len(files)} root files):")
    for f in files:
        size = int(f["size"])
        print(f"  - {f['name']} ({size / (1024 * 1024):.1f} MiB, {size} bytes)")
    for d in dirs:
        sub_path = f"{root_dir}/{d['name']}"
        _, sub_items = list_remote_entries(settings, sub_path, allow_missing=True)
        sub_files = sorted((x for x in sub_items if not x.get("is_dir")), key=lambda x: x["name"])
        print(f"  [{d['name']}/] ({len(sub_files)} files):")
        for f in sub_files:
            size = int(f["size"])
            print(f"    - {f['name']} ({size / (1024 * 1024):.1f} MiB, {size} bytes)")


def organize_root(settings: dict[str, str], *, dry_run: bool = False) -> int:
    root_dir = settings["dest_dir"]
    _, items = list_remote_entries(settings, root_dir)
    groups = plan_root_organization(items)
    if not groups:
        print(f"No loose versioned installers found in {root_dir}.")
        return 0
    for folder, names in groups.items():
        dst_dir = f"{root_dir}/{folder}"
        if dry_run:
            print(f"[dry-run] WOULD MOVE {len(names)} file(s) -> {dst_dir}/: {', '.join(names)}")
            continue
        ensure_remote_dir(settings, dst_dir)
        move_remote_files(settings, root_dir, dst_dir, names)
        print(f"Moved {len(names)} file(s) -> {dst_dir}/: {', '.join(names)}")
    return sum(len(names) for names in groups.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Upload Neos75 release installers to OpenList / Baidu Netdisk.")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to local JSON config.")
    parser.add_argument("--ssh-host", help="SSH host alias running OpenList.")
    parser.add_argument("--dest", help="Remote OpenList root directory path.")
    parser.add_argument("--subdir", help="Override target subfolder inside --dest (default: vX.Y.Z).")
    parser.add_argument("--flat", action="store_true", help="Upload directly into --dest without a version subfolder.")
    parser.add_argument("--openlist-url", help="Remote loopback OpenList URL.")
    parser.add_argument("--admin-file", help="Remote OpenList admin credentials file.")
    parser.add_argument("--repo", help="GitHub repository slug (owner/repo).")
    parser.add_argument("--tag", help="GitHub Release tag to sync (default: latest).")
    parser.add_argument("--files", nargs="+", help="Upload specific local files instead of auto-discovering.")
    parser.add_argument("--from-dir", action="append", default=[], help="Extra local folder(s) to look up installers before downloading from GitHub.")
    parser.add_argument("--local-only", action="store_true", help="Only upload installers found in app/dist/ (and --from-dir).")
    parser.add_argument("--organize-root", action="store_true", help="Move loose versioned files in root --dest into per-version folders.")
    parser.add_argument("--list", action="store_true", help="List remote root and version folders and exit.")
    parser.add_argument("--jobs", type=int, default=2, help="Concurrent upload streams (default: 2).")
    parser.add_argument("--force", action="store_true", help="Re-upload even if remote file exists with same size.")
    parser.add_argument("--dry-run", action="store_true", help="Show planned actions without transferring.")
    args = parser.parse_args(argv)

    settings = resolve_settings(args)

    if args.list:
        print_remote_tree(settings)
        return 0

    if args.organize_root:
        organize_root(settings, dry_run=args.dry_run)
        if not args.tag and not args.files and not args.local_only:
            if not args.dry_run:
                print_remote_tree(settings)
            return 0

    extra_dirs = [Path(d).expanduser().resolve() for d in args.from_dir]

    # Collect (name, local_path_or_none, remote_url_or_none, expected_size)
    plan: list[tuple[str, Path | None, str | None, int | None]] = []
    release_tag: str | None = None

    if args.files:
        for raw in args.files:
            p = Path(raw).expanduser().resolve()
            if not p.is_file():
                raise SystemExit(f"File not found: {p}")
            plan.append((p.name, p, None, p.stat().st_size))
    elif args.local_only:
        pkg_ver = json.loads((ROOT / "app" / "package.json").read_text(encoding="utf-8")).get("version")
        release_tag = normalize_version_folder(str(pkg_ver))
        for name, p in local_dist_candidates(pkg_ver, extra_dirs).items():
            plan.append((name, p, None, p.stat().st_size))
        if not plan:
            raise SystemExit(f"No .exe/.dmg installers for v{pkg_ver} found in app/dist/.")
    else:
        rel = fetch_release(settings["repo"], args.tag)
        release_tag = str(rel.get("tag_name") or "").strip()
        ver = release_tag.lstrip("vV")
        print(f"Target GitHub Release: {release_tag}")
        local_map = local_dist_candidates(ver, extra_dirs)
        seen: set[str] = set()
        for asset in rel.get("assets") or []:
            name = str(asset.get("name") or "")
            if not name.lower().endswith(INSTALLER_EXTS):
                continue
            seen.add(name)
            expected_size = int(asset.get("size") or 0) or None
            local_match = local_map.get(name)
            if local_match and (not expected_size or local_match.stat().st_size == expected_size):
                plan.append((name, local_match, None, expected_size))
            else:
                plan.append((name, None, str(asset.get("browser_download_url") or ""), expected_size))
        # Also include any locally built installer for the same version not yet on GitHub
        for name, p in local_map.items():
            if name not in seen:
                plan.append((name, p, None, p.stat().st_size))

    if not plan:
        print("No installers to upload.")
        return 0

    target_dir = resolve_target_dir(
        settings["dest_dir"],
        tag=release_tag,
        subdir=args.subdir,
        flat=args.flat,
        filenames=[item[0] for item in plan],
    )
    print(f"Target remote folder: {target_dir}")

    existing = list_remote(settings, target_dir, allow_missing=True)

    pending: list[tuple[str, Path | None, str | None, int | None]] = []
    for name, local_path, url, expected_size in plan:
        remote_size = existing.get(name)
        if not args.force and remote_size is not None and (expected_size is None or remote_size == expected_size):
            print(f"SKIP {name} (already uploaded, {remote_size} bytes)")
            continue
        source = str(local_path) if local_path else url
        if args.dry_run:
            print(f"[dry-run] WOULD UPLOAD {name} -> {target_dir}/{name} (from {source})")
            continue
        pending.append((name, local_path, url, expected_size))

    if args.dry_run:
        return 0

    if not pending:
        print("Everything is already up to date.")
        return 0

    ensure_remote_dir(settings, target_dir)

    workers = max(1, min(args.jobs, len(pending)))
    with tempfile.TemporaryDirectory(prefix="neos75-pan-") as tmpdir:
        tmp_path = Path(tmpdir)

        def _transfer_one(item: tuple[str, Path | None, str | None, int | None]) -> str:
            name, local_path, url, expected_size = item
            if local_path is None:
                assert url
                local_path = tmp_path / name
                download_asset(url, local_path, expected_size)
            stream_upload(settings, local_path, target_dir, name)
            return name

        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(_transfer_one, pending))
        else:
            for item in pending:
                _transfer_one(item)

    print(f"\nDone ({len(pending)} uploaded).")
    print_remote_tree(settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
