"""Allow ``python -m hwreview`` when the scripts directory is on sys.path."""

import sys

from .cli import main

sys.exit(main())
