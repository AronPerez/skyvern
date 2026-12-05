import os
import socket
import subprocess

import psutil
import pytest

from skyvern.cli import run_commands, stop_commands


def test_finds_own_listener_on_real_port() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert os.getpid() in stop_commands.get_pids_on_port(port)
        assert os.getpid() in run_commands.get_pids_on_port(port)


def test_falls_back_to_lsof_when_psutil_is_denied(monkeypatch) -> None:
    # macOS: system-wide net_connections() needs root and raises AccessDenied.
    def denied(*_args, **_kwargs):
        raise psutil.AccessDenied()

    calls = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="8548\n8601\n", stderr="")

    monkeypatch.setattr(psutil, "net_connections", denied)
    monkeypatch.setattr(subprocess, "run", fake_run)

    assert sorted(stop_commands.get_pids_on_port(8080)) == [8548, 8601]
    assert calls == [["lsof", "-nP", "-iTCP:8080", "-sTCP:LISTEN", "-t"]]


def test_lsof_missing_reports_no_pids(monkeypatch) -> None:
    def denied(*_args, **_kwargs):
        raise psutil.AccessDenied()

    def no_lsof(*_args, **_kwargs):
        raise FileNotFoundError("lsof")

    monkeypatch.setattr(psutil, "net_connections", denied)
    monkeypatch.setattr(subprocess, "run", no_lsof)

    assert stop_commands.get_pids_on_port(8080) == []


DOCKER_PROXY_PID = 8548
SKYVERN_UI = "skyvern-skyvern-ui-1\tpublic.ecr.aws/skyvern/skyvern-ui:latest\tskyvern"
GLPI = "glpi-glpi-1\tglpi/glpi:latest\tglpi"


def _fake_docker(monkeypatch, ps_output: str) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(cmd)
        stdout = ps_output + "\n" if cmd[:2] == ["docker", "ps"] else ""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def _port_held_by(monkeypatch, module, pids: list[int]) -> list[list[int]]:
    killed: list[list[int]] = []
    monkeypatch.setattr(module, "get_pids_on_port", lambda _port: pids)
    monkeypatch.setattr(module, "is_docker_port_proxy", lambda pid: pid == DOCKER_PROXY_PID)
    monkeypatch.setattr(module, "kill_pids", lambda pids, *_a, **_k: killed.append(pids) or bool(pids))
    return killed


def test_stop_brings_down_skyvern_compose_instead_of_killing_docker(monkeypatch) -> None:
    killed = _port_held_by(monkeypatch, stop_commands, [DOCKER_PROXY_PID])
    calls = _fake_docker(monkeypatch, SKYVERN_UI)

    assert stop_commands.stop_port(8080, "Skyvern UI server (port 8080)", quiet=True) is True
    assert killed == []
    assert ["docker", "compose", "-p", "skyvern", "down"] in calls


def test_stop_leaves_non_skyvern_container_running(monkeypatch) -> None:
    killed = _port_held_by(monkeypatch, stop_commands, [DOCKER_PROXY_PID])
    calls = _fake_docker(monkeypatch, GLPI)

    assert stop_commands.stop_port(8080, "Skyvern UI server (port 8080)", quiet=True) is False
    assert killed == []
    assert [c for c in calls if c[:2] != ["docker", "ps"]] == []


def test_stop_still_kills_regular_processes_next_to_docker(monkeypatch) -> None:
    killed = _port_held_by(monkeypatch, stop_commands, [DOCKER_PROXY_PID, 4242])
    _fake_docker(monkeypatch, GLPI)

    assert stop_commands.stop_port(8080, "Skyvern UI server (port 8080)", quiet=True) is True
    assert killed == [[4242]]


def test_run_force_never_kills_docker(monkeypatch) -> None:
    killed = _port_held_by(monkeypatch, run_commands, [DOCKER_PROXY_PID])
    _fake_docker(monkeypatch, GLPI)

    with pytest.raises(SystemExit):
        run_commands._handle_port_conflict(8080, force=True, command_hint="skyvern run ui --force")
    assert killed == []
