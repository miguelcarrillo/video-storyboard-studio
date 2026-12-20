"""Run pipeline front ends: ``python -m pipeline tui``."""

from __future__ import annotations

import sys


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print("Usage: python -m pipeline tui", file=sys.stderr)
        raise SystemExit(2)
    if args[0] in ("--help", "-h"):
        print("Usage: python -m pipeline tui")
        return
    if args[0] == "tui":
        if any(arg in ("--help", "-h") for arg in args[1:]):
            print("Usage: python -m pipeline tui")
            return
        from pipeline.tui import main as tui_main
        tui_main()
        return
    print(f"Unknown command: {args[0]}\nUsage: python -m pipeline tui", file=sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
