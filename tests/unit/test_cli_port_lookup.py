import os
import socket
import subprocess

import psutil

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
