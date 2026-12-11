"""Unit tests for the symmetric local + SSH CI worker dispatcher (`tools/ci_workers.py`)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "tools" / "ci_workers.py"
EXAMPLE_PATH = ROOT / "tools" / "ci_workers.example.json"


def _load_mod():
    spec = importlib.util.spec_from_file_location("ci_workers_under_test", MODULE_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ciw = _load_mod()


def test_example_config_is_valid_and_symmetric():
    workers, defaults, loaded = ciw.load_inventory(EXAMPLE_PATH, allow_fallback=False)
    assert loaded == EXAMPLE_PATH
    assert set(workers) == {"mac-arm64", "win-x64"}
    assert defaults == ["mac-arm64", "win-x64"]
    assert "ci" in workers["mac-arm64"].capabilities
    assert "nsis-smoke" in workers["win-x64"].capabilities


def test_auto_transport_resolves_symmetrically_on_mac_and_windows(tmp_path):
    mac_repo = tmp_path / "mac-repo"
    win_repo = tmp_path / "win-repo"
    mac_repo.mkdir()
    win_repo.mkdir()

    mac = ciw.WorkerSpec(
        name="mac-arm64",
        os="darwin",
        arch="arm64",
        transport="auto",
        ssh_host="my-mac",
        repo_dir=str(mac_repo),
        python="sdk/.venv/bin/python",
        capabilities=("ci", "build-mac"),
    )
    win = ciw.WorkerSpec(
        name="win-x64",
        os="windows",
        arch="x64",
        transport="auto",
        ssh_host="my-windows",
        repo_dir=str(win_repo),
        python=r"sdk\.venv\Scripts\python.exe",
        capabilities=("ci", "nsis-smoke", "build-win"),
    )

    # On macOS inside mac_repo: mac is local, win is ssh
    assert mac.resolve_transport(local_root=mac_repo, host_os="darwin") == "local"
    assert win.resolve_transport(local_root=mac_repo, host_os="darwin") == "ssh"

    # On Windows inside win_repo: win is local, mac is ssh
    assert win.resolve_transport(local_root=win_repo, host_os="windows") == "local"
    assert mac.resolve_transport(local_root=win_repo, host_os="windows") == "ssh"


def test_select_workers_routes_by_default_capability_os_and_local(tmp_path):
    mac_repo = tmp_path / "repo"
    mac_repo.mkdir()
    workers = {
        "mac-arm64": ciw.WorkerSpec(
            name="mac-arm64",
            os="darwin",
            arch="arm64",
            transport="auto",
            ssh_host="my-mac",
            repo_dir=str(mac_repo),
            python="sdk/.venv/bin/python",
            capabilities=("ci", "ci-fast", "build-mac-arm64"),
        ),
        "win-x64": ciw.WorkerSpec(
            name="win-x64",
            os="windows",
            arch="x64",
            transport="auto",
            ssh_host="my-windows",
            repo_dir=r"D:\workspace\aula-neos75-screen",
            python=r"sdk\.venv\Scripts\python.exe",
            capabilities=("ci", "ci-fast", "nsis-smoke", "build-win-x64"),
        ),
    }
    defaults = ["mac-arm64", "win-x64"]

    # Default `ci` fans out across all default workers
    got_ci = ciw.select_workers(workers, defaults, job="ci", local_root=mac_repo, host_os="darwin")
    assert [w.name for w in got_ci] == ["mac-arm64", "win-x64"]

    # Capability-routed job `nsis-smoke` automatically targets only win-x64
    got_nsis = ciw.select_workers(workers, defaults, job="nsis-smoke", local_root=mac_repo, host_os="darwin")
    assert [w.name for w in got_nsis] == ["win-x64"]

    # `--local` restricts to local peer
    got_local = ciw.select_workers(workers, defaults, job="ci", local_only=True, local_root=mac_repo, host_os="darwin")
    assert [w.name for w in got_local] == ["mac-arm64"]

    # `--os windows` selects Windows worker
    got_win = ciw.select_workers(workers, defaults, os_filter="win32", local_root=mac_repo, host_os="darwin")
    assert [w.name for w in got_win] == ["win-x64"]

    # Unknown worker name raises ValueError
    with pytest.raises(ValueError, match="Unknown worker"):
        ciw.select_workers(workers, defaults, names=["nonexistent"])


def test_missing_config_fallback_and_strict_mode(tmp_path):
    missing = tmp_path / "does-not-exist.json"
    workers, defaults, loaded = ciw.load_inventory(missing, allow_fallback=True)
    assert loaded is None
    assert len(workers) == 1
    only = next(iter(workers.values()))
    assert only.transport == "local"
    assert defaults == [only.name]

    with pytest.raises(FileNotFoundError):
        ciw.load_inventory(missing, allow_fallback=False)


def test_extract_marker_json_ignores_clixml_and_banner_noise():
    noisy = (
        "#< CLIXML\n"
        "<Objs Version=\"1.1.0.1\"></Objs>\n"
        "some banner line\n"
        f"{ciw.RESULT_MARKER}{{\"ok\": true, \"returncode\": 0}}\n"
    )
    assert ciw._extract_marker_json(noisy) == {"ok": True, "returncode": 0}
    assert ciw._extract_marker_json("no marker here") is None


def test_build_ssh_command_for_windows_and_posix():
    win = ciw.WorkerSpec(
        name="win-x64",
        os="windows",
        arch="x64",
        transport="ssh",
        ssh_host="win-box",
        repo_dir=r"D:\workspace\aula-neos75-screen",
        python=r"sdk\.venv\Scripts\python.exe",
        capabilities=("ci",),
    )
    cmd_win = ciw._build_ssh_command(win)
    assert cmd_win[:2] == ["ssh", "-T"]
    assert "win-box" in cmd_win
    assert r"D:\workspace\aula-neos75-screen\sdk\.venv\Scripts\python.exe" in cmd_win[-1]
    assert "sys.stdin.readline()" in cmd_win[-1]
    # Bootstrap snippet must have no quotes or $ so cmd.exe and PowerShell both pass it verbatim
    assert "'" not in ciw._WIRE_EXEC_SNIPPET
    assert '"' not in ciw._WIRE_EXEC_SNIPPET
    assert "$" not in ciw._WIRE_EXEC_SNIPPET
    compile(ciw._WIRE_EXEC_SNIPPET, "<wire_exec>", "exec")

    mac = ciw.WorkerSpec(
        name="mac-arm64",
        os="darwin",
        arch="arm64",
        transport="ssh",
        ssh_host="mac-box",
        repo_dir="/opt/aula-neos75-screen",
        python="sdk/.venv/bin/python",
        capabilities=("ci",),
    )
    cmd_mac = ciw._build_ssh_command(mac)
    assert cmd_mac[:2] == ["ssh", "-T"]
    assert "mac-box" in cmd_mac
    assert "/opt/aula-neos75-screen/sdk/.venv/bin/python" in cmd_mac[-1]
    assert ciw._WIRE_EXEC_SNIPPET in cmd_mac[-1]


def test_local_worker_probe_and_exec_roundtrip():
    local = ciw._detect_local_worker()
    probe = ciw.probe_worker(local)
    assert probe["ok"] is True
    assert probe["online"] is True
    assert probe["repo_exists"] is True
    assert len(probe["git_head"]) == 40

    res = ciw.run_job_on_worker(
        local,
        "exec",
        exec_cmd=[sys.executable, "-c", "print('hello-from-worker')"],
    )
    assert res["ok"] is True
    assert res["returncode"] == 0
    assert "hello-from-worker" in res["stdout"]


def test_schema_validation_rejects_invalid_configs(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({
        "workers": {
            "w1": {
                "os": "windows",
                "arch": "x64",
                "transport": "ssh",
                "repo_dir": r"D:\workspace\repo",
                "capabilities": ["ci"],
            }
        }
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="ssh_host"):
        ciw.load_inventory(bad, allow_fallback=False)
