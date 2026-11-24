"""Tests for theme loading, validation, and selection persistence."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from commdeck.configuration import ConfigurationError
from commdeck.theme import (
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
    configure_scrollbar_styles,
    contrast_ratio,
    load_theme_config,
    move_theme_selection,
    set_active_theme,
    split_command_text,
    theme_index_for_keysym,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ThemeConfigTests(unittest.TestCase):
    def test_uses_one_deck_typography_baseline(self) -> None:
        self.assertEqual(UI_FONT, ("Segoe UI", 8))

    def test_splits_footer_commands_from_muted_descriptions(self) -> None:
        self.assertEqual(
            split_command_text(
                "1-4 apply  ·  ↑↓ select  ·  Enter apply  ·  Esc cancel"
            ),
            (
                ("1-4", True),
                (" apply  ·  ", False),
                ("↑↓", True),
                (" select  ·  ", False),
                ("Enter", True),
                (" apply  ·  ", False),
                ("Esc", True),
                (" cancel", False),
            ),
        )

    def test_splits_modified_commands_and_leaves_state_text_muted(self) -> None:
        self.assertEqual(
            split_command_text(
                "Sort: Path ↑ · Alt+P/S/M/C · Shift+Enter folder · F5 refresh"
            ),
            (
                ("Sort: Path ", False),
                ("↑", True),
                (" · ", False),
                ("Alt+P/S/M/C", True),
                (" · ", False),
                ("Shift+Enter", True),
                (" folder · ", False),
                ("F5", True),
                (" refresh", False),
            ),
        )

    def test_does_not_treat_an_iso_date_as_a_numeric_command_range(self) -> None:
        self.assertEqual(
            split_command_text("modified:>=2026-08-01 · 1-4 select"),
            (
                ("modified:>=2026-08-01 · ", False),
                ("1-4", True),
                (" select", False),
            ),
        )

    def test_project_config_preserves_the_four_numbered_palettes(self) -> None:
        config = load_theme_config(PROJECT_ROOT / "config" / "themes.toml")
        themes = {theme.key: theme for theme in config.themes}

        self.assertIn(config.active, themes)
        self.assertEqual(
            set(themes),
            {
                "dracula",
                "monokai",
                "github_dark",
                "github_light",
            },
        )
        self.assertEqual(config.active, "github_dark")
        self.assertEqual(
            [theme.key for theme in config.themes],
            ["dracula", "monokai", "github_dark", "github_light"],
        )
        self.assertEqual(themes["dracula"].palette.background, "#282A36")
        self.assertEqual(themes["monokai"].palette.background, "#272822")
        self.assertEqual(themes["github_dark"].palette.background, "#0D1117")
        self.assertEqual(themes["github_light"].palette.background, "#FFFFFF")
        self.assertTrue(
            all(theme.palette.opacity == 1.0 for theme in themes.values())
        )

    def test_every_text_pairing_meets_normal_text_contrast(self) -> None:
        config = load_theme_config(PROJECT_ROOT / "config" / "themes.toml")

        for theme in config.themes:
            palette = theme.palette
            pairings = (
                (palette.text, palette.background),
                (palette.text, palette.panel),
                (palette.muted, palette.background),
                (palette.muted, palette.panel),
                (palette.selection_text, palette.selection_background),
            )
            for foreground, background in pairings:
                with self.subTest(
                    theme=theme.key,
                    foreground=foreground,
                    background=background,
                ):
                    self.assertGreaterEqual(
                        contrast_ratio(foreground, background),
                        4.5,
                    )

    def test_selection_is_saved_without_losing_themes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "themes.toml"
            shutil.copyfile(PROJECT_ROOT / "config" / "themes.toml", path)

            updated = set_active_theme("dracula", path)
            reloaded = load_theme_config(path)

        self.assertEqual(updated.active, "dracula")
        self.assertEqual(reloaded.active_theme.name, "Dracula")
        self.assertEqual(len(reloaded.themes), 4)

    def test_maps_number_row_keys_and_keypad_keys(self) -> None:
        self.assertEqual(theme_index_for_keysym("1", 4), 0)
        self.assertEqual(theme_index_for_keysym("KP_4", 4), 3)
        self.assertIsNone(theme_index_for_keysym("0", 4))
        self.assertIsNone(theme_index_for_keysym("5", 4))
        self.assertIsNone(theme_index_for_keysym("A", 4))

    def test_rejects_invalid_colors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "themes.toml"
            path.write_text(
                """version = 1
