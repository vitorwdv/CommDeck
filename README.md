# CommDeck

<p align="center">
  <img src="src/commdeck/assets/icon.png" alt="CommDeck icon" width="160">
</p>

CommDeck (short for **Command Deck**) is a small, keyboard-first collection
of Windows productivity utilities written in Python. One quiet background
runtime (**Flight**) opens a compact command surface (**Deck**) for
navigating windows, launching applications, finding files, copying date and
time values, sampling colors, restoring a workspace, and running configured,
bounded desktop actions.

The project favors useful behavior, fast interaction, and low background cost. It is a personal, source-available hobby project
rather than a general automation platform.

## Quick start

### Requirements & Launch

On Windows, run `commdeck.pyw` from the project folder to start CommDeck.
For full requirements, installation, and alternative launch commands,
see [Install and start in the User Manual](docs/manual.md#install-and-start).

Requirements: Windows 10 or 11 x64 and either
[uv](https://docs.astral.sh/uv/) or an existing Python 3.13.11 environment.

There are no third-party dependencies. The implementation uses Python's
standard library throughout: ``tkinter`` for the interface, ``ctypes`` for
Windows APIs, ``tomllib`` for configuration, and ``sqlite3`` (including FTS5)
for the File Search metadata index.

### How to use


Deck opens automatically when Flight starts, after any optional workspace restoration. You can dismiss it by pressing the Escape key and open it again as needed by pressing the configured
**Liftoff** key (right Shift in the checked-in configuration). Enter `CM` to see all enabled commands, such as `CLOSE` to stop Flight.

<p align="center">
  <img src="docs/screenshots/deck-command-map.png" alt="CommDeck Deck and Command Map with example service states" width="400">
</p>

CommDeck is modular: Deck can open focused utility modules, toggle passive
companion panels, run bounded actions, or toggle Flight services
while Flight coordinates their shared lifetime.

~~~mermaid
flowchart TD
    Start["Run commdeck.pyw"] --> Flight["Flight runs in the background"]
    Flight --> Deck["Deck opens"]
    Key["Press the Liftoff key to reopen Deck<br/>(Right Shift by default)"] --> Deck
    Deck --> Command["Type a command and press Enter"]
    Command --> Modules["Modules<br/>E.g.: Type F to search indexed files"]
    Command --> Actions["Actions<br/>E.g.: Type GAI to open Google AI Mode"]
    Command --> Services["Services<br/>E.g.: Type M to toggle Microphone"]
    Command --> Panels["Panels<br/>E.g.: Type CM to toggle Command Map"]
    Config["Customize commands and settings in TOML files"] -.-> Command
~~~

For instance, to open File Search (a local file indexer and search tool), enter `F`; press F5 in its panel to build the first index.

![File Search panel](docs/screenshots/file-search.png)

You can run the full CommDeck application or launch individual utilities like
File Search independently using the runnable scripts on `scripts/`. For example, from the
project folder:

~~~powershell
uv run --locked python scripts/run_files.py
~~~

Add or change application actions, HTTPS destinations, key sequences, and
timing in `state/config/actions.toml`, then assign commands in
`state/config/commands.toml` and restart Flight. No Python edit is needed.

For complete panel controls, standalone launch commands, configuration,
privacy, and troubleshooting, read the [User Manual](docs/manual.md).

## Development

This is a personal hobby project shared as-is. It will not be maintained by
the developer, and no support or ongoing updates are promised.

Source is under `src/commdeck/`; thin runnable entry points are
under `scripts/`; focused tests are under `tests/`.
The modular architecture allows for easy implementation of new modules
or actions in existing applications.
Feel free to improve, adapt, or extend CommDeck for your own needs.

Before committing, run the full regression suite from the repository root in
PowerShell:

~~~powershell
$env:PYTHONPATH = "src"
uv run --locked python -m unittest discover -s tests
~~~

The [Tests workflow](.github/workflows/tests.yml) runs the same suite on Windows
after pushes to `main`, using the Python version in `.python-version`. It also
supports manual runs from GitHub's Actions tab. Automated tests supplement
checks of real Windows focus, shortcuts, activation, and window handling;
they do not verify the current interface of external applications.

The rationale, measured tradeoffs, and UI contract live in the project’s
decision documents:

- [Software Structure and Architecture Decisions](docs/software-structure.md)
- [Performance and Efficiency Guidelines](docs/performance-guidelines.md)
- [UI Guidelines](docs/ui-guidelines.md)

The source is available under the [MIT License](LICENSE).

## Privacy and safety

CommDeck has no telemetry and does not persist Deck commands, search
text, general keyboard events, clipboard history, or usage history. File Search
stores metadata but never file contents. Workspace stores application identity
and display placement but not window titles, document names, tabs, or screen
contents. Liftoff's hook keeps only the configured chord state in memory and
discards unrelated keys; the optional Print Key overlay keeps key names in
memory only while enabled. Those visible key names can expose sensitive typing
to anyone watching or recording the screen.

Local metadata can still be private: the file index contains full paths, and
Workspace saves executable paths and application/display identities. Keep
`state/` out of shared copies. Clipboard values may be retained or synced by
Windows or other clipboard tools. Browser and dictation actions use external
applications and services under their own privacy settings. See the manual's
[privacy details](docs/manual.md#privacy-and-sharing).
