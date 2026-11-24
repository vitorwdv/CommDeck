# Software Structure and Architecture Decisions

## Purpose and direction

This document records the durable decisions behind CommDeck's structure. Read
it before changing repository layout, module boundaries, configuration,
execution architecture, or packaging. The small codebase is intentional, not
an unfinished framework.

CommDeck is a personal, source-available set of Windows utilities written in
Python. It remains optimized for one maintainer and concrete workflows, in this
order:

1. Useful and reliable behavior.
2. Fast interaction and low background cost.
3. Simple code the maintainer can understand and change.
4. Module boundaries that solve a demonstrated problem.
5. UI polish when it improves use.

Public visibility should improve clarity, but must not introduce contribution
processes, platform ambitions, or infrastructure before the maintainer wants
them.

## Vocabulary

- **Flight** is the background coordinator and application lifetime.
- **Deck** is Flight's transient command panel.
- **Liftoff** is the physical key or bounded chord that opens Deck; it is not a
  Deck command.
- A **command** is normalized text that selects an approved operation.
- A **module** is a focused CommDeck capability.
- A **panel** is a CommDeck window; an **application** is an external Windows
  program.
- An **action** is a short, bounded workflow against Windows or an expected
  application, never a general automation language.

Use the aviation/astronautics terms only when they clarify concrete ownership, focus,
event-loop, or cleanup behavior.

## Repository roles

The Python `src` layout and package namespace are intentional:

- `src/commdeck/` contains importable implementation code.
- `src/commdeck/assets/` contains package-owned static UI assets.
- `tests/` mirrors reusable package behavior.
- `config/` contains sanitized public TOML defaults.
- ignored `state/config/` contains writable private copies; other ignored
  `state/` files hold machine-specific indexes and snapshots.
- `scripts/` contains thin Python entry points and the two direct-Flight
  PowerShell diagnostic wrappers. Reusable behavior stays in the package.
- `docs/` contains the user manual and durable cross-cutting decisions.
- root `commdeck.pyw` is the normal console-free launcher with customized
  taskbar behavior.

Do not flatten the package or enumerate individual source files here. A routine
module addition must not require an architecture-document update.

## Module and dependency boundaries

Each utility owns its behavior in `commdeck`. Start with one module and split
only when real size or separate responsibilities justify it. Keep Windows API
calls behind small interfaces so matching, formatting, placement, and state
transitions can be tested without controlling the desktop. Give reusable
pure-Python behavior focused tests.

Do not add a plugin framework, dependency-injection layer, event bus, service
container, IPC system, or migration framework in anticipation of future work.
Extract shared infrastructure only after concrete modules demonstrate the
same need.

CommDeck currently has no third-party runtime dependencies. Python 3.13.11
provides Tk (`tkinter`), Windows/COM access (`ctypes`), TOML (`tomllib`), and
SQLite/FTS5 (`sqlite3`). Prefer documented Windows APIs and add a package only
when it materially lowers risk or complexity. Keep the application source in
Python.

Microsoft PowerToys remains a product reference for modular utilities, not a
template for its scale, settings application, or technology stack.
`boppreh/keyboard` and AutoHotkey may inform keyboard behavior but are not
runtime dependencies. Independently implement only the narrow behavior needed;
review licensing and record provenance before copying code. Use official
Microsoft documentation for Windows behavior, and test keyboard work primarily
with Brazilian ABNT2 while accounting for US layouts.

## Runtime architecture

~~~mermaid
flowchart TD
    Entry["commdeck.pyw"] --> Flight
    Config["commands.toml + actions.toml"] --> Validate["Validate commands and action targets"]
    Validate --> Flight

    Key["Liftoff hook"] --> Relay["Queue and Tk dispatcher"]
    Relay --> Flight

    Flight["Flight<br/>Application lifetime, focus, shared inventories"]
    Flight --> Deck["Deck<br/>Command prompt and docked maps"]
    Deck -->|Command text| Dispatch["Flight dispatch<br/>Resolve an allowed operation"]

    Dispatch --> Modules["Modules<br/>In-process panels or child utilities"]
    Dispatch --> Panels["Panels and overlays<br/>Independent toggles"]
    Dispatch --> Actions["Actions<br/>Bounded launch and verified key injection"]
    Dispatch --> Services["Services<br/>Session controls and Windows settings"]

    Settings["files, themes, workspace TOML"] -.-> Owners["Read by the components that own them"]
    Owners -.-> Flight
    Owners -.-> Modules
    Owners -.-> Deck
~~~

Flight owns one hidden Tk root and event loop. It enforces one instance per
Windows session; owns activation, shared inventories, dispatch, active-child
observation, and cleanup; prepares one withdrawn reusable Deck; retains enabled
docked maps while hidden; and creates Print Key only when requested. Shutdown
cancels its timers, closes owned panels, removes hooks, and destroys the root.

Flight treats a pending command, primary panel, child utility, or quick action
as busy. Passive maps and Print Key use independent toggle lifecycles. Existing
standalone utility processes may finish independently, but CommDeck never
creates a second resident coordinator.

### Activation and input boundaries

Flight's low-level keyboard hook runs on a dedicated message-loop thread. It
ignores injected input, discards unrelated events, and tracks only the one-to-
five configured Liftoff keys. A completed chord queues one notification; a
dispatcher relays it to Tk so native callbacks never mutate UI. Repeated
key-down events do not retrigger until release.

