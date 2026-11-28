"""Load Deck commands and the Liftoff shortcut from TOML configuration.

``state/config/commands.toml`` is the private source of truth for Deck activation
and commands. The ``[liftoff]`` section names one physical key or a
``+``-separated chord of up to five keys that opens Deck. Letters, digits,
function keys, navigation and editing keys, modifiers, Windows and application
keys, numeric-keypad keys, media keys, and ABNT2 punctuation keys are supported.
For example, ``]``, ``CTRL+SPACE``, and ``CTRL+]`` are valid.
Schema version 5 is current. Each ``[[commands]]`` entry records text typed in
Deck, a user-visible name, a bounded one-word operation, a validated dispatch
target, and whether the command is enabled. Service commands are limited to
Keep Awake, Keep Active, Windows Startup, Workspace Startup, Taskbar Numbers,
Microphone, Sound, Restart Flight, and Stop Flight. Command Map reports live
toggle states;
unavailable audio devices show #unavailable. Keep Awake and Keep Active may set
``start_enabled = true`` to activate at Flight takeoff; both do so in the
checked-in defaults. Set this field to false or omit it to start the service
off. These session toggles remain in memory and are not written back to TOML.
Other Service choices may persist in Windows or the private workspace
preference. Flight validates every entry at startup
and keeps the commands in memory, sorted by operation and then command.
Action targets resolve against the same actions.toml snapshot passed to the
runner; built-in module, panel, and service targets remain fixed. Action names
must not collide with built-in targets, and dangling references are rejected.
Editing configuration takes effect after Flight restarts; configuration can
never name Python callables or execute arbitrary code. General keyboard input
is neither recorded nor persisted.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from commdeck.configuration import (
    ConfigurationError,
    config_path,
    read_toml,
)
from commdeck.action_config import ActionConfig, load_action_config
from commdeck.keyboard_keys import (
    virtual_key_for_shortcut, virtual_keys_for_shortcut,
)


COMMAND_CONFIG_VERSION = 5

SUPPORTED_TARGETS = {
    "module": frozenset(
        {"applications", "files", "date_time", "color_picker", "workspace", "theme"}
    ),
    "panel": frozenset({"taskbar_map", "command_map", "print_key"}),
    "service": frozenset(
        {"keep_awake", "keep_active", "windows_startup", "exit_flight",
         "microphone", "sound", "taskbar_numbers", "workspace_startup",
         "restart_flight"}
    ),
    "action": frozenset(),
}

SESSION_SERVICE_TARGETS = frozenset({"keep_awake", "keep_active"})

@dataclass(frozen=True, slots=True)
class LiftoffShortcut:
    """Describe the physical shortcut that opens Deck."""

    shortcut: str


@dataclass(frozen=True, slots=True)
class Command:
    """Describe one configured Deck command."""

    command: str
    name: str
    operation: str
    target: str
    enabled: bool = True
    start_enabled: bool = False


def _command_sort_key(command: Command) -> tuple[str, str]:
    operation = (
        "x"
        if command.target == "exit_flight"
        else command.operation.replace("_", " ").casefold()
    )
    return operation, command.command.casefold()


@dataclass(frozen=True, slots=True)
class CommandConfig:
    """Hold one Liftoff shortcut and validated Deck commands."""

    liftoff: LiftoffShortcut
    commands: tuple[Command, ...]

    @property
    def active_commands(self) -> tuple[Command, ...]:
        """Return enabled commands in their in-memory sort order."""

        return tuple(command for command in self.commands if command.enabled)

    @property
    def command_bindings(self) -> dict[str, str]:
        """Map normalized command text to a validated dispatch target."""

        return {
            command.command: command.target
            for command in self.active_commands
        }

    @property
    def names(self) -> dict[str, str]:
        """Map enabled dispatch targets to user-visible names."""

        return {
            command.target: command.name
            for command in self.active_commands
        }

    @property
    def start_enabled_services(self) -> tuple[str, ...]:
        """Return enabled session services selected for Flight takeoff."""

        return tuple(
            command.target
            for command in self.active_commands
            if command.start_enabled
        )

    @property
    def liftoff_shortcut(self) -> str:
        """Return the configured physical Liftoff shortcut."""

        return self.liftoff.shortcut

    @property
    def liftoff_virtual_keys(self) -> tuple[int, ...]:
        """Return the virtual keys in the configured Liftoff shortcut."""

        virtual_keys = virtual_keys_for_shortcut(self.liftoff_shortcut)
        if virtual_keys is None:
            raise ConfigurationError(
                f"Unsupported Liftoff shortcut: {self.liftoff_shortcut!r}"
            )
        return virtual_keys

_cache: dict[
    tuple[Path, frozenset[str]], tuple[tuple[int, int], CommandConfig]
] = {}


def _required_text(entry: Mapping[str, object], field: str, label: str) -> str:
    value = entry.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(
            f"{label} requires non-empty string {field!r}"
        )
    return value.strip()


def _parse_command_config(
    data: Mapping[str, object], action_targets: frozenset[str],
) -> CommandConfig:
    if data.get("version") != COMMAND_CONFIG_VERSION:
        raise ConfigurationError(
            "commands.toml is incompatible; replace it with the current "
            f"defaults or update it to version = {COMMAND_CONFIG_VERSION}"
        )

    raw_liftoff = data.get("liftoff")
    if not isinstance(raw_liftoff, dict):
        raise ConfigurationError("commands.toml requires a [liftoff] table")
    liftoff_shortcut = _required_text(
        raw_liftoff, "shortcut", "Liftoff"
    ).upper()
    if virtual_keys_for_shortcut(liftoff_shortcut) is None:
        raise ConfigurationError(
            f"Unsupported Liftoff shortcut: {liftoff_shortcut!r}"
        )

    raw_commands = data.get("commands")
    if not isinstance(raw_commands, list) or not raw_commands:
        raise ConfigurationError(
            "commands.toml requires at least one [[commands]] entry"
        )

    commands: list[Command] = []
    seen_commands: set[str] = set()
    for index, raw_command in enumerate(raw_commands, start=1):
        if not isinstance(raw_command, dict):
            raise ConfigurationError(
                f"Command entry {index} must be a TOML table"
            )
        command_text = _required_text(
            raw_command, "command", f"Command entry {index}"
        ).upper()
        name = _required_text(raw_command, "name", f"Command {command_text!r}")
        operation = _required_text(
            raw_command, "operation", f"Command {command_text!r}"
        )
        target = _required_text(
            raw_command, "target", f"Command {command_text!r}"
        )
        enabled = raw_command.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigurationError(
                f"Command {command_text!r} requires boolean 'enabled'"
            )
        has_start_enabled = "start_enabled" in raw_command
        start_enabled = raw_command.get("start_enabled", False)
        if not isinstance(start_enabled, bool):
            raise ConfigurationError(
                f"Command {command_text!r} requires boolean 'start_enabled'"
            )
        if operation not in SUPPORTED_TARGETS:
            raise ConfigurationError(
                f"Command {command_text!r} has unsupported operation {operation!r}"
            )
        targets = (action_targets if operation == "action"
                   else SUPPORTED_TARGETS[operation])
        if target not in targets:
            raise ConfigurationError(
                f"Command {command_text!r} cannot use target {target!r} "
                f"with operation {operation!r}"
            )
        if has_start_enabled and (
            operation != "service" or target not in SESSION_SERVICE_TARGETS
        ):
            raise ConfigurationError(
                f"Command {command_text!r} cannot use 'start_enabled' "
                f"with target {target!r}"
            )
        if start_enabled and not enabled:
            raise ConfigurationError(
                f"Command {command_text!r} cannot start when disabled"
            )
        if command_text in seen_commands:
            raise ConfigurationError(f"Duplicate command: {command_text}")
        seen_commands.add(command_text)
        commands.append(
            Command(
                command_text,
                name,
                operation,
                target,
                enabled,
                start_enabled,
            )
        )
    commands.sort(key=_command_sort_key)
    return CommandConfig(LiftoffShortcut(liftoff_shortcut), tuple(commands))


def load_command_config(
    path: Path | None = None, *, action_config: ActionConfig | None = None,
) -> CommandConfig:
    """Load validated commands, reusing a cache while the file is unchanged."""

    if action_config is None:
        action_config = load_action_config()
    action_targets = frozenset(action_config.actions)
    builtins = set().union(*SUPPORTED_TARGETS.values())
    if action_targets & builtins:
        raise ConfigurationError(
            "actions.toml: action names conflict with built-in targets"
        )
    resolved_path = (path or config_path("commands.toml")).resolve()
    cache_key = (resolved_path, action_targets)
    try:
        stat = resolved_path.stat()
    except OSError as error:
        raise ConfigurationError(
            f"Unable to read command configuration: {resolved_path}"
        ) from error
    fingerprint = (stat.st_mtime_ns, stat.st_size)
    cached = _cache.get(cache_key)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]
    config = _parse_command_config(read_toml(resolved_path), action_targets)
    _cache[cache_key] = (fingerprint, config)
    return config
