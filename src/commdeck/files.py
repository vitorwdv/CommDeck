r"""Index, find, and open files from configured directories.

Roots and exclusions live in ``state/config/files.toml``; repeated ``--root``
arguments may override them. F5 refreshes the persistent SQLite metadata index
at ``state/file-index.sqlite3``. Refreshes stream into a temporary database and
replace the previous index only after success, so an existing index remains
searchable during failures. Opening the panel does not scan: press F5 to build
the first index. Public defaults cover ~/Desktop, ~/Documents, and ~/Downloads.
The index stores names, full paths, sizes, timestamps, and entry kinds; treat
it as private even though file contents are never indexed.

Plain terms must occur in the complete path. Prefix a term with ``~`` to
exclude it. Filters include ``name:``, ``path:``, ``ext:``, ``size:``,
``modified:``, and ``created:``. The ``path:`` filter searches the complete path
just like a plain term. Use ``ext:dir`` to return directories instead of files;
quoted values may contain spaces. Enter applies a changed query and opens the
selected result when pressed again. Up and Down select, Ctrl+C copies the path,
Shift+Enter opens a new Explorer window, and Ctrl+Enter requests a new Explorer
tab on Windows 11, restoring an existing Explorer window first if minimized.
If no Explorer window is available or tab automation fails, it opens a new
window instead. Escape clears before closing. Headings or Alt+P/S/M/C sort
the result columns.
The result table has horizontal and vertical scrollbars; use the bottom bar
to reach columns beyond a narrow or portrait monitor's visible width.
Ctrl+Backspace and Ctrl+Delete remove the previous or next word in the entry;
selected text is deleted first.

The query entry receives the insertion cursor when the panel opens. When File
Search was opened by Flight, pressing Liftoff again brings its process window
back to the foreground.

Searches return at most 500 rendered rows while reporting the complete count.
Searches index ordinary files and directories. Symlinked directories and
junctions are neither indexed nor traversed; inaccessible descendants are
skipped. Search text and opened-result history are never saved. Appearance
comes from ``state/config/themes.toml``.

Open File Search with ``F`` in Deck or run
``uv run --locked python scripts/run_files.py``. ``--reindex-only`` refreshes
the index without opening the Windows panel.

The panel fills the usable monitor work area with 48-pixel margins on all
four sides, excluding the taskbar.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from commdeck.configuration import (
    ConfigurationError,
    config_path,
    read_toml,
    state_directory,
)
from commdeck.text_editing import bind_entry_word_deletion
from commdeck.theme import (
    PANEL_TOP_MARGIN,
    UI_FONT,
    apply_panel_window_opacity,
    apply_theme,
    configure_scrollbar_styles,
    create_command_text,
)

from commdeck.applications import (
    ScreenBounds,
)


_OPEN_EXPLORER_TAB_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$filePath = [Environment]::GetEnvironmentVariable(
    'COMMDECK_SELECTED_FILE',
    'Process'
)
try {
    if (-not $filePath) {
        throw 'Selected file path is unavailable'
    }
    $folderPath = [IO.Path]::GetDirectoryName($filePath)
    $fileName = [IO.Path]::GetFileName($filePath)
    $windowHandle = [int64][Environment]::GetEnvironmentVariable(
        'COMMDECK_EXPLORER_HANDLE',
        'Process'
    )
    $shell = New-Object -ComObject Shell.Application
    $firstTab = @(
        $shell.Windows() | Where-Object {
            try {
                [int64]$_.HWND -eq $windowHandle -and
                    [IO.Path]::GetFileName($_.FullName) -ieq 'explorer.exe'
            } catch {
                $false
            }
        } | Select-Object -First 1
    )
    if ($firstTab.Count -eq 0) {
        throw 'Explorer window is not available through Shell automation'
    }
    $tabsBefore = @(
        $shell.Windows() | Where-Object {
            try {
                [int64]$_.HWND -eq $windowHandle -and
                    [IO.Path]::GetFileName($_.FullName) -ieq 'explorer.exe'
            } catch {
                $false
            }
        }
    ).Count

    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    $root = [Windows.Automation.AutomationElement]::FromHandle(
        [IntPtr]$windowHandle
    )
    $condition = New-Object Windows.Automation.PropertyCondition(
        [Windows.Automation.AutomationElement]::AutomationIdProperty,
        'AddButton'
    )
    $addButton = $root.FindFirst(
        [Windows.Automation.TreeScope]::Descendants,
        $condition
    )
    if ($null -eq $addButton) {
        throw 'Explorer Add New Tab button was not found'
    }
    $invoke = $addButton.GetCurrentPattern(
        [Windows.Automation.InvokePattern]::Pattern
    )
    $invoke.Invoke()

    $tabs = @()
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        Start-Sleep -Milliseconds 50
        $tabs = @(
            $shell.Windows() | Where-Object {
                try {
                    [int64]$_.HWND -eq $windowHandle -and
                        [IO.Path]::GetFileName($_.FullName) -ieq 'explorer.exe'
                } catch {
                    $false
                }
            }
        )
        if ($tabs.Count -gt $tabsBefore) {
            break
        }
    }
    if ($tabs.Count -le $tabsBefore) {
        throw 'Explorer did not publish the new tab'
    }

    $newTab = $tabs[-1]
    $newTab.Navigate2($folderPath)
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        Start-Sleep -Milliseconds 50
        try {
            $currentPath = [string]$newTab.Document.Folder.Self.Path
            if (
                [IO.Path]::GetFullPath($currentPath).TrimEnd('\') -ieq
                [IO.Path]::GetFullPath($folderPath).TrimEnd('\')
            ) {
                $item = $newTab.Document.Folder.ParseName($fileName)
                if ($null -ne $item) {
                    $newTab.Document.SelectItem($item, 29)
                }
                exit 0
            }
        } catch {
            # The tab can expose its view shortly after navigation completes.
        }
    }
    throw 'Explorer did not finish navigating the new tab'
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""


def default_search_root() -> Path:
    """Return the source checkout used for relative search paths."""

    return Path(__file__).resolve().parents[2]


MAX_VISIBLE_RESULTS = 500
FILES_EDGE_MARGIN = 48


@dataclass(frozen=True, slots=True)
class FilesConfig:
    """Describe configured index roots and traversal exclusions."""

    directories: tuple[Path, ...]
    exclude_dot_names: bool
    ignored_directory_names: frozenset[str]


@dataclass(frozen=True, slots=True)
class FileEntry:
    """Describe indexed metadata for one file-system entry."""

    name: str
    path: str
    size: int
    modified_at: float
    created_at: float
    is_directory: bool = False

    @property
    def parent_path(self) -> str:
        """Return the containing directory shown in the Path column."""

        return str(Path(self.path).parent)


@dataclass(frozen=True, slots=True)
class NumericConstraint:
    """Describe one comparison against a numeric file attribute."""

    operator: str
    value: int


@dataclass(frozen=True, slots=True)
class DateConstraint:
    """Describe one comparison against a local calendar date."""

    operator: str
    value: date


@dataclass(frozen=True, slots=True)
class FileQuery:
    """Contain parsed filters from one search entry value."""

    name_terms: tuple[str, ...] = ()
    path_terms: tuple[str, ...] = ()
    excluded_path_terms: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    sizes: tuple[NumericConstraint, ...] = ()
    modified_dates: tuple[DateConstraint, ...] = ()
    created_dates: tuple[DateConstraint, ...] = ()


@dataclass(frozen=True, slots=True)
class FileIndexSnapshot:
    """Describe the current state of the configured file index."""

    revision: int
    error: str | None
    is_refreshing: bool
    completed_at: float | None
    last_refresh: date | datetime | None
    index_available: bool
    settings_changed: bool


@dataclass(frozen=True, slots=True)
class FileSearchResult:
    """Contain one bounded database query and its complete match count."""

    entries: tuple[FileEntry, ...]
    total_count: int


class FilesDesktop(Protocol):
    """Describe desktop operations used by the transient file panel."""

    def enable_dpi_awareness(self) -> None:
        """Keep Tk and Win32 coordinates aligned."""

    def cursor_position(self) -> tuple[int, int]:
        """Return the cursor position in virtual-screen coordinates."""

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        """Return usable bounds for the monitor containing one point."""

    def foreground_window(self) -> int | None:
        """Return the foreground window handle, if one exists."""

    def focus_window(self, window_handle: int) -> None:
        """Bring a native window to the foreground."""

    def window_is_foreground(self, window_handle: int) -> bool:
        """Return whether a native window owns the foreground."""

    def keep_window_topmost(self, window_handle: int) -> None:
        """Keep a native window above ordinary windows."""

    def open_file(self, path: str) -> None:
        """Open a file with its Windows-associated application."""

    def show_in_folder(self, path: str) -> None:
        """Show a file selected in Windows File Explorer."""

    def show_in_new_tab(self, path: str) -> None:
        """Show a file in a new tab of the first Explorer window."""


def calculate_files_geometry(
    screen: ScreenBounds,
) -> tuple[int, int, int, int]:
    """Return Files geometry with 48-pixel margins inside the usable work area."""

    top_offset = PANEL_TOP_MARGIN
    width = max(1, screen.width - (2 * FILES_EDGE_MARGIN))
    height = max(1, screen.height - top_offset - FILES_EDGE_MARGIN)
    return (
        screen.left + FILES_EDGE_MARGIN,
        screen.top + top_offset,
        width,
        height,
    )


def normalize_search_text(value: str) -> str:
    """Normalize searchable metadata for accent-insensitive matching."""

    decomposed = unicodedata.normalize("NFKD", value)
    return " ".join(
        "".join(
            character
            for character in decomposed
            if not unicodedata.combining(character)
        )
        .casefold()
        .split()
    )


def _query_tokens(value: str) -> list[str]:
    lexer = shlex.shlex(value, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.escape = ""
    try:
        return list(lexer)
    except ValueError as error:
        raise ValueError("Close the unfinished quote") from error


_SIZE_PATTERN = re.compile(
    r"^(?P<operator><=|>=|<|>|=)?"
    r"(?P<number>\d+(?:\.\d+)?)"
    r"(?P<unit>b|kb|mb|gb)?$",
    re.IGNORECASE,
)
_DATE_PATTERN = re.compile(
    r"^(?P<operator><=|>=|<|>|=)?(?P<value>\d{4}-\d{2}-\d{2})$"
)
_SIZE_MULTIPLIERS = {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3}


def parse_size_constraint(value: str) -> NumericConstraint:
    """Parse a comparison such as ``<100kb`` into bytes."""

    match = _SIZE_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ValueError("Size must look like size:<100kb")
    operator = match.group("operator") or "="
    unit = (match.group("unit") or "b").casefold()
    size = float(match.group("number")) * _SIZE_MULTIPLIERS[unit]
    return NumericConstraint(operator, round(size))


def parse_date_constraint(value: str, field_name: str) -> DateConstraint:
    """Parse a local-date comparison such as ``>=2026-08-01``."""

    match = _DATE_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"{field_name.title()} must use YYYY-MM-DD")
    try:
        parsed_date = date.fromisoformat(match.group("value"))
    except ValueError as error:
        raise ValueError(f"{field_name.title()} is not a valid date") from error
    return DateConstraint(match.group("operator") or "=", parsed_date)


def parse_file_query(value: str) -> FileQuery:
    """Parse user text into composable file metadata filters."""

    name_terms: list[str] = []
    path_terms: list[str] = []
    excluded_path_terms: list[str] = []
    extensions: list[str] = []
    sizes: list[NumericConstraint] = []
    modified_dates: list[DateConstraint] = []
    created_dates: list[DateConstraint] = []

    for token in _query_tokens(value):
        if token.startswith("~"):
            excluded_value = token[1:]
            if not excluded_value:
                raise ValueError("Exclusion needs a value")
            excluded_path_terms.append(normalize_search_text(excluded_value))
            continue
        if ":" not in token:
            path_terms.append(normalize_search_text(token))
            continue
        field, field_value = token.split(":", 1)
        field = field.casefold()
        if not field_value:
            raise ValueError(f"{field or 'Filter'} needs a value")
        if field == "name":
            name_terms.append(normalize_search_text(field_value))
        elif field == "path":
            path_terms.append(normalize_search_text(field_value))
        elif field == "ext":
            extensions.append(field_value.casefold().lstrip("."))
        elif field == "size":
            sizes.append(parse_size_constraint(field_value))
        elif field == "modified":
            modified_dates.append(
                parse_date_constraint(field_value, "modified")
            )
        elif field == "created":
            created_dates.append(parse_date_constraint(field_value, "created"))
        else:
            raise ValueError(f"Unknown filter: {field}")

    return FileQuery(
        name_terms=tuple(term for term in name_terms if term),
        path_terms=tuple(term for term in path_terms if term),
        excluded_path_terms=tuple(
            term for term in excluded_path_terms if term
        ),
        extensions=tuple(extension for extension in extensions if extension),
        sizes=tuple(sizes),
        modified_dates=tuple(modified_dates),
        created_dates=tuple(created_dates),
    )


def _compare(left: int | date, constraint: NumericConstraint | DateConstraint) -> bool:
    if constraint.operator == "<":
        return left < constraint.value
    if constraint.operator == "<=":
        return left <= constraint.value
    if constraint.operator == ">":
        return left > constraint.value
    if constraint.operator == ">=":
        return left >= constraint.value
    return left == constraint.value


def file_matches_query(entry: FileEntry, query: FileQuery) -> bool:
    """Return whether one indexed entry satisfies every query filter."""

    normalized_name = normalize_search_text(entry.name)
    normalized_path = normalize_search_text(entry.path)
    if not all(term in normalized_name for term in query.name_terms):
        return False
    if not all(term in normalized_path for term in query.path_terms):
        return False
    if any(term in normalized_path for term in query.excluded_path_terms):
        return False
    if query.extensions:
        file_extensions = tuple(
            extension for extension in query.extensions if extension != "dir"
        )
        includes_directories = "dir" in query.extensions
        if entry.is_directory:
            if not includes_directories:
                return False
        else:
            suffix = Path(entry.name).suffix.casefold().lstrip(".")
            if suffix not in file_extensions:
                return False
    if not all(_compare(entry.size, item) for item in query.sizes):
        return False
    modified_date = datetime.fromtimestamp(entry.modified_at).date()
    if not all(_compare(modified_date, item) for item in query.modified_dates):
        return False
    created_date = datetime.fromtimestamp(entry.created_at).date()
    return all(_compare(created_date, item) for item in query.created_dates)


def filter_files(
    entries: Sequence[FileEntry],
    query_text: str,
) -> tuple[FileEntry, ...]:
    """Return indexed entries matching a query in complete-path order."""

    query = parse_file_query(query_text)
    matches = [
        entry
        for entry in entries
        if file_matches_query(entry, query)
    ]
    return sort_files(matches, "path")


def sort_files(
    entries: Sequence[FileEntry],
    column: str,
    *,
    descending: bool = False,
) -> tuple[FileEntry, ...]:
    """Sort file-system entries by one displayed metadata column."""

    key_functions: dict[str, Callable[[FileEntry], object]] = {
        "name": lambda entry: normalize_search_text(entry.name),
        "path": lambda entry: normalize_search_text(entry.path),
        "size": lambda entry: entry.size,
        "modified": lambda entry: entry.modified_at,
        "created": lambda entry: entry.created_at,
    }
    try:
        primary_key = key_functions[column]
    except KeyError as error:
        raise ValueError(f"Unknown sort column: {column}") from error

    name_sorted = sorted(
        entries,
        key=lambda entry: (
            normalize_search_text(entry.name),
            entry.path.casefold(),
        ),
    )
    return tuple(
        sorted(name_sorted, key=primary_key, reverse=descending)
    )


def format_file_size(size: int) -> str:
    """Format a byte count compactly for the Size column."""

    if size < 1024:
        return f"{size} B"
    for unit, divisor in (("KB", 1024), ("MB", 1024**2), ("GB", 1024**3)):
        amount = size / divisor
        if amount < 1024 or unit == "GB":
            return f"{amount:.1f} {unit}"
    return f"{size} B"


def format_file_time(timestamp: float) -> str:
    """Format a local file timestamp for a stable-width table cell."""

    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def format_last_refresh(value: date | datetime | None) -> str:
    """Format the last successful index completion for the panel."""

    if value is None:
        return "Last refreshed · Never"
    if isinstance(value, datetime):
        local_value = value.astimezone() if value.tzinfo else value
        return f"Last refreshed · {local_value:%Y-%m-%d %H:%M}"
    return f"Last refreshed · {value.isoformat()} · Time unavailable"


def file_entry_display_values(entry: FileEntry) -> tuple[str, ...]:
    """Return the exact text shown across one result table row."""

    return (
        entry.path,
        "Folder" if entry.is_directory else format_file_size(entry.size),
        format_file_time(entry.modified_at),
        format_file_time(entry.created_at),
    )


def load_files_config(path: Path | None = None) -> FilesConfig:
    """Load and validate configured file-index roots and ignore rules."""

    resolved_path = (path or config_path("files.toml")).resolve()
    data = read_toml(resolved_path)
    if data.get("version") != 1:
        raise ConfigurationError("files.toml requires version = 1")

    raw_directories = data.get("directories")
    if not isinstance(raw_directories, list) or not raw_directories:
        raise ConfigurationError(
            "files.toml requires a non-empty directories array"
        )
    project_root = (
        default_search_root() if path is None else resolved_path.parent.parent
    )
    directories: list[Path] = []
    identities: set[str] = set()
    for index, raw_directory in enumerate(raw_directories, start=1):
        if not isinstance(raw_directory, str) or not raw_directory.strip():
            raise ConfigurationError(
                f"files.toml directory {index} must be a non-empty string"
            )
        directory = Path(raw_directory.strip()).expanduser()
        if not directory.is_absolute():
            directory = project_root / directory
        resolved_directory = directory.resolve()
        identity = os.path.normcase(str(resolved_directory))
        if identity not in identities:
            identities.add(identity)
            directories.append(resolved_directory)

    exclude_dot_names = data.get("exclude_dot_names")
    if not isinstance(exclude_dot_names, bool):
        raise ConfigurationError(
            "files.toml requires boolean exclude_dot_names"
        )
    raw_ignored_names = data.get("ignored_directory_names")
    if not isinstance(raw_ignored_names, list):
        raise ConfigurationError(
            "files.toml requires an ignored_directory_names array"
        )
    ignored_names: set[str] = set()
    for index, raw_name in enumerate(raw_ignored_names, start=1):
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ConfigurationError(
                "files.toml ignored directory "
                f"{index} must be a non-empty string"
            )
        ignored_names.add(raw_name.strip().casefold())
    return FilesConfig(
        tuple(directories),
        exclude_dot_names,
        frozenset(ignored_names),
    )


def _index_signature(config: FilesConfig) -> str:
    """Return a stable cache identity for roots and traversal rules."""

    return json.dumps(
        {
            "directories": [str(path) for path in config.directories],
            "exclude_dot_names": config.exclude_dot_names,
            "ignored_directory_names": sorted(
                config.ignored_directory_names
            ),
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def iter_directory_entries(config: FilesConfig) -> Iterable[FileEntry]:
    """Yield entry metadata with one scandir traversal and no directory links."""

    for root in config.directories:
        if not root.is_dir():
            raise OSError(f"configured index directory is unavailable: {root}")

    roots = tuple(
        root
        for root in config.directories
        if not any(
            root != other and root.is_relative_to(other)
            for other in config.directories
        )
    )
    for root in roots:
        pending = [root]
        while pending:
            directory = pending.pop()
            try:
                children = os.scandir(directory)
            except OSError:
                continue
            with children:
                for child in children:
                    if config.exclude_dot_names and child.name.startswith("."):
                        continue
                    try:
                        is_link = child.is_symlink()
                        is_junction = (
                            child.is_junction()
                            if hasattr(child, "is_junction")
                            else False
                        )
                        if is_junction:
                            continue
                        if child.is_dir(follow_symlinks=False):
                            if child.name.casefold() in (
                                config.ignored_directory_names
                            ):
                                continue
                            metadata = child.stat(follow_symlinks=False)
                            yield FileEntry(
                                name=child.name,
                                path=str(child.path),
                                size=0,
                                modified_at=metadata.st_mtime,
                                created_at=metadata.st_ctime,
                                is_directory=True,
                            )
                            pending.append(Path(child.path))
                            continue
                        if is_link and child.is_dir(follow_symlinks=True):
                            continue
                        metadata = child.stat(follow_symlinks=False)
                    except (FileNotFoundError, PermissionError, OSError):
                        continue
                    yield FileEntry(
                        name=child.name,
                        path=str(child.path),
                        size=metadata.st_size,
                        modified_at=metadata.st_mtime,
                        created_at=metadata.st_ctime,
                    )


def scan_directories(config: FilesConfig) -> tuple[FileEntry, ...]:
    """Return a stable materialized scan for callers that need a snapshot."""

    entries = list(iter_directory_entries(config))
    entries.sort(
        key=lambda entry: (normalize_search_text(entry.name), entry.path)
    )
    return tuple(entries)


class FileIndexStore:
    """Persist and query the configured metadata inventory in SQLite."""

    _SCHEMA_VERSION = "3"
    _ENTRY_KINDS = "files_and_directories"

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def _connect(self) -> sqlite3.Connection:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path, timeout=10)
        has_schema = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1"
        ).fetchone()
        if has_schema is None:
            self._create_schema(connection)
        else:
            self._migrate_directory_column(connection)
        return connection

    @classmethod
    def _migrate_directory_column(
        cls,
        connection: sqlite3.Connection,
    ) -> None:
        """Add the entry-kind column while keeping an older index searchable."""

        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(files)")
        }
        if "is_directory" not in columns:
            connection.execute(
                "ALTER TABLE files ADD COLUMN "
                "is_directory INTEGER NOT NULL DEFAULT 0"
            )
        metadata = dict(connection.execute("SELECT key, value FROM metadata"))
        if metadata.get("schema_version") == "2":
            connection.execute(
                "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
                ("schema_version", cls._SCHEMA_VERSION),
            )
        connection.commit()

    @staticmethod
    def _create_schema(
        connection: sqlite3.Connection,
        *,
        create_indexes: bool = True,
    ) -> None:
        """Create the compact metadata and trigram-search schema."""

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                size INTEGER NOT NULL,
                modified_at REAL NOT NULL,
                created_at REAL NOT NULL,
                is_directory INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS search_text (
                file_id INTEGER PRIMARY KEY,
                normalized_name TEXT NOT NULL,
                normalized_path TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS file_search_fts USING fts5(
                normalized_name,
                normalized_path,
                content='search_text',
                content_rowid='file_id',
                tokenize='trigram'
            )
            """
        )
        connection.commit()
        if create_indexes:
            FileIndexStore._create_indexes(connection)

    @staticmethod
    def _create_indexes(connection: sqlite3.Connection) -> None:
        """Create indexes after bulk loading when building a replacement."""

        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS search_text_by_path
            ON search_text(normalized_path)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS files_by_size
            ON files(size)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS files_by_modified
            ON files(modified_at)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS files_by_created
            ON files(created_at)
            """
        )
        connection.commit()

    def index_status(
        self,
        config: FilesConfig,
    ) -> tuple[date | datetime | None, bool, bool]:
        """Return last completion, availability, and settings mismatch."""

        with closing(self._connect()) as connection:
            metadata = dict(
                connection.execute("SELECT key, value FROM metadata")
            )
        stored_signature = metadata.get("index_signature")
        index_available = stored_signature is not None or any(
            key in metadata for key in ("last_scan_date", "last_refresh_at")
        )
        settings_changed = (
            index_available
            and (
                stored_signature != _index_signature(config)
                or metadata.get("entry_kinds") != self._ENTRY_KINDS
            )
        )
        raw_refresh = metadata.get("last_refresh_at")
        if raw_refresh:
            try:
                return (
                    datetime.fromisoformat(raw_refresh),
                    index_available,
                    settings_changed,
                )
            except ValueError:
                pass
        raw_scan_date = metadata.get("last_scan_date")
        try:
            scan_date = (
                date.fromisoformat(raw_scan_date)
                if raw_scan_date
                else None
            )
        except ValueError:
            scan_date = None
        if scan_date is not None:
            try:
                modified_at = datetime.fromtimestamp(
                    self.database_path.stat().st_mtime
                ).astimezone()
            except OSError:
                modified_at = None
            if modified_at is not None and modified_at.date() == scan_date:
                return modified_at, index_available, settings_changed
        return scan_date, index_available, settings_changed

    @staticmethod
    def _scan_date(
        connection: sqlite3.Connection,
    ) -> date | None:
        metadata = dict(connection.execute("SELECT key, value FROM metadata"))
        raw_scan_date = metadata.get("last_scan_date")
        try:
            return date.fromisoformat(raw_scan_date) if raw_scan_date else None
        except ValueError:
            return None

    def load(
        self,
        config: FilesConfig,
    ) -> tuple[tuple[FileEntry, ...], date | None]:
        """Load cached entries even when traversal settings have changed."""

        with closing(self._connect()) as connection:
            scan_date = self._scan_date(connection)
            rows = connection.execute(
                """
                SELECT name, path, size, modified_at, created_at, is_directory
                FROM files
                ORDER BY name COLLATE NOCASE, path COLLATE NOCASE
                """
            )
            entries = tuple(
                FileEntry(*row[:5], is_directory=bool(row[5]))
                for row in rows
            )
        return entries, scan_date

    @staticmethod
    def _ensure_search_rows(connection: sqlite3.Connection) -> None:
        metadata = dict(connection.execute("SELECT key, value FROM metadata"))
        index_signature = metadata.get("index_signature")
        if metadata.get("search_signature") == index_signature:
            return
        file_count = int(
            connection.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        )
        search_count = int(
            connection.execute("SELECT COUNT(*) FROM file_search").fetchone()[0]
        )
        rebuild_required = file_count != search_count
        with connection:
            if rebuild_required:
                source_rows = connection.execute("SELECT path, name FROM files")
                connection.execute("DELETE FROM file_search")
                connection.executemany(
                    """
                    INSERT INTO file_search(
                        path, normalized_name, normalized_path
                    ) VALUES (?, ?, ?)
                    """,
                    (
                        (
                            path,
                            normalize_search_text(name),
                            normalize_search_text(path),
                        )
                        for path, name in source_rows
                    ),
                )
            connection.execute(
                """
                INSERT OR REPLACE INTO metadata(key, value)
                VALUES ('search_signature', ?)
                """,
                (index_signature or "",),
            )

    @staticmethod
    def _like_pattern(value: str) -> str:
        escaped = value.replace("\\", "\\\\")
        escaped = escaped.replace("%", "\\%").replace("_", "\\_")
        return f"%{escaped}%"

    @classmethod
    def _like_suffix(cls, value: str) -> str:
        return cls._like_pattern(value).removesuffix("%")

    @staticmethod
    def _fts_phrase(value: str) -> str:
        return '"' + value.replace('"', '""') + '"'

    def _search_v2(
        self,
        connection: sqlite3.Connection,
        query: FileQuery,
        sort_column: str,
        descending: bool,
        limit: int,
    ) -> FileSearchResult:
        """Search the compact schema through a bounded trigram candidate set."""

        clauses: list[str] = []
        parameters: list[object] = []
        fts_clauses: list[str] = []

        for column, terms in (
            ("normalized_name", query.name_terms),
            ("normalized_path", query.path_terms),
        ):
            for term in terms:
                clauses.append(f"t.{column} LIKE ? ESCAPE '\\'")
                parameters.append(self._like_pattern(term))
                if len(term) >= 3:
                    fts_clauses.append(
                        f"{column} : {self._fts_phrase(term)}"
                    )

        for term in query.excluded_path_terms:
            clauses.append("t.normalized_path NOT LIKE ? ESCAPE '\\'")
            parameters.append(self._like_pattern(term))

        file_extensions = tuple(
            extension for extension in query.extensions if extension != "dir"
        )
        includes_directories = "dir" in query.extensions
        if query.extensions:
            extension_clauses = []
            if includes_directories:
                extension_clauses.append("f.is_directory = 1")
            extension_clauses.extend(
                "(f.is_directory = 0 AND "
                "t.normalized_name LIKE ? ESCAPE '\\')"
                for _extension in file_extensions
            )
            clauses.append("(" + " OR ".join(extension_clauses) + ")")
            parameters.extend(
                self._like_suffix(f".{extension}")
                for extension in file_extensions
            )
            extension_terms = tuple(
                f".{extension}" for extension in file_extensions
            )
            if (
                extension_terms
                and not includes_directories
                and all(len(term) >= 3 for term in extension_terms)
            ):
                fts_clauses.append(
                    "("
                    + " OR ".join(
                        "normalized_name : " + self._fts_phrase(term)
                        for term in extension_terms
                    )
                    + ")"
                )

        for constraint in query.sizes:
            clauses.append(f"f.size {constraint.operator} ?")
            parameters.append(constraint.value)
        for column, constraints in (
            ("f.modified_at", query.modified_dates),
            ("f.created_at", query.created_dates),
        ):
            for constraint in constraints:
                start = datetime.combine(
                    constraint.value,
                    datetime.min.time(),
                ).timestamp()
                next_day = datetime.combine(
                    constraint.value + timedelta(days=1),
                    datetime.min.time(),
                ).timestamp()
                if constraint.operator == "=":
                    clauses.extend((f"{column} >= ?", f"{column} < ?"))
                    parameters.extend((start, next_day))
                elif constraint.operator == "<":
                    clauses.append(f"{column} < ?")
                    parameters.append(start)
                elif constraint.operator == "<=":
                    clauses.append(f"{column} < ?")
                    parameters.append(next_day)
                elif constraint.operator == ">":
                    clauses.append(f"{column} >= ?")
                    parameters.append(next_day)
                else:
                    clauses.append(f"{column} >= ?")
                    parameters.append(start)

        requires_file_columns = bool(
            query.extensions
            or query.sizes
            or query.modified_dates
            or query.created_dates
        )
        if fts_clauses:
            clauses.insert(0, "file_search_fts MATCH ?")
            parameters.insert(0, " AND ".join(fts_clauses))
            search_from_sql = (
                " FROM file_search_fts"
                " JOIN search_text AS t ON t.file_id = file_search_fts.rowid"
            )
        else:
            search_from_sql = " FROM search_text AS t"
        count_from_sql = search_from_sql
        if requires_file_columns:
            count_from_sql += " JOIN files AS f ON f.id = t.file_id"
        selection_from_sql = (
            search_from_sql + " JOIN files AS f ON f.id = t.file_id"
        )
        where_sql = " WHERE " + " AND ".join(clauses) if clauses else ""
        sort_expression = {
            "name": "t.normalized_name",
            "path": "t.normalized_path",
            "size": "f.size",
            "modified": "f.modified_at",
            "created": "f.created_at",
        }[sort_column]
        direction = "DESC" if descending else "ASC"
        order_sql = (
            f" ORDER BY {sort_expression} {direction}, "
            "t.normalized_name ASC, t.normalized_path ASC"
        )
        total_count = int(
            connection.execute(
                "SELECT COUNT(*)" + count_from_sql + where_sql,
                parameters,
            ).fetchone()[0]
        )
        rows = connection.execute(
            "SELECT f.name, f.path, f.size, f.modified_at, f.created_at, "
            "f.is_directory"
            + selection_from_sql
            + where_sql
            + order_sql
            + " LIMIT ?",
            (*parameters, limit),
        )
        return FileSearchResult(
            tuple(
                FileEntry(*row[:5], is_directory=bool(row[5]))
                for row in rows
            ),
            total_count,
        )

    def search(
        self,
        config: FilesConfig,
        query_text: str,
        sort_column: str,
        descending: bool,
        limit: int = MAX_VISIBLE_RESULTS,
    ) -> FileSearchResult:
        """Query only bounded visible rows while returning the full count."""

        query = parse_file_query(query_text)
        sort_expressions = {
            "name": "s.normalized_name",
            "path": "s.normalized_path",
            "size": "f.size",
            "modified": "f.modified_at",
            "created": "f.created_at",
        }
        try:
            sort_expression = sort_expressions[sort_column]
        except KeyError as error:
            raise ValueError(f"Unknown sort column: {sort_column}") from error

        clauses: list[str] = []
        parameters: list[object] = []
        for term in query.name_terms:
            clauses.append("s.normalized_name LIKE ? ESCAPE '\\'")
            parameters.append(self._like_pattern(term))
        for term in query.path_terms:
            clauses.append("s.normalized_path LIKE ? ESCAPE '\\'")
            parameters.append(self._like_pattern(term))
        for term in query.excluded_path_terms:
            clauses.append("s.normalized_path NOT LIKE ? ESCAPE '\\'")
            parameters.append(self._like_pattern(term))
        file_extensions = tuple(
            extension for extension in query.extensions if extension != "dir"
        )
        includes_directories = "dir" in query.extensions
        if query.extensions and file_extensions:
            extension_clauses = [
                "s.normalized_name LIKE ? ESCAPE '\\'"
                for _extension in file_extensions
            ]
            clauses.append("(" + " OR ".join(extension_clauses) + ")")
            parameters.extend(
                self._like_suffix(f".{extension}")
                for extension in file_extensions
            )
        for constraint in query.sizes:
            clauses.append(f"f.size {constraint.operator} ?")
            parameters.append(constraint.value)
        for column, constraints in (
            ("f.modified_at", query.modified_dates),
            ("f.created_at", query.created_dates),
        ):
            for constraint in constraints:
                start = datetime.combine(
                    constraint.value,
                    datetime.min.time(),
                ).timestamp()
                next_day = datetime.combine(
                    constraint.value + timedelta(days=1),
                    datetime.min.time(),
                ).timestamp()
                if constraint.operator == "=":
                    clauses.extend((f"{column} >= ?", f"{column} < ?"))
                    parameters.extend((start, next_day))
                elif constraint.operator == "<":
                    clauses.append(f"{column} < ?")
                    parameters.append(start)
                elif constraint.operator == "<=":
                    clauses.append(f"{column} < ?")
                    parameters.append(next_day)
                elif constraint.operator == ">":
                    clauses.append(f"{column} >= ?")
                    parameters.append(next_day)
                else:
                    clauses.append(f"{column} >= ?")
                    parameters.append(start)
        where_sql = " WHERE " + " AND ".join(clauses) if clauses else ""
        direction = "DESC" if descending else "ASC"
        order_sql = (
            f" ORDER BY {sort_expression} {direction}, "
            "s.normalized_name ASC, s.normalized_path ASC"
        )

        with closing(self._connect()) as connection:
            metadata = dict(
                connection.execute("SELECT key, value FROM metadata")
            )
            if not any(
                key in metadata
                for key in (
                    "index_signature",
                    "last_scan_date",
                    "last_refresh_at",
                )
            ):
                return FileSearchResult((), 0)
            if metadata.get("schema_version") == self._SCHEMA_VERSION:
                return self._search_v2(
                    connection,
                    query,
                    sort_column,
                    descending,
                    limit,
                )
            if includes_directories and not file_extensions:
                return FileSearchResult((), 0)
            self._ensure_search_rows(connection)
            from_sql = (
                " FROM files AS f JOIN file_search AS s ON s.path = f.path"
            )
            requires_file_columns = bool(
                query.sizes
                or query.modified_dates
                or query.created_dates
            )
            if not clauses:
                count_from_sql = " FROM files AS f"
            elif requires_file_columns:
                count_from_sql = from_sql
            else:
                count_from_sql = " FROM file_search AS s"
            total_count = int(
                connection.execute(
                    "SELECT COUNT(*)" + count_from_sql + where_sql,
                    parameters,
                ).fetchone()[0]
            )
            selection_from_sql = {
                "name": (
                    " FROM file_search AS s INDEXED BY file_search_by_name"
                    " JOIN files AS f ON f.path = s.path"
                ),
                "path": (
                    " FROM file_search AS s INDEXED BY file_search_by_path"
                    " JOIN files AS f ON f.path = s.path"
                ),
                "size": (
                    " FROM files AS f INDEXED BY files_by_size"
                    " JOIN file_search AS s ON s.path = f.path"
                ),
                "modified": (
                    " FROM files AS f INDEXED BY files_by_modified"
                    " JOIN file_search AS s ON s.path = f.path"
                ),
                "created": (
                    " FROM files AS f INDEXED BY files_by_created"
                    " JOIN file_search AS s ON s.path = f.path"
                ),
            }[sort_column]
            if clauses and not requires_file_columns:
                search_index = (
                    "file_search_by_path"
                    if sort_column == "path"
                    else "file_search_by_name"
                )
                bounded_in_search_table = sort_column in {"name", "path"}
                search_limit_sql = (
                    order_sql + " LIMIT ?"
                    if bounded_in_search_table
                    else ""
                )
                selection_sql = (
                    "WITH search_matches AS MATERIALIZED ("
                    "SELECT path, normalized_name, normalized_path"
                    f" FROM file_search AS s INDEXED BY {search_index}"
                    + where_sql
                    + search_limit_sql
                    + ") "
                    "SELECT f.name, f.path, f.size, "
                    "f.modified_at, f.created_at"
                    " FROM search_matches AS s"
                    " JOIN files AS f ON f.path = s.path"
                    + order_sql
                )
                if not bounded_in_search_table:
                    selection_sql += " LIMIT ?"
            else:
                selection_sql = (
                    "SELECT f.name, f.path, f.size, "
                    "f.modified_at, f.created_at"
                    + selection_from_sql
                    + where_sql
                    + order_sql
                    + " LIMIT ?"
                )
            rows = connection.execute(
                selection_sql,
                (*parameters, limit),
            )
            entries = tuple(FileEntry(*row) for row in rows)
        return FileSearchResult(entries, total_count)

    def replace(
        self,
        config: FilesConfig,
        entries: Iterable[FileEntry],
        refreshed_at: datetime | None = None,
    ) -> datetime:
        """Atomically replace cached metadata after a successful scan."""

        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f"{self.database_path.name}.",
            suffix=".tmp",
            dir=self.database_path.parent,
        )
        os.close(descriptor)
        temporary_path = Path(temporary_name)
        try:
            with closing(
                sqlite3.connect(temporary_path, timeout=10)
            ) as connection:
                connection.execute("PRAGMA journal_mode = OFF")
                connection.execute("PRAGMA synchronous = OFF")
                self._create_schema(connection, create_indexes=False)
                with connection:
                    file_rows: list[tuple[object, ...]] = []
                    search_rows: list[tuple[object, ...]] = []

                    def flush_rows() -> None:
                        connection.executemany(
                            """
                            INSERT INTO files(
                                id, path, name, size, modified_at, created_at,
                                is_directory
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            file_rows,
                        )
                        connection.executemany(
                            """
                            INSERT INTO search_text(
                                file_id, normalized_name, normalized_path
                            ) VALUES (?, ?, ?)
                            """,
                            search_rows,
                        )
                        file_rows.clear()
                        search_rows.clear()

                    for index, entry in enumerate(entries, start=1):
                        file_rows.append(
                            (
                                index,
                                entry.path,
                                entry.name,
                                entry.size,
                                entry.modified_at,
                                entry.created_at,
                                int(entry.is_directory),
                            )
                        )
                        search_rows.append(
                            (
                                index,
                                normalize_search_text(entry.name),
                                normalize_search_text(entry.path),
                            )
                        )
                        if len(file_rows) == 5_000:
                            flush_rows()
                    if file_rows:
                        flush_rows()
                    self._create_indexes(connection)
                    connection.execute(
                        "INSERT INTO file_search_fts(file_search_fts) "
                        "VALUES ('rebuild')"
                    )
                    completed_at = refreshed_at or datetime.now().astimezone()
                    signature = _index_signature(config)
                    connection.executemany(
                        "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
                        (
                            ("schema_version", self._SCHEMA_VERSION),
                            ("entry_kinds", self._ENTRY_KINDS),
                            ("index_signature", signature),
                            ("search_signature", signature),
                            ("last_scan_date", completed_at.date().isoformat()),
                            (
                                "last_refresh_at",
                                completed_at.isoformat(timespec="seconds"),
                            ),
                        ),
                    )
            temporary_path.replace(self.database_path)
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise
        return completed_at


