"""Allow running `python3 -m sharp_copybot`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
