#!/usr/bin/env python3
"""Upload release installers to an OpenList-mounted cloud drive (e.g. Baidu Netdisk) over SSH.

Streams files directly over SSH stdin to the remote host's loopback OpenList `/api/fs/put`
endpoint so no temporary archive is written to the VPS disk.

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
    python3 tools/upload_pan.py                     # sync latest GitHub Release + local app/dist
    python3 tools/upload_pan.py --tag v1.8.0        # sync a specific GitHub Release tag
    python3 tools/upload_pan.py --files a.exe b.dmg # upload specific local files
    python3 tools/upload_pan.py --list              # list remote folder contents
    python3 tools/upload_pan.py --dry-run           # preview uploads without transferring
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "neos75screen" / "pan_upload.json"
DEFAULT_REPO = "Tsukumi233/aula-neos75-screen"
INSTALLER_EXTS = (".exe", ".dmg")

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

if mode == "list":
    dest_dir = sys.argv[4]
    req = urllib.request.Request(
        f"{base_url}/api/fs/list",
        data=json.dumps({"path": dest_dir, "refresh": True}).encode(),
        headers={"Content-Type": "application/json", "Authorization": token},
    )
    res = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
    if res.get("code") != 200:
        sys.stderr.write(f"OpenList list failed: code={res.get('code')} msg={res.get('message')}\n")
        sys.exit(3)
    items = [
        {"name": x["name"], "size": int(x.get("size") or 0), "is_dir": bool(x.get("is_dir"))}
        for x in (res.get("data", {}).get("content") or [])
    ]
    print(json.dumps(items, ensure_ascii=False))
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


def list_remote(settings: dict[str, str]) -> dict[str, int]:
    cmd = [
        "ssh",
        settings["ssh_host"],
        _remote_cmd(["list", settings["openlist_url"], settings["admin_file"], settings["dest_dir"]]),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Remote list failed ({proc.returncode}): {proc.stderr.strip()}")
    items = json.loads(proc.stdout)
    return {item["name"]: item["size"] for item in items if not item["is_dir"]}


def stream_upload(settings: dict[str, str], local_file: Path, remote_name: str | None = None) -> None:
    name = remote_name or local_file.name
    size = local_file.stat().st_size
    remote_path = f"{settings['dest_dir']}/{name}"
    cmd = [
        "ssh",
        settings["ssh_host"],
        _remote_cmd(["put", settings["openlist_url"], settings["admin_file"], remote_path, str(size)]),
    ]
    print(f"Uploading {name} ({size / (1024 * 1024):.1f} MB) -> {settings['ssh_host']}:{remote_path} ...")
    with local_file.open("rb") as fh:
        proc = subprocess.run(cmd, stdin=fh, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise SystemExit(f"Upload failed for {name} (exit {proc.returncode}): {detail}")
    print(f"  OK: {name}")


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


def local_dist_candidates(version: str | None = None) -> dict[str, Path]:
    dist = ROOT / "app" / "dist"
    if not dist.is_dir():
        return {}
    found: dict[str, Path] = {}
    for p in sorted(dist.iterdir()):
        if not p.is_file() or p.suffix.lower() not in INSTALLER_EXTS:
            continue
        if version and version not in p.name:
            continue
        found[p.name] = p
    return found


def download_asset(url: str, dest: Path, expected_size: int | None) -> None:
    print(f"Downloading {dest.name} from GitHub Releases ...")
    proc = subprocess.run(["curl", "-fL", "--max-time", "300", url, "-o", str(dest)], check=False)
    if proc.returncode != 0:
        raise SystemExit(f"Failed to download {url} (curl exit {proc.returncode})")
    actual = dest.stat().st_size
    if expected_size and actual != expected_size:
        raise SystemExit(f"Size mismatch for {dest.name}: expected {expected_size}, got {actual}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Upload Neos75 release installers to OpenList / Baidu Netdisk.")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to local JSON config.")
    parser.add_argument("--ssh-host", help="SSH host alias running OpenList.")
    parser.add_argument("--dest", help="Remote OpenList directory path.")
    parser.add_argument("--openlist-url", help="Remote loopback OpenList URL.")
    parser.add_argument("--admin-file", help="Remote OpenList admin credentials file.")
    parser.add_argument("--repo", help="GitHub repository slug (owner/repo).")
    parser.add_argument("--tag", help="GitHub Release tag to sync (default: latest).")
    parser.add_argument("--files", nargs="+", help="Upload specific local files instead of auto-discovering.")
    parser.add_argument("--local-only", action="store_true", help="Only upload installers found in app/dist/.")
    parser.add_argument("--list", action="store_true", help="List files currently in the remote folder and exit.")
    parser.add_argument("--force", action="store_true", help="Re-upload even if remote file exists with same size.")
    parser.add_argument("--dry-run", action="store_true", help="Show planned uploads without uploading.")
    args = parser.parse_args(argv)

    settings = resolve_settings(args)
    existing = list_remote(settings)

    if args.list:
        print(f"Remote folder {settings['dest_dir']} ({len(existing)} files):")
        for name, size in sorted(existing.items()):
            print(f"  - {name} ({size / (1024 * 1024):.1f} MB, {size} bytes)")
        return 0

    # Collect (name, local_path_or_none, remote_url_or_none, expected_size)
    plan: list[tuple[str, Path | None, str | None, int | None]] = []

    if args.files:
        for raw in args.files:
            p = Path(raw).expanduser().resolve()
            if not p.is_file():
                raise SystemExit(f"File not found: {p}")
            plan.append((p.name, p, None, p.stat().st_size))
    elif args.local_only:
        pkg_ver = json.loads((ROOT / "app" / "package.json").read_text(encoding="utf-8")).get("version")
        for name, p in local_dist_candidates(pkg_ver).items():
            plan.append((name, p, None, p.stat().st_size))
        if not plan:
            raise SystemExit(f"No .exe/.dmg installers for v{pkg_ver} found in app/dist/.")
    else:
        rel = fetch_release(settings["repo"], args.tag)
        tag = str(rel.get("tag_name") or "").strip()
        ver = tag.lstrip("vV")
        print(f"Target GitHub Release: {tag}")
        local_map = local_dist_candidates(ver)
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
        # Also include any locally built installer for the same version not yet on GitHub (e.g. macOS DMG)
        for name, p in local_map.items():
            if name not in seen:
                plan.append((name, p, None, p.stat().st_size))

    if not plan:
        print("No installers to upload.")
        return 0

    uploaded = 0
    with tempfile.TemporaryDirectory(prefix="neos75-pan-") as tmpdir:
        for name, local_path, url, expected_size in plan:
            remote_size = existing.get(name)
            if not args.force and remote_size is not None and (expected_size is None or remote_size == expected_size):
                print(f"SKIP {name} (already uploaded, {remote_size} bytes)")
                continue
            source = str(local_path) if local_path else url
            if args.dry_run:
                print(f"[dry-run] WOULD UPLOAD {name} from {source}")
                continue
            if local_path is None:
                assert url
                local_path = Path(tmpdir) / name
                download_asset(url, local_path, expected_size)
            stream_upload(settings, local_path, name)
            uploaded += 1

    if not args.dry_run and uploaded:
        final = list_remote(settings)
        print(f"Done ({uploaded} uploaded). Remote folder now has {len(final)} files:")
        for name, size in sorted(final.items()):
            print(f"  - {name} ({size / (1024 * 1024):.1f} MB)")
    elif not args.dry_run:
        print("Everything is already up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
