"""Run CommDeck with its customized taskbar button and no console.

Explicit arguments use the shared command-line parser, including --utility
diagnostics. This also supports python -m commdeck from the repository root
on Windows, where this launcher can shadow the src-layout package entry point.
"""

from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parent
PACKAGE_ROOT = PROJECT_ROOT / "src" / "commdeck"

if __name__ == "commdeck":
    # Keep this convenient launcher name from shadowing the src-layout package.
    __path__ = [str(PACKAGE_ROOT)]
else:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))


if __name__ == "__main__":
    if sys.argv[1:]:
        from commdeck.__main__ import main

        raise SystemExit(main())
    from commdeck.flight import main

    raise SystemExit(main(show_taskbar=True))
