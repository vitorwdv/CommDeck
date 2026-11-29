"""Tests for Files panel's reusable pure-Python behavior."""

from __future__ import annotations

import base64
import os
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import commdeck.files as files_module
from commdeck.applications import ScreenBounds
from commdeck.files import (
    FileEntry,
    FileIndex,
    FileIndexStore,
    FilesConfig,
    FilesPanel,
    FilesRunner,
    NumericConstraint,
    WindowsFilesDesktop,
    calculate_files_geometry,
    default_database_path,
    file_entry_display_values,
    filter_files,
    format_file_size,
    format_last_refresh,
    load_files_config,
    parse_date_constraint,
    parse_file_query,
    parse_size_constraint,
    scan_directories,
    sort_files,
)


def timestamp(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def make_file(
    name: str,
    parent: str = r"C:\Project",
    *,
    size: int = 100,
    modified: str = "2026-08-20 12:00",
    created: str = "2026-08-01 09:00",
) -> FileEntry:
    return FileEntry(
        name=name,
        path=str(Path(parent) / name),
        size=size,
        modified_at=timestamp(modified),
        created_at=timestamp(created),
    )


def make_folder(
    name: str,
    parent: str = r"C:\Project",
    *,
    modified: str = "2026-08-20 12:00",
    created: str = "2026-08-01 09:00",
) -> FileEntry:
    return FileEntry(
        name=name,
        path=str(Path(parent) / name),
        size=0,
        modified_at=timestamp(modified),
        created_at=timestamp(created),
        is_directory=True,
    )


def make_config(
    *directories: Path,
    exclude_dot_names: bool = True,
    ignored_directory_names: frozenset[str] = frozenset(
        {
            "__pycache__",
            "node_modules",
        }
    ),
) -> FilesConfig:
    return FilesConfig(
        tuple(path.resolve() for path in directories),
        exclude_dot_names,
        ignored_directory_names,
    )


class FileQueryTests(unittest.TestCase):
    def test_plain_terms_filter_the_complete_path(self) -> None:
        entries = (
            make_file("notes.txt", r"C:\OneDrive\Project A"),
            make_file("notes.txt", r"C:\OneDrive\Project B"),
            make_file("summary.txt", r"C:\Archive\Project A"),
        )

        matches = filter_files(entries, "OneDrive Project A notes")

        self.assertEqual(matches, entries[:1])

    def test_tilde_term_excludes_matching_complete_paths(self) -> None:
        entries = (
            make_file(
                "_172637.jpg",
                (
                    r"C:\Users\Example\OneDrive\Documents\Project Photos"
                    r"\20260409"
                ),
            ),
            make_file(
                "_edited.jpg",
                r"C:\Users\Example\Documents\Project Photos\20260409",
            ),
        )

        matches = filter_files(entries, "20260409 jpg ~ONEDRIVE")

        self.assertEqual(matches, entries[1:])

    def test_supports_quoted_path_exclusions(self) -> None:
        query = parse_file_query('report ~"One Drive"')

        self.assertEqual(query.path_terms, ("report",))
        self.assertEqual(query.excluded_path_terms, ("one drive",))

    def test_name_is_an_optional_narrowing_filter(self) -> None:
        entries = (
            make_file("panel.py", r"C:\OneDrive\Project A"),
            make_file("notes.txt", r"C:\OneDrive\Project A"),
        )

        matches = filter_files(entries, "OneDrive Project name:panel")

        self.assertEqual(matches, entries[:1])

    def test_ext_dir_returns_only_directories(self) -> None:
        entries = (
            make_folder("Reports", r"C:\OneDrive"),
            make_file("Reports.dir", r"C:\OneDrive"),
            make_file("report.txt", r"C:\OneDrive\Reports"),
        )

        matches = filter_files(entries, "onedrive ext:DIR")

        self.assertEqual(matches, entries[:1])

    def test_combines_path_extension_size_and_dates(self) -> None:
        entries = (
            make_file(
                "test_panel.py",
                r"C:\Project\tests",
                size=5 * 1024,
                modified="2026-08-29 10:00",
                created="2026-08-01 10:00",
            ),
            make_file(
                "panel.py",
                r"C:\Project\src",
                size=5 * 1024,
                modified="2026-08-29 10:00",
            ),
            make_file(
                "test_panel.txt",
                r"C:\Project\tests",
                size=200 * 1024,
                modified="2026-08-10 10:00",
            ),
        )

        matches = filter_files(
            entries,
            "panel path:tests ext:py size:<10kb "
            "modified:>=2026-08-20 created:2026-08-01",
        )

        self.assertEqual([entry.name for entry in matches], ["test_panel.py"])

    def test_supports_quoted_values_and_accent_insensitive_text(self) -> None:
        entries = (make_file("Estrutura de Software.md"),)

        matches = filter_files(entries, 'name:"estrutura de software"')

        self.assertEqual(matches, entries)

    def test_reports_invalid_filters_concisely(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown filter"):
            parse_file_query("owner:me")
        with self.assertRaisesRegex(ValueError, "unfinished quote"):
            parse_file_query('name:"unfinished')
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            parse_file_query("modified:yesterday")
        with self.assertRaisesRegex(ValueError, "Exclusion needs a value"):
            parse_file_query("report ~")

    def test_parses_size_units_and_date_operators(self) -> None:
        self.assertEqual(
            parse_size_constraint(">=1.5mb"),
            NumericConstraint(">=", round(1.5 * 1024**2)),
        )
        self.assertEqual(
            parse_date_constraint("<2026-08-30", "created").value,
            date(2026, 8, 30),
        )

    def test_formats_compact_file_sizes(self) -> None:
        self.assertEqual(format_file_size(30), "30 B")
        self.assertEqual(format_file_size(1536), "1.5 KB")
        self.assertEqual(format_file_size(2 * 1024**2), "2.0 MB")

    def test_formats_last_refresh_date_time_and_empty_state(self) -> None:
        self.assertEqual(
            format_last_refresh(datetime(2026, 9, 5, 15, 34)),
            "Last refreshed · 2026-09-05 15:34",
        )
        self.assertEqual(
            format_last_refresh(date(2026, 9, 5)),
            "Last refreshed · 2026-09-05 · Time unavailable",
        )
        self.assertEqual(
            format_last_refresh(None),
            "Last refreshed · Never",
        )

    def test_displays_the_complete_file_path_in_the_path_column(self) -> None:
        entry = make_file("panel.py", r"C:\Project\src")

        values = file_entry_display_values(entry)

        self.assertEqual(values[0], r"C:\Project\src\panel.py")
        self.assertEqual(values[1], "100 B")

    def test_displays_folder_instead_of_a_synthetic_size(self) -> None:
        values = file_entry_display_values(make_folder("Reports"))

        self.assertEqual(values[1], "Folder")

    def test_sorts_every_displayed_metadata_column_in_both_directions(self) -> None:
        entries = (
            make_file(
                "beta.py",
                r"C:\Project\a",
                size=20,
                modified="2026-08-20 12:00",
                created="2026-08-01 09:00",
            ),
            make_file(
                "alpha.py",
                r"C:\Project\z",
                size=10,
                modified="2026-08-29 12:00",
                created="2026-08-02 09:00",
            ),
        )

        expectations = {
            "name": ["alpha.py", "beta.py"],
            "path": ["beta.py", "alpha.py"],
            "size": ["alpha.py", "beta.py"],
            "modified": ["beta.py", "alpha.py"],
            "created": ["beta.py", "alpha.py"],
        }
        for column, expected_names in expectations.items():
            with self.subTest(column=column):
                ascending = sort_files(entries, column)
                descending = sort_files(entries, column, descending=True)
                self.assertEqual(
                    [entry.name for entry in ascending],
                    expected_names,
                )
                self.assertEqual(
                    [entry.name for entry in descending],
                    list(reversed(expected_names)),
                )

        with self.assertRaisesRegex(ValueError, "Unknown sort column"):
            sort_files(entries, "owner")


class FileScanningTests(unittest.TestCase):
    def test_scans_files_and_applies_configured_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "src").mkdir()
            (root / ".git").mkdir()
            (root / "__pycache__").mkdir()
            (root / "NODE_MODULES").mkdir()
            (root / "state").mkdir()
            (root / "src" / "module.py").write_text("pass", encoding="utf-8")
            (root / ".env").write_text("skip", encoding="utf-8")
            (root / ".git" / "config").write_text("secret", encoding="utf-8")
            (root / "__pycache__" / "module.pyc").write_text(
                "skip",
                encoding="utf-8",
            )
            (root / "NODE_MODULES" / "package.js").write_text(
                "skip",
                encoding="utf-8",
            )
            (root / "state" / "file-index.sqlite3").write_text(
                "skip",
                encoding="utf-8",
            )

            entries = scan_directories(make_config(root))

        self.assertEqual(
            sorted(entry.name for entry in entries),
            ["file-index.sqlite3", "module.py", "src", "state"],
        )
        module = next(entry for entry in entries if entry.name == "module.py")
        self.assertEqual(module.size, 4)
        source_directory = next(
            entry for entry in entries if entry.name == "src"
        )
        self.assertTrue(source_directory.is_directory)

    def test_scans_multiple_roots_and_deduplicates_overlaps(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            nested = root / "nested"
            nested.mkdir()
            (root / "root.txt").write_text("root", encoding="utf-8")
            (nested / "nested.txt").write_text("nested", encoding="utf-8")

            entries = scan_directories(make_config(root, nested))

        self.assertEqual(
            sorted(entry.name for entry in entries),
            ["nested", "nested.txt", "root.txt"],
        )

    def test_skips_inaccessible_descendant_without_aborting_scan(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            # make_config resolves roots; temp directories may use junctions
            # on Windows runners, so the mock must use the same path identity.
            root = Path(temporary_directory).resolve()
            readable = root / "readable.txt"
            readable.write_text("readable", encoding="utf-8")
            denied = root / "denied"
            denied.mkdir()
            (denied / "hidden.txt").write_text("hidden", encoding="utf-8")
            real_scandir = os.scandir

            def scandir_with_denied_descendant(path: object) -> object:
                if Path(path) == denied:
                    raise PermissionError("denied child")
                return real_scandir(path)

            with mock.patch(
                "commdeck.files.os.scandir",
                side_effect=scandir_with_denied_descendant,
            ):
                entries = scan_directories(make_config(root))

        self.assertEqual(
            sorted(entry.name for entry in entries),
            ["denied", "readable.txt"],
        )


class FilesConfigTests(unittest.TestCase):
    def test_loads_tracked_default_config(self) -> None:
        project_root = Path(__file__).resolve().parents[1]

        config = load_files_config(project_root / "config" / "files.toml")

        self.assertTrue(config.directories)
        self.assertTrue(
            all(directory.is_absolute() for directory in config.directories)
        )
        self.assertTrue(config.exclude_dot_names)
        self.assertEqual(
            config.ignored_directory_names,
            frozenset(
                {
                    "__pycache__",
                    "node_modules",
                }
            ),
        )

    def test_resolves_relative_directories_and_removes_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            project_root = Path(temporary_directory)
            config_directory = project_root / "config"
            config_directory.mkdir()
            (project_root / "documents").mkdir()
            path = config_directory / "files.toml"
            path.write_text(
                """version = 1
directories = ["documents", "documents"]
exclude_dot_names = false
ignored_directory_names = ["Cache", "CACHE"]
""",
                encoding="utf-8",
            )

            config = load_files_config(path)

        self.assertEqual(
            config.directories,
            ((project_root / "documents").resolve(),),
        )
        self.assertFalse(config.exclude_dot_names)
        self.assertEqual(config.ignored_directory_names, frozenset({"cache"}))

    def test_private_config_resolves_relative_paths_from_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            project_root = Path(temporary_directory)
            path = project_root / "state" / "config" / "files.toml"
            path.parent.mkdir(parents=True)
            (project_root / "documents").mkdir()
            path.write_text(
                """version = 1
directories = ["documents"]
exclude_dot_names = true
ignored_directory_names = []
""",
                encoding="utf-8",
            )
            with (
                mock.patch(
                    "commdeck.files.config_path", return_value=path
                ),
                mock.patch(
                    "commdeck.files.default_search_root",
                    return_value=project_root,
                ),
            ):
                config = load_files_config()

        self.assertEqual(
            config.directories, ((project_root / "documents").resolve(),)
        )

    def test_rejects_missing_directories_array(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "files.toml"
            path.write_text(
                "version = 1\nexclude_dot_names = true\n"
                "ignored_directory_names = []\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "directories array"):
                load_files_config(path)


class WindowsFileActionsTests(unittest.TestCase):
    def test_opens_the_containing_directory_in_explorer(self) -> None:
        desktop = object.__new__(WindowsFilesDesktop)

        with mock.patch(
            "commdeck.files.subprocess.Popen"
        ) as popen:
            desktop.show_in_folder(r"C:\Project\tests\test_panel.py")

        arguments = popen.call_args.args[0]
        self.assertTrue(str(arguments[0]).endswith("explorer.exe"))
        self.assertEqual(arguments[1:], ["/n,", r"C:\Project\tests"])

    def test_opens_a_selected_file_through_the_fixed_explorer_tab_script(
        self,
    ) -> None:
        desktop = object.__new__(WindowsFilesDesktop)
        desktop._desktop = mock.Mock()
        selected_path = r"C:\Project\tests\test_panel.py"
        calls = mock.Mock()
        calls.attach_mock(desktop._desktop.focus_window, "focus")
        desktop._user32 = mock.Mock()
        desktop._user32.IsIconic.return_value = True
        calls.attach_mock(desktop._user32.ShowWindow, "restore")

        with (
            mock.patch.object(
                desktop,
                "_first_explorer_window",
                return_value=12345,
            ),
            mock.patch(
                "commdeck.files.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, b"", b""),
            ) as run,
        ):
            calls.attach_mock(run, "automate")
            desktop.show_in_new_tab(selected_path)

        arguments = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertTrue(str(arguments[0]).endswith("powershell.exe"))
        self.assertEqual(arguments[-2], "-EncodedCommand")
        decoded_script = base64.b64decode(arguments[-1]).decode("utf-16-le")
        self.assertIn("'AddButton'", decoded_script)
        self.assertIn("$invoke.Invoke()", decoded_script)
        self.assertIn("$newTab.Navigate2($folderPath)", decoded_script)
        self.assertIn("$newTab.Document.SelectItem($item, 29)", decoded_script)
        self.assertNotIn("SendKeys", decoded_script)
        self.assertNotIn(selected_path, decoded_script)
        self.assertEqual(
            options["env"]["COMMDECK_SELECTED_FILE"],
            selected_path,
        )
        self.assertEqual(
            options["env"]["COMMDECK_EXPLORER_HANDLE"],
            "12345",
        )
        self.assertEqual(
            [call[0] for call in calls.mock_calls],
            ["restore", "focus", "automate", "focus"],
        )
        desktop._user32.ShowWindow.assert_called_once_with(12345, 9)
        desktop._desktop.focus_window.assert_has_calls(
            [mock.call(12345), mock.call(12345)]
        )
        self.assertIs(options["stdout"], subprocess.PIPE)
        self.assertIs(options["stderr"], subprocess.PIPE)
        self.assertEqual(options["timeout"], 6)

    def test_falls_back_when_no_explorer_window_is_available(self) -> None:
        desktop = object.__new__(WindowsFilesDesktop)
        desktop._desktop = mock.Mock()

        with (
            mock.patch.object(
                desktop,
                "_first_explorer_window",
                return_value=None,
            ),
            mock.patch.object(
                desktop,
                "_show_selected_in_explorer",
            ) as fallback,
        ):
            desktop.show_in_new_tab(r"C:\Project\tests\test_panel.py")

        fallback.assert_called_once_with(
            r"C:\Project\tests\test_panel.py"
        )
        desktop._desktop.focus_window.assert_not_called()

    def test_falls_back_when_tab_automation_fails(self) -> None:
        desktop = object.__new__(WindowsFilesDesktop)
        desktop._desktop = mock.Mock()
        desktop._user32 = mock.Mock()
        desktop._user32.IsIconic.return_value = False
        selected_path = r"C:\Project\tests\test_panel.py"

        with (
            mock.patch.object(
                desktop,
                "_first_explorer_window",
                return_value=12345,
            ),
            mock.patch(
                "commdeck.files.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [], 1, b"", b"blocked"
                ),
            ),
            mock.patch.object(
                desktop,
                "_show_selected_in_explorer",
            ) as fallback,
        ):
            desktop.show_in_new_tab(selected_path)

        fallback.assert_called_once_with(selected_path)
        desktop._desktop.focus_window.assert_called_once_with(12345)
        desktop._user32.ShowWindow.assert_not_called()

    def test_new_window_fallback_selects_the_file(self) -> None:
        selected_path = r"C:\Project\tests\test_panel.py"

        with mock.patch(
            "commdeck.files.subprocess.Popen"
        ) as popen:
            WindowsFilesDesktop._show_selected_in_explorer(selected_path)

        arguments = popen.call_args.args[0]
        self.assertTrue(str(arguments[0]).endswith("explorer.exe"))
        self.assertEqual(arguments[1:], ["/n,/select,", selected_path])


class FileIndexStoreTests(unittest.TestCase):
    def test_migrates_file_only_index_and_requests_folder_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            config = make_config(root)
            database_path = Path(temporary_directory) / "index.sqlite3"
            with closing(sqlite3.connect(database_path)) as connection:
                with connection:
                    connection.executescript(
                        """
                        CREATE TABLE metadata (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        );
                        CREATE TABLE files (
                            id INTEGER PRIMARY KEY,
                            path TEXT NOT NULL UNIQUE,
                            name TEXT NOT NULL,
                            size INTEGER NOT NULL,
                            modified_at REAL NOT NULL,
                            created_at REAL NOT NULL
                        );
                        """
                    )
                    connection.executemany(
                        "INSERT INTO metadata(key, value) VALUES (?, ?)",
                        (
                            ("schema_version", "2"),
                            (
                                "index_signature",
                                files_module._index_signature(config),
                            ),
                            ("last_refresh_at", "2026-08-30T14:25:00"),
                        ),
                    )

            _last_refresh, available, changed = FileIndexStore(
                database_path
            ).index_status(config)
            with closing(sqlite3.connect(database_path)) as connection:
                columns = {
                    row[1]
                    for row in connection.execute("PRAGMA table_info(files)")
                }
                metadata = dict(
                    connection.execute("SELECT key, value FROM metadata")
                )

        self.assertIn("is_directory", columns)
        self.assertEqual(metadata["schema_version"], "3")
        self.assertNotIn("entry_kinds", metadata)
        self.assertTrue(available)
        self.assertTrue(changed)

    def test_existing_legacy_index_remains_searchable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            config = make_config(root)
            database_path = Path(temporary_directory) / "index.sqlite3"
            entry = make_file("legacy report.txt", str(root))
            excluded_entry = make_file(
                "legacy draft.txt",
                str(root / "OneDrive"),
            )
            signature = files_module._index_signature(config)
            with closing(sqlite3.connect(database_path)) as connection:
                with connection:
                    connection.executescript(
                        """
                        CREATE TABLE metadata (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        );
                        CREATE TABLE files (
                            path TEXT PRIMARY KEY,
                            name TEXT NOT NULL,
                            size INTEGER NOT NULL,
                            modified_at REAL NOT NULL,
                            created_at REAL NOT NULL
                        );
                        CREATE TABLE file_search (
                            path TEXT PRIMARY KEY,
                            normalized_name TEXT NOT NULL,
                            normalized_path TEXT NOT NULL
                        );
                        CREATE INDEX file_search_by_name
                        ON file_search(normalized_name, normalized_path);
                        CREATE INDEX file_search_by_path
                        ON file_search(normalized_path, normalized_name);
                        CREATE INDEX files_by_size
                        ON files(size, name, path);
                        CREATE INDEX files_by_modified
                        ON files(modified_at, name, path);
                        CREATE INDEX files_by_created
                        ON files(created_at, name, path);
                        """
                    )
                    connection.executemany(
                        "INSERT INTO metadata(key, value) VALUES (?, ?)",
                        (
                            ("index_signature", signature),
                            ("search_signature", signature),
                            ("last_scan_date", "2026-08-30"),
                            ("last_refresh_at", "2026-08-30T14:25:00"),
                        ),
                    )
                    connection.executemany(
                        "INSERT INTO files VALUES (?, ?, ?, ?, ?)",
                        (
                            (
                                item.path,
                                item.name,
                                item.size,
                                item.modified_at,
                                item.created_at,
                            )
                            for item in (entry, excluded_entry)
                        ),
                    )
                    connection.executemany(
                        "INSERT INTO file_search VALUES (?, ?, ?)",
                        (
                            (
                                item.path,
                                files_module.normalize_search_text(item.name),
                                files_module.normalize_search_text(item.path),
                            )
                            for item in (entry, excluded_entry)
                        ),
                    )

            result = FileIndexStore(database_path).search(
                config, "legacy ~onedrive", "name", False
            )

        self.assertEqual(result.entries, (entry,))

    def test_round_trips_entries_for_matching_roots_and_rules(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            config = make_config(root)
            store = FileIndexStore(Path(temporary_directory) / "index.sqlite3")
            entries = (
                make_file("panel.py", str(root)),
                make_folder("reports", str(root)),
            )

            refreshed_at = datetime(2026, 8, 30, 14, 25)
            store.replace(config, entries, refreshed_at)
            loaded_entries, scan_date = store.load(config)

            self.assertEqual(loaded_entries, entries)
            self.assertEqual(scan_date, date(2026, 8, 30))
            other_root = Path(temporary_directory) / "other"
            other_root.mkdir()
            self.assertEqual(
                store.load(make_config(other_root)),
                (entries, date(2026, 8, 30)),
            )
            changed_rules = make_config(root, exclude_dot_names=False)
            self.assertEqual(
                store.load(changed_rules),
                (entries, date(2026, 8, 30)),
            )
            last_refresh, available, changed = store.index_status(
                changed_rules
            )
            self.assertEqual(last_refresh, refreshed_at)
            self.assertTrue(available)
            self.assertTrue(changed)

    def test_queries_bounded_normalized_rows_and_full_match_count(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            config = make_config(root)
            store = FileIndexStore(Path(temporary_directory) / "index.sqlite3")
            entries = (
                make_file(
                    "Café notes.txt",
                    str(root),
                    size=50,
                    modified="2026-08-20 12:00",
                ),
                make_file("Cafe plan.md", str(root), size=75),
                make_file(
                    "report.py",
                    str(root),
                    size=150,
                    modified="2026-08-21 12:00",
                ),
                make_file("report.txt", str(root), size=250),
                make_file(
                    "report excluded.txt",
                    str(root / "OneDrive"),
                    size=300,
                ),
                make_folder("reports", str(root)),
            )
            store.replace(config, entries, datetime(2026, 8, 30, 14, 25))

            accent_result = store.search(
                config, "cafe", "name", False, limit=1,
            )
            filtered_result = store.search(
                config,
                "name:report ext:txt size:>200b ~onedrive",
                "size",
                True,
            )
            directory_result = store.search(
                config,
                "ext:DIR",
                "name",
                False,
            )

        self.assertEqual(accent_result.total_count, 2)
        self.assertEqual(
            [entry.name for entry in accent_result.entries],
            ["Café notes.txt"],
        )
        self.assertEqual(filtered_result.total_count, 1)
        self.assertEqual(
            [entry.name for entry in filtered_result.entries],
            ["report.txt"],
        )
        self.assertEqual(
            [entry.name for entry in directory_result.entries],
            ["reports"],
        )
        self.assertTrue(directory_result.entries[0].is_directory)


class FileIndexTests(unittest.TestCase):
    def test_new_store_reports_that_it_has_never_been_refreshed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            store = FileIndexStore(Path(temporary_directory) / "index.sqlite3")

            snapshot = FileIndex(make_config(root), store).snapshot()

        self.assertIsNone(snapshot.last_refresh)
        self.assertFalse(snapshot.index_available)
        self.assertFalse(snapshot.settings_changed)

    def test_changed_settings_keep_previous_index_available(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            config = make_config(root)
            store = FileIndexStore(Path(temporary_directory) / "index.sqlite3")
            cached = (make_file("one.py", str(root)),)
            store.replace(config, cached, datetime(2026, 8, 29, 10, 30))
            changed_config = make_config(root, exclude_dot_names=False)
            index = FileIndex(changed_config, store)

            snapshot = index.snapshot()
            self.assertTrue(snapshot.index_available)
            self.assertTrue(snapshot.settings_changed)
            self.assertEqual(
                index.search("", "name", False).entries,
                cached,
            )

    def test_empty_successful_index_is_still_available(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            config = make_config(root)
            store = FileIndexStore(Path(temporary_directory) / "index.sqlite3")
            store.replace(config, (), datetime(2026, 8, 30, 12, 15))

            index = FileIndex(config, store)

            snapshot = index.snapshot()
            self.assertTrue(snapshot.index_available)
            self.assertFalse(snapshot.settings_changed)

    def test_rejects_overlapping_refreshes_and_preserves_cache_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "project"
            root.mkdir()
            config = make_config(root)
            store = FileIndexStore(Path(temporary_directory) / "index.sqlite3")
            cached = (make_file("cached.py", str(root)),)
            store.replace(config, cached, datetime(2026, 8, 29, 10, 30))
            index = FileIndex(config, store)
            started = threading.Event()
            release = threading.Event()

            def failing_scan(_config: FilesConfig) -> tuple[FileEntry, ...]:
                started.set()
                release.wait(timeout=1)
                raise OSError("scan failed")

            with mock.patch(
                "commdeck.files.iter_directory_entries",
                side_effect=failing_scan,
            ):
                self.assertTrue(index.request_refresh())
                self.assertTrue(started.wait(timeout=1))
                self.assertFalse(index.request_refresh())
                release.set()
                deadline = time.monotonic() + 1
                while index.snapshot().is_refreshing and time.monotonic() < deadline:
                    time.sleep(0.005)

            snapshot = index.snapshot()
            self.assertFalse(snapshot.is_refreshing)
            self.assertEqual(snapshot.error, "scan failed")
            self.assertEqual(
                index.search("", "name", False).entries,
                cached,
            )


class FilesRunnerTests(unittest.TestCase):
    def test_opening_panel_does_not_request_an_index_refresh(self) -> None:
        desktop = mock.Mock()
        index = mock.Mock()
        index.snapshot.return_value = mock.Mock(
            revision=4,
            is_refreshing=False,
            error=None,
            last_refresh=datetime(2026, 9, 5, 15, 34),
            index_available=True,
            settings_changed=False,
        )
        root = mock.Mock()

        with (
            mock.patch("tkinter.Tk", return_value=root),
            mock.patch("commdeck.files.FilesPanel") as panel,
        ):
            FilesRunner(desktop, index).run()

        index.request_refresh.assert_not_called()
        self.assertIs(panel.call_args.args[2], index.search)
        root.after.assert_not_called()
        root.mainloop.assert_called_once_with()


class FilesPanelInteractionTests(unittest.TestCase):
    def test_horizontal_scroll_reaches_last_column_on_portrait_monitor(self):
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.addCleanup(root.destroy)
        root.withdraw()
        desktop = mock.Mock()
        desktop.foreground_window.return_value = None
        desktop.cursor_position.return_value = (30000, 0)
        desktop.screen_bounds_at.return_value = ScreenBounds(30000, 0, 720, 940)
        panel = FilesPanel(
            root, desktop,
            lambda *_args: files_module.FileSearchResult((), 0),
            loading=False, error=None, last_refresh=None,
            index_available=True, settings_changed=False,
            on_refresh_requested=lambda: None, on_close=lambda: None,
        )

        def close_panel() -> None:
            # Offscreen focus retries must not reach the next test's Tcl loop.
            for timer in root.tk.call("after", "info"):
                panel.window.after_cancel(timer)
            panel.close(restore_focus=False)

        self.addCleanup(close_panel)
        root.update()
        self.assertLess(panel.tree.xview()[1], 1)
        bars = [
            child for child in panel.tree.master.winfo_children()
            if child.winfo_class() == "TScrollbar"
        ]
        horizontal = next(
            bar for bar in bars if str(bar["orient"]) == "horizontal"
        )
        self.assertEqual(horizontal.winfo_manager(), "grid")
        panel.tree.xview_moveto(1)
        root.update_idletasks()
        self.assertAlmostEqual(panel.tree.xview()[1], 1)
        self.assertGreater(panel.tree.xview()[0], 0)
        panel.entry.insert(0, "report")
        self.assertEqual(panel.entry.get(), "report")

    def test_portrait_geometry_stays_within_work_area(self) -> None:
        self.assertEqual(
            calculate_files_geometry(ScreenBounds(1920, 0, 1080, 1872)),
            (1968, 48, 984, 1776),
        )

    def test_uses_margins_inside_bottom_taskbar_work_area(self) -> None:
        geometry = calculate_files_geometry(
            ScreenBounds(left=0, top=0, width=1920, height=1032)
        )

        self.assertEqual(geometry, (48, 48, 1824, 936))

    def test_uses_offset_work_area_for_top_and_side_taskbars(self) -> None:
        geometry = calculate_files_geometry(
            ScreenBounds(left=80, top=48, width=1840, height=1032)
        )

        self.assertEqual(geometry, (128, 96, 1744, 936))

    def test_typing_marks_query_pending_without_searching(self) -> None:
        panel = object.__new__(FilesPanel)
        panel.entry = mock.Mock()
        panel.entry.get.return_value = "report"
        panel._applied_query_text = ""
        panel.status = mock.Mock()
        panel._render_query = mock.Mock()

        panel._handle_query_changed()

        panel.status.set.assert_called_once_with(
            "Query changed · Press Enter to search"
        )
        panel._render_query.assert_not_called()

    def test_first_enter_applies_changed_query_and_second_opens(self) -> None:
        panel = object.__new__(FilesPanel)
        panel.entry = mock.Mock()
        panel.entry.get.return_value = "report"
        panel._applied_query_text = ""
        panel._render_query = mock.Mock()
        panel._handle_open = mock.Mock(return_value="break")
        event = object()

        self.assertEqual(panel._handle_enter(event), "break")

        self.assertEqual(panel._applied_query_text, "report")
        panel._render_query.assert_called_once_with()
        panel._handle_open.assert_not_called()

        self.assertEqual(panel._handle_enter(event), "break")
        panel._handle_open.assert_called_once_with(event)

    def test_explorer_error_keeps_the_panel_available_for_reporting(self) -> None:
        panel = object.__new__(FilesPanel)
        panel._selected_entry = mock.Mock(return_value=make_file("report.txt"))
        panel._desktop = mock.Mock()
        panel._desktop.show_in_new_tab.side_effect = OSError("blocked")
        panel.close = mock.Mock()

        with self.assertRaisesRegex(OSError, "blocked"):
            panel._handle_show_in_new_tab(object())

        panel.close.assert_not_called()


class DefaultSearchRootTests(unittest.TestCase):
    def test_search_paths_default_to_the_checkout_and_ignored_state(self) -> None:
        from commdeck.files import default_search_root

        project_root = Path(__file__).resolve().parents[1]
        self.assertEqual(default_search_root(), project_root)
        self.assertEqual(
            default_database_path(),
            project_root / "state" / "file-index.sqlite3",
        )


if __name__ == "__main__":
    unittest.main()
