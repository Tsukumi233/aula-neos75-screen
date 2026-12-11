#!/usr/bin/env python3
"""Symmetric multi-machine CI worker dispatcher for AULA Neos75 Screen.

Treats every configured machine (including the local Mac or Windows workstation) as a peer
worker with uniform capabilities and transport (`local` or `ssh`, with `auto` self-detection).

Personal worker inventory lives outside the repository (never committed) at:
    ~/.config/neos75screen/ci_workers.json   (mode 0600 on POSIX)

See `tools/ci_workers.example.json` for a sanitized template.

Usage:
    python tools/ci_workers.py status --json
    python tools/ci_workers.py run ci                        # parallel across all default workers
    python tools/ci_workers.py run ci --local                # local worker only
    python tools/ci_workers.py run nsis-smoke                # auto-routed to workers with nsis-smoke
    python tools/ci_workers.py run ci --worker win-x64       # specific worker
    python tools/ci_workers.py exec --worker win-x64 -- node -v
    python tools/ci_workers.py config --check
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "neos75screen" / "ci_workers.json"
CONFIG_ENV_VAR = "NEOS75_CI_WORKERS_CONFIG"
RESULT_MARKER = "NEOS75_WORKER_JSON:"

# Jobs whose results verify the current tree (run in isolated remote worktree by default).
VERIFY_JOBS = ("ci", "ci-fast", "typecheck", "sdk", "node", "nsis-smoke", "firmware")
# Jobs that write release artifacts into <repo_dir>/app/dist (require in-place repo execution).
BUILD_JOBS = (
    "build-mac",
    "build-mac-arm64",
    "build-mac-x64",
    "build-win",
    "build-win-x64",
    "build-win-arm64",
)
ALL_JOBS = (*VERIFY_JOBS, *BUILD_JOBS)
# Jobs that auto-route by matching capability across all configured workers when no filter is given.
CAPABILITY_ROUTED_JOBS = ("nsis-smoke", "firmware", *BUILD_JOBS)


def normalize_os(name: str) -> str:
    low = (name or "").strip().lower()
    if low in ("win", "win32", "windows"):
        return "windows"
    if low in ("mac", "macos", "darwin", "osx"):
        return "darwin"
    if low in ("linux", "linux2"):
        return "linux"
    return low


def normalize_arch(name: str) -> str:
    low = (name or "").strip().lower()
    if low in ("amd64", "x86_64", "x64"):
        return "x64"
    if low in ("aarch64", "arm64"):
        return "arm64"
    return low


def current_os() -> str:
    return normalize_os(sys.platform)


def current_arch() -> str:
    return normalize_arch(platform.machine())


@dataclass(frozen=True)
class WorkerSpec:
    name: str
    os: str
    arch: str
    transport: str  # "auto" | "local" | "ssh"
    repo_dir: str
    python: str
    capabilities: tuple[str, ...]
    ssh_host: str = ""
    firmware_python: str = ""
    ssh_options: tuple[str, ...] = ()

    def resolve_transport(self, *, local_root: Path = ROOT, host_os: str | None = None) -> str:
        if self.transport in ("local", "ssh"):
            return self.transport
        cur_os = normalize_os(host_os) if host_os else current_os()
        if self.os == cur_os:
            if not self.ssh_host:
                return "local"
            try:
                if Path(self.repo_dir).expanduser().resolve() == local_root.resolve():
                    return "local"
            except OSError:
                pass
        if self.ssh_host:
            return "ssh"
        return "local"


def _default_python_rel(worker_os: str) -> str:
    if worker_os == "windows":
        return r"sdk\.venv\Scripts\python.exe"
    return "sdk/.venv/bin/python"


def _detect_local_worker() -> WorkerSpec:
    os_name = current_os()
    arch_name = current_arch()
    py_rel = _default_python_rel(os_name)
    fw_rel = r"firmware\.venv\Scripts\python.exe" if os_name == "windows" else "firmware/.venv/bin/python"
    caps = ["ci", "ci-fast", "typecheck", "sdk", "node"]
    if os_name == "windows":
        if (ROOT / "app" / "node_modules" / ".bin" / "electron-builder.cmd").is_file():
            caps.extend(["nsis-smoke", "build-win", "build-win-x64", "build-win-arm64"])
    elif os_name == "darwin":
        if (ROOT / "app" / "node_modules" / ".bin" / "electron-builder").is_file():
            caps.extend(["build-mac", "build-mac-arm64", "build-mac-x64"])
    if (ROOT / fw_rel).is_file():
        caps.append("firmware")
    return WorkerSpec(
        name=f"{'mac' if os_name == 'darwin' else ('win' if os_name == 'windows' else os_name)}-{arch_name}",
        os=os_name,
        arch=arch_name,
        transport="local",
        repo_dir=str(ROOT),
        python=py_rel,
        firmware_python=fw_rel if (ROOT / fw_rel).is_file() else "",
        capabilities=tuple(caps),
    )


def resolve_config_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_val = os.environ.get(CONFIG_ENV_VAR, "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return DEFAULT_CONFIG_PATH


def load_inventory(
    config_path: Path | None = None,
    *,
    allow_fallback: bool = True,
) -> tuple[dict[str, WorkerSpec], list[str], Path | None]:
    path = config_path if config_path is not None else resolve_config_path()
    if not path.is_file():
        if not allow_fallback:
            raise FileNotFoundError(
                f"CI worker config not found: {path}. Copy tools/ci_workers.example.json to {path}."
            )
        local = _detect_local_worker()
        return {local.name: local}, [local.name], None

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc

    if not isinstance(raw, dict) or not isinstance(raw.get("workers"), dict):
        raise ValueError(f"{path} must be a JSON object with a 'workers' mapping")

    workers: dict[str, WorkerSpec] = {}
    for name, entry in raw["workers"].items():
        if not isinstance(entry, dict):
            raise ValueError(f"Worker {name!r} in {path} must be an object")
        w_os = normalize_os(str(entry.get("os", "")))
        w_arch = normalize_arch(str(entry.get("arch", "")))
        transport = str(entry.get("transport", "auto")).strip().lower()
        if w_os not in ("windows", "darwin", "linux"):
            raise ValueError(f"Worker {name!r} has unsupported os: {entry.get('os')!r}")
        if transport not in ("auto", "local", "ssh"):
            raise ValueError(f"Worker {name!r} has unsupported transport: {transport!r}")
        repo_dir = str(entry.get("repo_dir", "")).strip()
        if not repo_dir:
            raise ValueError(f"Worker {name!r} is missing required field 'repo_dir'")
        ssh_host = str(entry.get("ssh_host", "")).strip()
        if transport == "ssh" and not ssh_host:
            raise ValueError(f"Worker {name!r} uses transport='ssh' without 'ssh_host'")
        py = str(entry.get("python", "")).strip() or _default_python_rel(w_os)
        fw_py = str(entry.get("firmware_python", "")).strip()
        caps_raw = entry.get("capabilities")
        if not isinstance(caps_raw, list) or not all(isinstance(c, str) for c in caps_raw):
            raise ValueError(f"Worker {name!r} must specify 'capabilities' as a list of strings")
        ssh_opts_raw = entry.get("ssh_options", [])
        if not isinstance(ssh_opts_raw, list) or not all(isinstance(o, str) for o in ssh_opts_raw):
            raise ValueError(f"Worker {name!r} 'ssh_options' must be a list of strings")
        workers[str(name)] = WorkerSpec(
            name=str(name),
            os=w_os,
            arch=w_arch or "x64",
            transport=transport,
            repo_dir=repo_dir,
            python=py,
            firmware_python=fw_py,
            capabilities=tuple(caps_raw),
            ssh_host=ssh_host,
            ssh_options=tuple(ssh_opts_raw),
        )

    if not workers:
        raise ValueError(f"{path} defines no workers")

    defaults_raw = raw.get("default_workers")
    if defaults_raw is None:
        defaults = list(workers.keys())
    else:
        if not isinstance(defaults_raw, list) or not all(isinstance(x, str) for x in defaults_raw):
            raise ValueError(f"{path}: 'default_workers' must be a list of worker names")
        unknown = [x for x in defaults_raw if x not in workers]
        if unknown:
            raise ValueError(f"{path}: 'default_workers' references unknown worker(s): {unknown}")
        defaults = list(defaults_raw)

    return workers, defaults, path


def select_workers(
    workers: dict[str, WorkerSpec],
    defaults: list[str],
    *,
    names: list[str] | None = None,
    os_filter: str | None = None,
    cap_filter: str | None = None,
    local_only: bool = False,
    all_workers: bool = False,
    job: str | None = None,
    local_root: Path = ROOT,
    host_os: str | None = None,
) -> list[WorkerSpec]:
    if names:
        unknown = [n for n in names if n not in workers]
        if unknown:
            raise ValueError(f"Unknown worker(s): {', '.join(unknown)} (configured: {', '.join(workers)})")
        pool = [workers[n] for n in names]
    elif all_workers or os_filter or cap_filter or local_only or (job in CAPABILITY_ROUTED_JOBS):
        pool = list(workers.values())
    else:
        pool = [workers[n] for n in defaults if n in workers]

    if local_only:
        pool = [w for w in pool if w.resolve_transport(local_root=local_root, host_os=host_os) == "local"]
    if os_filter:
        norm = normalize_os(os_filter)
        pool = [w for w in pool if w.os == norm]
    if cap_filter:
        pool = [w for w in pool if cap_filter in w.capabilities]
    if job and job in ALL_JOBS and not names:
        pool = [w for w in pool if job in w.capabilities]

    # Deduplicate preserving order
    seen: set[str] = set()
    selected: list[WorkerSpec] = []
    for w in pool:
        if w.name not in seen:
            seen.add(w.name)
            selected.append(w)
    return selected


# ---------------------------------------------------------------------------
# Remote + local uniform task runner script (executed on each target worker)
# ---------------------------------------------------------------------------

WORKER_AGENT_SCRIPT = r'''
import base64
import io
import json
import os
import pathlib
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

MARKER = "NEOS75_WORKER_JSON:"


def emit(obj):
    sys.stdout.write("\n" + MARKER + json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def norm_os():
    p = sys.platform.lower()
    if p.startswith("win"):
        return "windows"
    if p == "darwin":
        return "darwin"
    return "linux"


def norm_arch():
    m = platform.machine().lower()
    if m in ("amd64", "x86_64", "x64"):
        return "x64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    return m


def git_out(repo, *args):
    r = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def resolve_python(repo, py_spec):
    p = pathlib.Path(py_spec)
    if p.is_absolute():
        return p
    return repo / p


def handle_probe(payload):
    repo = pathlib.Path(payload["repo_dir"]).expanduser()
    py_path = resolve_python(repo, payload["python"])
    fw_spec = payload.get("firmware_python") or ""
    fw_path = resolve_python(repo, fw_spec) if fw_spec else None
    repo_ok = repo.is_dir() and (repo / ".git").exists()
    head = ""
    branch = ""
    dirty = False
    if repo_ok:
        rc, head, _ = git_out(repo, "rev-parse", "HEAD")
        if rc != 0:
            head = ""
        _, branch, _ = git_out(repo, "rev-parse", "--abbrev-ref", "HEAD")
        _, st, _ = git_out(repo, "status", "--porcelain")
        dirty = bool(st)
    eb_name = "electron-builder.cmd" if norm_os() == "windows" else "electron-builder"
    emit({
        "ok": True,
        "online": True,
        "hostname": platform.node(),
        "os": norm_os(),
        "arch": norm_arch(),
        "repo_dir": str(repo),
        "repo_exists": repo_ok,
        "git_head": head,
        "git_branch": branch,
        "git_dirty": dirty,
        "python_exists": py_path.is_file(),
        "firmware_python_exists": bool(fw_path and fw_path.is_file()),
        "node_available": bool(shutil.which("node")),
        "electron_builder_exists": (repo / "app" / "node_modules" / ".bin" / eb_name).is_file(),
    })


def link_dir(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        return False
    if norm_os() == "windows":
        r = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if r.returncode != 0:
            raise RuntimeError(f"mklink /J failed ({dst} -> {src}): {r.stderr or r.stdout}")
        return True
    os.symlink(str(src), str(dst), target_is_directory=True)
    return True


def unlink_dir_link(dst):
    if not (dst.exists() or dst.is_symlink()):
        return
    if norm_os() == "windows":
        # rmdir removes a Windows directory junction without descending into its target.
        os.rmdir(str(dst))
    else:
        dst.unlink()


def run_cmd_capture(cmd, *, cwd, env):
    r = subprocess.run(
        cmd,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return r.returncode, r.stdout, r.stderr


def run_nsis_smoke(work_dir, repo_dir, py_exe, env):
    logs = []
    if norm_os() != "windows":
        return 2, "", "nsis-smoke is only supported on Windows workers"

    nsh_path = work_dir / "app" / "installer.nsh"
    raw_nsh = nsh_path.read_bytes()
    lf_count = raw_nsh.count(b"\n")
    crlf_count = raw_nsh.count(b"\r\n")
    if lf_count != crlf_count:
        return 1, "", f"app/installer.nsh must use CRLF line endings (lf={lf_count}, crlf={crlf_count})"

    nsh_text = raw_nsh.decode("utf-8")
    ps_cmds = []
    for line in nsh_text.splitlines():
        if "nsExec::Exec" in line and "-Command" in line:
            m = re.search(r'-Command "([^"]+)"', line)
            if not m:
                return 1, "", f"Malformed nsExec::Exec -Command line: {line}"
            ps_cmds.append(m.group(1).replace("$$", "$"))
    if len(ps_cmds) != 3:
        return 1, "", f"Expected 3 PowerShell hooks in installer.nsh, found {len(ps_cmds)}"

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="neos75-nsis-smoke-"))
    try:
        for i, cmd in enumerate(ps_cmds):
            f = tmp / f"hook_{i}.ps1"
            f.write_text(cmd, encoding="utf-8")
            rc, out, err = run_cmd_capture(
                [
                    "powershell", "-NoProfile", "-Command",
                    f"$t=$null;$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('{f}',[ref]$t,[ref]$e);if($e.Count){{Write-Error ($e|Out-String);exit 1}}",
                ],
                cwd=work_dir,
                env=env,
            )
            if rc != 0:
                return rc, out, f"PowerShell 5.1 syntax check failed for hook {i}:\n{err}"
        logs.append("1. installer.nsh CRLF & PowerShell 5.1 syntax (3 hooks): PASS")

        pids_before_rc, pids_before, _ = run_cmd_capture(
            [
                "powershell", "-NoProfile", "-Command",
                "(Get-Process -Name Neos75Screen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id | Sort-Object) -join ','",
            ],
            cwd=work_dir,
            env=env,
        )
        pids_before = pids_before.strip() if pids_before_rc == 0 else ""

        app_dir = work_dir / "app"
        pkg = json.loads((app_dir / "package.json").read_text(encoding="utf-8"))
        version = str(pkg.get("version", ""))
        base = pkg["build"]
        eb = str(app_dir / "node_modules" / ".bin" / "electron-builder.cmd")
        if not pathlib.Path(eb).is_file():
            return 1, "\n".join(logs), f"electron-builder not found at {eb}"

        def build_one(arch):
            pre = tmp / f"pre-{arch}"
            (pre / "resources").mkdir(parents=True, exist_ok=True)
            (pre / "Neos75Screen.exe").write_bytes(b"MZ" + b"\x00" * 1024)
            out_dir = tmp / f"out-{arch}"
            cfg = json.loads(json.dumps(base))
            cfg["extends"] = None
            cfg["compression"] = "store"
            cfg["extraResources"] = []
            cfg["directories"]["output"] = str(out_dir)
            cfg["nsis"]["include"] = str(nsh_path)
            cfg["nsis"]["differentialPackage"] = False
            cfg_path = tmp / f"eb-{arch}.json"
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            rc, out, err = run_cmd_capture(
                [eb, "--win", "nsis", f"--{arch}", "--prepackaged", str(pre), "--publish", "never", "--config", str(cfg_path)],
                cwd=app_dir,
                env=env,
            )
            return arch, rc, out, err, out_dir

        with ThreadPoolExecutor(max_workers=2) as pool:
            build_results = list(pool.map(build_one, ["arm64", "x64"]))

        built = {}
        for arch, rc, out, err, out_dir in build_results:
            if rc != 0:
                return rc, "\n".join(logs) + "\n" + out, f"NSIS build ({arch}) failed:\n{err}"
            exes = list(out_dir.glob(f"Neos75Screen-Setup-*-{arch}.exe"))
            if len(exes) != 1:
                return 1, "\n".join(logs), f"Expected 1 built exe for {arch}, found {exes}"
            built[arch] = exes[0]
        logs.append(f"2. Parallel NSIS build (-WX, arm64 + x64, v{version}): PASS")

        expected_hint = f"Neos75Screen-Setup-{version}-x64.exe"
        for arch in ("arm64", "x64"):
            data = built[arch].read_bytes()
            pos = data.find(b"\xef\xbe\xad\xdeNullsoftInst")
            if pos < 0:
                return 1, "\n".join(logs), f"NSIS header signature not found in {arch} installer"
            comp_len = struct.unpack_from("<I", data, pos + 24)[0]
            is_comp = bool(comp_len & 0x80000000)
            raw = data[pos + 28 : pos + 28 + (comp_len & 0x7fffffff)]
            hdr = zlib.decompress(raw, -15) if is_comp else raw
            s = hdr.decode("utf-16le", errors="ignore")
            has_msg = "仅适用于 Windows ARM64 设备" in s
            has_hint = expected_hint in s
            if arch == "arm64" and not (has_msg and has_hint):
                return 1, "\n".join(logs), f"ARM64 installer missing guard strings (has_msg={has_msg}, has_hint={has_hint})"
            if arch == "x64" and (has_msg or has_hint):
                return 1, "\n".join(logs), "x64 installer unexpectedly contains ARM64 guard strings"
        logs.append(f"3. NSIS header guard verification (arm64 guarded with {expected_hint}, x64 clean): PASS")

        if norm_arch() == "x64":
            target_dir = tmp / "should-not-exist"
            r = subprocess.run([str(built["arm64"]), "/S", f"/D={target_dir}"], timeout=25)
            if r.returncode != 2:
                return 1, "\n".join(logs), f"ARM64 installer on x64 exited with {r.returncode}, expected 2"
            # Note: electron-builder's installer.nsi calls `SetOutPath $INSTDIR` on .onInit line 52
            # before customInit runs (creating an empty dir when /D= is given), so assert zero files.
            written = [str(p.relative_to(target_dir)) for p in target_dir.rglob("*")] if target_dir.exists() else []
            if written:
                return 1, "\n".join(logs), f"ARM64 installer unexpectedly wrote files on x64: {written}"
            _, pids_after, _ = run_cmd_capture(
                [
                    "powershell", "-NoProfile", "-Command",
                    "(Get-Process -Name Neos75Screen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id | Sort-Object) -join ','",
                ],
                cwd=work_dir,
                env=env,
            )
            if pids_before != pids_after.strip():
                return 1, "\n".join(logs), f"Running Neos75Screen PIDs changed: {pids_before!r} -> {pids_after.strip()!r}"
            logs.append("4. Live ARM64-on-x64 silent guard (/S -> exit 2, zero files written, running app untouched): PASS")
        else:
            logs.append(f"4. Live ARM64-on-x64 check skipped (worker arch is {norm_arch()})")

        return 0, "\n".join(logs), ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def execute_job(job, work_dir, repo_dir, payload, env):
    py_exe = str(resolve_python(repo_dir, payload["python"]))
    fw_spec = payload.get("firmware_python") or ""
    fw_exe = str(resolve_python(repo_dir, fw_spec)) if fw_spec else ""

    if job == "ci":
        return run_cmd_capture([py_exe, "tools/ci_check.py"], cwd=work_dir, env=env)
    if job == "ci-fast":
        return run_cmd_capture([py_exe, "tools/ci_check.py", "--fast"], cwd=work_dir, env=env)
    if job == "sdk":
        return run_cmd_capture([py_exe, "-m", "pytest", "-q", "sdk/tests"], cwd=work_dir, env=env)
    if job == "node":
        node = shutil.which("node")
        if not node:
            return 1, "", "node not found in PATH"
        js_tests = sorted((work_dir / "tests").glob("*.test.js"))
        return run_cmd_capture([node, "--test", *[p.relative_to(work_dir).as_posix() for p in js_tests]], cwd=work_dir, env=env)
    if job == "typecheck":
        npm = shutil.which("npm.cmd") if norm_os() == "windows" else shutil.which("npm")
        npm = npm or shutil.which("npm")
        if not npm:
            return 1, "", "npm not found in PATH"
        return run_cmd_capture([npm, "--prefix", "app", "run", "typecheck"], cwd=work_dir, env=env)
    if job == "nsis-smoke":
        return run_nsis_smoke(work_dir, repo_dir, py_exe, env)
    if job == "firmware":
        if not fw_exe or not pathlib.Path(fw_exe).is_file():
            return 1, "", f"firmware python not found: {fw_exe or '(not configured)'}"
        steps = [
            [fw_exe, "-B", "firmware/make_patch.py"],
            [fw_exe, "-B", "-m", "pytest", "-c", "firmware/pytest.ini", "firmware/tests", "-q"],
            [fw_exe, "-m", "pytest", "-q", "tests/integration"],
        ]
        outs, errs = [], []
        for cmd in steps:
            rc, out, err = run_cmd_capture(cmd, cwd=work_dir, env=env)
            if out.strip():
                outs.append(out.strip())
            if err.strip():
                errs.append(err.strip())
            if rc != 0:
                return rc, "\n".join(outs), "\n".join(errs)
        return 0, "\n".join(outs), "\n".join(errs)
    if job in ("build-mac", "build-win"):
        return run_cmd_capture([py_exe, "tools/build_app.py"], cwd=work_dir, env=env)
    if job in ("build-mac-arm64", "build-win-arm64"):
        return run_cmd_capture([py_exe, "tools/build_app.py", "--arch", "arm64"], cwd=work_dir, env=env)
    if job in ("build-mac-x64", "build-win-x64"):
        return run_cmd_capture([py_exe, "tools/build_app.py", "--arch", "x64"], cwd=work_dir, env=env)
    if job == "exec":
        custom_cmd = payload.get("exec_cmd") or []
        if not custom_cmd:
            return 2, "", "exec job requires a command"
        return run_cmd_capture(custom_cmd, cwd=work_dir, env=env)
    return 2, "", f"Unsupported job: {job}"


def handle_run(payload):
    t0 = time.perf_counter()
    repo = pathlib.Path(payload["repo_dir"]).expanduser()
    if not repo.is_dir():
        emit({"ok": False, "returncode": 2, "stdout": "", "stderr": f"repo_dir does not exist: {repo}", "elapsed": 0.0})
        return

    sync = payload.get("sync")
    tmp_root = None
    work_dir = repo
    created_links = []
    try:
        if sync is not None:
            base_commit = sync["base_commit"]
            tmp_root = pathlib.Path(tempfile.mkdtemp(prefix="neos75-ci-wt-"))
            work_dir = tmp_root / "repo"
            rc, out, err = git_out(repo, "worktree", "add", "--detach", str(work_dir), base_commit)
            if rc != 0:
                emit({
                    "ok": False,
                    "returncode": rc,
                    "stdout": out,
                    "stderr": f"git worktree add failed for {base_commit}: {err}",
                    "elapsed": round(time.perf_counter() - t0, 2),
                })
                return

            deleted = sync.get("deleted") or []
            safe_deleted = []
            for rel in deleted:
                rel_p = pathlib.PurePosixPath(rel)
                if rel_p.is_absolute() or ".." in rel_p.parts:
                    continue
                target = work_dir.joinpath(*rel_p.parts)
                if target.is_file() or target.is_symlink():
                    target.unlink()
                safe_deleted.append(rel)
            if safe_deleted:
                subprocess.run(
                    ["git", "-C", str(work_dir), "rm", "--quiet", "--force", "--ignore-unmatch", "--", *safe_deleted],
                    capture_output=True,
                )

            tar_b64 = sync.get("tar_b64") or ""
            if tar_b64:
                tar_bytes = base64.b64decode(tar_b64)
                with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
                    for member in tf.getmembers():
                        rel_p = pathlib.PurePosixPath(member.name)
                        if rel_p.is_absolute() or ".." in rel_p.parts:
                            continue
                        if not member.isfile():
                            continue
                        dst = work_dir.joinpath(*rel_p.parts)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        fobj = tf.extractfile(member)
                        if fobj is not None:
                            dst.write_bytes(fobj.read())

            # Reuse ignored heavy dependency directories from main repo via directory junctions / symlinks.
            for rel_parts in (
                ("app", "node_modules"),
                ("app", "build"),
                ("sdk", ".venv"),
                ("firmware", ".venv"),
                ("design", "official"),
                ("design", "vendor"),
            ):
                src = repo.joinpath(*rel_parts)
                dst = work_dir.joinpath(*rel_parts)
                if src.is_dir() and not (dst.exists() or dst.is_symlink()):
                    if link_dir(src, dst):
                        created_links.append(dst)

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        if sync is not None:
            # Ensure editable SDK install resolves to the synced worktree's sdk/src first.
            sdk_src = str(work_dir / "sdk" / "src")
            prev_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{sdk_src}{os.pathsep}{prev_pp}" if prev_pp else sdk_src
            env["NEOS75_CI_WORKTREE"] = "1"

        rc, out, err = execute_job(payload["job"], work_dir, repo, payload, env)
        emit({
            "ok": rc == 0,
            "returncode": rc,
            "stdout": out,
            "stderr": err,
            "elapsed": round(time.perf_counter() - t0, 2),
            "worktree": sync is not None,
        })
    finally:
        # Always unlink directory junctions / symlinks BEFORE removing the worktree!
        for link_p in reversed(created_links):
            try:
                unlink_dir_link(link_p)
            except OSError:
                pass
        if tmp_root is not None:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(work_dir)], capture_output=True)
            subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)
            shutil.rmtree(tmp_root, ignore_errors=True)


def main():
    payload = globals().get("PAYLOAD")
    if payload is None:
        payload = json.loads(sys.stdin.read())
    action = payload.get("action")
    if action == "probe":
        handle_probe(payload)
    elif action == "run":
        handle_run(payload)
    else:
        emit({"ok": False, "returncode": 2, "stdout": "", "stderr": f"Unknown action: {action}"})


if __name__ == "__main__":
    main()
'''

# Quote-free, dollar-free, single-line bootstrap that works identically across
# Windows cmd.exe, Windows PowerShell, POSIX shells, and direct local execution.
_WIRE_EXEC_SNIPPET = "import base64,sys,zlib;exec(zlib.decompress(base64.b64decode(sys.stdin.readline())))"


def _extract_marker_json(stdout: str) -> dict[str, Any] | None:
    for line in reversed((stdout or "").splitlines()):
        if line.startswith(RESULT_MARKER):
            return json.loads(line[len(RESULT_MARKER):])
    return None


def _pack_wire_line(payload: dict[str, Any]) -> bytes:
    """Pack runner script + JSON payload into a single zlib+base64 ASCII line."""
    payload_json = json.dumps(payload, ensure_ascii=False)
    boot = (
        f"import json as _n75_json\n"
        f"PAYLOAD = _n75_json.loads({payload_json!r})\n"
        f"__name__ = '__main__'\n"
        + WORKER_AGENT_SCRIPT
    )
    compressed = zlib.compress(boot.encode("utf-8"), level=6)
    return base64.b64encode(compressed) + b"\n"


def _build_ssh_command(worker: WorkerSpec) -> list[str]:
    base_ssh = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *worker.ssh_options, worker.ssh_host]
    if worker.os == "windows":
        py_path = worker.python
        if not (len(py_path) >= 2 and py_path[1] == ":"):
            py_path = worker.repo_dir.rstrip("\\/") + "\\" + py_path.replace("/", "\\")
        py_inv = f'"{py_path}"' if " " in py_path else py_path
        remote_cmd = f'{py_inv} -u -c "{_WIRE_EXEC_SNIPPET}"'
        return [*base_ssh, remote_cmd]

    py_path = worker.python
    if not py_path.startswith("/"):
        py_path = worker.repo_dir.rstrip("/") + "/" + py_path
    remote_cmd = f"PYTHONUTF8=1 {shlex.quote(py_path)} -u -c {shlex.quote(_WIRE_EXEC_SNIPPET)}"
    return [*base_ssh, remote_cmd]


def _invoke_worker(worker: WorkerSpec, payload: dict[str, Any], *, timeout: int = 1800) -> dict[str, Any]:
    transport = worker.resolve_transport()
    wire = _pack_wire_line(payload)

    if transport == "local":
        py_path = Path(worker.python)
        if not py_path.is_absolute():
            py_path = Path(worker.repo_dir).expanduser() / py_path
        py_cmd = str(py_path) if py_path.is_file() else sys.executable
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        proc = subprocess.run(
            [py_cmd, "-u", "-c", _WIRE_EXEC_SNIPPET],
            input=wire,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
    else:
        cmd = _build_ssh_command(worker)
        proc = subprocess.run(cmd, input=wire, capture_output=True, timeout=timeout)

    stdout_text = proc.stdout.decode("utf-8", errors="replace")
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    parsed = _extract_marker_json(stdout_text)
    if parsed is not None:
        return parsed
    return {
        "ok": False,
        "online": False,
        "returncode": proc.returncode or 1,
        "stdout": stdout_text,
        "stderr": stderr_text.strip() or f"Worker transport ({transport}) exited with code {proc.returncode}",
        "elapsed": 0.0,
    }


def _git_local(*args: str, binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(ROOT), *args],
        capture_output=True,
        text=not binary,
        encoding=None if binary else "utf-8",
        errors=None if binary else "replace",
    )


def build_sync_bundle(base_commit: str) -> dict[str, Any]:
    """Pack exact file-level delta from `base_commit` to the local working tree."""
    check = _git_local("cat-file", "-e", f"{base_commit}^{{commit}}")
    if check.returncode != 0:
        raise RuntimeError(
            f"Remote worker HEAD ({base_commit[:12]}) is not in local git history. "
            "Run `git fetch` locally or pass `--no-sync`."
        )

    changed_proc = _git_local("diff", "--name-only", "--diff-filter=ACMRT", "-z", base_commit, binary=True)
    deleted_proc = _git_local("diff", "--name-only", "--diff-filter=D", "-z", base_commit, binary=True)
    untracked_proc = _git_local("ls-files", "--others", "--exclude-standard", "-z", binary=True)
    for p in (changed_proc, deleted_proc, untracked_proc):
        if p.returncode != 0:
            raise RuntimeError(f"git delta inspection failed: {p.stderr.decode('utf-8', errors='replace')}")

    changed = sorted({
        x.decode("utf-8")
        for x in (changed_proc.stdout.split(b"\x00") + untracked_proc.stdout.split(b"\x00"))
        if x
    })
    deleted = sorted({x.decode("utf-8") for x in deleted_proc.stdout.split(b"\x00") if x})

    buf = io.BytesIO()
    packed_count = 0
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        for rel in changed:
            full = ROOT / rel
            if not full.is_file() or full.is_symlink():
                continue
            data = full.read_bytes()
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
            packed_count += 1

    tar_bytes = buf.getvalue() if packed_count else b""
    return {
        "base_commit": base_commit,
        "changed_count": packed_count,
        "deleted": deleted,
        "tar_b64": base64.b64encode(tar_bytes).decode("ascii") if tar_bytes else "",
        "tar_bytes": len(tar_bytes),
    }


def probe_worker(worker: WorkerSpec) -> dict[str, Any]:
    t0 = time.perf_counter()
    transport = worker.resolve_transport()
    payload = {
        "action": "probe",
        "repo_dir": worker.repo_dir,
        "python": worker.python,
        "firmware_python": worker.firmware_python,
    }
    res = _invoke_worker(worker, payload, timeout=25)
    return {
        "name": worker.name,
        "configured_os": worker.os,
        "configured_arch": worker.arch,
        "transport": transport,
        "ssh_host": worker.ssh_host if transport == "ssh" else "",
        "capabilities": list(worker.capabilities),
        "elapsed": round(time.perf_counter() - t0, 2),
        **res,
    }


def run_job_on_worker(
    worker: WorkerSpec,
    job: str,
    *,
    exec_cmd: list[str] | None = None,
    no_sync: bool = False,
    in_place: bool = False,
    allow_dirty: bool = False,
) -> dict[str, Any]:
    transport = worker.resolve_transport()
    is_build = job in BUILD_JOBS
    t0 = time.perf_counter()

    sync_payload: dict[str, Any] | None = None
    sync_summary = "local-inplace" if transport == "local" else "remote-inplace"

    if transport == "ssh" and not no_sync and not in_place and not is_build:
        probe = probe_worker(worker)
        if not probe.get("online") or not probe.get("repo_exists"):
            return {
                "name": worker.name,
                "transport": transport,
                "job": job,
                "ok": False,
                "returncode": probe.get("returncode", 1),
                "stdout": probe.get("stdout", ""),
                "stderr": probe.get("stderr") or f"Worker {worker.name} is offline or missing repo_dir",
                "elapsed": round(time.perf_counter() - t0, 2),
                "sync": "failed",
            }
        remote_head = probe.get("git_head", "")
        if not remote_head:
            return {
                "name": worker.name,
                "transport": transport,
                "job": job,
                "ok": False,
                "returncode": 1,
                "stdout": "",
                "stderr": f"Worker {worker.name} has no valid git HEAD at {worker.repo_dir}",
                "elapsed": round(time.perf_counter() - t0, 2),
                "sync": "failed",
            }
        try:
            bundle = build_sync_bundle(remote_head)
        except Exception as exc:
            return {
                "name": worker.name,
                "transport": transport,
                "job": job,
                "ok": False,
                "returncode": 2,
                "stdout": "",
                "stderr": str(exc),
                "elapsed": round(time.perf_counter() - t0, 2),
                "sync": "failed",
            }
        sync_payload = {
            "base_commit": bundle["base_commit"],
            "deleted": bundle["deleted"],
            "tar_b64": bundle["tar_b64"],
        }
        sync_summary = (
            f"worktree@{bundle['base_commit'][:7]} "
            f"(+{bundle['changed_count']} files, -{len(bundle['deleted'])} deleted, {bundle['tar_bytes']} B)"
        )
    elif transport == "ssh" and is_build and not allow_dirty:
        local_head = _git_local("rev-parse", "HEAD").stdout.strip()
        local_dirty = bool(_git_local("status", "--porcelain").stdout.strip())
        probe = probe_worker(worker)
        if not probe.get("online") or not probe.get("repo_exists"):
            return {
                "name": worker.name,
                "transport": transport,
                "job": job,
                "ok": False,
                "returncode": 1,
                "stdout": "",
                "stderr": probe.get("stderr") or f"Worker {worker.name} is offline",
                "elapsed": round(time.perf_counter() - t0, 2),
                "sync": "failed",
            }
        if local_dirty or probe.get("git_head") != local_head:
            return {
                "name": worker.name,
                "transport": transport,
                "job": job,
                "ok": False,
                "returncode": 2,
                "stdout": "",
                "stderr": (
                    f"Refusing remote release build '{job}' while local tree is dirty or remote HEAD "
                    f"({str(probe.get('git_head', ''))[:7]}) != local HEAD ({local_head[:7]}). "
                    "Push & pull on the remote worker first, or pass --allow-dirty."
                ),
                "elapsed": round(time.perf_counter() - t0, 2),
                "sync": "blocked",
            }

    payload = {
        "action": "run",
        "job": job,
        "repo_dir": worker.repo_dir,
        "python": worker.python,
        "firmware_python": worker.firmware_python,
        "sync": sync_payload,
        "exec_cmd": exec_cmd or [],
    }
    res = _invoke_worker(worker, payload)
    return {
        "name": worker.name,
        "os": worker.os,
        "arch": worker.arch,
        "transport": transport,
        "job": job,
        "sync": sync_summary,
        "ok": bool(res.get("ok")),
        "returncode": int(res.get("returncode", 1)),
        "stdout": res.get("stdout", ""),
        "stderr": res.get("stderr", ""),
        "elapsed": round(time.perf_counter() - t0, 2),
    }


def _cmd_status(args: argparse.Namespace) -> int:
    workers, defaults, cfg_path = load_inventory(resolve_config_path(args.config))
    selected = select_workers(
        workers,
        defaults,
        names=args.worker,
        os_filter=args.os,
        cap_filter=args.cap,
        local_only=args.local,
        all_workers=args.all or not args.worker,
    )
    if not selected:
        raise SystemExit("No workers matched the given filters.")

    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        results = list(pool.map(probe_worker, selected))

    if args.json:
        print(json.dumps({
            "config_path": str(cfg_path) if cfg_path else None,
            "using_fallback": cfg_path is None,
            "default_workers": defaults,
            "workers": results,
        }, ensure_ascii=False, indent=2))
    else:
        src = str(cfg_path) if cfg_path else "(auto-detected local worker; no config file)"
        print(f"Config: {src}")
        for r in results:
            state = "ONLINE" if r.get("online") else "OFFLINE"
            head = (r.get("git_head") or "")[:7]
            dirty = "*" if r.get("git_dirty") else ""
            caps = ", ".join(r.get("capabilities") or [])
            print(
                f"  - {r['name']} [{state}] {r['configured_os']}/{r['configured_arch']} "
                f"via {r['transport']} ({r['elapsed']:.2f}s)"
            )
            if r.get("online"):
                print(
                    f"      repo={r.get('repo_dir')} head={head}{dirty} "
                    f"py={'ok' if r.get('python_exists') else 'missing'} "
                    f"eb={'ok' if r.get('electron_builder_exists') else 'missing'}"
                )
                print(f"      caps=[{caps}]")
            elif r.get("stderr"):
                print(f"      err={r['stderr'].splitlines()[0]}")

    return 0 if all(r.get("online") for r in results) else 1


def _cmd_run(args: argparse.Namespace) -> int:
    workers, defaults, cfg_path = load_inventory(resolve_config_path(args.config))
    selected = select_workers(
        workers,
        defaults,
        names=args.worker,
        os_filter=args.os,
        cap_filter=args.cap,
        local_only=args.local,
        all_workers=args.all,
        job=args.job,
    )
    if not selected:
        raise SystemExit(
            f"No configured workers support job {args.job!r} with the given filters. "
            f"Check `{resolve_config_path(args.config)}` or run `status`."
        )

    total_t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        futs = [
            pool.submit(
                run_job_on_worker,
                w,
                args.job,
                no_sync=args.no_sync,
                in_place=args.in_place,
                allow_dirty=args.allow_dirty,
            )
            for w in selected
        ]
        results = [f.result() for f in futs]
    total_elapsed = round(time.perf_counter() - total_t0, 2)
    all_ok = all(r["ok"] for r in results)

    if args.json:
        print(json.dumps({
            "job": args.job,
            "config_path": str(cfg_path) if cfg_path else None,
            "ok": all_ok,
            "elapsed": total_elapsed,
            "results": results,
        }, ensure_ascii=False, indent=2))
    else:
        for r in results:
            tag = "PASS" if r["ok"] else f"FAIL (exit {r['returncode']})"
            print(f"=== [{r['name']}] {r['job']} via {r['transport']} ({r['sync']}) -> {tag} [{r['elapsed']:.2f}s] ===")
            if r["stdout"].strip():
                print(r["stdout"].rstrip())
            if r["stderr"].strip():
                print(f"--- stderr ({r['name']}) ---")
                print(r["stderr"].rstrip())
            print()
        summary = ", ".join(f"{r['name']}={'PASS' if r['ok'] else 'FAIL'}({r['elapsed']:.1f}s)" for r in results)
        print(f"SUMMARY ({args.job}, {total_elapsed:.2f}s): {summary}")

    return 0 if all_ok else 1


def _cmd_exec(args: argparse.Namespace) -> int:
    exec_cmd = list(args.cmd)
    if exec_cmd and exec_cmd[0] == "--":
        exec_cmd = exec_cmd[1:]
    if not exec_cmd:
        raise SystemExit("Pass the command to execute after `--`, e.g. `exec --worker win-x64 -- node -v`.")

    workers, defaults, _ = load_inventory(resolve_config_path(args.config))
    selected = select_workers(
        workers,
        defaults,
        names=args.worker,
        os_filter=args.os,
        cap_filter=args.cap,
        local_only=args.local,
        all_workers=args.all,
    )
    if not selected:
        raise SystemExit("No workers matched the given filters.")

    with ThreadPoolExecutor(max_workers=len(selected)) as pool:
        futs = [
            pool.submit(
                run_job_on_worker,
                w,
                "exec",
                exec_cmd=exec_cmd,
                no_sync=args.no_sync,
                in_place=args.in_place,
                allow_dirty=True,
            )
            for w in selected
        ]
        results = [f.result() for f in futs]

    all_ok = all(r["ok"] for r in results)
    if args.json:
        print(json.dumps({"ok": all_ok, "results": results}, ensure_ascii=False, indent=2))
    else:
        for r in results:
            tag = "PASS" if r["ok"] else f"FAIL (exit {r['returncode']})"
            print(f"=== [{r['name']}] exec via {r['transport']} ({r['sync']}) -> {tag} [{r['elapsed']:.2f}s] ===")
            if r["stdout"].strip():
                print(r["stdout"].rstrip())
            if r["stderr"].strip():
                print(f"--- stderr ({r['name']}) ---")
                print(r["stderr"].rstrip())
    return 0 if all_ok else 1


def _cmd_config(args: argparse.Namespace) -> int:
    path = resolve_config_path(args.config)
    if args.path:
        print(str(path))
        return 0
    if args.check:
        workers, defaults, loaded = load_inventory(path, allow_fallback=False)
        print(f"OK: {loaded} ({len(workers)} workers: {', '.join(workers)}; default: {', '.join(defaults)})")
        for w in workers.values():
            print(f"  - {w.name}: {w.os}/{w.arch}, resolved_transport={w.resolve_transport()}, caps={len(w.capabilities)}")
        return 0
    exists = path.is_file()
    print(f"Config path: {path} ({'exists' if exists else 'not found'})")
    print(f"Template:    {ROOT / 'tools' / 'ci_workers.example.json'}")
    return 0


def _add_filter_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help=f"worker config JSON path (default: {DEFAULT_CONFIG_PATH})")
    p.add_argument("--worker", action="append", help="target worker name (repeatable)")
    p.add_argument("--os", help="filter by OS (windows / darwin / linux)")
    p.add_argument("--cap", help="filter by capability")
    p.add_argument("--local", action="store_true", help="only run on the local worker")
    p.add_argument("--all", action="store_true", help="select all configured workers")
    p.add_argument("--json", action="store_true", help="machine-readable JSON output")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Symmetric local + SSH CI worker dispatcher")
    sub = parser.add_subparsers(dest="subcmd", required=True)

    p_status = sub.add_parser("status", help="probe configured workers and capabilities")
    _add_filter_args(p_status)
    p_status.set_defaults(func=_cmd_status)

    p_run = sub.add_parser("run", help="run a standard CI or build job across selected workers")
    p_run.add_argument("job", choices=ALL_JOBS, help="standard job name")
    _add_filter_args(p_run)
    p_run.add_argument("--no-sync", action="store_true", help="do not sync local changes to remote workers")
    p_run.add_argument("--in-place", action="store_true", help="run directly in worker repo_dir instead of temp worktree")
    p_run.add_argument("--allow-dirty", action="store_true", help="allow remote build jobs even if HEAD/working tree differs")
    p_run.set_defaults(func=_cmd_run)

    p_exec = sub.add_parser("exec", help="run an ad-hoc command on selected workers")
    _add_filter_args(p_exec)
    p_exec.add_argument("--no-sync", action="store_true", help="do not sync local changes to remote workers")
    p_exec.add_argument("--in-place", action="store_true", help="run directly in worker repo_dir")
    p_exec.add_argument("cmd", nargs=argparse.REMAINDER, help="command to run (prefix with --)")
    p_exec.set_defaults(func=_cmd_exec)

    p_cfg = sub.add_parser("config", help="inspect or validate worker configuration")
    p_cfg.add_argument("--config", help=f"worker config JSON path (default: {DEFAULT_CONFIG_PATH})")
    p_cfg.add_argument("--path", action="store_true", help="print resolved config path")
    p_cfg.add_argument("--check", action="store_true", help="validate config JSON schema")
    p_cfg.set_defaults(func=_cmd_config)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
