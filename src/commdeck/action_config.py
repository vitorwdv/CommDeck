"""Load declarative application and action definitions from actions.toml.

Flight loads the complete private ``state/config/actions.toml`` at takeoff and
uses its action names to validate commands.toml and dispatch actions. Public
``config/actions.toml`` defaults are copied only when the private file is
missing. Edit the private files and restart Flight to add or change actions;
there is no application, action-name, process, or URL registry in Python.

Applications declare an installed name, exact process name (without .exe),
and title substring. Optional Windows app_id or Edge PWA fields select bounded
launch adapters. All launch identities and provider URLs belong in TOML;
launch fields do not accept shell command strings, arbitrary argument lists,
executable paths, or Python callables. Installed-name lookup uses Flight's
application cache.

Actions either open an absolute HTTPS URL in Edge or refer to an application
and send at most 16 key steps. Chords use the shared Windows key translator;
see keyboard_keys and docs/manual.md for supported keys and URL/launch rules.
Defaults supply timeout_ms, focus_wait_ms, and step_wait_ms. Application actions override
these; steps override wait_after_ms. The final step's wait is unused. Timing
is bounded and foreground checks cannot be disabled. Empty registries are
valid, but every command's action reference must resolve at startup.

Configuring applications and HTTPS destinations explicitly chooses where
CommDeck may open windows and inject the configured shortcuts. Use only trusted
definitions: key sequences can submit input and change external application
state. No input or usage history is recorded; external applications retain
their own network, audio, and privacy behavior.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from commdeck.configuration import ConfigurationError, config_path, read_toml
from commdeck.keyboard_keys import virtual_keys_for_action


@dataclass(frozen=True)
class ActionApplication:
    """Identify an installed application and its expected window."""

    installed_name: str
    process: str
    title_contains: str
    app_id: str | None = None
    edge_app_id: str | None = None
    edge_profile: str | None = None
    launch_url: str | None = None


@dataclass(frozen=True)
class ActionStep:
    """Describe one key chord and the delay before the following step."""

    keys: tuple[str, ...]
    wait_after_ms: int


@dataclass(frozen=True)
class ActionDefinition:
    """Describe one configured URL or application workflow."""

    application: str | None
    steps: tuple[ActionStep, ...]
    timeout_ms: int
    focus_wait_ms: int
    url: str | None = None


@dataclass(frozen=True)
class ActionConfig:
    """Hold validated applications and the configured action registry."""

    applications: Mapping[str, ActionApplication]
    actions: Mapping[str, ActionDefinition]


def _table(
    value: object, allowed: set[str], label: str,
) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - allowed:
        raise ConfigurationError(f"actions.toml: invalid fields in {label}")
    return value


def _text(
    data: dict[str, Any], key: str, label: str, maximum: int = 256,
) -> str:
    value = data.get(key)
    if (
        not isinstance(value, str) or not value.strip()
        or len(value) > maximum or any(ord(char) < 32 for char in value)
    ):
        raise ConfigurationError(f"actions.toml: {label}.{key} requires text")
    return value.strip()


def _timing(
    data: dict[str, Any], key: str, default: int, minimum: int = 0,
) -> int:
    value = data.get(key, default)
    if type(value) is not int or not minimum <= value <= 30_000:
        raise ConfigurationError(
            f"actions.toml: {key} must be {minimum}..30000 milliseconds"
        )
    return value


def _identifier(value: str) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value):
        raise ConfigurationError(
            "actions.toml: names must use lowercase snake_case"
        )


def validate_https_url(value: str) -> str:
    """Validate an absolute HTTPS destination without embedded credentials."""

    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "https" and parsed.hostname
            and parsed.username is None and parsed.password is None
            and not any(char.isspace() or ord(char) < 32 for char in value)
            and "\\" not in value
            and (parsed.port is None or 1 <= parsed.port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ConfigurationError(
            "actions.toml: absolute HTTPS URLs only, without credentials"
        )
    return value


def load_action_config(path: Path | None = None) -> ActionConfig:
    """Read and validate every action before any desktop operation occurs."""

    resolved = path if path is not None else config_path("actions.toml")
    try:
        data = read_toml(resolved)
    except OSError as error:
        raise ConfigurationError(
            f"Unable to read actions.toml: {resolved}"
        ) from error
    _table(data, {"defaults", "applications", "actions"}, "root")
    defaults = _table(
        data.get("defaults", {}),
        {"timeout_ms", "focus_wait_ms", "step_wait_ms"}, "defaults",
    )
    timeout = _timing(defaults, "timeout_ms", 5000, 100)
    focus = _timing(defaults, "focus_wait_ms", 150, 1)
    delay = _timing(defaults, "step_wait_ms", 200)
    raw_apps = data.get("applications", {})
    raw_actions = data.get("actions", {})
    if not isinstance(raw_apps, dict) or not isinstance(raw_actions, dict):
        raise ConfigurationError(
            "actions.toml: applications/actions require tables"
        )
    applications = {}
    for name, raw in raw_apps.items():
        _identifier(name)
        entry = _table(
            raw, {"installed_name", "process", "title_contains", "app_id",
                  "edge_app_id", "edge_profile", "launch_url"}, name,
        )
        installed = _text(entry, "installed_name", name)
        process = _text(entry, "process", name)
        title = _text(entry, "title_contains", name)
        if not re.fullmatch(r"[\w.-]+", process):
            raise ConfigurationError(
                "actions.toml: process must be a process name"
            )
        app_id = _text(entry, "app_id", name) if "app_id" in entry else None
        if app_id is not None and not re.fullmatch(
            r"[A-Za-z0-9_.!{}-]+", app_id,
        ):
            raise ConfigurationError("actions.toml: invalid Windows app_id")
        edge_fields = (
            {"edge_app_id", "edge_profile", "launch_url"} & entry.keys()
        )
        edge_id = profile = launch_url = None
        if edge_fields:
            if (
                app_id or len(edge_fields) != 3
                or process.casefold() != "msedge"
            ):
                raise ConfigurationError(
                    "actions.toml: invalid Edge PWA launch fields"
                )
            edge_id = _text(entry, "edge_app_id", name)
            profile = _text(entry, "edge_profile", name)
            launch_url = validate_https_url(
                _text(entry, "launch_url", name, 8192),
            )
            if not re.fullmatch(r"[a-p]{32}", edge_id):
                raise ConfigurationError("actions.toml: invalid Edge app ID")
            if not re.fullmatch(r"[A-Za-z0-9_ -]+", profile):
                raise ConfigurationError(
                    "actions.toml: invalid Edge profile name"
                )
        applications[name] = ActionApplication(
            installed, process, title, app_id, edge_id, profile, launch_url,
        )
    actions = {}
    for name, raw in raw_actions.items():
        _identifier(name)
        if not isinstance(raw, dict):
            raise ConfigurationError(f"actions.toml: {name} requires a table")
        if "url" in raw:
            entry = _table(raw, {"url", "browser"}, name)
            url = validate_https_url(_text(entry, "url", name, 8192))
            if entry.get("browser") != "edge":
                raise ConfigurationError("actions.toml: browser must be edge")
            actions[name] = ActionDefinition(None, (), timeout, focus, url)
            continue
        entry = _table(
            raw, {"application", "steps", "timeout_ms", "focus_wait_ms",
                  "step_wait_ms"}, name,
        )
        application_name = _text(entry, "application", name)
        if application_name not in applications:
            raise ConfigurationError(
                f"actions.toml: unknown application in {name}"
            )
        action_timeout = _timing(entry, "timeout_ms", timeout, 100)
        action_focus = _timing(entry, "focus_wait_ms", focus, 1)
        action_delay = _timing(entry, "step_wait_ms", delay)
        raw_steps = entry.get("steps", [])
        if not isinstance(raw_steps, list) or len(raw_steps) > 16:
            raise ConfigurationError(
                "actions.toml: steps must be a list of up to 16 tables"
            )
        steps = []
        for raw_step in raw_steps:
            step = _table(raw_step, {"keys", "wait_after_ms"}, f"{name} step")
            keys = step.get("keys")
            if (
                not isinstance(keys, list) or not 1 <= len(keys) <= 5
                or any(not isinstance(key, str) for key in keys)
            ):
                raise ConfigurationError(
                    "actions.toml: keys requires 1..5 key names"
                )
            normalized = tuple(key.upper() for key in keys)
            if virtual_keys_for_action(normalized) is None:
                raise ConfigurationError(
                    "actions.toml: unsupported key or chord"
                )
            steps.append(ActionStep(
                normalized, _timing(step, "wait_after_ms", action_delay),
            ))
        planned_wait = action_focus + sum(
            step.wait_after_ms for step in steps[:-1]
        )
        if planned_wait >= action_timeout:
            raise ConfigurationError(
                f"actions.toml: {name} delays exceed timeout_ms"
            )
        actions[name] = ActionDefinition(
            application_name, tuple(steps), action_timeout, action_focus,
        )
    return ActionConfig(
        MappingProxyType(applications), MappingProxyType(actions),
    )
