"""`python -m karaoke ...`: the same as the `karaoke` command (the desktop app runs it so)."""

import sys

from .cli import main

sys.exit(main())