class FileIndex:
    """Maintain a cached file inventory and refresh it on one worker."""

    def __init__(self, config: FilesConfig, store: FileIndexStore) -> None:
        self.config = config
        self._store = store
        last_refresh, index_available, settings_changed = store.index_status(
            config
        )
        self._lock = threading.Lock()
        self._revision = 0
        self._error: str | None = None
        self._is_refreshing = False
        self._completed_at: float | None = None
        self._last_refresh = last_refresh
        self._index_available = index_available
        self._settings_changed = settings_changed

    def request_refresh(self) -> bool:
        """Start a background scan unless one is already running."""

        with self._lock:
            if self._is_refreshing:
                return False
            self._is_refreshing = True
        threading.Thread(
            target=self._refresh,
            name="File index refresh",
            daemon=True,
        ).start()
        return True

    def _refresh(self) -> None:
        try:
            last_refresh = self._store.replace(
                self.config,
                iter_directory_entries(self.config),
            )
            error = None
        except Exception as scan_error:
            last_refresh = None
            error = str(scan_error)
        with self._lock:
            if last_refresh is not None:
                self._last_refresh = last_refresh
                self._index_available = True
                self._settings_changed = False
            self._error = error
            self._is_refreshing = False
            self._completed_at = time.monotonic()
            self._revision += 1

    def snapshot(self) -> FileIndexSnapshot:
        """Return cached state without touching the filesystem."""

        with self._lock:
            return FileIndexSnapshot(
                revision=self._revision,
                error=self._error,
                is_refreshing=self._is_refreshing,
                completed_at=self._completed_at,
                last_refresh=self._last_refresh,
                index_available=self._index_available,
                settings_changed=self._settings_changed,
            )

    def search(
        self,
        query_text: str,
        sort_column: str,
        descending: bool,
    ) -> FileSearchResult:
        """Return one bounded search without loading the entire index."""

        return self._store.search(
            self.config,
            query_text,
            sort_column,
            descending,
        )


