"""matrix gateway — start, stop, status, restart, logs."""

import json
import os
import signal
import subprocess
import sys
import time
from cli.home import checkout, home, module_command

# ── Paths ────────────────────────────────────────────────────────────────────

# A clone keeps these at its root, as it always has; an installed package
# keeps them in ~/.matrix, or $MATRIX_HOME (cli/home.py says why). The gateway
# runs with that folder as its working directory, so it reads the config, the
# .env and data/ there.
CHECKOUT = checkout()
HOME_DIR = home()
PID_FILE = HOME_DIR / "data" / "gateway.pid"
LOG_FILE = HOME_DIR / "data" / "gateway.log"
# The port `matrix gateway start --port` handed the gateway, kept beside its
# PID so that status, health and restart reach the gateway that is running
# rather than the port the config names.
PORT_FILE = HOME_DIR / "data" / "gateway.port"
CONFIG_FILE = HOME_DIR / "matrix.config.json"

# ── Colors ───────────────────────────────────────────────────────────────────

BOLD = "\033[1m"
CYAN = "\033[36m"
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
DIM = "\033[2m"
NC = "\033[0m"


def _info(msg: str) -> None:
    print(f"{GREEN}[matrix]{NC} {msg}")


def _warn(msg: str) -> None:
    print(f"{YELLOW}[matrix]{NC} {msg}")


def _error(msg: str) -> None:
    print(f"{RED}[matrix]{NC} {msg}", file=sys.stderr)


# ── PID management ───────────────────────────────────────────────────────────

def _read_pid() -> int | None:
    if not PID_FILE.exists():
        return None
    try:
        pid = int(PID_FILE.read_text().strip())
        # Check if process is actually alive
        os.kill(pid, 0)
        return pid
    except (ValueError, ProcessLookupError, PermissionError):
        PID_FILE.unlink(missing_ok=True)
        return None


def _write_pid(pid: int) -> None:
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(pid))


def _write_started_port(port: int | None) -> None:
    if port is None:
        PORT_FILE.unlink(missing_ok=True)
    else:
        PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
        PORT_FILE.write_text(str(port))


def _remove_pid() -> None:
    PID_FILE.unlink(missing_ok=True)
    PORT_FILE.unlink(missing_ok=True)


def _read_started_port() -> int | None:
    """The port a running gateway was started on with --port, or None."""
    if not PORT_FILE.exists() or _read_pid() is None:
        return None
    try:
        return int(PORT_FILE.read_text().strip())
    except ValueError:
        return None


# ── Config ───────────────────────────────────────────────────────────────────

def _load_config() -> dict:
    if not CONFIG_FILE.exists():
        return {}
    return json.loads(CONFIG_FILE.read_text())


def _env_port(env) -> int | None:
    """The port the environment gives the gateway: PORT, then MATRIX_PORT.

    The same order, and the same tolerance of a value that is not a number,
    as gateway/server.py's _apply_env_overrides.
    """
    value = env.get("PORT") or env.get("MATRIX_PORT")
    if value:
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _get_host_port(env=None) -> tuple[str, int]:
    """Where the gateway listens: what it was started on with --port, else
    what it reads itself — MATRIX_HOST and PORT / MATRIX_PORT over the config's
    gateway.host and gateway.port."""
    env = os.environ if env is None else env
    config = _load_config()
    gw = config.get("gateway", {}) or {}
    host = env.get("MATRIX_HOST") or gw.get("host", "0.0.0.0")
    port = _read_started_port() or _env_port(env) or gw.get("port", 18790)
    return host, port


def _health_url(host: str, port: int) -> str:
    """The /health address of a gateway listening on host:port. A gateway on
    every interface (0.0.0.0, ::, or no host) is asked on localhost."""
    if host in ("", "0.0.0.0", "::", "[::]"):
        host = "localhost"
    elif ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}/health"


def _uptime(data) -> str | None:
    """How long the gateway has been up, as "3h 12m", when its answer says.

    /health (gateway/server.py handle_health) carries no uptime: that is in
    the key-gated /status. Both commands that read /health printed "0h 0m"
    for the field it never sends; they now print it only when it is there.
    """
    if not isinstance(data, dict):
        return None
    uptime = data.get("uptime_seconds")
    if isinstance(uptime, bool) or not isinstance(uptime, (int, float)):
        return None
    return f"{int(uptime // 3600)}h {int((uptime % 3600) // 60)}m"


def _server_command() -> list[str]:
    """How the gateway process is started.

    From a clone: its .venv's interpreter when there is one, as always, and
    `-m gateway.server` resolved from the clone's root. From an installed
    package: the interpreter this command runs under, with the install's
    folder kept off the import path (cli/home.py).
    """
    if CHECKOUT is not None:
        venv_python = CHECKOUT / ".venv" / "bin" / "python3"
        python = str(venv_python) if venv_python.exists() else sys.executable
        return [python, "-m", "gateway.server"]
    return module_command("gateway.server")


