"""matrix CLI — command-line interface for The Matrix."""

import argparse
import sys

from cli.gateway import register_gateway_commands
from cli.info import register_info_commands
from cli.models import register_models_commands


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="matrix",
        description="The Matrix — multi-agent crypto-native platform",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
examples:
  matrix gateway start          Start the gateway server
  matrix gateway start -d       Start in background (daemon)
  matrix gateway start -p 9000  Start on another port than gateway.port
  matrix gateway stop           Stop a running gateway
  matrix gateway status         Check if gateway is running
  matrix gateway restart        Restart the gateway
  matrix gateway logs           Tail gateway logs
  matrix setup                  Run interactive setup
  matrix health                 Quick health check
  matrix config                 Show the config, secrets hidden
  matrix models                 List, check or switch your provider's model
  matrix version                Show version

where it keeps its files:
  Run from a clone, the configuration, the data, and the gateway's PID and
  log stay in the clone. An installed package keeps them in ~/.matrix, or in
  $MATRIX_HOME when that is set.
""",
    )

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    register_gateway_commands(sub)
    register_info_commands(sub)
    register_models_commands(sub)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        sys.exit(0)

    if hasattr(args, "func"):
        try:
            args.func(args)
        except KeyboardInterrupt:
            print("\nInterrupted.")
            sys.exit(130)
    else:
        parser.print_help()
        sys.exit(1)
