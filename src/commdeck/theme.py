"""Load CommDeck themes and provide the Theme selection panel.

Themes and the active selection live in ``state/config/themes.toml``. Open
Theme with ``THEME``; select with a displayed number, Up/Down and Enter, or the
mouse. Escape closes without saving. The chosen theme applies to panels opened
afterward and to any visible Taskbar Numbers in Flight. The selection is
written atomically after validation.

The configuration supports semantic colors and opacity. No keyboard or
clipboard data is stored. Windows and Tk are required. Run the independent
panel with ``uv run --locked python scripts/run_theme.py``.
The panel starts 48 pixels below the usable monitor top, excluding the
taskbar, moving upward only when needed to fit.
Shared scrollbar styles use the same palette, thickness, and interaction
colors in both orientations throughout CommDeck.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from commdeck.configuration import (
    ConfigurationError,
    config_path,
    read_toml,
)


_HEX_COLOR = re.compile(r"#[0-9A-Fa-f]{6}\Z")
_COMMAND_TEXT = re.compile(
    r"(?<!\w)(?:"
    r"Ctrl\+(?:Enter|[A-Z])|Shift\+Enter|Alt\+[A-Z](?:/[A-Z])*|"
    r"F(?:[1-9]|1[0-2])|Enter|Esc|Home|End|↑↓|[↑↓]|"
    r"(?<![–-])[0-9]+(?:[–-][0-9]+)(?![–-][0-9])|"
    r"[A-Z](?:/[A-Z]){1,}|CM"
    r")(?!\w)"
)
UI_FONT = ("Segoe UI", 8)
PANEL_TOP_MARGIN = 48
_COLOR_FIELDS = (
    "background",
    "panel",
    "border",
    "text",
    "muted",
    "accent",
    "light_outline",
    "dark_outline",
)


@dataclass(frozen=True, slots=True)
class ThemePalette:
    """Map semantic CommDeck color roles to Tk-compatible hex colors."""

    background: str
    panel: str
    border: str
    text: str
    muted: str
    accent: str
    light_outline: str
    dark_outline: str
    opacity: float = 1.0

    @property
    def selection_background(self) -> str:
        """Return the standard selected-row and selected-text background."""

        return self.accent

    @property
    def selection_text(self) -> str:
        """Return the configured outline with strongest accent contrast."""

        return max(
            (self.light_outline, self.dark_outline),
            key=lambda color: contrast_ratio(self.accent, color),
        )


@dataclass(frozen=True, slots=True)
class ThemeDefinition:
    """Describe one named selectable theme."""

    key: str
    name: str
    source: str
    palette: ThemePalette


def _relative_luminance(color: str) -> float:
    channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        channel / 12.92
        if channel <= 0.04045
        else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(first: str, second: str) -> float:
    """Return the WCAG contrast ratio between two six-digit hex colors."""

    lighter, darker = sorted(
        (_relative_luminance(first), _relative_luminance(second)),
        reverse=True,
    )
    return (lighter + 0.05) / (darker + 0.05)


@dataclass(frozen=True, slots=True)
class ThemeConfig:
    """Hold the active key and configured themes in file order."""

    active: str
    themes: tuple[ThemeDefinition, ...]

    @property
    def active_theme(self) -> ThemeDefinition:
        """Return the selected theme definition."""

        return next(theme for theme in self.themes if theme.key == self.active)


class ThemeDesktop(Protocol):
    """Describe desktop operations needed by the Theme panel."""

    def cursor_position(self) -> tuple[int, int]: ...
    def screen_bounds_at(self, x_position: int, y_position: int) -> object: ...
    def foreground_window(self) -> int | None: ...
    def focus_window(self, window_handle: int) -> None: ...
    def window_is_foreground(self, window_handle: int) -> bool: ...
    def keep_window_topmost(self, window_handle: int) -> None: ...


_cache: dict[Path, tuple[tuple[int, int], ThemeConfig]] = {}


def _required_text(table: Mapping[str, object], field: str, context: str) -> str:
    value = table.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{context} requires non-empty string {field!r}")
    return value.strip()


def _theme_opacity(table: Mapping[str, object], context: str) -> float:
    value = table.get("opacity", 1.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigurationError(f"{context} opacity must be a number")
    opacity = float(value)
    if not 0.1 <= opacity <= 1.0:
        raise ConfigurationError(
            f"{context} opacity must be between 0.1 and 1.0"
        )
    return opacity


def _parse_theme_config(data: Mapping[str, object]) -> ThemeConfig:
    if data.get("version") != 1:
        raise ConfigurationError("themes.toml requires version = 1")
    active = data.get("active")
    raw_themes = data.get("themes")
    if not isinstance(active, str) or not active.strip():
        raise ConfigurationError("themes.toml requires a non-empty active theme")
    if not isinstance(raw_themes, dict) or not raw_themes:
        raise ConfigurationError(
            "themes.toml requires at least one [themes.NAME] table"
        )

    themes: list[ThemeDefinition] = []
    for key, raw_theme in raw_themes.items():
        if not isinstance(key, str) or not isinstance(raw_theme, dict):
            raise ConfigurationError("Each theme must be a named TOML table")
        context = f"Theme {key!r}"
        colors = {
            field: _required_text(raw_theme, field, context).upper()
            for field in _COLOR_FIELDS
        }
        for field, color in colors.items():
            if _HEX_COLOR.fullmatch(color) is None:
                raise ConfigurationError(
                    f"{context} has invalid {field} color {color!r}"
                )
        themes.append(
            ThemeDefinition(
                key=key,
                name=_required_text(raw_theme, "name", context),
                source=_required_text(raw_theme, "source", context),
                palette=ThemePalette(
                    **colors,
                    opacity=_theme_opacity(raw_theme, context),
                ),
            )
        )
    normalized_active = active.strip()
    if normalized_active not in {theme.key for theme in themes}:
        raise ConfigurationError(f"Unknown active theme: {normalized_active}")
    return ThemeConfig(normalized_active, tuple(themes))


def load_theme_config(path: Path | None = None) -> ThemeConfig:
    """Load themes, reusing a cache while the TOML file is unchanged."""

    resolved_path = (path or config_path("themes.toml")).resolve()
    try:
        stat = resolved_path.stat()
    except OSError as error:
        raise ConfigurationError(
            f"Unable to read theme configuration: {resolved_path}"
        ) from error
    fingerprint = (stat.st_mtime_ns, stat.st_size)
    cached = _cache.get(resolved_path)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]
    config = _parse_theme_config(read_toml(resolved_path))
    _cache[resolved_path] = (fingerprint, config)
    return config


def load_active_theme(path: Path | None = None) -> ThemeDefinition:
    """Return the currently selected theme."""

    return load_theme_config(path).active_theme


def apply_theme(target: object, theme: ThemeDefinition | None = None) -> None:
    """Apply semantic colors to one panel instance's established attributes."""

    palette = (theme or load_active_theme()).palette
    target._BACKGROUND = palette.background
    target._PANEL = palette.panel
    target._BORDER = palette.border
    target._TEXT = palette.text
    target._MUTED = palette.muted
    target._ACCENT = palette.accent
    target._LIGHT_OUTLINE = palette.light_outline
    target._DARK_OUTLINE = palette.dark_outline
    target._OPACITY = palette.opacity
    target._SELECTION_BACKGROUND = palette.selection_background
    target._SELECTION_TEXT = palette.selection_text


