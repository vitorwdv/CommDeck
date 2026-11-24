"""Run CommDeck from its shared Python entry point.

With no arguments, start Flight and its existing single-instance runtime.
The --utility option runs one utility panel independently; it uses the same
source modules as Flight and the utility's thin script. Some of these panels
run in Flight's process during normal Deck dispatch.
Panel-specific arguments follow --utility NAME, including Workspace's
--load-only option. Theme accepts no additional arguments. The root launcher
also forwards explicit arguments here. No arguments or input are persisted
by this entry point. Windows is required for desktop operations.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence


def main(arguments: Sequence[str] | None = None) -> int:
    """Start Flight or dispatch one independently run utility panel."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--utility",
        choices=("color_picker", "date_time", "files", "theme", "workspace"),
        help="run a utility panel instead of the background runtime",
    )
    options, remaining = parser.parse_known_args(arguments)
    if options.utility == "color_picker":
        from commdeck.color_picker import main as run
        return run(remaining)
    if options.utility == "date_time":
        from commdeck.date_time import main as run
        return run(remaining)
    if options.utility == "files":
        from commdeck.files import main as run
        return run(remaining)
    if options.utility == "workspace":
        from commdeck.workspace import main as run
        return run(remaining)
    if remaining:
        parser.error("unrecognized arguments: " + " ".join(remaining))
    if options.utility == "theme":
        from commdeck.theme import main as run
        return run()
    from commdeck.flight import main as run
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
