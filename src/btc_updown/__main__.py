"""Entry point: ``python -m btc_updown``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