def apply_panel_window_opacity(window: object, opacity: float) -> bool:
    """Apply theme transparency while keeping fully opaque windows native."""

    if opacity >= 1.0:
        return False
    window.attributes("-alpha", opacity)
    return True


def configure_scrollbar_styles(
    parent: object, palette: ThemePalette | None = None,
) -> None:
    """Give both scrollbar orientations the shared palette and state colors."""

    from tkinter import ttk

    palette = palette or load_active_theme().palette
    style = ttk.Style(parent)
    if style.theme_use() != "clam":
        style.theme_use("clam")
    options = {
        "background": palette.panel,
        "troughcolor": palette.background,
        "bordercolor": palette.border,
        "lightcolor": palette.border,
        "darkcolor": palette.border,
        "arrowcolor": palette.muted,
        "borderwidth": 1,
        "arrowsize": 14,
        "width": 14,
        "relief": "flat",
    }
    states = {
        "background": [
            ("disabled", palette.panel),
            ("pressed", palette.muted),
            ("active", palette.border),
        ],
        "arrowcolor": [
            ("disabled", palette.border),
            ("pressed", palette.text),
            ("active", palette.text),
        ],
    }
    for orientation in ("Horizontal", "Vertical"):
        name = f"CommDeck.{orientation}.TScrollbar"
        if any(
            str(style.lookup(name, key)) != str(value)
            for key, value in options.items()
        ) or any(style.map(name, key) != value for key, value in states.items()):
            style.configure(name, **options)
            style.map(name, **states)


