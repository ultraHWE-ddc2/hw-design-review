"""Launcher for the hwreview command line.

Works under ``python -I`` (isolated mode), which ignores PYTHONPATH and does not
add the script's directory to sys.path: the launcher adds its own directory
explicitly, so the package next to it is the one that runs.

    python -I scripts/hwreview_cli.py --help
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hwreview.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
