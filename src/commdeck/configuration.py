"""Initialize and validate private TOML configuration for source runs.

Tracked TOML files in the root ``config`` directory are public defaults.
On first use, each default is copied to the ignored ``state/config``
directory. Existing private files are preserved, and runtime reads and writes
only those private copies. Callers may still pass explicit paths for tests.
Configuration is data only and never executes Python or shell commands.
"""

from __future__ import annotations

import tomllib
from functools import cache
from pathlib import Path
from typing import Any


class ConfigurationError(ValueError):
    """Report invalid or unsupported CommDeck configuration."""


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def default_config_directory() -> Path:
    """Return the tracked directory containing public TOML defaults."""

    return PROJECT_ROOT / "config"


def state_directory() -> Path:
    """Return the ignored directory containing private runtime data."""

    return PROJECT_ROOT / "state"


def initialize_config_directory(
    defaults: Path | None = None,
    destination: Path | None = None,
) -> Path:
    """Copy missing TOML defaults and preserve existing private files."""

    source_directory = defaults or default_config_directory()
    target_directory = destination or state_directory() / "config"
    try:
        sources = tuple(sorted(source_directory.glob("*.toml")))
        if not sources:
            raise ConfigurationError(
                f"No default TOML configuration found: {source_directory}"
            )
        target_directory.mkdir(parents=True, exist_ok=True)
        for source in sources:
            target = target_directory / source.name
            if target.exists():
                continue
            try:
                with target.open("xb") as stream:
                    stream.write(source.read_bytes())
            except FileExistsError:
                pass
    except ConfigurationError:
        raise
    except OSError as error:
        raise ConfigurationError(
            f"Unable to initialize configuration: {target_directory}"
        ) from error
    return target_directory


@cache
def config_directory() -> Path:
    """Return the initialized private configuration directory."""

    return initialize_config_directory()


def config_path(file_name: str) -> Path:
    """Return one private runtime configuration path."""

    return config_directory() / file_name


def read_toml(path: Path) -> dict[str, Any]:
    """Parse one TOML file and add concise path context to failures."""

    try:
        with path.open("rb") as stream:
            return tomllib.load(stream)
    except FileNotFoundError as error:
        raise ConfigurationError(f"Configuration file not found: {path}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigurationError(f"Invalid TOML in {path}: {error}") from error