def split_command_text(text: str) -> tuple[tuple[str, bool], ...]:
    """Split UI text into muted copy and accent-colored keyboard commands."""

    segments: list[tuple[str, bool]] = []
    position = 0
    for match in _COMMAND_TEXT.finditer(text):
        if match.start() > position:
            segments.append((text[position:match.start()], False))
        segments.append((match.group(), True))
        position = match.end()
    if position < len(text):
        segments.append((text[position:], False))
    return tuple(segments)


def create_command_text(
    parent: object,
    *,
    background: str,
    muted: str,
    accent: str,
    text: str | None = None,
    textvariable: object | None = None,
) -> object:
    """Create a one-line label with keyboard commands in the theme accent."""

    import tkinter as tk

    if (text is None) == (textvariable is None):
        raise ValueError("Provide exactly one of text or textvariable")
    widget = tk.Text(
        parent,
        height=1,
        width=1,
        background=background,
        foreground=muted,
        font=UI_FONT,
        relief="flat",
        borderwidth=0,
        highlightthickness=0,
        padx=0,
        pady=0,
        wrap="none",
        takefocus=False,
        cursor="arrow",
    )
    widget.tag_configure("muted", foreground=muted)
    widget.tag_configure("command", foreground=accent)

    def render(value: str) -> None:
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        for segment, is_command in split_command_text(value):
            widget.insert("end", segment, "command" if is_command else "muted")
        widget.configure(state="disabled")

    if textvariable is not None:
        render(textvariable.get())
        textvariable.trace_add(
            "write",
            lambda *_arguments: render(textvariable.get()),
        )
    else:
        render(text or "")
    return widget


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _serialize_theme_config(config: ThemeConfig) -> str:
    lines = ["version = 1", f"active = {_toml_string(config.active)}", ""]
    for theme in config.themes:
        lines.extend(
            [
                f"[themes.{theme.key}]",
                f"name = {_toml_string(theme.name)}",
                f"source = {_toml_string(theme.source)}",
            ]
        )
        for field in _COLOR_FIELDS:
            lines.append(
                f"{field} = {_toml_string(getattr(theme.palette, field))}"
            )
        lines.append(f"opacity = {theme.palette.opacity}")
        lines.append("")
    return "\n".join(lines)


def set_active_theme(theme_key: str, path: Path | None = None) -> ThemeConfig:
    """Atomically save one configured theme as active and return new state."""

    resolved_path = (path or config_path("themes.toml")).resolve()
    current = load_theme_config(resolved_path)
    if theme_key not in {theme.key for theme in current.themes}:
        raise ConfigurationError(f"Unknown theme: {theme_key}")
    updated = ThemeConfig(theme_key, current.themes)
    temporary_path = resolved_path.with_suffix(resolved_path.suffix + ".tmp")
    temporary_path.write_text(
        _serialize_theme_config(updated), encoding="utf-8", newline="\n"
    )
    temporary_path.replace(resolved_path)
    _cache.pop(resolved_path, None)
    return load_theme_config(resolved_path)