def default_database_path() -> Path:
    """Return the ignored project-local path used by the file panel."""

    return state_directory() / "file-index.sqlite3"


class WindowsFilesDesktop:
    """Provide Win32 placement, focus, and file-opening operations."""

    def __init__(self) -> None:
        from commdeck.deck import WindowsDeckDesktop

        self._desktop = WindowsDeckDesktop()
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.IsIconic.argtypes = [ctypes.c_void_p]
        self._user32.IsIconic.restype = ctypes.c_bool
        self._user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._user32.ShowWindow.restype = ctypes.c_bool
        self._user32.FindWindowExW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_wchar_p,
        ]
        self._user32.FindWindowExW.restype = ctypes.c_void_p

    def enable_dpi_awareness(self) -> None:
        self._desktop.enable_dpi_awareness()

    def cursor_position(self) -> tuple[int, int]:
        return self._desktop.cursor_position()

    def screen_bounds_at(self, x_position: int, y_position: int) -> ScreenBounds:
        return self._desktop.screen_bounds_at(x_position, y_position)

    def foreground_window(self) -> int | None:
        return self._desktop.foreground_window()

    def focus_window(self, window_handle: int) -> None:
        self._desktop.focus_window(window_handle)

    def window_is_foreground(self, window_handle: int) -> bool:
        return self._desktop.window_is_foreground(window_handle)

    def keep_window_topmost(self, window_handle: int) -> None:
        self._desktop.keep_window_topmost(window_handle)

    def open_file(self, path: str) -> None:
        """Open a file with its registered Windows application."""

        os.startfile(path)  # type: ignore[attr-defined]

    def show_in_folder(self, path: str) -> None:
        """Open a file's containing directory in a new Explorer window."""

        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        subprocess.Popen(
            [
                str(system_root / "explorer.exe"),
                "/n,",
                str(Path(path).parent),
            ],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def show_in_new_tab(self, path: str) -> None:
        """Select a file in a new tab of the first Explorer window."""

        window_handle = self._first_explorer_window()
        if window_handle is None:
            self._show_selected_in_explorer(path)
            return

        # Minimized Explorer windows do not expose the XAML tab controls.
        # Restore the window before the automation process looks for AddButton.
        if self._user32.IsIconic(window_handle):
            self._user32.ShowWindow(window_handle, 9)  # SW_RESTORE
        self._desktop.focus_window(window_handle)
        encoded_script = base64.b64encode(
            _OPEN_EXPLORER_TAB_SCRIPT.encode("utf-16-le")
        ).decode("ascii")
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        powershell = (
            system_root / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        environment = os.environ.copy()
        environment["COMMDECK_SELECTED_FILE"] = path
        environment["COMMDECK_EXPLORER_HANDLE"] = str(
            window_handle
        )
        try:
            result = subprocess.run(
                [
                    str(powershell),
                    "-NoProfile",
                    "-NonInteractive",
                    "-EncodedCommand",
                    encoded_script,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env=environment,
                check=False,
                timeout=6,
            )
        except (OSError, subprocess.TimeoutExpired):
            self._show_selected_in_explorer(path)
            return
        if result.returncode != 0:
            self._show_selected_in_explorer(path)
            return
        self._desktop.focus_window(window_handle)

    def _first_explorer_window(self) -> int | None:
        window_handle = self._user32.FindWindowExW(
            None,
            None,
            "CabinetWClass",
            None,
        )
        return int(window_handle) if window_handle else None

    @staticmethod
    def _show_selected_in_explorer(path: str) -> None:
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        subprocess.Popen(
            [str(system_root / "explorer.exe"), "/n,/select,", path],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


class FilesPanel:
    """Show the searchable, metadata-rich project file list."""

    _TREE_HEIGHT = 15

    def __init__(
        self,
        owner: object,
        desktop: FilesDesktop,
        search_index: Callable[[str, str, bool], FileSearchResult],
        *,
        loading: bool,
        error: str | None,
        last_refresh: date | datetime | None,
        index_available: bool,
        settings_changed: bool,
        on_refresh_requested: Callable[[], None],
        on_close: Callable[[], None],
    ) -> None:
        import tkinter as tk
        from tkinter import ttk

        apply_theme(self)
        self._tk = tk
        self._desktop = desktop
        self._search_index = search_index
        self._matches: tuple[FileEntry, ...] = ()
        self._result_count = 0
        self._invalid_filter = False
        self._applied_query_text = ""
        self._loading = loading
        self._error = error
        self._last_refresh = last_refresh
        self._index_available = index_available
        self._settings_changed = settings_changed
        self._sort_column = "path"
        self._sort_descending = False
        self._on_refresh_requested = on_refresh_requested
        self._on_close = on_close
        self._closed = False
        self._previous_foreground_window = desktop.foreground_window()
        cursor_x, cursor_y = desktop.cursor_position()
        screen = desktop.screen_bounds_at(cursor_x, cursor_y)
        x_position, y_position, window_width, window_height = (
            calculate_files_geometry(screen)
        )

        self.window = tk.Toplevel(owner)
        self.window.title("File Search")
        self.window.overrideredirect(True)
        self.window.resizable(False, False)
        self.window.configure(background=self._BACKGROUND)
        self.window.attributes("-topmost", True)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", self._handle_escape)
        self.window.bind("<F5>", self._handle_refresh)
        self.window.bind("<Shift-Return>", self._handle_show_in_folder)
        self.window.bind("<Control-Return>", self._handle_show_in_new_tab)
        self.window.bind("<Control-c>", self._handle_copy_path)
        sort_shortcuts = {
            "p": "path",
            "s": "size",
            "m": "modified",
            "c": "created",
        }
        for key, column in sort_shortcuts.items():
            self.window.bind(
                f"<Alt-{key}>",
                lambda event, selected_column=column: self._change_sort(
                    selected_column
                ),
            )

        body = tk.Frame(
            self.window,
            width=window_width,
            height=window_height,
            background=self._BACKGROUND,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        body.pack(fill="both", expand=True)

        header = tk.Frame(body, background=self._BACKGROUND)
        header.pack(fill="x", padx=14, pady=(11, 6))
        tk.Label(
            header,
            text="FILE SEARCH",
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="left")
        self.range_text = tk.StringVar(value="0 results")
        tk.Label(
            header,
            textvariable=self.range_text,
            background=self._BACKGROUND,
            foreground=self._ACCENT,
            font=UI_FONT,
        ).pack(side="right")

        entry_frame = tk.Frame(
            body,
            background=self._PANEL,
            highlightbackground=self._BORDER,
            highlightthickness=1,
        )
        entry_frame.pack(fill="x", padx=14)
        self._entry_text = tk.StringVar()
        self.entry = tk.Entry(
            entry_frame,
            textvariable=self._entry_text,
            background=self._PANEL,
            foreground=self._TEXT,
            insertbackground=self._TEXT,
            selectbackground=self._SELECTION_BACKGROUND,
            selectforeground=self._SELECTION_TEXT,
            relief="flat",
            borderwidth=0,
            font=UI_FONT,
        )
        bind_entry_word_deletion(self.entry)
        self.entry.pack(fill="x", padx=9, pady=7)
        self.entry.bind("<Return>", self._handle_enter)
        self.entry.bind("<KP_Enter>", self._handle_enter)
        self.entry.bind("<Shift-Return>", self._handle_show_in_folder)
        self.entry.bind("<Control-Return>", self._handle_show_in_new_tab)
        self.entry.bind("<Control-c>", self._handle_copy_path)
        self.entry.bind("<Up>", lambda event: self._move_selection(-1))
        self.entry.bind("<Down>", lambda event: self._move_selection(1))
        self._entry_text.trace_add("write", self._handle_query_changed)

        create_command_text(
            body,
            text=(
                "Filters: words included ~excluded · name:report · ext:py · "
                "ext:dir folders only · size:<100kb · modified:>=2026-08-01 · "
                "Enter search/open"
            ),
            background=self._BACKGROUND,
            muted=self._MUTED,
            accent=self._ACCENT,
        ).pack(fill="x", padx=15, pady=(5, 7))

        style = ttk.Style(self.window)
        style.theme_use("clam")
        style.configure(
            "Files.Treeview",
            background=self._PANEL,
            fieldbackground=self._PANEL,
            foreground=self._TEXT,
            bordercolor=self._BORDER,
            borderwidth=0,
            rowheight=26,
            font=UI_FONT,
        )
        style.map(
            "Files.Treeview",
            background=[("selected", self._SELECTION_BACKGROUND)],
            foreground=[("selected", self._SELECTION_TEXT)],
        )
        style.configure(
            "Files.Treeview.Heading",
            background=self._BACKGROUND,
            foreground=self._MUTED,
            bordercolor=self._BORDER,
            relief="flat",
            font=UI_FONT,
        )
        configure_scrollbar_styles(self.window)

        columns = ("path", "size", "modified", "created")
        table = tk.Frame(body, background=self._BACKGROUND)
        table.pack(fill="both", expand=True, padx=14)
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(
            table,
            columns=columns,
            show="headings",
            height=self._TREE_HEIGHT,
            selectmode="browse",
            style="Files.Treeview",
        )
        self._headings = {
            "path": "Path",
            "size": "Size",
            "modified": "Modified",
            "created": "Created",
        }
        widths = {
            "path": 815,
            "size": 90,
            "modified": 150,
            "created": 150,
        }
        for column in columns:
            self.tree.heading(
                column,
                text=self._headings[column],
                anchor="w",
                command=lambda selected_column=column: self._change_sort(
                    selected_column
                ),
            )
            self.tree.column(
                column,
                width=widths[column],
                minwidth=widths[column],
                stretch=column == "path",
                anchor="e" if column == "size" else "w",
            )
        scrollbar = ttk.Scrollbar(
            table,
            orient="vertical",
            command=self.tree.yview,
            style="CommDeck.Vertical.TScrollbar",
            takefocus=False,
        )
        horizontal_scrollbar = ttk.Scrollbar(
            table,
            orient="horizontal",
            command=self.tree.xview,
            style="CommDeck.Horizontal.TScrollbar",
            takefocus=False,
        )
        self.tree.configure(
            yscrollcommand=scrollbar.set,
            xscrollcommand=horizontal_scrollbar.set,
        )
        self.tree.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal_scrollbar.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<Double-Button-1>", self._handle_open)
        self.tree.bind("<Return>", self._handle_open)
        self.tree.bind("<Shift-Return>", self._handle_show_in_folder)
        self.tree.bind("<Control-Return>", self._handle_show_in_new_tab)
        self.tree.bind("<Control-c>", self._handle_copy_path)
        self._update_sort_headings()

        self.status = tk.StringVar()
        create_command_text(
            body,
            textvariable=self.status,
            background=self._BACKGROUND,
            muted=self._MUTED,
            accent=self._ACCENT,
        ).pack(fill="x", padx=15, pady=(7, 11))

        self._render_query()
        self._update_refresh_text()
        self.window.geometry(
            f"{window_width}x{window_height}+{x_position}+{y_position}"
        )
        apply_panel_window_opacity(self.window, self._OPACITY)
        self.window.after_idle(self._take_focus)

    def _handle_query_changed(self, *_trace_arguments: object) -> None:
        if self.entry.get() != self._applied_query_text:
            self.status.set("Query changed · Press Enter to search")
        else:
            self._update_status()

    def _render_query(self) -> None:
        try:
            result = self._search_index(
                self._applied_query_text,
                self._sort_column,
                self._sort_descending,
            )
            self._matches = result.entries
            self._result_count = result.total_count
            self._invalid_filter = False
        except ValueError as error:
            self._matches = ()
            self._result_count = 0
            self._invalid_filter = True
            self._replace_rows(())
            self._update_refresh_text()
            self.status.set(str(error))
            return
        self._replace_rows(self._matches)
        self._update_refresh_text()
        self._update_status()

    def _change_sort(self, column: str) -> str:
        if column == self._sort_column:
            self._sort_descending = not self._sort_descending
        else:
            self._sort_column = column
            self._sort_descending = False
        self._update_sort_headings()
        self._render_query()
        self.entry.focus_force()
        return "break"

    def _update_sort_headings(self) -> None:
        for column, label in self._headings.items():
            indicator = ""
            if column == self._sort_column:
                indicator = " ▼" if self._sort_descending else " ▲"
            self.tree.heading(column, text=f"{label}{indicator}")

    def _replace_rows(self, entries: Sequence[FileEntry]) -> None:
        existing_rows = self.tree.get_children()
        if existing_rows:
            self.tree.delete(*existing_rows)
        for index, entry in enumerate(entries):
            self.tree.insert(
                "",
                "end",
                iid=str(index),
                values=file_entry_display_values(entry),
            )
        if entries:
            self.tree.selection_set("0")
            self.tree.focus("0")

    def _update_status(self) -> None:
        if self._loading:
            if self._index_available:
                self.status.set(
                    "Refreshing file index · Previous index remains available"
                )
            else:
                self.status.set("Building file index · Pressing F5 again is ignored")
        elif self._error:
            if self._index_available:
                self.status.set(
                    f"Refresh failed · Using previous index · {self._error}"
                )
            else:
                self.status.set(f"Refresh failed · No index available · {self._error}")
        elif self._settings_changed:
            self.status.set(
                "Settings changed · Showing previous index · Press F5 to refresh"
            )
        elif not self._index_available:
            self.status.set("Never refreshed · Press F5 to build the index")
        elif self.entry.get() != self._applied_query_text:
            self.status.set("Query changed · Press Enter to search")
        elif not self._matches:
            self.status.set("No matching results · Esc clears search")
        else:
            sort_label = self._headings[self._sort_column].title()
            sort_arrow = "↓" if self._sort_descending else "↑"
            self.status.set(
                f"Sort: {sort_label} {sort_arrow} or click heading or "
                "Alt+P/S/M/C · "
                "↑↓ select · Enter open result · Shift+Enter containing folder "
                "in new window · Ctrl+Enter containing folder in new tab · "
                "Ctrl+C copy path · F5 refresh index"
            )

    def _update_refresh_text(self) -> None:
        prefix = ""
        if self._loading:
            prefix = "Refreshing · "
        elif self._error:
            prefix = "Refresh failed · "
        elif self._settings_changed:
            prefix = "Settings changed · "
        if self._invalid_filter:
            result_text = "Invalid filter"
        elif self._result_count > MAX_VISIBLE_RESULTS:
            result_text = f"{MAX_VISIBLE_RESULTS} of {self._result_count}"
        else:
            result_text = f"{self._result_count} results"
        self.range_text.set(
            f"{result_text} | {prefix}{format_last_refresh(self._last_refresh)}"
        )

    def _selected_entry(self) -> FileEntry | None:
        selection = self.tree.selection()
        if not selection:
            return None
        index = int(selection[0])
        return self._matches[index] if index < len(self._matches) else None

    def _move_selection(self, offset: int) -> str:
        visible_count = len(self._matches)
        if not visible_count:
            return "break"
        selection = self.tree.selection()
        current = int(selection[0]) if selection else 0
        target = min(visible_count - 1, max(0, current + offset))
        item_id = str(target)
        self.tree.selection_set(item_id)
        self.tree.focus(item_id)
        self.tree.see(item_id)
        return "break"

    def _handle_enter(self, event: object) -> str:
        if self.entry.get() != self._applied_query_text:
            self._applied_query_text = self.entry.get()
            self._render_query()
            self.entry.focus_force()
            return "break"
        return self._handle_open(event)

    def _handle_open(self, _event: object) -> str:
        entry = self._selected_entry()
        if entry is None:
            return "break"
        self._desktop.open_file(entry.path)
        self.close(restore_focus=False)
        return "break"

    def _handle_show_in_folder(self, _event: object) -> str:
        entry = self._selected_entry()
        if entry is None:
            return "break"
        self._desktop.show_in_folder(entry.path)
        self.close(restore_focus=False)
        return "break"

    def _handle_show_in_new_tab(self, _event: object) -> str:
        entry = self._selected_entry()
        if entry is None:
            return "break"
        self._desktop.show_in_new_tab(entry.path)
        self.close(restore_focus=False)
        return "break"

    def _handle_copy_path(self, _event: object) -> str:
        entry = self._selected_entry()
        if entry is None:
            return "break"
        self.window.clipboard_clear()
        self.window.clipboard_append(entry.path)
        self.window.update()
        self.status.set(f"Copied path · {entry.path}")
        self.entry.focus_force()
        return "break"

    def _handle_escape(self, _event: object) -> str:
        if self.entry.get():
            self.entry.delete(0, "end")
            self._applied_query_text = ""
            self._render_query()
        else:
            self.close()
        return "break"

    def _handle_refresh(self, _event: object) -> str:
        self._loading = True
        self._on_refresh_requested()
        self._update_refresh_text()
        self._update_status()
        self.entry.focus_force()
        return "break"

    def update_index(
        self,
        *,
        error: str | None = None,
        last_refresh: date | datetime | None,
        index_available: bool,
        settings_changed: bool,
        announce: bool = False,
    ) -> None:
        """Rerun the visible query after a background index refresh."""

        if self._closed:
            return
        self._loading = False
        self._error = error
        self._last_refresh = last_refresh
        self._index_available = index_available
        self._settings_changed = settings_changed
        self._render_query()
        self._update_refresh_text()
        if (
            announce
            and error is None
            and not settings_changed
            and self.entry.get() == self._applied_query_text
        ):
            self.status.set(f"File index refreshed · {self.status.get()}")

    def _take_focus(self, attempt: int = 0) -> None:
        if self._closed:
            return
        self.window.attributes("-topmost", True)
        self._desktop.keep_window_topmost(self.window.winfo_id())
        self.window.lift()
        self._desktop.focus_window(self.window.winfo_id())
        self.entry.icursor("end")
        self.entry.focus_force()
        if (
            attempt < 4
            and (
                not self._desktop.window_is_foreground(self.window.winfo_id())
                or self.window.focus_get() != self.entry
            )
        ):
            retry_delays = (40, 90, 180, 320)
            self.window.after(
                retry_delays[attempt],
                lambda: self._take_focus(attempt + 1),
            )

    def close(self, *, restore_focus: bool = True) -> None:
        """Close the panel and optionally restore the previous application."""

        if self._closed:
            return
        self._closed = True
        self.window.withdraw()
        self.window.destroy()
        if restore_focus and self._previous_foreground_window is not None:
            self._desktop.focus_window(self._previous_foreground_window)
        self._on_close()


class FilesRunner:
    """Own the directly runnable window and its manual index refresh."""

    _POLL_MS = 30

    def __init__(self, desktop: FilesDesktop, index: FileIndex) -> None:
        import tkinter as tk

        self._desktop = desktop
        self._desktop.enable_dpi_awareness()
        self._index = index
        self._revision = -1
        self._manual_refresh_pending = False
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = self._report_callback_exception
        self.window: FilesPanel | None = None

    def _report_callback_exception(
        self,
        exception_type: type[BaseException],
        error: BaseException,
        _traceback: object,
    ) -> None:
        from tkinter import messagebox

        messagebox.showerror(
            "File Search Panel Error",
            f"{exception_type.__name__}: {error}",
            parent=self.root,
        )
        if self.window is not None:
            self.window.close()

    def _request_refresh(self) -> None:
        if self._index.request_refresh():
            self._manual_refresh_pending = True
            self.root.after(0, self._poll_index)

    def _poll_index(self) -> None:
        snapshot = self._index.snapshot()
        if snapshot.revision != self._revision:
            self._revision = snapshot.revision
            if self.window is not None:
                self.window.update_index(
                    error=snapshot.error,
                    last_refresh=snapshot.last_refresh,
                    index_available=snapshot.index_available,
                    settings_changed=snapshot.settings_changed,
                    announce=self._manual_refresh_pending,
                )
            self._manual_refresh_pending = False
        if snapshot.is_refreshing:
            self.root.after(self._POLL_MS, self._poll_index)

    def run(self) -> None:
        """Show database results without starting a per-open refresh."""

        snapshot = self._index.snapshot()
        self._revision = snapshot.revision
        self.window = FilesPanel(
            self.root,
            self._desktop,
            self._index.search,
            loading=snapshot.is_refreshing,
            error=snapshot.error,
            last_refresh=snapshot.last_refresh,
            index_available=snapshot.index_available,
            settings_changed=snapshot.settings_changed,
            on_refresh_requested=self._request_refresh,
            on_close=self.root.destroy,
        )
        self.root.mainloop()


def build_argument_parser() -> argparse.ArgumentParser:
    """Build command-line options for normal and diagnostic use."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        action="append",
        help=(
            "Directory to index instead of files.toml; may be repeated."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=config_path("files.toml"),
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=default_database_path(),
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--reindex-only",
        action="store_true",
        help="Refresh the index, print its file count, and exit.",
    )
    return parser


def main(arguments: Sequence[str] | None = None) -> int:
    """Run File Search panel or its non-interactive index command."""

    parsed = build_argument_parser().parse_args(arguments)
    try:
        files_config = load_files_config(parsed.config)
        if parsed.root:
            directories = tuple(
                path.expanduser().resolve() for path in parsed.root
            )
            files_config = FilesConfig(
                directories,
                files_config.exclude_dot_names,
                files_config.ignored_directory_names,
            )
        store = FileIndexStore(parsed.cache)
        index = FileIndex(files_config, store)
        if parsed.reindex_only:
            indexed_count = 0

            def counted_entries() -> Iterable[FileEntry]:
                nonlocal indexed_count
                for entry in iter_directory_entries(files_config):
                    indexed_count += 1
                    yield entry

            store.replace(files_config, counted_entries())
            print(
                f"Indexed {indexed_count} files and folders from "
                f"{len(files_config.directories)} directories"
            )
            return 0
        FilesRunner(WindowsFilesDesktop(), index).run()
        return 0
    except KeyboardInterrupt:
        return 0
    except (
        ConfigurationError,
        OSError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        print(f"File Search panel error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