# ── Commands ─────────────────────────────────────────────────────────────────

def cmd_start(args) -> None:
    """Start the gateway server."""
    existing = _read_pid()
    if existing:
        _error(f"Gateway is already running (PID {existing}).")
        _info(f"Use {CYAN}matrix gateway restart{NC} to restart it.")
        sys.exit(1)

    if not CONFIG_FILE.exists():
        _warn("No configuration found.")
        _info(f"Run {CYAN}matrix setup{NC} first, or create {CONFIG_FILE}")
        sys.exit(1)

    host, port = _get_host_port()
    command = _server_command()

    # --port is handed to the gateway as PORT, the variable it reads first
    # (gateway/server.py _apply_env_overrides). It used to be parsed and
    # dropped, so the gateway came up on the config's port whatever was asked.
    env = os.environ.copy()
    override = getattr(args, "port", None)
    if override is not None:
        port = override
        env["PORT"] = str(override)

    if args.daemon:
        # Background mode
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        log_fd = open(LOG_FILE, "a")

        # A daemon reads nothing: it does not keep the terminal's input, or
        # the input of the script that started it, open after this returns.
        proc = subprocess.Popen(
            command,
            cwd=str(HOME_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log_fd,
            stderr=log_fd,
            env=env,
            start_new_session=True,
        )
        _write_pid(proc.pid)
        _write_started_port(override)

        # Wait briefly to confirm it started
        time.sleep(1.5)
        if proc.poll() is not None:
            _error("Gateway failed to start. Check logs:")
            _info(f"  {CYAN}matrix gateway logs{NC}")
            _remove_pid()
            sys.exit(1)

        print()
        print(f"  {CYAN}{BOLD}The Matrix Gateway{NC}")
        print(f"  {DIM}{'─' * 40}{NC}")
        _info(f"Running in background (PID {proc.pid})")
        _info(f"Listening on {BOLD}http://{host}:{port}{NC}")
        _info(f"Logs: {LOG_FILE}")
        print()
        _info(f"Stop with:    {CYAN}matrix gateway stop{NC}")
        _info(f"View logs:    {CYAN}matrix gateway logs{NC}")
        _info(f"Check status: {CYAN}matrix gateway status{NC}")
        print()
    else:
        # Foreground mode — clean output, logs go to file
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        log_fd = open(LOG_FILE, "a")

        if not getattr(args, "verbose", False):
            env["MATRIX_LOG_LEVEL"] = "WARNING"

        proc = subprocess.Popen(
            command,
            cwd=str(HOME_DIR),
            stdout=log_fd,
            stderr=subprocess.PIPE,
            env=env,
        )
        _write_pid(proc.pid)
        _write_started_port(override)

        # Wait briefly to confirm it started
        time.sleep(1.5)
        if proc.poll() is not None:
            stderr_out = proc.stderr.read().decode() if proc.stderr else ""
            log_fd.close()
            _error("Gateway failed to start.")
            if stderr_out.strip():
                print(stderr_out.strip(), file=sys.stderr)
            _info(f"Check logs: {CYAN}matrix gateway logs{NC}")
            _remove_pid()
            sys.exit(1)

        print()
        print(f"  {CYAN}{BOLD}┌──────────────────────────────────┐{NC}")
        print(f"  {CYAN}{BOLD}│     The Matrix Gateway — Live      │{NC}")
        print(f"  {CYAN}{BOLD}└──────────────────────────────────┘{NC}")
        print()
        _info(f"Listening on {BOLD}http://{host}:{port}{NC}")
        print(f"  {GREEN}●{NC} Gateway ready")
        print()
        _info(f"Logs:  {DIM}{LOG_FILE}{NC}")
        _info("Press Ctrl+C to stop")
        print()

        try:
            # Monitor subprocess — every line goes to the log file; lines that
            # mention ERROR/CRITICAL/FATAL, and lines that mention WARNING, are
            # also shown in the terminal. (This said "forward only errors", and
            # warnings are forwarded too; the match is a substring, so a line
            # that merely contains the word is shown as well.)
            while proc.poll() is None:
                if proc.stderr:
                    line = proc.stderr.readline()
                    if line:
                        decoded = line.decode().strip()
                        log_fd.write(decoded + "\n")
                        log_fd.flush()
                        # Show warnings/errors to user
                        if any(k in decoded.upper() for k in ("ERROR", "CRITICAL", "FATAL")):
                            _error(decoded)
                        elif "WARNING" in decoded.upper():
                            _warn(decoded)
                else:
                    time.sleep(0.5)
        except KeyboardInterrupt:
            print()
            _info("Stopping gateway...")
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            _info("Gateway stopped.")
        finally:
            _remove_pid()
            log_fd.close()
            if proc.poll() is not None and proc.returncode and proc.returncode != 0:
                sys.exit(proc.returncode)


def cmd_stop(args) -> None:
    """Stop the gateway server."""
    pid = _read_pid()
    if not pid:
        _warn("Gateway is not running.")
        return

    _info(f"Stopping gateway (PID {pid})...")

    try:
        os.kill(pid, signal.SIGTERM)

        # Wait for graceful shutdown (up to 10 seconds)
        for _ in range(20):
            try:
                os.kill(pid, 0)
                time.sleep(0.5)
            except ProcessLookupError:
                break
        else:
            # Force kill if still running
            _warn("Graceful shutdown timed out. Sending SIGKILL...")
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    except ProcessLookupError:
        pass

    _remove_pid()
    _info("Gateway stopped.")


def cmd_status(args) -> None:
    """Check gateway status."""
    pid = _read_pid()
    host, port = _get_host_port()

    if not pid:
        print(f"  {RED}●{NC} Gateway is {RED}not running{NC}")
        print()
        _info(f"Start with: {CYAN}matrix gateway start{NC}")
        return

    print(f"  {GREEN}●{NC} Gateway is {GREEN}running{NC}")
    print(f"  {DIM}PID:{NC}  {pid}")
    print(f"  {DIM}URL:{NC}  http://{host}:{port}")

    if LOG_FILE.exists():
        size = LOG_FILE.stat().st_size
        if size > 1024 * 1024:
            print(f"  {DIM}Logs:{NC} {size / 1024 / 1024:.1f} MB")
        else:
            print(f"  {DIM}Logs:{NC} {size / 1024:.1f} KB")

    # Try a health check
    try:
        import urllib.request
        req = urllib.request.urlopen(_health_url(host, port), timeout=3)
        if req.status == 200:
            data = json.loads(req.read())
            uptime = _uptime(data)
            if uptime:
                print(f"  {DIM}Up:{NC}   {uptime}")
            print(f"  {GREEN}●{NC} Health: {GREEN}OK{NC}")
        else:
            print(f"  {YELLOW}●{NC} Health: responded with {req.status}")
    except Exception:
        print(f"  {YELLOW}●{NC} Health: could not reach /health endpoint")
    print()


def cmd_restart(args) -> None:
    """Restart the gateway server, on the port it was started on with --port
    if it was."""
    pid = _read_pid()
    if getattr(args, "port", None) is None:
        args.port = _read_started_port()
    if pid:
        _info("Stopping current instance...")
        cmd_stop(args)
        time.sleep(1)

    args.daemon = True
    cmd_start(args)


def cmd_logs(args) -> None:
    """Tail gateway logs."""
    if not LOG_FILE.exists():
        _warn("No log file found.")
        _info("Gateway may not have been started in daemon mode.")
        return

    lines = args.lines or 50
    follow = args.follow

    if follow:
        _info(f"Tailing {LOG_FILE} (Ctrl+C to stop)...")
        try:
            proc = subprocess.run(
                ["tail", f"-n{lines}", "-f", str(LOG_FILE)],
            )
        except KeyboardInterrupt:
            print()
    else:
        _info(f"Last {lines} lines from {LOG_FILE}:")
        print()
        subprocess.run(["tail", f"-n{lines}", str(LOG_FILE)])


# ── Register ─────────────────────────────────────────────────────────────────

def register_gateway_commands(subparsers) -> None:
    gw = subparsers.add_parser(
        "gateway",
        help="Manage the gateway server",
        description="Start, stop, and manage the Matrix gateway server.",
    )
    gw_sub = gw.add_subparsers(dest="gateway_command", metavar="<action>")

    # start
    start = gw_sub.add_parser("start", help="Start the gateway server")
    start.add_argument(
        "-d", "--daemon", action="store_true",
        help="Run in background (daemon mode)",
    )
    start.add_argument(
        "-p", "--port", type=int, default=None,
        help="Override gateway port",
    )
    start.add_argument(
        "-v", "--verbose", action="store_true",
        help="Show full server logs in the terminal",
    )
    start.set_defaults(func=cmd_start)

    # stop
    stop = gw_sub.add_parser("stop", help="Stop the gateway server")
    stop.set_defaults(func=cmd_stop)

    # status
    status = gw_sub.add_parser("status", help="Check gateway status")
    status.set_defaults(func=cmd_status)

    # restart
    restart = gw_sub.add_parser(
        "restart", help="Restart the gateway (in the background)")
    restart.add_argument(
        "-p", "--port", type=int, default=None,
        help="Override gateway port (default: the port it was started on)",
    )
    restart.set_defaults(func=cmd_restart, daemon=True)

    # logs
    logs = gw_sub.add_parser("logs", help="View gateway logs")
    logs.add_argument(
        "-n", "--lines", type=int, default=50,
        help="Number of lines to show (default: 50)",
    )
    logs.add_argument(
        "-f", "--follow", action="store_true",
        help="Follow log output in real time",
    )
    logs.set_defaults(func=cmd_logs)

    # If no subcommand given, show gateway help
    gw.set_defaults(func=lambda a: gw.print_help())