def move_theme_selection(index: int, offset: int, count: int) -> int:
    """Clamp keyboard selection within the available themes."""

    if count <= 0:
        return 0
    return min(count - 1, max(0, index + offset))


def theme_index_for_keysym(keysym: str, theme_count: int) -> int | None:
    """Return the zero-based theme selected by a number key symbol."""

    key_text = keysym.removeprefix("KP_")
    if len(key_text) != 1 or not key_text.isdigit():
        return None
    theme_index = int(key_text) - 1
    if 0 <= theme_index < theme_count:
        return theme_index
    return None


class ThemePanel:
    """Show and persist a compact keyboard-first theme choice."""

    _ROW_HEIGHT = 48
    _CANVAS_WIDTH = 500

    def __init__(
        self,
        owner: object,
        desktop: ThemeDesktop,
        *,
        on_selected: Callable[[ThemeDefinition], None],
        on_close: Callable[[], None],
        config_file: Path | None = None,
    ) -> None:
        import tkinter as tk

        self._desktop = desktop
        self._config_file = config_file
        self._config = load_theme_config(config_file)
        apply_theme(self, self._config.active_theme)
        self._on_selected = on_selected
        self._on_close = on_close
        self._closed = False
        self._previous_foreground = desktop.foreground_window()
        self._selected_index = next(
            index
            for index, theme in enumerate(self._config.themes)
            if theme.key == self._config.active
        )

        self.window = tk.Toplevel(owner)
        self.window.title("CommDeck - Theme")
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        body = tk.Frame(
            self.window,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        body.pack()
        tk.Label(
            body,
            text="THEME",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
            anchor="w",
        ).pack(fill="x", padx=15, pady=(11, 7))
        self._canvas = tk.Canvas(
            body,
            width=self._CANVAS_WIDTH,
            height=self._ROW_HEIGHT * len(self._config.themes),
            background=self._PANEL,
            borderwidth=0,
            highlightbackground=self._BORDER,
            highlightcolor=self._BORDER,
            highlightthickness=1,
            takefocus=False,
        )
        self._canvas.pack(padx=14)
        self._canvas.bind("<Button-1>", self._handle_click)
        self._canvas.bind("<Double-Button-1>", self._handle_double_click)
        create_command_text(
            body,
            text="1-4 apply  ·  ↑↓ select  ·  Enter apply  ·  Esc cancel",
            background=self._BACKGROUND,
            muted=self._MUTED,
            accent=self._ACCENT,
        ).pack(fill="x", padx=15, pady=(7, 11))
        for key, handler in (
            ("<Up>", self._handle_up),
            ("<Down>", self._handle_down),
            ("<Return>", self._handle_apply),
            ("<KP_Enter>", self._handle_apply),
            ("<Escape>", self._handle_close),
        ):
            self.window.bind(key, handler)
        self.window.bind("<KeyPress>", self._handle_number_key)
        self._draw_themes()
        self.window.update_idletasks()
        cursor_x, cursor_y = desktop.cursor_position()
        screen = desktop.screen_bounds_at(cursor_x, cursor_y)
        width = body.winfo_reqwidth()
        height = body.winfo_reqheight()
        x_position = int(screen.left) + max(0, int(screen.width) - width) // 2
        y_position = int(screen.top) + min(
            max(0, int(screen.height) - height), PANEL_TOP_MARGIN
        )
        self.window.geometry(f"{width}x{height}+{x_position}+{y_position}")
        apply_panel_window_opacity(self.window, self._OPACITY)
        self.window.after_idle(self._take_focus)

    def _draw_themes(self) -> None:
        self._canvas.delete("all")
        for index, theme in enumerate(self._config.themes):
            row_top = index * self._ROW_HEIGHT
            selected = index == self._selected_index
            background = (
                self._SELECTION_BACKGROUND if selected else self._PANEL
            )
            self._canvas.create_rectangle(
                0,
                row_top,
                self._CANVAS_WIDTH,
                row_top + self._ROW_HEIGHT,
                fill=background,
                outline=background,
            )
            self._canvas.create_text(
                12,
                row_top + 16,
                text=str(index + 1),
                fill=self._SELECTION_TEXT if selected else self._ACCENT,
                font=UI_FONT,
                anchor="w",
            )
            self._canvas.create_text(
                38,
                row_top + 16,
                text=theme.name,
                fill=self._SELECTION_TEXT if selected else self._TEXT,
                font=UI_FONT,
                anchor="w",
            )
            state = (
                "Active"
                if theme.key == self._config.active
                else ""
            )
            self._canvas.create_text(
                self._CANVAS_WIDTH - 12,
                row_top + 16,
                text=state,
                fill=self._SELECTION_TEXT if selected else self._MUTED,
                font=UI_FONT,
                anchor="e",
            )
            self._canvas.create_text(
                38,
                row_top + 34,
                text=theme.source,
                fill=self._SELECTION_TEXT if selected else self._MUTED,
                font=UI_FONT,
                anchor="w",
            )

    def _set_selected_index(self, index: int) -> None:
        self._selected_index = move_theme_selection(
            index, 0, len(self._config.themes)
        )
        self._draw_themes()

    def _handle_up(self, _event: object) -> str:
        self._set_selected_index(self._selected_index - 1)
        return "break"

    def _handle_down(self, _event: object) -> str:
        self._set_selected_index(self._selected_index + 1)
        return "break"

    def _handle_click(self, event: object) -> str:
        self._set_selected_index(int(getattr(event, "y", 0)) // self._ROW_HEIGHT)
        return "break"

    def _handle_double_click(self, event: object) -> str:
        self._handle_click(event)
        return self._apply_selected()

    def _handle_apply(self, _event: object) -> str:
        return self._apply_selected()

    def _handle_number_key(self, event: object) -> str | None:
        theme_index = theme_index_for_keysym(
            str(getattr(event, "keysym", "")),
            len(self._config.themes),
        )
        if theme_index is None:
            return None
        self._set_selected_index(theme_index)
        return self._apply_selected()

    def _apply_selected(self) -> str:
        selected = self._config.themes[self._selected_index]
        updated = set_active_theme(selected.key, self._config_file)
        self.close(restore_focus=False)
        self._on_selected(updated.active_theme)
        return "break"

    def _handle_close(self, _event: object) -> str:
        self.close()
        return "break"

    def _take_focus(self, attempt: int = 0) -> None:
        if self._closed:
            return
        self.window.attributes("-topmost", True)
        self._desktop.keep_window_topmost(self.window.winfo_id())
        self.window.lift()
        self._desktop.focus_window(self.window.winfo_id())
        self.window.focus_force()
        if (
            attempt < 4
            and not self._desktop.window_is_foreground(self.window.winfo_id())
        ):
            delays = (40, 90, 180, 320)
            self.window.after(
                delays[attempt], lambda: self._take_focus(attempt + 1)
            )

    def focus(self) -> None:
        """Bring the active Theme panel back to the foreground."""

        self._take_focus()

    def close(self, *, restore_focus: bool = True) -> None:
        """Close Theme and optionally restore the previous application."""

        if self._closed:
            return
        self._closed = True
        self.window.withdraw()
        self.window.destroy()
        if restore_focus and self._previous_foreground is not None:
            self._desktop.focus_window(self._previous_foreground)
        self._on_close()


def main() -> int:
    """Run the Theme panel independently from the source checkout."""

    import tkinter as tk

    from commdeck.deck import WindowsDeckDesktop

    root = tk.Tk()
    root.withdraw()
    desktop = WindowsDeckDesktop()
    desktop.enable_dpi_awareness()
    def close_root() -> None:
        root.destroy()

    ThemePanel(
        root,
        desktop,
        on_selected=lambda _theme: None,
        on_close=close_root,
    )
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
