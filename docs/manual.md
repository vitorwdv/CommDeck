# CommDeck User Manual

## What CommDeck does

CommDeck (short for **Command Deck**) keeps one small Windows runtime,
Flight, ready in the background. Its Deck panel accepts short commands that
open focused utilities, toggle passive companions, run configured desktop
actions, or control Flight services. Most interactions are keyboard-first and
return you to the application you were using.

## Install and start

CommDeck requires Windows 10 or 11 x64 and either
[uv](https://docs.astral.sh/uv/) or an existing Python 3.13.11 environment.
It has no third-party runtime dependencies.

The easiest installation is **Code** > **Download ZIP** on GitHub. Extract the
archive; Git is not required. If you prefer Git:

~~~powershell
git clone https://github.com/vitorwdv/CommDeck.git CommDeck
cd CommDeck
~~~

With Python 3.13.11 already installed, open the extracted project folder
and run `commdeck.pyw`, or start it from PowerShell:

~~~powershell
pythonw commdeck.pyw
~~~

The root launcher is the normal console-free path and enables CommDeck's
customized taskbar button. With uv, the equivalent source run is:

~~~powershell
uv run --locked pythonw commdeck.pyw
~~~

You can run the full CommDeck application or launch individual utilities like
File Search independently using the runnable scripts. For example, from the
project folder:

~~~powershell
uv run --locked python scripts/run_files.py
~~~

Press F5 in the File Search panel to build or refresh its index.

Only one Flight instance can run in a Windows session. Clicking its taskbar
button opens Deck; clicking again while an in-process CommDeck panel is visible
hides that interface without stopping Flight. Use `CLOSE`, or close the
taskbar window, to stop the runtime cleanly.

## Open Deck and run a command

Deck opens when Flight starts, after any optional automatic workspace load.
Later, press the configured **Liftoff** shortcut
(right Shift in the checked-in defaults), type a command, and press Enter.
Matching ignores capitalization and surrounding spaces. Examples:

- Escape dismisses Deck or the active transient panel; Flight keeps running.
- `CM` toggles the live [Command Map](#find-commands-in-command-map).
- `TBM` toggles Taskbar Map. Its numeric commands also work while hidden.
- F5 refreshes taskbar data from Deck and refreshes Applications or File Search
  from their panels.
- `CLOSE` stops Flight and cleans up its panels, timers, and input hooks.
- `RESTART` performs the same cleanup and starts a fresh Flight process,
  reloading code and configuration with the same interpreter and taskbar mode.
  Session toggles return to configured startup values; enabled workspace
  startup restoration runs again. Existing standalone utilities may finish
  independently, as with `CLOSE`.

An unknown command remains selected for immediate replacement. Only one
primary utility or action runs at a time; passive maps and Print Key have
independent toggle lifecycles.

## Find commands in Command Map

Type `CM` in Deck and press Enter to open Command Map. Find a command in the
list, then type its code into Deck and press Enter. Try `A` to open Applications.
Press Liftoff again after closing Applications to return to Deck.

![Deck and Command Map showing the default commands](screenshots/deck-command-map.png)

The screenshots in this manual use synthetic examples. Your enabled commands
and service states follow your configuration and Windows settings.

| Operation | What happens when you run it | Example |
| --- | --- | --- |
| Panel | Toggles a map or overlay | `TBM` shows taskbar shortcuts |
| Module | Opens a utility for a focused task | `A` opens Applications |
| Action | Opens or focuses an external app or page and may send shortcuts | `G` opens Google in Edge |
| Service | Changes a setting or controls Flight | `M` toggles microphone mute |

Command Map groups commands by operation and shows the current state beside
service toggles. Scroll the list to see more commands. Run `CM` again to close
it. Opening Taskbar Map switches away from Command Map.

## Included commands

These are the checked-in defaults. After customization,
`state/config/commands.toml` defines the commands, `state/config/actions.toml`
defines their action behavior, and the live `CM` panel lists enabled commands.

| Command | Name | Result |
| --- | --- | --- |
| `A` | Applications | Search and launch Windows Start applications |
| `F` | File Search | Search the persistent metadata index |
| `D` | Date & Time | Copy a date or time representation |
| `CP` | Color Picker | Magnify the pointer area and copy HEX or RGB |
| `WS` | Workspace | Load, inspect, or save application placement |
| `THEME` | Theme | Choose the palette used by newly opened panels |
| `TBM` | Taskbar Map | Toggle numbered taskbar targets |
| `TBN` | Taskbar Numbers | Toggle small numbers along the taskbar's inner edge |
| `CM` | Command Map | Toggle the enabled command reference |
| `PRINTKEY` | Print Key | Toggle the passive key-name overlay |
| `C` | ChatGPT | Focus or open ChatGPT_Web |
| `CD` | ChatGPT Dictation | Focus or open ChatGPT_Web and toggle dictation |
| `CI` | ChatGPT Inbox | Start a new ChatGPT chat |
| `CID` | ChatGPT Inbox Dictation | Start a new chat and then dictation |
| `COP` | Copilot | Focus or open the Copilot_Web |
| `COPD` | Copilot Dictation | Focus or open Copilot_Web and start dictation |
| `G` | Google | Open Google in Edge |
| `GAI` | Google AI Mode | Open Google AI Mode in Edge |
| `TI` | TickTick Inbox Task | Focus or open TickTick and begin an Inbox item |
| `TS` | TickTick Search | Focus or open TickTick and open search |
| `M` | Microphone | Toggle default microphone mute; #on means unmuted |
| `S` | Sound | Toggle default speakers/headphones mute; #on means unmuted |
| `AWAKE` | Keep Awake | Toggle display and system wake requests |
| `ACTIVE` | Keep Active | Toggle an activity signal |
| `STARTUP` | Windows Startup | Toggle launch at current-user sign-in |
| `WSSTARTUP` | Workspace Startup | Toggle saved workspace loading at Flight startup |
| `CLOSE` | Stop Flight | Stop the complete runtime |
| `RESTART` | Restart Flight | Clean up and reload the complete runtime |

## Modules

### Applications

Open from Deck with `A`.

![Applications panel](screenshots/applications.png)

Type to filter the cached Start application list. Up/Down selects and Enter
launches. Shift+Enter opens the selected desktop application's containing
folder in a new Explorer window; on Windows 11, Ctrl+Enter tries a new tab in
an existing Explorer window. Escape clears a query before closing, and F5
requests a background rescan. Search text and launch history are not saved.

### File Search

Open from Deck with `F`.

![File Search using filters on example data](screenshots/file-search.png)

The screenshot uses a synthetic `C:\Example Projects` tree. File Search reads
roots and exclusions from `state/config/files.toml`. The defaults cover
`~/Desktop`, `~/Documents`, and `~/Downloads`; adjust them if Windows redirects
those folders elsewhere. Dot-prefixed names, `__pycache__`, and `node_modules`
are excluded by default. Directory symlinks and junctions are not traversed.
Press F5 to build the first index or refresh it later; opening the panel does
not start a scan. A failed refresh leaves the previous successful index
available. The standalone `--reindex-only` option also refreshes the index.

Plain words must all occur in the full path. Prefix a word with `~` to exclude
it. Available filters are `name:`, `path:`, `ext:`, `size:`, `modified:`, and
`created:`. The `path:` filter searches the full path just like a plain word;
`ext:dir` returns directories instead of files. Filters combine:

~~~text
Project ~archive name:report ext:pdf size:<10mb modified:>=2026-01-01
~~~

Quote values containing spaces. Size units are B, KB, MB, and GB; dates use
`YYYY-MM-DD`. Enter applies a changed query and opens the selected result when
pressed again. Up/Down selects, Ctrl+C copies the full path, Shift+Enter opens
the containing folder in a new Explorer window, and Ctrl+Enter requests a new
Explorer tab on Windows 11, restoring a minimized Explorer window first.
If no Explorer window is available or tab automation fails, a new window opens
instead. Escape clears the query before closing. Click a
heading or use Alt+P/S/M/C to sort. Up to 500 rows are shown while the header
reports the complete count. The SQLite index stores metadata, never file
contents.
Use the table's bottom scrollbar to reach the remaining columns on a narrow
or portrait monitor; the right scrollbar moves through result rows.

### Color Picker

Open from Deck with `CP`.

![Color Picker panel](screenshots/color-picker.png)

The 9 by 9 magnifier shows the pixels around the pointer without interpolation.
Press 1 to copy uppercase HEX, 2 to copy RGB, or Escape to close. Losing focus
also closes the picker. After the pointer remains over the panel for half a
second, the panel moves between two predictable positions so covered pixels
can be sampled. It installs no keyboard hook.

### Workspace

Open from Deck with `WS`.

![Workspace panel](screenshots/workspace.png)

Choose Load Saved, Open Config File, or Save Current with Up/Down and Enter;
`L`, `O`, and `S` are direct shortcuts. Workspace reuses matching open windows
and launches an application only when none is open, then moves and maximizes
the window on its saved display. It does not recreate extra saved windows for
an already-running application. Loading waits up to one minute in total for
newly launched applications' windows, finishing sooner when all are found.
WindowsApps updates retain application identity despite versioned installation
paths. If all applications are already open, loading skips the launch wait.

The ignored `state/workspace.json` stores application names, executable paths,
registered application IDs, display devices, and the save time. It does not
save exact window sizes or positions: restoration maximizes windows on their
saved displays, falling back to the primary display when one is missing.
Window titles, document names, tabs, keyboard input, and screen contents are
not saved. Windows Terminal and Windows PowerShell (`powershell.exe`) are
excluded because they may host Flight; PowerShell 7 (`pwsh.exe`) is not excluded.

### Date & Time

Open from Deck with `D`.

![Date & Time panel](screenshots/date-time.png)

Press 1 through 6 to copy a displayed value. Up/Down, Home/End, and Enter also
work; click selects and double-click copies. Every value comes from the same
instant captured when the panel opened. Clipboard history is not kept.

### Theme

Open from Deck with `THEME`.

![Theme selection panel](screenshots/theme.png)

Choose a displayed number, use Up/Down and Enter, or double-click a row.
Escape closes without saving. The chosen palette applies to panels opened
afterward and updates visible Taskbar Numbers immediately.

## Maps and overlays

### Taskbar Map

Type `TBM` in Deck to look up taskbar shortcuts. Running applications use
bright text and closed pinned applications use muted text. Positions 1-9 use
`1`-`9`; position 10 uses `0`; later positions keep their full number. Multiple
windows receive variants such as `1A` and `1B`. Activation preserves the
window arrangement and restores only a genuinely minimized window.

![Deck above Taskbar Map with example window titles](screenshots/taskbar-map.png)

### Taskbar Numbers

TBN toggles small shortcut numbers beside primary-taskbar icons,
using the same base commands as TBM: 1–9, 0 for the tenth, then 11 onwards.
Labels remain visible with Deck hidden and let clicks pass through without
taking focus. Windows groups the labels with the taskbar to keep them above
it when opening Start or clicking a taskbar icon, without a delayed stacking
correction.

![Taskbar Numbers above synthetic taskbar icons](screenshots/taskbar-numbers.png)

The service starts off and ends with Flight. It shares TBM's
in-memory inventory, refreshed every two seconds while enabled; reordering and
auto-hide may take one refresh to appear. Failed scans hide labels until the
next successful refresh. No keyboard input or taskbar data is recorded.
If `TBN` is missing from your private `state/config/commands.toml`, add a command with
`command = "TBN"`, `name = "Taskbar Numbers"`, `operation = "service"`,
`target = "taskbar_numbers"`, and `enabled = true` under a new `[[commands]]`
table, then restart Flight.

### Print Key

Print Key appears near the lower-right of the monitor under the pointer. It
shows physical key names while enabled, never takes focus, ignores injected
input, and retains names only in memory. Its hook is removed when disabled or
when Flight stops.

![Print Key overlay showing a sample Left Ctrl + Shift + A chord](screenshots/print-key.png)

The overlay can reveal sensitive typing to someone watching or recording the
screen. Keep Print Key off while entering passwords or other private text.

## Actions

ChatGPT, Copilot, and TickTick actions target Edge-installed applications named
`ChatGPT_Web`, `Copilot_Web`, and `TickTick`. Native Microsoft applications are not
used. These defaults use bounded launch and shortcut workflows. Add or change
their definitions using the private action configuration described below.

ChatGPT dictation uses Tab, Tab, Enter after focusing the application.
Ctrl+Shift+O opens a new chat. CID opens a new chat, waits three seconds,
then sends Tab, Tab, Enter to activate dictation.
Copilot dictation uses Tab, Tab, Enter after focusing the application.
TickTick Inbox Task (TI) uses G, I, N to open the Inbox and begin a task.
TickTick Search (TS) presses `/` to open search. These sequences
depend on the target application's current shortcuts and focus state.

### Configuring actions

Edit `state/config/actions.toml` and restart Flight to change application names,
window matching, key sequences, and delays. The file is copied once from
`config/actions.toml`; existing private files are preserved. Command text and
its action target remain in `state/config/commands.toml`.

For example, the default TickTick action is:

```toml
[actions.ticktick_new]
application = "ticktick"
steps = [
    { keys = ["G"], wait_after_ms = 200 },
    { keys = ["I"], wait_after_ms = 200 },
    { keys = ["N"] },
]
```

Each `keys` array is one chord; separate steps run in order. For example,
`["CTRL", "SHIFT", "O"]` presses those keys together. At most 16 steps and five
keys per chord are allowed. Omitting steps opens or focuses the application.

#### Add an action without editing Python

Application and action names are arbitrary lowercase snake_case identifiers
(up to 64 characters). For example, add these definitions to your private
`actions.toml`:

```toml
[applications.editor]
installed_name = "Notepad"
process = "notepad"
title_contains = "Notepad"

[actions.editor_find]
application = "editor"
steps = [{ keys = ["CTRL", "F"] }]

[actions.documentation]
browser = "edge"
url = "https://docs.python.org/3/"
```

Use the installed application name shown by Applications, the process name
without `.exe`, and a specific substring of its window title. Matching ignores
case; the installed name and process name must otherwise match exactly. Titles
can vary with language and application state; adjust this example to your system.
Then add a command in private `commands.toml`:

```toml
[[commands]]
command = "EF"
name = "Find in editor"
enabled = true
operation = "action"
target = "editor_find"
```

Restart Flight. It loads the action definitions once, validates command
references, and uses that same snapshot for dispatch. You may rename or remove
definitions, including the supplied defaults, provided every command reference
still resolves (even a disabled command's reference). Empty application and
action tables are valid. Action names cannot match built-in module, panel, or
service targets such as `applications`, `files`, or `keep_awake`.

#### Key reference

Action key names use the same Windows translation as Liftoff. Each chord has
optional CTRL, ALT, and SHIFT modifiers followed by exactly one primary key.
Names are case-insensitive; spaces and underscores in names are equivalent.

| Family | Supported names/examples |
| --- | --- |
| Letters and digits | A–Z, 0–9 |
| Function keys | F1–F24 |
| Editing | BACKSPACE, TAB, CLEAR, ENTER/RETURN, ESC/ESCAPE, SPACE, INSERT, DELETE |
| Navigation | LEFT, RIGHT, UP, DOWN, HOME, END, PAGE UP, PAGE DOWN |
| Modifiers | CTRL/CONTROL, ALT, SHIFT; LEFT/RIGHT variants such as LEFT CTRL |
| Other keys | PAUSE, CAPS LOCK, PRINT SCREEN/PRTSC, HELP, NUM LOCK, SCROLL LOCK |
| Keypad | NUMPAD 0–9; NUMPAD MULTIPLY, ADD, SEPARATOR, SUBTRACT, DECIMAL, DIVIDE |
| Browser | BROWSER BACK, FORWARD, REFRESH, STOP, SEARCH, FAVORITES, HOME |
| Media | VOLUME MUTE/DOWN/UP; MEDIA NEXT/PREVIOUS/STOP/PLAY PAUSE |
| Punctuation | ABNT2 characters such as `;`, `+`, `!`, `Ç`; named physical keys such as SEMICOLON, EQUALS/PLUS, COMMA, MINUS, PERIOD, SLASH, BACKTICK, LEFT/RIGHT BRACKET, BACKSLASH, APOSTROPHE, OEM 102, ABNT C1/C2 |

Literal punctuation inserts its required Shift modifier where applicable;
named physical keys do not. Punctuation assumes Brazilian ABNT2, so verify it
on other layouts. Windows keys, the application-menu key, sleep, and application
launch keys are excluded from action injection. Those exclusions do not change
which keys may activate Liftoff. Unsupported names, duplicate keys, modifier-only
chords, and multiple primary keys in one chord are rejected.

#### Timing and URL rules

`[defaults]` supplies `timeout_ms = 5000`, `focus_wait_ms = 150`, and
`step_wait_ms = 200`. Application actions may override those fields; each step
may override `wait_after_ms`. The final step's wait is unused. Delays must be
integers from 0 to 30000 ms, except focus waits require at least 1 ms and
timeouts at least 100 ms. The focus wait plus planned step delays must fit
inside the timeout. The timeout covers window discovery, focus, and the entire
sequence, so cold launches may need a larger value. Every key step verifies
the intended window is foreground; configuration cannot disable that check.

URL actions accept any absolute HTTPS URL with a hostname, without embedded
credentials, whitespace, backslashes, or an invalid port. They currently require
`browser = "edge"`. URL and application workflows are mutually exclusive.
URLs can contain paths, query strings, and fragments; they are passed as one
argument, never as shell command text. Keep private destinations and sensitive
query strings in ignored private configuration, not public defaults.

#### Application launch fields

Each application requires `installed_name`, `process`, and `title_contains`.
Processes are not limited to Edge. Choose a specific title substring so an
unrelated window in the same process is not selected. With no extra launch
fields, Flight launches the exact installed name from its application cache;
wait for the inventory or refresh Applications if it is not available.

An optional `app_id` supplies a Windows AppsFolder identity instead. It accepts
letters, digits, `_`, `.`, `!`, `{`, `}`, and `-`, without paths or arguments.
The TickTick public default supplies its installed Windows identity this way.

An Edge PWA can instead supply all three fields below (and use `process =
"msedge"`). This retains the default ChatGPT dedicated-window behavior:

```toml
edge_app_id = "cadlkienfkclaiaibeoongdcgmdikeeg"
edge_profile = "Default"
launch_url = "https://chatgpt.com/"
```

`edge_app_id` must be 32 lowercase letters from a through p. `edge_profile`
accepts letters, digits, spaces, underscores, and hyphens, without path
separators. `launch_url` follows the HTTPS rules above. PWA fields cannot be
combined with `app_id`. Adjust installation identities in TOML, not Python.
Existing private files are preserved; copy optional launch fields from public
defaults if you want them in an older private configuration.

Unknown fields, unsupported keys, invalid launch data or timing, and missing
application/action references stop startup with a configuration error. No fixed
list of providers, action names, or destinations exists in Python. Launch fields
accept installed identities, not executable paths, shell command strings,
arbitrary argument lists, or Python callables. Use only action definitions you
trust: key sequences can submit input and change state in the configured
applications. They remain sensitive to UI state; focus and fixed waits do not
prove that a page or button is ready.

## Service commands

### Microphone and sound mute

Press Liftoff, type `M` or `S`, and press Enter. These Service toggles keep
Deck open and update Command Map immediately. Names appear as `Microphone #on`
or `Sound #off`: **#on means unmuted; #off means muted**. If Windows cannot
provide a device's state, its name shows `#unavailable`; attempting to toggle
it reports an error. State is reread when Command Map or Deck opens, after a
Service toggle, and on F5. There is no continuous audio polling.

Each invocation resolves Windows' current console/default input or output
device, so changing headsets does not leave CommDeck targeting a cached device.
A separate communications device, an application's own mute control, and
physical microphone privacy switches are outside this control's scope. Output
volume is preserved. Flight startup and shutdown leave mute settings unchanged;
these Services cannot use `start_enabled` and do not install Windows services.

New installations include these definitions. For older private configurations,
add the following to `state/config/commands.toml` and restart Flight:

~~~toml
[[commands]]
command = "M"
name = "Microphone"
operation = "service"
target = "microphone"
enabled = true

[[commands]]
command = "S"
name = "Sound"
operation = "service"
target = "sound"
enabled = true
~~~

No entries in `actions.toml` are needed. Existing private files are preserved.

### Wake, activity, and startup

AWAKE keeps the monitor on and the system awake for reading, presentations,
or other work that does not require continuous input. While Flight runs, it
asks Windows to prevent idle display power-off and system sleep through
SetThreadExecutionState with ES_DISPLAY_REQUIRED and ES_SYSTEM_REQUIRED.
Manual sleep and laptop lid actions still take precedence.

ACTIVE is an independent optional companion for uninterrupted screen use with little keyboard or mouse input. Once per minute, it sends a
small mouse-motion event through Windows SendInput, alternating one unit right
and one unit left. It sends no clicks or keystrokes and records no pointer
positions. Windows settings and organizational policies still apply. Both
services turn off when Flight stops.

**Both AWAKE and ACTIVE start enabled in the checked-in defaults.** To start
either service off, set its `start_enabled = false` in
`state/config/commands.toml` and restart Flight. Omitting that field also starts
the service off; `true` enables it automatically at takeoff. Existing private
configuration is preserved, so its values may differ. Session toggles remain
in memory and do not edit TOML.

STARTUP adds or removes a shortcut (CommDeck.lnk) in the current user's Startup folder.
The shortcut targets the root commdeck.pyw launcher directly and starts in
this source checkout. Keep the checkout at the same path and ensure Windows
associates .pyw files with a compatible Python installation. This setting
persists after Flight exits.

WSSTARTUP toggles one automatic Load Saved operation whenever Flight starts.
It persists `startup_enabled = true` or `false` in
`state/config/workspace.toml`; the public default is off. Turning it on takes
effect at the next start, without loading immediately. Flight waits for the
windowless loader to finish before opening Deck, allowing up to one minute
for newly launched windows and continuing as soon as all are found. Already
open applications, including updated WindowsApps packages, are reused without
waiting for the launch timeout. If no snapshot is saved, Flight reports the error
and opens Deck; use WS and Save Current first. STARTUP controls whether Flight
runs at Windows sign-in; enable both choices to restore at sign-in.
Existing private command lists are preserved: add a Service entry with
`command = "WSSTARTUP"`, `name = "Workspace Startup"`,
`operation = "service"`, `target = "workspace_startup"`, and `enabled = true`
if it is missing, then restart Flight.

Each toggle keeps Deck open; Command Map shows #on or #off beside its name.
CLOSE appears under the Service operation and still stops Flight.
RESTART also appears under Service. Existing private command files are
preserved; to enable it, add this entry to `state/config/commands.toml`:

```toml
[[commands]]
command = "RESTART"
name = "Restart Flight"
operation = "service"
target = "restart_flight"
enabled = true
```

## Configuration and private state

On first access, tracked defaults from `config/` are copied to ignored private
files under `state/config/`. Existing private files are never overwritten.

- `commands.toml` controls Liftoff and enabled commands. Module, panel, and
  service targets are built in; action targets refer to `actions.toml`.
- `actions.toml` defines application identities, window matching, HTTPS
  destinations, key sequences, and bounded timing. See
  [Configuring actions](#configuring-actions). Restart Flight after editing
  either commands or actions.
- `files.toml` controls File Search roots and exclusions. Tilde expands to the
  home directory; single-quoted TOML strings avoid escaping Windows slashes.
- `themes.toml` contains complete semantic palettes and the active theme.
- `workspace.toml` stores the `startup_enabled` preference controlled by
  `WSSTARTUP`. It is separate from the saved `workspace.json` snapshot and
  Windows' sign-in startup setting; the default is `false`.

File Search's SQLite index and Workspace's JSON snapshot also live under
ignored `state/`. Configuration is declarative and cannot name callables or
execute code.

When upgrading an older checkout, a missing private `actions.toml` is copied
from the new defaults automatically. Existing private action definitions and
command bindings stay intact. Check both files together if an old command
references an action you have renamed or removed.

`state/config/commands.toml` must use schema version 5 and the operations
`panel`, `module`, `action`, and `service`. Canonical targets include
`copilot_web`, `copilot_web_dictation`, and `keep_active`. Flight stops and
displays a configuration error when this private file is outdated or
incompatible.

## Privacy and sharing

CommDeck adds no telemetry. Its application inventories and window titles are
used locally for matching and activation. Liftoff tracks only its configured
chord; Print Key displays physical key names only while explicitly enabled.
Color Picker samples a small screen region in memory and does not save images.
Deck input, search queries, keyboard events, and clipboard history are not
persisted by CommDeck.

The ignored `state/` directory still contains private data: configuration,
file names and full paths, sizes and timestamps in the SQLite index, and
application/executable/display identities in the Workspace snapshot. Git
ignores do not protect a manually zipped working folder; exclude `state/`,
`tmp/`, `.venv/`, and `.git/` when sharing a source-only copy. A Git repository
also exposes earlier committed versions, even after a sensitive file is
changed or removed from its latest revision.

Copied values go to the Windows clipboard, where Windows history, clipboard
sync, or other applications may retain them. Web and dictation actions open
external applications or services; their network activity, account data,
microphone permissions, and retention follow those applications' settings.
The M and S Services only read and change default-device mute through Windows
Core Audio. CommDeck opens no audio stream, records no audio, and stores no
audio-device identifiers or mute history. Unmuting enables the selected device
for applications already using it; their permissions and recording behavior
remain their responsibility.
Workspace snapshots can launch the executable paths and registered application
IDs they contain. Load only snapshots you trust.

## Standalone diagnostics

For diagnostics with a visible console, use the appropriate wrapper:

~~~powershell
.\scripts\run_flight_in_powershell_uv.ps1
.\scripts\run_flight_in_powershell_python.ps1
~~~

Focused panels remain runnable through `scripts/run_<utility>.py`, for example:

~~~powershell
uv run --locked python scripts/run_files.py
uv run --locked python scripts/run_color_picker.py --sample
uv run --locked python scripts/run_date_time.py --list
uv run --locked python scripts/run_audio.py microphone
~~~

`run_audio.py microphone` and `run_audio.py speakers` inspect mute state without
changing it. Add `--toggle` to explicitly toggle the selected default device.

Equivalent scripts exist for Applications, Deck, Taskbar Map, Theme, and
Workspace. `run_files.py --reindex-only` rebuilds the file index without
opening a panel. `run_workspace.py --load-only` restores the saved workspace
without a panel. `run_taskbar_numbers.py` shows the passive taskbar labels;
Ctrl+C stops that standalone diagnostic.

## Troubleshooting

- If Deck does not open, confirm Flight is still running and validate the
  Liftoff setting in `state/config/commands.toml`.
- If a second launch exits immediately, another Flight instance owns the
  Windows session mutex.
- If application or taskbar discovery is stale, press F5 in the relevant
  panel. If File Search is empty, check `state/config/files.toml` and press F5.
- If a quick action targets the wrong environment, review
  application matching and launch fields in `state/config/actions.toml`.
- If Windows Application Control blocks uv's repository-local environment,
  use an existing Python 3.13.11 installation as described above.

For implementation rationale, see the [architecture](software-structure.md),
[performance](performance-guidelines.md), and [UI](ui-guidelines.md) guides.
