# UI Guidelines

## Purpose

CommDeck should feel immediate, compact, and subordinate to the task. Reliable
Windows behavior and clear keyboard interaction take priority over decoration,
animation, or settings infrastructure. Exact controls belong in each module's
opening docstring; this document defines the shared UI contract.

Flight has no permanent dashboard. The normal launcher keeps only a minimized
taskbar owner with the CommDeck icon and `CommDeck.Flight` application identity.
Its button opens Deck while the interface is hidden and hides a visible
in-process panel without stopping Flight. Closing the taskbar window stops
Flight normally.

## Panel roles and lifecycle

Call CommDeck interfaces **panels**; reserve **applications** for external
Windows programs.

| Role | Behavior | Examples |
| --- | --- | --- |
| Primary transient | Replaces Deck for one focused task, then closes | Applications, File Search, Date & Time, Color Picker, Workspace, Theme |
| Docked passive | Appears below Deck without taking focus | Taskbar Map, Command Map |
| Passive overlay | Can outlive Deck, never takes focus, toggles explicitly | Print Key, Taskbar Numbers |

Quick actions create no panel. They dismiss Deck and run a bounded workflow
against Windows or an expected application.

Flight prepares Deck once and keeps it withdrawn between interactions. Position
Deck and enabled docked panels while hidden, then reveal the group in one event-
loop turn so default-position frames never flash. Retained panels may cache
requested geometry; invalidate it when dynamic content changes instead of
forcing a full layout pass on every reopening.

Only one primary interaction may be active. A shortcut-driven panel must own
foreground focus before accepting input. Docked panels and passive overlays
must not steal focus from Deck or the user's current application.

## Placement and focus

- Center primary panels horizontally in the usable area of the monitor under
  the pointer. Place their top edge 48 pixels below its top, moving upward only
  when necessary to stay on-screen. The usable area excludes the Windows taskbar.
  File Search uses 48-pixel margins on all four sides. Keep docked maps below
  Deck with their existing six-pixel gap; passive overlays retain their own
  placement.
- Place Taskbar Numbers two pixels inside the primary taskbar's inner edge.
  Use the theme's accent and background colors for the labels.
- Keep an active transient panel above other windows and restore the previous
  application when cancellation or completion does not intentionally focus a
  different application.
- A keyboard-only panel may close after losing foreground focus, but arm this
  behavior only after initial focus acquisition succeeds.
- Never restore the earlier application between a recognized Deck command and
  the module it opens. The destination must receive foreground and keyboard
  focus; Liftoff reasserts focus on the active CommDeck interaction.
- Do not follow the pointer continuously. When pointer avoidance is necessary,
  use a few predictable positions and a dwell threshold; Color Picker uses
  500 milliseconds.

## Deck behavior

- Keep one command text box; docked maps contain no competing controls.
- Trim surrounding whitespace and compare commands case-insensitively while
  preserving configured spelling for display.
- Enter dispatches a known command. Modules and actions dismiss Deck; toggles
  leave it open.
- Unknown text stays selected and editable with a concise explanation.
- Escape closes the current interaction, never Flight. Stopping Flight requires
  the explicit configured stop command.
- Taskbar activation codes work while Taskbar Map is hidden.
- Opening Taskbar Map closes Command Map and vice versa.
- Service toggles keep Deck open and show their current state in Command Map.
  This category includes persistent Windows settings as well as Flight-owned
  background features. Microphone and Sound use #on for unmuted, #off for muted,
  and #unavailable when their state cannot be read. Refresh these labels when
  the map or Deck opens, after toggling, and on F5; do not poll audio in the
  background or change it automatically at startup or shutdown.

## Keyboard and mouse

Keyboard operation is primary; mouse support is welcome when it remains simple.

- Use Up/Down for row selection, Enter for activation, and Escape for
  cancellation or documented progressive clearing.