If hook installation fails, Flight reports the error and uses the 30 ms
configured-key polling fallback. Print Key has a separate, explicitly enabled
hook that names physical keys in memory for its overlay. Both hooks are removed
at shutdown; neither records general typing.

### Deck and dispatch

Deck owns the prompt and its Taskbar/Command Map windows. Flight owns the
validated registry, inventories, work dispatch, and process lifetime. Escape
hides Deck and restores the previous application without stopping Flight.
Primary modules and actions dismiss Deck; toggle commands leave it open.

Every `[[commands]]` entry supplies command text, name, enabled state,
operation, and target. The Commands module validates the operation/target pair
against built-in targets or the loaded actions.toml registry; configuration
cannot route to arbitrary code. Action/application names and destinations come
from TOML. Flight passes one validated action snapshot to command validation
and execution at takeoff. Native key translation is shared by Liftoff and
action injection; Python owns validation and bounded execution mechanics.

| Operation | Lifecycle | Example |
| --- | --- | --- |
| `module` | Open a focused in-process or child utility | `F` opens File Search |
| `panel` | Toggle a passive companion or resident feature | `TBM` toggles Taskbar Map |
| `action` | Run a configured workflow and release Flight on completion or timeout | `G` opens Google in Edge |
| `service` | Toggle a Flight-owned service or stop Flight | `AWAKE` prevents idle sleep and display-off; `CLOSE` stops Flight |

This segregation is behavioral, not decorative. File Search owns a persistent
SQLite index and child lifetime; Applications consumes Flight's shared cache
in-process; Date & Time runs in-process because measured readiness improved;
Taskbar Map is passive; browser and application actions need no CommDeck panel.
Quick actions may reuse or launch an expected application, wait within its
configured timeout, verify foreground ownership, and inject only a validated
configured sequence.

Microphone (`microphone`) and Sound (`sound`) are Service toggles for persistent
Windows default-device mute settings. They keep Deck open, show unmuted as #on,
and never change audio at Flight startup or shutdown. Service is a UI and
lifecycle category, not a Windows service installation. The small Core Audio
adapter reads state on demand without recording or polling.

Service targets use the same names throughout configuration and code: Keep
Awake is `keep_awake` and Keep Active is `keep_active`. Both run only while
Flight lives and may opt into takeoff with `start_enabled = true`; toggling them
during a session does not rewrite configuration. Windows Startup is a current-
user shortcut that persists until toggled off. Command configuration must use
the current schema and canonical operation and target names; an incompatible
private file stops Flight with a visible configuration error.

Flight, Deck, Applications, Date & Time, Theme, docked maps, and Print Key share
the coordinator process and Tk loop. File Search, Color Picker, and Workspace
currently run as children. Every utility keeps a thin independent diagnostic
entry point. A module may move in-process when measured or functional evidence
justifies it; callers must depend on behavior, not process placement.

## Execution and configuration

Users run from source through `commdeck.pyw`, either directly with a compatible
Python 3.13.11 installation or through `uv run --locked pythonw commdeck.pyw`.
Direct Flight wrappers under `scripts/` exist for console diagnostics.
Executable packaging is outside the current direction.

Configuration remains human-readable, declarative TOML split by responsibility:

- `commands.toml`: Liftoff, enabled allowlisted commands, and session-service
  takeoff defaults;
- `actions.toml`: configured application identities, window matching, key sequences,
  and bounded timing; Python retains launch adapters and mandatory focus checks;
- `themes.toml`: complete semantic palettes and active theme;
- `files.toml`: File Search roots and exclusions;
- `workspace.toml`: the persistent choice to restore the saved workspace at
  Flight startup. The application snapshot remains in `state/workspace.json`.

Missing public defaults are copied once from `config/` to ignored
`state/config/`; existing private files are never overwritten. Runtime reads
and writes only private copies. Machine-generated results, including the file
index and workspace snapshot, belong under ignored `state/`, not in TOML.
Configuration must never execute Python or shell code.

## UI and documentation boundaries

CommDeck is functionality-first: it stays quiet until an action needs a compact,
keyboard-friendly panel. Primary panels normally share a top edge 48 pixels
below the top of the pointer's active monitor work area, excluding the taskbar.
The complete interaction contract lives in
[UI Guidelines](ui-guidelines.md); measured design evidence lives in
[Performance and Efficiency Guidelines](performance-guidelines.md).

Documentation has distinct jobs:

- `README.md` is the concise public landing page and quick start.
- `docs/manual.md` is the user journey, with sanitized screenshots.
- Opening module docstrings are canonical for exact module behavior, controls,
  platform constraints, privacy, and direct run commands.
- These decision documents preserve cross-cutting architecture, performance,
  and UI rules.

When module behavior changes, update its docstring first and the manual summary
when normal use changes. Update this document only for a durable project-wide
decision.

## Non-goals and change test

Unless the maintainer changes direction, CommDeck is not a
general automation or plugin platform, separate executable per utility,
cross-platform abstraction, complex settings/backup system, or community-
process experiment.

Before structural work:

1. Read `AGENTS.md`, this document, and the affected module docstring.
2. Name the concrete behavior that requires the change.
3. Prefer extending the existing module and single coordinator.
4. Add infrastructure only for a current requirement.
5. Preserve minimum-data storage, no telemetry, narrow input observation, and
   foreground verification before fixed key injection.

The maintainer's latest instruction wins when it changes a recorded decision.
