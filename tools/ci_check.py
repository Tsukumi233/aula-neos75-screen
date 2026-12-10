"""Local CI check script for AULA Neos75 Screen.

Runs repository hygiene checks (no vendor binaries, no official artwork, no personal paths,
no broken Markdown links), syntax checks (Python, JSON, TOML, JS), and SDK unit tests
without consuming hosted GitHub Actions minutes.

Usage:
    sdk/.venv/Scripts/python tools/ci_check.py [--fast]
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_EXTS = {".bin", ".hex", ".dfu", ".dmg", ".zip"}
FORBIDDEN_PREFIXES = (
    "firmware/analysis/",
    "firmware/build/",
    "firmware/toolchain/",
    "design/official/",
    "design/vendor/",
    "app/dist/",
    "app/build/",
    "app/screenshots/",
    ".agents/",
)
FORBIDDEN_NAME_RE = re.compile(r"^hwtest/current_.*_run\.txt$")
PERSONAL_PATH_RE = re.compile(r"[A-Za-z]:[/\\]Users[/\\]", re.IGNORECASE)
LINK_RE = re.compile(r"(!?)\[([^\]]*)\]\(([^)]+)\)")


def tracked_files() -> list[str]:
    out = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True)
    return [line.strip() for line in out.splitlines() if line.strip()]


def check_hygiene(files: list[str]) -> list[str]:
    errors: list[str] = []
    for rel in files:
        p = Path(rel)
        if p.suffix.lower() in FORBIDDEN_EXTS:
            errors.append(f"forbidden binary tracked: {rel}")
        if any(rel.startswith(prefix) for prefix in FORBIDDEN_PREFIXES):
            errors.append(f"forbidden directory tracked: {rel}")
        if FORBIDDEN_NAME_RE.match(rel):
            errors.append(f"local run pointer tracked: {rel}")
        if rel in ("LICENSE", "tools/ci_check.py", "app/package-lock.json"):
            continue
        full = ROOT / rel
        if not full.is_file():
            continue
        try:
            raw = full.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            if PERSONAL_PATH_RE.search(line):
                errors.append(f"hardcoded user path in {rel}:{lineno}")
    return errors


def check_syntax(files: list[str]) -> list[str]:
    errors: list[str] = []

    # JSON manifests
    for rel in ("app/package.json", "app/jsconfig.json", "app/renderer/jsconfig.json"):
        full = ROOT / rel
        try:
            json.loads(full.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"invalid JSON {rel}: {exc}")

    # TOML manifest (Python 3.11+)
    try:
        import tomllib
    except ImportError:
        tomllib = None
    if tomllib is not None:
        pyproject = ROOT / "sdk" / "pyproject.toml"
        try:
            tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"invalid TOML sdk/pyproject.toml: {exc}")

    # Python AST check
    for rel in files:
        if not rel.endswith(".py"):
            continue
        full = ROOT / rel
        if not full.is_file():
            continue
        try:
            ast.parse(full.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError as exc:
            errors.append(f"Python syntax error in {rel}:{exc.lineno}: {exc.msg}")

    # JavaScript syntax check via node --check (if node is available)
    node = shutil.which("node")
    if node:
        js_files = [
            "app/main.js",
            "app/preload.js",
            "app/renderer/app.js",
            "app/renderer/troubleshoot.js",
            "app/renderer/keyboard.js",
            "app/renderer/theme-init.js",
            *(p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "app" / "main").rglob("*.js"))),
        ]
        for rel in js_files:
            full = ROOT / rel
            if not full.is_file():
                continue
            proc = subprocess.run([node, "--check", str(full)], capture_output=True, text=True)
            if proc.returncode != 0:
                msg = (proc.stderr or proc.stdout).strip().splitlines()[0] if (proc.stderr or proc.stdout).strip() else "syntax error"
                errors.append(f"JS syntax error in {rel}: {msg}")

    # Zero-build TypeScript checkJs static analysis via app/node_modules/.bin/tsc (when installed)
    tsc_bin = ROOT / "app" / "node_modules" / ".bin" / ("tsc.cmd" if sys.platform == "win32" else "tsc")
    if tsc_bin.is_file():
        for cfg in ("app/jsconfig.json", "app/renderer/jsconfig.json"):
            cfg_path = ROOT / cfg
            if not cfg_path.is_file():
                continue
            proc = subprocess.run([str(tsc_bin), "-p", str(cfg_path), "--noEmit"], capture_output=True, text=True)
            if proc.returncode != 0:
                out_lines = [ln for ln in (proc.stdout + "\n" + proc.stderr).splitlines() if ln.strip()]
                for ln in out_lines[:15]:
                    errors.append(f"TypeScript ({cfg}): {ln}")
                if len(out_lines) > 15:
                    errors.append(f"TypeScript ({cfg}): ... and {len(out_lines) - 15} more error(s)")

    return errors


def check_markdown_links(files: list[str]) -> list[str]:
    errors: list[str] = []
    tracked_set = set(files)
    # Also include newly created untracked markdown/files present in working tree?
    # Keep strict against tracked files OR existing non-ignored files so pre-commit works smoothly.
    for rel in files:
        if not rel.endswith(".md"):
            continue
        md = ROOT / rel
        if not md.is_file():
            continue
        text = md.read_text(encoding="utf-8", errors="replace")
        # Strip fenced code blocks to avoid false positives on code examples
        cleaned = re.sub(r"```.*?```", "", text, flags=re.S)
        for m in LINK_RE.finditer(cleaned):
            _bang, _label, target = m.groups()
            target = target.strip()
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path_part = target.split("#", 1)[0].strip()
            if not path_part:
                continue
            resolved = (md.parent / path_part).resolve()
            try:
                target_rel = resolved.relative_to(ROOT).as_posix()
            except ValueError:
                errors.append(f"link escapes repo in {rel}: {target}")
                continue
            is_tracked = target_rel in tracked_set or any(
                t.startswith(target_rel.rstrip("/") + "/") for t in tracked_set
            )
            if not resolved.exists():
                errors.append(f"broken link in {rel}: {target}")
            elif not is_tracked:
                # Allow untracked non-ignored files (e.g. freshly added files before `git add`)
                chk = subprocess.run(["git", "check-ignore", "-q", target_rel], cwd=ROOT)
                if chk.returncode == 0:
                    errors.append(f"link points to gitignored file in {rel}: {target}")
    return errors


def run_sdk_tests() -> int:
    cmd = [sys.executable, "-m", "pytest", "-q", "sdk/tests"]
    print("  $", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode


def run_node_tests() -> int:
    node = shutil.which("node")
    if not node:
        print("   SKIP (node not found)", flush=True)
        return 0
    js_tests = sorted((ROOT / "tests").glob("*.test.js"))
    if not js_tests:
        return 0
    cmd = [node, "--test", *[str(p.relative_to(ROOT)) for p in js_tests]]
    print("  $", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Local CI verification for AULA Neos75 Screen")
    parser.add_argument("--fast", action="store_true", help="skip pytest and run only static/hygiene checks")
    args = parser.parse_args()

    files = tracked_files()
    # Include newly added non-ignored files in the working tree so contributors can run before `git add`
    extra = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"], cwd=ROOT, text=True
    ).splitlines()
    all_files = sorted(set(files) | {e.strip() for e in extra if e.strip()})

    failed = False
    for name, fn in (
        ("Repository hygiene", check_hygiene),
        ("Syntax & manifests", check_syntax),
        ("Markdown links", check_markdown_links),
    ):
        print(f"== {name}", flush=True)
        errs = fn(all_files)
        if errs:
            failed = True
            for e in errs:
                print(f"   FAIL: {e}", flush=True)
        else:
            print(f"   OK ({len(all_files)} files checked)", flush=True)

    if not args.fast:
        print("== SDK unit tests (pytest)", flush=True)
        rc = run_sdk_tests()
        if rc != 0:
            failed = True
            print(f"   FAIL: pytest exited with {rc}", flush=True)
        else:
            print("   OK", flush=True)

        print("== App unit tests (node --test)", flush=True)
        nrc = run_node_tests()
        if nrc != 0:
            failed = True
            print(f"   FAIL: node --test exited with {nrc}", flush=True)
        else:
            print("   OK", flush=True)

    print("\nRESULT:", "FAIL" if failed else "PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
