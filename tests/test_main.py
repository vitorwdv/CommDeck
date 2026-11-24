"""Tests for the shared source application entry point."""

import runpy
import sys
import unittest
from pathlib import Path
from unittest import mock

from commdeck.__main__ import main


class EntryPointTests(unittest.TestCase):
    def test_default_runs_flight(self) -> None:
        with mock.patch("commdeck.flight.main", return_value=0) as run:
            self.assertEqual(main([]), 0)
            run.assert_called_once_with()

    def test_dispatched_panels_receive_only_their_own_arguments(self) -> None:
        cases = (
            ("color_picker", ["--sample"]),
            ("date_time", ["--list"]),
            ("files", ["--root", "folder with spaces", "--reindex-only"]),
            ("workspace", []),
            ("workspace", ["--load-only"]),
        )
        for utility, arguments in cases:
            with self.subTest(utility=utility), mock.patch(
                f"commdeck.{utility}.main", return_value=7,
            ) as run:
                self.assertEqual(main(["--utility", utility, *arguments]), 7)
                run.assert_called_once_with(arguments)

    def test_theme_does_not_receive_dispatch_arguments(self) -> None:
        with mock.patch(
            "commdeck.theme.main", return_value=0,
        ) as run:
            self.assertEqual(main(["--utility", "theme"]), 0)
            run.assert_called_once_with()

    def test_invalid_arguments_do_not_start_flight(self) -> None:
        for arguments in (
            ["--utility", "unknown"],
            ["--unknown"],
            ["--utility", "workspace", "--unknown"],
        ):
            with self.subTest(arguments=arguments), mock.patch(
                "commdeck.flight.main",
            ) as run, mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit) as error:
                    main(arguments)
                self.assertEqual(error.exception.code, 2)
                run.assert_not_called()


class RootLauncherTests(unittest.TestCase):
    def run_launcher(self, arguments: list[str]) -> int:
        launcher = Path(__file__).resolve().parents[1] / "commdeck.pyw"
        with (
            mock.patch.object(sys, "argv", [str(launcher), *arguments]),
            mock.patch.object(sys, "path", sys.path.copy()),
            self.assertRaises(SystemExit) as error,
        ):
            runpy.run_path(str(launcher), run_name="__main__")
        return error.exception.code

    def test_default_keeps_customized_taskbar_mode(self) -> None:
        with mock.patch("commdeck.flight.main", return_value=0) as flight:
            self.assertEqual(self.run_launcher([]), 0)
        flight.assert_called_once_with(show_taskbar=True)

    def test_utility_arguments_reach_workspace_without_starting_flight(self) -> None:
        with (
            mock.patch("commdeck.flight.main") as flight,
            mock.patch("commdeck.workspace.main", return_value=7) as workspace,
        ):
            self.assertEqual(
                self.run_launcher(["--utility", "workspace", "--load-only"]), 7,
            )
        workspace.assert_called_once_with(["--load-only"])
        flight.assert_not_called()

    def test_invalid_arguments_cannot_start_flight(self) -> None:
        with (
            mock.patch("commdeck.flight.main") as flight,
            mock.patch("sys.stderr"),
        ):
            self.assertEqual(self.run_launcher(["--unknown"]), 2)
        flight.assert_not_called()