active = "bad"
[themes.bad]
name = "Bad"
source = "test"
background = "python()"
panel = "#000000"
border = "#000000"
text = "#FFFFFF"
muted = "#777777"
accent = "#123456"
light_outline = "#FFFFFF"
dark_outline = "#000000"
""",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ConfigurationError, "invalid background"):
                load_theme_config(path)

    def test_applies_semantic_palette_to_panel_instance(self) -> None:
        config = load_theme_config(PROJECT_ROOT / "config" / "themes.toml")
        target = type("Panel", (), {})()

        apply_theme(target, config.active_theme)

        palette = config.active_theme.palette
        self.assertEqual(target._BACKGROUND, palette.background)
        self.assertEqual(target._ACCENT, palette.accent)
        self.assertEqual(target._LIGHT_OUTLINE, palette.light_outline)
        self.assertEqual(target._OPACITY, palette.opacity)
        self.assertEqual(
            target._SELECTION_BACKGROUND,
            palette.selection_background,
        )
        self.assertEqual(target._SELECTION_TEXT, palette.selection_text)


class PanelWindowOpacityTests(unittest.TestCase):
    def test_fully_opaque_window_avoids_layered_alpha(self) -> None:
        window = mock.Mock()

        self.assertFalse(apply_panel_window_opacity(window, 1.0))

        window.attributes.assert_not_called()

    def test_theme_transparency_uses_tk_alpha(self) -> None:
        window = mock.Mock()

        self.assertTrue(apply_panel_window_opacity(window, 0.82))

        window.attributes.assert_called_once_with("-alpha", 0.82)


class ThemeOpacityConfigTests(unittest.TestCase):
    def test_missing_opacity_defaults_to_fully_opaque(self) -> None:
        source = (PROJECT_ROOT / "config" / "themes.toml").read_text(
            encoding="utf-8"
        )
        without_opacity = "\n".join(
            line for line in source.splitlines() if not line.startswith("opacity =")
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "themes.toml"
            path.write_text(without_opacity, encoding="utf-8")

            config = load_theme_config(path)

        self.assertTrue(
            all(theme.palette.opacity == 1.0 for theme in config.themes)
        )

    def test_custom_opacity_is_loaded(self) -> None:
        source = (PROJECT_ROOT / "config" / "themes.toml").read_text(
            encoding="utf-8"
        )
        custom = source.replace("opacity = 1.0", "opacity = 0.82", 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "themes.toml"
            path.write_text(custom, encoding="utf-8")

            config = load_theme_config(path)

        self.assertEqual(config.themes[0].palette.opacity, 0.82)

    def test_rejects_opacity_outside_supported_range(self) -> None:
        source = (PROJECT_ROOT / "config" / "themes.toml").read_text(
            encoding="utf-8"
        )
        invalid = source.replace("opacity = 1.0", "opacity = 0.0", 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "themes.toml"
            path.write_text(invalid, encoding="utf-8")

            with self.assertRaisesRegex(ConfigurationError, "opacity"):
                load_theme_config(path)


class ThemeSelectionTests(unittest.TestCase):
    def test_panel_uses_48_pixel_top_inset_in_offset_work_area(self) -> None:
        import tkinter as tk
        from commdeck.applications import ScreenBounds
        from commdeck.theme import ThemePanel

        root = tk.Tk()
        self.addCleanup(root.destroy)
        root.withdraw()
        desktop = mock.Mock()
        desktop.cursor_position.return_value = (100, 100)
        desktop.screen_bounds_at.return_value = ScreenBounds(80, 48, 1840, 1032)
        panel = ThemePanel(
            root, desktop, on_selected=lambda _theme: None,
            on_close=lambda: None, config_file=PROJECT_ROOT / 'config/themes.toml',
        )
        panel.window.update_idletasks()
        self.assertEqual(panel.window.winfo_y(), 96)
        self.assertEqual(
            panel.window.winfo_x(),
            80 + (1840 - panel.window.winfo_width()) // 2,
        )
        panel.close(restore_focus=False)

    def test_selection_is_clamped(self) -> None:
        self.assertEqual(move_theme_selection(0, -1, 2), 0)
        self.assertEqual(move_theme_selection(0, 1, 2), 1)
        self.assertEqual(move_theme_selection(1, 1, 2), 1)


class ScrollbarStyleTests(unittest.TestCase):
    def test_orientations_share_colors_states_and_thickness(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(root.destroy)
        root.withdraw()
        themes = load_theme_config(PROJECT_ROOT / "config/themes.toml").themes
        for theme in themes:
            with self.subTest(theme=theme.key):
                configure_scrollbar_styles(root, theme.palette)
                style = ttk.Style(root)
                vertical = "CommDeck.Vertical.TScrollbar"
                horizontal = "CommDeck.Horizontal.TScrollbar"
                for state in ((), ("active",), ("pressed",), ("disabled",)):
                    for option in (
                        "background", "troughcolor", "bordercolor",
                        "arrowcolor", "lightcolor", "darkcolor",
                    ):
                        self.assertEqual(
                            style.lookup(vertical, option, state),
                            style.lookup(horizontal, option, state),
                        )
                self.assertEqual(
                    style.lookup(vertical, "background", ("active",)),
                    theme.palette.border,
                )
                vbar = ttk.Scrollbar(root, style=vertical)
                hbar = ttk.Scrollbar(
                    root, orient="horizontal", style=horizontal,
                )
                root.update_idletasks()
                self.assertEqual(vbar.winfo_reqwidth(), hbar.winfo_reqheight())
                self.assertEqual(vbar.winfo_reqwidth(), 14)
                vbar.destroy()
                hbar.destroy()


if __name__ == "__main__":
    unittest.main()
