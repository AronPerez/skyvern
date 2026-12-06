import subprocess
from typing import List, Tuple

import psutil
import typer
from rich.panel import Panel

from .commands._output import emit_tool_result
from .console import console

stop_app = typer.Typer(help="Commands to stop Skyvern services.")


def _emit_stop_result(
    *,
    action: str,
    payload: dict,
    stopped: bool,
    not_found_message: str,
) -> None:
    emit_tool_result(
        {
            "ok": stopped,
            "action": action,
            "data": payload,
            "error": None if stopped else {"message": not_found_message, "hint": ""},
        },
        json_output=True,
    )


def get_pids_on_port(port: int) -> List[int]:
    """Return a list of PIDs listening on the given port."""
    try:
        return list(
            {
                conn.pid
                for conn in psutil.net_connections(kind="inet")
                if conn.laddr and conn.laddr.port == port and conn.pid and conn.status == psutil.CONN_LISTEN
            }
        )
    except psutil.AccessDenied:
        # macOS needs root for system-wide net_connections(); lsof still sees this user's listeners.
        pass
    except Exception:
        return []
    try:
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True, text=True, check=False
        ).stdout
    except OSError:
        return []
    return list({int(pid) for pid in out.split() if pid.isdigit()})


# Processes that hold a published container port on the host. Killing one takes down Docker itself
# (on macOS the listener is Docker Desktop's backend), so stop the container instead.
DOCKER_PORT_PROXIES = {"com.docker.backend", "com.docker.vpnkit", "vpnkit", "docker-proxy"}


def is_docker_port_proxy(pid: int) -> bool:
    try:
        return psutil.Process(pid).name() in DOCKER_PORT_PROXIES
    except psutil.Error:
        return False


