"""matrix info commands — version, health, setup."""

import json
import os
import subprocess
import sys

from cli.home import checkout, home, make_home, module_command

# A clone keeps its config at its root, as it always has; an installed package
# keeps it in ~/.matrix, or $MATRIX_HOME (cli/home.py says why).
CHECKOUT = checkout()
HOME_DIR = home()
CONFIG_FILE = HOME_DIR / "matrix.config.json"

# ── Colors ───────────────────────────────────────────────────────────────────

BOLD = "\033[1m"
CYAN = "\033[36m"
GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
DIM = "\033[2m"
NC = "\033[0m"

# One source of truth (see runtime/__init__.py); never restate the number.
from runtime import __version__ as VERSION


def _info(msg: str) -> None:
    print(f"{GREEN}[matrix]{NC} {msg}")


def _warn(msg: str) -> None:
    print(f"{YELLOW}[matrix]{NC} {msg}")


def _error(msg: str) -> None:
    print(f"{RED}[matrix]{NC} {msg}", file=sys.stderr)


# ── Commands ─────────────────────────────────────────────────────────────────

def cmd_version(args) -> None:
    """Show version."""
    print(f"The Matrix v{VERSION}")


def cmd_health(args) -> None:
    """Quick health check of the running gateway."""
    if not CONFIG_FILE.exists():
        _error("No config found. Run: matrix setup")
        sys.exit(1)

    # The address the gateway listens on, as `matrix gateway status` reads it:
    # the port it was started on with --port, else MATRIX_HOST and PORT /
    # MATRIX_PORT over the config (cli/gateway.py).
    from cli.gateway import _get_host_port, _health_url
    host, port = _get_host_port()
    url = _health_url(host, port)

    # Only the request is inside the try: a gateway that answered is reachable,
    # whatever its answer holds.
    try:
        import urllib.request
        req = urllib.request.urlopen(url, timeout=5)
        data = json.loads(req.read())
    except Exception:
        print()
        print(f"  {RED}●{NC} {BOLD}Gateway not reachable{NC}")
        print(f"  {DIM}Tried:{NC} {url}")
        print()
        _info(f"Start with: {CYAN}matrix gateway start{NC}")
        sys.exit(1)

    print()
    print(f"  {GREEN}●{NC} {BOLD}Gateway healthy{NC}")
    status = data.get("status", "unknown") if isinstance(data, dict) else "unknown"
    print(f"  {DIM}Status:{NC}  {status}")
    print(f"  {DIM}Port:{NC}    {port}")

    from cli.gateway import _uptime
    uptime = _uptime(data)
    if uptime:
        print(f"  {DIM}Uptime:{NC}  {uptime}")
    if isinstance(data, dict) and data.get("model_provider"):
        print(f"  {DIM}Model:{NC}   {data['model_provider']}")

    # /health lists the enabled agents by name (gateway/server.py handle_health).
    agents = (data.get("agents") if isinstance(data, dict) else None) or []
    if agents:
        print(f"  {DIM}Agents:{NC}  {', '.join(str(name) for name in agents)}")

    print()


def cmd_setup(args) -> None:
    """Run interactive first-boot setup.

    From a clone: the clone's setup.py, under its .venv when there is one. From
    an installed package: the same wizard from the package, writing into the
    install's folder, which is kept off its import path (cli/home.py).
    """
    if CHECKOUT is not None:
        venv_python = CHECKOUT / ".venv" / "bin" / "python3"
        python = str(venv_python) if venv_python.exists() else sys.executable
        proc = subprocess.run([python, str(CHECKOUT / "setup.py")], cwd=str(CHECKOUT))
        sys.exit(proc.returncode)

    make_home(HOME_DIR)
    proc = subprocess.run(module_command("setup.wizard", "--home", str(HOME_DIR)), cwd=str(HOME_DIR))
    sys.exit(proc.returncode)


def cmd_config(args) -> None:
    """Show current configuration (redacted secrets)."""
    if not CONFIG_FILE.exists():
        _error("No config found. Run: matrix setup")
        sys.exit(1)

    config = json.loads(CONFIG_FILE.read_text())

    print(json.dumps(redact_config(config), indent=2))


#: Words that, anywhere in a setting's name, have always had it hidden.
_HIDDEN_WORDS = ("key", "secret", "password", "private")


def _is_hidden(name: str) -> bool:
    """Is the setting called *name* hidden by `matrix config`?

    What the platform itself calls a secret (runtime/config/validation.py
    is_secret_shaped: bot and auth tokens, SMTP passwords, webhook URLs and
    the rest), and every name the command has always hidden. Matching words
    alone let `bot_token`, `auth_token`, `access_token`, `bearer_token`,
    `smtp_pass` and the Discord and Slack webhook URLs through in the clear.
    """
    from runtime.config.validation import is_secret_shaped

    lowered = str(name).lower()
    return is_secret_shaped(lowered) or any(word in lowered for word in _HIDDEN_WORDS)


def redact_config(obj):
    """*obj* with the value of every secret setting replaced by ``***``.

    A secret held as a list is hidden whole. An empty value is left as it
    is, so the output still says what is unset.
    """
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if _is_hidden(k) and isinstance(v, (str, list)) and v:
                out[k] = "***"
            else:
                out[k] = redact_config(v)
        return out
    if isinstance(obj, list):
        return [redact_config(v) for v in obj]
    return obj


# ── Register ─────────────────────────────────────────────────────────────────

def register_info_commands(subparsers) -> None:
    # version
    ver = subparsers.add_parser("version", help="Show version")
    ver.set_defaults(func=cmd_version)

    # health
    health = subparsers.add_parser("health", help="Quick health check")
    health.set_defaults(func=cmd_health)

    # setup
    setup = subparsers.add_parser("setup", help="Run interactive setup")
    setup.set_defaults(func=cmd_setup)

    # config
    cfg = subparsers.add_parser("config", help="Show config (secrets redacted)")
    cfg.set_defaults(func=cmd_config)