- Use numeric or mnemonic direct keys for short stable lists.
- Keep keyboard and mouse selection synchronized; a documented double-click
  may activate the selected row.
- Use focused Tk bindings for ordinary panel input. Reserve native global hooks
  for explicit global behavior such as Liftoff and Print Key.

## Palette, typography, and shape

The tracked default is GitHub Dark:

| Role | Value |
| --- | --- |
| Window background | `#0D1117` |
| Secondary panel or key background | `#161B22` |
| Outer border | `#30363D` |
| Primary text | `#E6EDF3` |
| Secondary text | `#8B949E` |
| Command accent | `#58A6FF` |
| Light contrast outline | `#FFFFFF` |
| Dark contrast outline | `#0D1117` |

Every theme in `state/config/themes.toml` must define all semantic roles.
Theme changes affect panels opened afterward and update visible Taskbar Numbers.

- Use regular 8-point Segoe UI throughout, except Print Key at 24 points and
  Taskbar Numbers at 7 points. Use semantic color, not weight or size, for emphasis.
- Use uppercase for panel titles, normal title or sentence case elsewhere, and
  preserve uppercase commands and technical acronyms.
- Render panel titles and command affordances with the accent color.
- Keep Deck the same width as Command Map. Show the panel title on the left and
  Liftoff shortcut on the right.
- Prefer square borderless panels with a subtle one-pixel border. Keep public
  themes fully opaque; only apply whole-window alpha when a theme explicitly
  requests lower opacity.
- Avoid ornament, animation, shadows, emoji decoration, and large title areas.

## Scrollbars and list height

- Use the shared `CommDeck.Horizontal.TScrollbar` and
  `CommDeck.Vertical.TScrollbar` styles configured in `theme.py`. Both use the
  Tk `clam` theme, matching thickness and arrow size, square edges, and a
  one-pixel border. Do not mix native Tk bars with themed ttk bars.
- Use semantic palette colors consistently in both orientations: background
  for the trough, panel for the idle thumb, border for its outline and hover
  state, and muted for the pressed thumb. Arrows use muted normally, text on
  hover or press, and border when disabled. Explicit state colors prevent
  platform-default highlights from changing the appearance of one bar.
- Apply these styles to File Search, Applications, Command Map, and Taskbar
  Map. File Search's bottom and right bars must look like rotated versions of
  the same control, including hover, pressed, and disabled states.
- Adding scrolling must not impose a shorter list. Command Map keeps its full
  content height when it fits beneath Deck and scrolls only when the monitor
  requires a smaller viewport. Taskbar Map retains its twenty-row viewport.
- Keep headings visible while rows scroll. Scrolling a docked map must leave
  Deck ready for keyboard input; scrollbars must not become Tab stops.

## Readability and accessibility

- Never communicate selection, loading, success, failure, or enabled state by
  color alone.
- Maintain clear contrast between text, muted text, panels, and accent colors.
- Prefer an understandable label over an unexplained abbreviation; Command Map
  connects terse command codes to names.
- Use stable row heights and visible selection treatment.
- Do not silently truncate text needed to distinguish targets. Use bounded
  scrolling, a secondary identifier, or narrow display normalization while
  preserving the original action target.
- Test layouts with Windows scaling and multiple monitors. Tk and Win32 must
  share a DPI-awareness context.

## Responsiveness and errors

- Show useful text before optional visual work and avoid background work after
  a transient panel closes.
- Keep refresh and drawing bounded. Large results use a fixed visible slice or
  Canvas, not an unbounded widget tree.
- Show loading or last-known data while a shared inventory refreshes; opening
  Deck must not wait for expensive discovery.
- Preserve valid previous data after an asynchronous refresh failure.
- Keep invalid Deck text editable. Show failures in the requesting panel, or in
  Flight's error dialog when no panel can own them.
- Error text should identify the failed action and next useful choice without
  exposing raw keyboard input, clipboard data, or unrelated system details.
