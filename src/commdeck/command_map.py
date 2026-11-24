"""Display Deck's enabled command bindings in a passive map.

CM toggles the docked Command Map, whose rows show Command, Name, and Operation
from the live validated TOML registry. Rows show Panel, Module, Action,
then Service, with commands sorted within each operation.
The map draws its rows on one Canvas and updates only changed Service labels.
Its row viewport keeps its full content height whenever it fits beneath Deck
in the active monitor's work area. A vertical scrollbar and mouse wheel
reveal additional rows while the headings stay visible. Scrolling does not
change commands; keyboard input stays in Deck. The physical Liftoff shortcut
is shown by Deck rather than listed as a command.

Service toggle names include their live #on or #off state. Unavailable audio
devices use #unavailable. For Microphone and Sound,
#on means unmuted and #off means muted. State refreshes when the map or Deck
opens, after a Service toggle, and on F5; no background polling is added.
Display-only text
drops unsupported controls and supplementary glyphs; long values show an
ellipsis rather than overlapping adjacent columns. Command input remains
unchanged and is not stored or reported.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from commdeck.commands import CommandConfig, SUPPORTED_TARGETS
from commdeck.taskbar_map import normalize_canvas_text
from commdeck.theme import UI_FONT, apply_theme, configure_scrollbar_styles


DEFAULT_NAMES: dict[str, str] = {
    "applications": "Applications",
    "color_picker": "Color picker",
    "taskbar_map": "Taskbar map",
    "command_map": "Command map",
    "print_key": "Print key overlay",
    "exit_flight": "Stop Flight",
    "keep_awake": "Keep Awake",
    "keep_active": "Keep Active",
    "windows_startup": "Windows Startup",
    "workspace_startup": "Workspace Startup",
}


@dataclass(frozen=True, slots=True)
class CommandLine:
    """Describe one enabled command for the passive map."""

    command: str
    name: str
    operation: str


def _operation_for_target(
    target: str, action_targets: frozenset[str],
) -> str:
    if target in action_targets:
        return "action"
    for operation, targets in SUPPORTED_TARGETS.items():
        if target in targets:
            return operation
    return "unknown"


_OPERATION_ORDER = {
    "Panel": 0,
    "Module": 1,
    "Action": 2,
    "Service": 3,
}


def _display_operation(operation: str) -> str:
    return {
        "panel": "Panel",
        "module": "Module",
        "action": "Action",
        "service": "Service",
    }.get(operation, "Unknown")


def _display_name(
    name: str,
    target: str,
    service_states: Mapping[str, bool | None] | None,
) -> str:
    if service_states is not None and target in service_states:
        if service_states[target] is None:
            return f"{name} #unavailable"
        return f"{name} #{'on' if service_states[target] else 'off'}"
    return name


def build_command_lines(
    command_bindings: Mapping[str, str] | CommandConfig,
    names: Mapping[str, str] = DEFAULT_NAMES,
    service_states: Mapping[str, bool | None] | None = None,
    action_targets: frozenset[str] = frozenset(),
) -> list[CommandLine]:
    """Build lines in display operation order, then by command."""

    if isinstance(command_bindings, CommandConfig):
        lines = [
            CommandLine(
                binding.command,
                _display_name(binding.name, binding.target, service_states),
                _display_operation(binding.operation),
            )
            for binding in command_bindings.active_commands
        ]
    else:
        lines = [
            CommandLine(
                command=command.strip().upper(),
                name=_display_name(
                    names.get(target, target.replace("_", " ").title()),
                    target,
                    service_states,
                ),
                operation=_display_operation(
                    _operation_for_target(target, action_targets),
                ),
            )
            for command, target in command_bindings.items()
        ]
    return sorted(
        lines,
        key=lambda line: (
            _OPERATION_ORDER.get(line.operation, len(_OPERATION_ORDER)),
            line.command.casefold(),
        ),
    )


class CommandMapPanel:
    """Render a passive three-column map of enabled Deck bindings."""

    PANEL_WIDTH = 530
    _COMMAND_WIDTH = 100
    _NAME_WIDTH = 220
    _OPERATION_WIDTH = 180
    _ROW_HEIGHT = 26

    def __init__(
        self,
        parent: object,
        command_bindings: Mapping[str, str] | CommandConfig,
        service_states: Mapping[str, bool | None] | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import font as tkfont
        from tkinter import ttk

        apply_theme(self)
        self._bindings = command_bindings
        self._tk = tk
        self._row_font = tkfont.Font(
            root=parent,
            family=UI_FONT[0],
            size=UI_FONT[1],
        )
        self._name_items: dict[str, int] = {}
        self._displayed_names: dict[str, str] = {}
        self.frame = tk.Frame(
            parent,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        header = tk.Frame(self.frame, background=self._BACKGROUND)
        header.pack(fill="x", padx=14, pady=(10, 5))
        tk.Label(
            header,
            text="COMMAND MAP",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="left")
        column_header = tk.Frame(self.frame, background=self._BACKGROUND)
        column_header.pack(fill="x", padx=14, pady=(0, 4))
        self._add_cell(
            column_header,
            "Command",
            self._COMMAND_WIDTH,
            self._BACKGROUND,
            self._MUTED,
            UI_FONT,
        )
        self._add_cell(
            column_header,
            "Name",
            self._NAME_WIDTH,
            self._BACKGROUND,
            self._MUTED,
            UI_FONT,
        )
        self._add_cell(
            column_header,
            "Operation",
            self._OPERATION_WIDTH,
            self._BACKGROUND,
            self._MUTED,
            UI_FONT,
        )
        lines = build_command_lines(
            command_bindings, service_states=service_states
        )
        self._content_height = max(
            self._ROW_HEIGHT, len(lines) * self._ROW_HEIGHT
        )
        self._viewport_height = self._content_height
        self._chrome_height: int | None = None
        self.canvas = tk.Canvas(
            self.frame,
            width=self._COMMAND_WIDTH + self._NAME_WIDTH + self._OPERATION_WIDTH,
            height=self._viewport_height,
            background=self._PANEL,
            borderwidth=0,
            highlightthickness=0,
            takefocus=False,
            yscrollincrement=self._ROW_HEIGHT,
            scrollregion=(0, 0, 500, self._content_height),
        )
        self.canvas.pack(padx=14, pady=(0, 12))
        configure_scrollbar_styles(parent)
        self.scrollbar = ttk.Scrollbar(
            self.canvas,
            orient="vertical",
            command=self.canvas.yview,
            takefocus=False,
            style="CommDeck.Vertical.TScrollbar",
        )
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self._update_scrollbar()
        self.canvas.bind("<MouseWheel>", self._handle_mouse_wheel)
        self.scrollbar.bind("<MouseWheel>", self._handle_mouse_wheel)
        for index, line in enumerate(lines):
            center_y = index * 26 + 13
            self.canvas.create_text(
                0,
                center_y,
                text=self._canvas_text(line.command, self._COMMAND_WIDTH),
                fill=self._ACCENT,
                font=self._row_font,
                anchor="w",
            )
            self._name_items[line.command] = self.canvas.create_text(
                self._COMMAND_WIDTH,
                center_y,
                text=self._canvas_text(line.name, self._NAME_WIDTH),
                fill=self._TEXT,
                font=self._row_font,
                anchor="w",
            )
            self._displayed_names[line.command] = line.name
            self.canvas.create_text(
                self._COMMAND_WIDTH + self._NAME_WIDTH,
                center_y,
                text=line.operation,
                fill=self._MUTED,
                font=self._row_font,
                anchor="w",
            )

    def _update_scrollbar(self) -> None:
        if self._content_height > self._viewport_height:
            self.scrollbar.place(relx=1, y=0, anchor="ne", relheight=1, width=14)
        else:
            self.scrollbar.place_forget()

    def limit_height(self, maximum_height: int) -> bool:
        """Fit the row viewport into the available dock height; report changes."""

        if self._chrome_height is None:
            self._chrome_height = (
                self.frame.winfo_reqheight() - self.canvas.winfo_reqheight()
            )
        height = max(1, min(
            self._content_height,
            maximum_height - self._chrome_height,
        ))
        if height == self._viewport_height:
            return False
        self._viewport_height = height
        self.canvas.configure(height=height)
        self._update_scrollbar()
        return True

    def _handle_mouse_wheel(self, event: object) -> str:
        delta = event.delta
        if delta:
            units = -int(delta / 120) or (-1 if delta > 0 else 1)
            self.canvas.yview_scroll(units, "units")
        return "break"

    def _add_cell(
        self,
        parent: object,
        text: str,
        width_pixels: int,
        background: str,
        foreground: str,
        font: tuple[object, ...],
    ) -> object:
        cell = self._tk.Frame(
            parent,
            width=width_pixels,
            height=26,
            background=background,
        )
        cell.pack(side="left")
        cell.pack_propagate(False)
        label = self._tk.Label(
            cell,
            text=text,
            background=background,
            foreground=foreground,
            font=font,
            anchor="w",
        )
        label.pack(fill="both")
        return label

    def _canvas_text(self, value: str, width: int) -> str:
        """Fit display text within one column, marking any truncation."""

        text = normalize_canvas_text(value)
        available = width - 8
        if self._row_font.measure(text) <= available:
            return text
        ellipsis = "…"
        available -= self._row_font.measure(ellipsis)
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if self._row_font.measure(text[:middle]) <= available:
                low = middle
            else:
                high = middle - 1
        return text[:low].rstrip() + ellipsis

    def update_service_states(self, states: Mapping[str, bool | None]) -> None:
        """Update changed Service labels without rebuilding the Canvas."""

        for line in build_command_lines(self._bindings, service_states=states):
            if self._displayed_names.get(line.command) != line.name:
                self.canvas.itemconfigure(
                    self._name_items[line.command],
                    text=self._canvas_text(line.name, self._NAME_WIDTH),
                )
                self._displayed_names[line.command] = line.name