def docker_containers_on_port(port: int) -> List[Tuple[str, str, str]]:
    """Return (name, image, compose project) for each running container publishing the port."""
    try:
        out = subprocess.run(
            [
                "docker",
                "ps",
                "--filter",
                f"publish={port}",
                "--format",
                '{{.Names}}\t{{.Image}}\t{{.Label "com.docker.compose.project"}}',
            ],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    except OSError:
        return []
    containers = []
    for line in out.splitlines():
        name, image, project = (line.split("\t") + ["", ""])[:3]
        if name:
            containers.append((name, image, project))
    return containers


def _down_skyvern_containers(port: int, *, quiet: bool) -> bool:
    """Bring down the Skyvern compose stack publishing the port; leave any other container running."""
    stopped = False
    for name, image, project in docker_containers_on_port(port):
        # ponytail: Skyvern = image from the skyvern repo, as in docker-compose.yml; widen if renamed images appear
        if "skyvern" in image and project:
            result = subprocess.run(["docker", "compose", "-p", project, "down"], capture_output=True, check=False)
            stopped = stopped or result.returncode == 0
            if quiet:
                continue
            if result.returncode == 0:
                console.print(f"[green]Brought down Skyvern Docker Compose project '{project}' (port {port})[/green]")
            else:
                console.print(f"[red]Failed to bring down Docker Compose project '{project}' (port {port})[/red]")
        elif not quiet:
            console.print(
                f"[yellow]Port {port} is held by Docker container '{name}', not Skyvern; leaving it.[/yellow]"
            )
    return stopped


def stop_port(port: int, service_name: str, *, quiet: bool = False) -> bool:
    """Stop whatever Skyvern runs on the port, without ever signalling Docker's port proxy."""
    pids = get_pids_on_port(port)
    docker_pids = [pid for pid in pids if is_docker_port_proxy(pid)]
    other_pids = [pid for pid in pids if pid not in docker_pids]
    stopped = kill_pids(other_pids, service_name, quiet=quiet) if other_pids or not docker_pids else False
    if docker_pids:
        stopped = _down_skyvern_containers(port, quiet=quiet) or stopped
    return stopped


def kill_pids(pids: List[int], service_name: str, *, quiet: bool = False) -> bool:
    """Kill the given list of PIDs in a cross-platform way."""
    if not pids:
        if not quiet:
            console.print(f"[yellow]No {service_name} processes found.[/yellow]")
        return False

    killed_any = False
    for pid in pids:
        try:
            process = psutil.Process(pid)
            process.terminate()

            process_stopped = False
            try:
                process.wait(timeout=3)
                process_stopped = True
            except psutil.TimeoutExpired:
                if not quiet:
                    console.print(f"[yellow]Process {pid} didn't terminate gracefully, forcing kill...[/yellow]")
                process.kill()
                try:
                    process.wait(timeout=3)
                    process_stopped = True
                except psutil.TimeoutExpired:
                    if not quiet:
                        console.print(f"[red]Process {pid} remains unresponsive even after force kill[/red]")

            if process_stopped:
                killed_any = True
                if not quiet:
                    console.print(f"[green]Stopped {service_name} process (PID: {pid})[/green]")
            else:
                if not quiet:
                    console.print(f"[red]Failed to stop {service_name} process (PID: {pid})[/red]")
        except psutil.NoSuchProcess:
            if not quiet:
                console.print(f"[yellow]Process {pid} was already stopped[/yellow]")
        except psutil.AccessDenied:
            if not quiet:
                console.print(f"[red]Access denied when trying to stop process {pid}[/red]")
        except Exception as e:
            if not quiet:
                console.print(f"[red]Failed to stop process {pid}: {e}[/red]")

    return killed_any


@stop_app.command(name="all")
def stop_all(
    json_output: bool = typer.Option(False, "--json", help="Output as JSON."),
) -> None:
    """Stop all Skyvern services running on ports 8000, 8080, and 9090.

    Examples:
      skyvern stop all
      skyvern stop all --json
    """
    if not json_output:
        console.print(Panel("[bold red]Stopping All Skyvern Services...[/bold red]", border_style="red"))

    killed_8000 = stop_port(8000, "Skyvern API server (port 8000)", quiet=json_output)

    killed_8080 = stop_port(8080, "Skyvern UI server (port 8080)", quiet=json_output)

    killed_9090 = stop_port(9090, "Skyvern UI server (port 9090)", quiet=json_output)

    stopped = killed_8000 or killed_8080 or killed_9090
    not_found_message = "No Skyvern services found running on ports 8000, 8080, or 9090."
    if json_output:
        _emit_stop_result(
            action="stop.all",
            payload={"stopped": stopped, "services": ["api", "ui", "ui-dev"]},
            stopped=stopped,
            not_found_message=not_found_message,
        )
    elif stopped:
        console.print("[green]All Skyvern services stopped successfully.[/green]")
    else:
        console.print(f"[yellow]{not_found_message}[/yellow]")


@stop_app.command(name="ui")
def stop_ui(
    json_output: bool = typer.Option(False, "--json", help="Output as JSON."),
) -> None:
    """Stop the Skyvern UI servers running on ports 8080 and 9090."""
    if not json_output:
        console.print(Panel("[bold red]Stopping Skyvern UI Servers...[/bold red]", border_style="red"))

    killed_8080 = stop_port(8080, "Skyvern UI server (port 8080)", quiet=json_output)

    killed_9090 = stop_port(9090, "Skyvern UI server (port 9090)", quiet=json_output)

    stopped = killed_8080 or killed_9090
    not_found_message = "No Skyvern UI servers found running on ports 8080 or 9090."
    if json_output:
        _emit_stop_result(
            action="stop.ui",
            payload={"stopped": stopped, "services": ["ui", "ui-dev"]},
            stopped=stopped,
            not_found_message=not_found_message,
        )
    elif stopped:
        console.print("[green]Skyvern UI servers stopped successfully.[/green]")
    else:
        console.print(f"[yellow]{not_found_message}[/yellow]")


@stop_app.command(name="server")
def stop_server(
    port: int = typer.Option(8000, "--port", "-p", help="Port number for the Skyvern API server"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON."),
) -> None:
    """Stop the Skyvern API server running on the specified port (default: 8000)."""
    if not json_output:
        console.print(Panel(f"[bold red]Stopping Skyvern API Server (port {port})...[/bold red]", border_style="red"))

    stopped = stop_port(port, f"Skyvern API server (port {port})", quiet=json_output)
    not_found_message = f"No Skyvern API server found running on port {port}."
    if json_output:
        _emit_stop_result(
            action="stop.server",
            payload={"stopped": stopped, "port": port},
            stopped=stopped,
            not_found_message=not_found_message,
        )
    elif stopped:
        console.print(f"[green]Skyvern API server on port {port} stopped successfully.[/green]")
    else:
        console.print(f"[yellow]{not_found_message}[/yellow]")


@stop_app.command(name="docker")
def stop_docker() -> None:
    """Stop Skyvern Docker Compose services.

    Examples:
      skyvern stop docker
    """
    console.print(Panel("[bold red]Stopping Skyvern Docker Compose...[/bold red]", border_style="red"))
    try:
        subprocess.run(["docker", "compose", "down"], check=True)
        console.print("[green]Skyvern Docker Compose services stopped.[/green]")
    except FileNotFoundError:
        console.print("[bold red]Docker is not installed.[/bold red]")
        raise typer.Exit(1)
    except subprocess.CalledProcessError as e:
        console.print(f"[bold red]Failed to stop Docker Compose: {e}[/bold red]")
        raise typer.Exit(1)
