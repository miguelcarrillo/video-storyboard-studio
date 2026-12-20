"""Run pipeline front ends: ``python -m pipeline tui`` and ``python -m pipeline inbox``."""

from __future__ import annotations

import sys

USAGE = "Usage: python -m pipeline tui\n       python -m pipeline inbox [options]\n       python -m pipeline inbox --help"


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print(USAGE, file=sys.stderr)
        raise SystemExit(2)
    if args[0] in ("--help", "-h"):
        print(USAGE)
        return
    if args[0] == "tui":
        if any(arg in ("--help", "-h") for arg in args[1:]):
            print("Usage: python -m pipeline tui")
            return
        from pipeline.tui import main as tui_main
        tui_main()
        return
    if args[0] == "inbox":
        from pipeline.inbox_cli import main as inbox_main
        raise SystemExit(inbox_main(args[1:]))
    print(f"Unknown command: {args[0]}\n{USAGE}", file=sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
