# Performance and Efficiency Guidelines

## Purpose

CommDeck should feel immediate while using little CPU and memory in the
background. This document preserves reusable performance rules and the
measurements that justify current design choices. Module docstrings remain
canonical for exact behavior and timing.

Flight's presence is not itself an optimization. Its value is one owner for
activation, caches, dispatch, and cleanup. Claims still require end-to-end
measurement from the physical gesture to a focused, usable result.

Prioritize:

1. The first correct user action and reliable focus.
2. Low latency to a usable result.
3. Low idle CPU and memory.
4. Simple, measurable implementations.

Treat cleanup, privacy, input correctness, and preservation of previous valid
data as performance acceptance conditions.

## Review checklist

For a performance-sensitive change:

1. Identify the exact slow operation and whether its data must be live.
2. Measure cold and warm user-visible paths, not only construction or imports.
3. Exercise relevant panels, cache states, refresh failures, focus, and cleanup.
4. Coalesce duplicate work and preserve the last successful result on failure.
5. Test external text with accents, controls, and supplementary characters.
6. For activation, measure idle cost, median and tail latency, missed input
   under load, and hook/timer removal. Never record general typing.
7. For quick actions, test existing-window reuse, cold launch, foreground
   verification, timeout cleanup, and the next Deck activation.
8. Run focused tests and a safe representative Windows invocation.

Before adding polling, caching, threads, or a new renderer, ask whether a
simple direct read is already fast enough, how quickly the result changes, what
the first interaction does without a cache, and how errors and shutdown work.

## User-visible path

~~~text
Liftoff transition
    -> Flight confirms it is idle
    -> prepared Deck is positioned, revealed, and focused
    -> command resolves in memory
    -> Flight dispatches the operation
    -> a panel is usable or a bounded action completes
    -> Flight releases busy state
~~~

| Category | Measure |
| --- | --- |
| In-process panel | Construction, first content, foreground, focus, callback cleanup |
| Child panel | Dispatch, process startup, readiness, exit observation, return to Deck |
| Passive toggle | Toggle latency, enabled idle cost, rendering, removal |
| Quick action | Window discovery/launch, bounded wait, foreground verification, sequence, timeout |
| Background refresh | Worker duration, coalescing, publication, error preservation, visible impact |

A fast lookup does not compensate for late focus. A cache helps only when the
first correct action still uses sufficiently current data.

## Implementation rules

### Hooks and polling

Choose from the problem shape. Flight normally uses a low-level keyboard hook
for the configured one-to-five-key Liftoff chord. Its dedicated native thread
ignores injected and unrelated input, queues only a newly completed chord, and
relays it to Tk; UI work never runs in the hook callback. The 30 ms configured-
key poll remains only as an installation fallback.

Print Key uses a separate hook because its explicitly enabled purpose is to
name arbitrary physical keys. Create it lazily and remove it immediately when
disabled or at shutdown. For any new observer, minimize the event surface,
keep callbacks short, move UI work to Tk, ignore self-injected input, and prove
cleanup on success and error paths.

### Caching and background work

Cache expensive, slowly changing discovery; read cheap live state when needed.
The preferred cache lifecycle is:

1. Start one background refresh.
2. Publish an immutable snapshot.
3. Let panels read it without waiting.
4. Combine it with cheap live state on the UI thread.
5. Refresh at a modest interval or by explicit request.

Only one worker may refresh a cache. Never hold its state lock while calling a
slow API. Preserve the last successful snapshot after failure. Before the first
snapshot, show an understandable loading state instead of freezing the prompt.
Periodic refresh is a reliability fallback, not the source of responsiveness.

Workers collect plain data only. Tk creation, updates, focus, and callbacks
stay on the UI thread. Daemon workers are acceptable only when abandoning
partial work at shutdown is safe.

Observe temporary state only while needed. Applications once polled its cache
every 30 ms for its full window lifetime; limiting observation to active
refreshes removed roughly 33 unnecessary Tk callbacks per idle second. This is
a deterministic callback reduction, not a measured CPU or latency result.

### Rendering

Keep widget trees bounded. Prefer a Canvas for repeated passive rows, reuse
font/image objects, and update only changed content. Use the shared Segoe UI
font for text, codes, and values, as specified in [UI Guidelines](ui-guidelines.md);
avoid decorative emoji.

External titles may contain controls, invisible formatting, or supplementary
glyphs that trigger expensive fallback rendering. Preserve the original string
for matching and activation, but narrowly normalize a display-only copy. Keep
ordinary language, accents, numbers, punctuation, and supported symbols; do
not use blanket ASCII conversion.

### Taskbar index reference pattern

Taskbar order comes from an expensive UI Automation scan cached by Flight.
Opening Deck uses that order immediately and combines it with a cheap live
enumeration of top-level windows. Numeric commands remain available while the
map is hidden. Taskbar Map normalizes only Canvas display text; original titles
and activation targets remain unchanged.

## Acceptance criteria for future changes

1. Measure command-to-keyboard readiness and utility-to-Deck return, reporting
   median, a tail percentile, sample count, failures, and controlled conditions.
2. Alternate versions and control interpreter, inventory, cache warmth, and
   map visibility. Do not compare unlike historical states.
3. Test rapid Liftoff -> command -> Enter routing, especially immediately after
   a utility exits, for lost, duplicated, or misdirected actions.
4. Exercise cold/warm caches and every supported map state.
5. Preserve corrected child-exit handling and remeasure before claiming faster
   repeated actions.
6. Measure idle CPU and memory over intervals that include periodic refreshes;
   fewer timers or imports alone prove nothing.
7. Record unresolved regressions explicitly. Historical numbers are evidence,
   not latency budgets.

Update the record when comparable evidence supersedes it. The first correct
keyboard action remains more important than architectural neatness or a small
unverified resource saving.

## Historical evidence

These machine-specific records explain decisions; they are not universal
promises. Private-prototype commit hashes may not resolve in the public repo,
but remain as provenance.

Find the subsystem first, then read its dated entries from oldest to newest.
Each entry records **Test**, **Results**, **Decision**, and **Limits / open
work**. Dates identify the original work, not a fresh validation of the current
implementation. Keep baselines and rejected approaches alongside later changes;
state explicitly when a comparable measurement supersedes an earlier result. If
the original record omitted conditions or sample counts, leave that gap visible
rather than reconstructing them.

| Subsystem or concern | Evidence |
| --- | --- |
| [Flight and Deck](#flight-and-deck) | Readiness baseline, dispatch, child exit, prompt reuse |
| [Liftoff](#liftoff) | Hook delivery, idle cost, load, cleanup |
| [Taskbar discovery](#taskbar-discovery) | UI Automation adapters and inventory correctness |
| [Applications](#applications) | Target lookup during discovery |
| [Date & Time](#date--time) | In-process execution |
| [File Search](#file-search) | Query schema, indexing, scan and build |
| [Color Picker](#color-picker) | Rendering and focus-loss dismissal |
| [Command Map](#command-map) | Canvas rendering and toggle cost |
| [Taskbar Numbers](#taskbar-numbers) | Enabled cost, stacking, shared overlay |
| [Configuration](#configuration) | TOML loading and lookup |
| [Shared panel rendering](#shared-panel-rendering) | Rejected rounded shaping |

### Flight and Deck

#### 2026-09-03 — Flight readiness baseline

**Test.** Baseline `8e2c22849f62b1e7811df094f8eecafa3c2bd51e` (private
prototype repository) predates Flight and the current naming. It was compared
with the initial Flight implementation on the maintainer's Windows machine.
Times are milliseconds; delta is Flight minus old.

Versions ran old/new/new/old for five rounds using the same Python 3.12
executable, warmed real inventories, both maps enabled, and a 44-file index.
Readiness required viewability, native foreground, and Tk focus. Utility timing
included prompt dismissal, a 75 ms dispatch delay, and child startup where
applicable. All 140 Deck and 100 utility openings completed, and hashes
confirmed no production-file changes.

**Results.**

| Action | Old median | Flight median | Delta | Old p90 | Flight p90 | Samples/version |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Open Deck with both maps | 384 | 352 | -32 | 569 | 586 | 70 |
| Close Deck | 87 | 74 | -13 | 113 | 129 | 22 |
| Open Applications | 320 | 288 | -32 | 424 | 383 | 10 |
| Open Files | 1166 | 1182 | +17 | 1366 | 1319 | 10 |
| Open Date & Time | 972 | 898 | -74 | 1053 | 1012 | 10 |
| Open Color Picker | 1036 | 1017 | -19 | 1075 | 1204 | 10 |
| Open Workspace | 959 | 985 | +26 | 1032 | 1127 | 10 |
| Recognize utility exit | 16 | 63 | +47 | 32 | 109 | 40 |

Taskbar/Command Map enable medians were 32/33 ms and 29/27 ms (old/Flight),
with two samples per toggle. Results were mixed: Deck's median improved while
its p90 worsened, and exit recognition regressed.

**Decision.** Preserve this end-to-end baseline. The mixed results do not
justify a general claim that Flight made every interaction faster. Track the
utility-exit regression separately; its correction is recorded below.

**Limits / open work.** The run did not establish cold startup, map-hidden
behavior, external application startup, rapid Shift -> command -> Enter
routing, or idle CPU/memory improvements. Scheduling and instrumentation add
noise; small differences must not be attributed to architecture without
stronger evidence.

#### 2026-09-06 — Dispatch delay and child-exit handling

**Test.** Review the scheduled delay for in-process panels and the child-exit
regression observed in the 2026-09-03 baseline.

**Results.** In-process dispatch moved to the next Tk turn, removing exactly 75
scheduled milliseconds for Applications, Date & Time, and Theme. Child panels
and actions retained the delay; no full focus matrix was rerun.

The 63 ms exit regression came from a 100 ms child timer. On 2026-09-06 child
observation moved into Flight's 30 ms active check, and tests proved that a
finished child cannot consume the next Liftoff transition. The full return path
has not been remeasured.

**Decision.** Dispatch in-process panels on the next Tk turn and observe child
exit in Flight's existing active check, so a finished child cannot consume the
next Liftoff transition.

**Limits / open work.** Removing a scheduled delay is not an end-to-end latency
measurement. No full focus matrix was rerun, and the full utility-to-Deck
return path has not been remeasured.

#### 2026-09-07 — Reuse Deck and retained maps

**Test.** Commit `dd453b5b9a3bca9582a482128b46788c7a618980` (private prototype
repository) reused one withdrawn Deck and retained enabled docked maps. It was
compared with parent `831fff1c5ac90eb11ddafc44b0d283223901216b` (private
prototype repository), using Python 3.13.11, warmed real inventories, and 30
successful openings per state.

**Results.**

| Warm state | Parent median | Current median | Median change | Parent p90 | Current p90 | P90 change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| No map | 50.85 | 33.85 | -17.00 (-33.4%) | 65.09 | 49.96 | -15.12 (-23.2%) |
| Taskbar Map | 68.71 | 59.16 | -9.55 (-13.9%) | 83.55 | 84.52 | +0.97 (+1.2%) |
| Command Map | 67.20 | 121.50 | +54.30 (+80.8%) | 83.68 | 154.20 | +70.51 (+84.3%) |

Prompt reuse improved no-map readiness in this run, but Command Map became a
clear regression.

**Decision.** Reuse one withdrawn Deck and retain enabled docked maps. Keep the
Command Map readiness regression visible; no-map gains do not establish a gain
with every map state.

**Limits / open work.** Blocks were not fully alternated, and the comparison
omitted cold startup, closing, dispatch, return, physical scan-out, rapid
routing, and idle resources. The 2026-09-03 both-maps state is not directly
comparable because current maps are mutually exclusive.

### Liftoff

#### 2026-09-12 — Dedicated hook and Tk queue relay

**Test.** Commit `8cda782037902e5cb969991e7c2d71a9c004ced4` (private prototype
repository) replaced normal 30 ms Liftoff polling with the dedicated hook/Tk
relay described above. A Python 3.13.11 benchmark used otherwise-unused F24
events; production still rejects injected events.

**Results.**

| Delivery to Tk, 160 samples | Median | Mean | P90 | P99 | Maximum |
| --- | ---: | ---: | ---: | ---: | ---: |
| Hook and Tk relay | 0.4593 ms | 0.5252 ms | 0.5705 ms | 1.1884 ms | 9.5851 ms |
| 30 ms poll | 16.4411 ms | 16.0126 ms | 29.8218 ms | 34.2140 ms | 41.3777 ms |

The focused saving was 15.98 ms median and 29.25 ms p90; an earlier corrected
repeat measured 0.4803 versus 17.6469 ms. Fifteen-second idle samples recorded
15.625 ms process CPU for the hook versus 109.375 ms for 474 polls, but
Windows' 15.625 ms accounting granularity means only that the hook was
indistinguishable from Tk idle noise in this sample.

Under one deliberately CPU-bound Python thread, both versions delivered all 80
events, but hook cross-thread delivery was slower: 77.35/110.07 ms median/p90
versus 61.08/95.19 ms. Repeat this test before adding CPU-heavy Python work.

The design completed 250 install/remove cycles, 2,000 rapid events, 1,000
events alongside Print Key, and ignored all 500 injected production-filter
events. Two lower-thread relays were rejected after fatal CPython GIL failures:
subclassing Tk's window procedure with a Python callback, and installing the
hook on Tk's thread while calling Tk from the callback. Keep native callbacks
off Tk and use the queue relay.

**Decision.** Use the dedicated hook thread and queue relay. Keep native
callbacks off Tk; reject the lower-thread relays that caused fatal CPython GIL
failures. Retain the configured-key poll as the installation fallback.

**Limits / open work.** This benchmark ends at Tk delivery, not visible focused
Deck readiness. It does not supersede the Deck measurements above.

The CPU-bound-thread result above remains a reason to repeat the load test
before adding CPU-heavy Python work.

### Taskbar discovery

#### 2026-09-06 — In-process COM inventory adapter

**Test.** Compare PowerShell UI Automation discovery with an in-process COM
adapter and check that both discover the same fifteen taskbar buttons.

**Results.** Five PowerShell UI Automation scans had a 1050.44 ms median and
1611.66 ms slowest result. Twenty in-process COM scans had a 106.27 ms median
and 197.97 ms p90: 89.9% lower median with all fifteen buttons matching.

**Decision.** The isolated `ctypes` adapter releases COM resources; the
PowerShell path remains an error fallback.

**Limits / open work.** The samples cover inventory discovery. They do not
measure physical Liftoff, Deck readiness, or a full idle-resource comparison.

### Applications

#### 2026-09-12 — Resolve application targets during discovery

**Test.** Read `System.Link.TargetParsingPath` during the existing AppsFolder
worker and compare five interleaved discovery scans with and without it.

**Results.** Reading `System.Link.TargetParsingPath` during the existing
AppsFolder worker produced 130 entries: 85 targets, 80 existing files, and 73
executable/management-console targets. Five interleaved scans measured disabled
median 350.92 ms and enabled 349.67 ms (-1.25 ms), showing no measurable
penalty rather than an improvement.

**Decision.** Keep target resolution in the existing discovery worker; the
measured difference showed no measurable penalty.

**Limits / open work.** This is a discovery-cost check, not evidence of faster
application launch or panel readiness.

### Date & Time

#### 2026-09-06 — Move execution in-process

**Test.** Compare child-process and repeated in-process openings in a pilot.

**Results.** Date & Time moved in-process. A pilot measured child median/p90
245.5/328.6 ms (10 samples) versus repeated in-process 50.3/59.5 ms (20
samples).

**Decision.** Keep Date & Time in-process.

**Limits / open work.** Treat the roughly 80% reduction as directional:
conditions were not fully alternated, and an earlier focus attempt failed.

### File Search

#### 2026-09-06 — Compact metadata and FTS5 schema

**Test.** File Search's compact metadata/FTS5 schema matched exact counts and
the first 500 ordered rows for seven queries over a 275,376-entry snapshot:

**Results.**

| Query | Legacy | Compact FTS | Change |
| --- | ---: | ---: | ---: |
| `python` | 263.76 ms | 25.01 ms | -90.5% |
| `invoice` | 390.85 ms | 5.20 ms | -98.7% |
| no matching long term | 419.00 ms | 7.72 ms | -98.2% |
| `ext:py` | 262.34 ms | 19.09 ms | -92.7% |
| `py` | 243.61 ms | 354.78 ms | +45.6% |
| combined text/extension/size | 5911.72 ms | 6.95 ms | -99.9% |
| modified since 2026-01-01 | 245.85 ms | 79.15 ms | -67.8% |

A name-order index was rejected: about 139 to 135 ms while adding about 39 MiB.
The retained database was 318.7 MiB versus 456.0 MiB (-30.1%); controlled cold
build was 23.704 versus 29.149 seconds (-18.7%).

**Decision.** Retain the compact metadata/FTS5 schema. Reject the name-order
index because its small query-time reduction did not justify the added size.

**Limits / open work.** The two-character query regression remains: trigrams
cannot help it. These are query and database-build measurements, not
panel-focus timings.

#### 2026-09-06 — Stream filesystem refresh and swap atomically

**Test.** Compare filesystem scan and database-build paths while retaining the
same-snapshot query correctness check above.

**Results.** A streaming `os.scandir` refresh, pruned roots, 5,000-row batches,
deferred indexes, and atomic database swap reduced scan-only time from 83.020
seconds for 274,987 entries to 2.531 seconds for 275,376 entries (-96.95%). A
warm full scan/build took 12.099 seconds.

**Decision.** Retain streaming `os.scandir`, pruned roots, 5,000-row batches,
deferred indexes, and atomic database replacement.

**Limits / open work.** Live filesystem entry counts differed between scans.
Use the same-snapshot query comparison for correctness rather than treating
those live counts as identical inputs.

### Color Picker

#### 2026-09-06 — Reuse an enlarged PhotoImage

**Test.** Compare 81 Canvas rectangles with one reusable `PhotoImage` across
300 changing 9x9 grids, using exact 16x enlargement.

**Results.** Across 300 changing 9x9 grids, 81 Canvas rectangles measured
8.2564 ms median/11.0428 ms p90; one reusable `PhotoImage` with exact 16x
enlargement measured 1.1210/1.7919 ms (-86.4% median). Independent checks found
zero differences across the 81 sampled pixels and all 20,736 magnified pixels.

**Decision.** Use the reusable `PhotoImage`; preserve the sampled colors and
output pixels exactly.

**Limits / open work.** Only presentation changed. This does not establish a
gain in focus, activation, or the complete Color Picker interaction.

#### 2026-09-12 — Arm focus-loss dismissal after focus succeeds

**Test.** Exercise focus acquisition, dismissal, hover, and reset.

**Results.** Focus-loss closing now arms only after native and Tk focus
succeed. The existing 33 ms refresh verifies foreground ownership and the same
cycle handles the 500 ms hover dwell. Tests cover focus, dismissal, hover, and
reset.

**Decision.** Arm focus-loss closing only after both native and Tk focus
succeed. Reuse the existing refresh for foreground verification and hover
dwell.

**Limits / open work.** Tests cover the behavior; no speed claim was made.

### Command Map

#### 2026-09-21 — Draw rows on one Canvas

**Test.** Command Map previously built a row frame and three labels for every
command. It now draws the rows on one Canvas and changes only Service text
whose state changed. A focused Tk run on the maintainer's Windows machine used
Python 3.13.11 and 22 configured commands across 32 sequential on/off cycles of
Deck's Command Map toggle. The first two cycles were discarded; each timing
includes Tk layout through update_idletasks. The Deck and map windows remained
withdrawn, and both versions used the same machine and command configuration.

**Results.**

| Toggle path, 30 samples | Widget rows median | Canvas median | Widget rows p90 | Canvas p90 |
| --- | ---: | ---: | ---: | ---: |
| On: construct and lay out map | 11.67 ms | 3.72 ms | 13.72 ms | 4.37 ms |
| Off: destroy and lay out map | 69.27 ms | 5.41 ms | 71.52 ms | 5.63 ms |

The median decreased 68% for on and 92% for off in this local test. A separate
offscreen warm Deck reopen check with the map retained measured 3.53 ms before
and 4.29 ms after, so it does not establish a reopen improvement. These
non-alternated, withdrawn-window measurements exclude physical Liftoff,
foreground focus, visible paint, and idle CPU/memory. They do not supersede the
2026-09-07 user-visible readiness baseline above. A real Tk check confirmed the
22 rows fit the existing 530-pixel panel and a Service state update changed
only its displayed text.

**Decision.** Use one Canvas for command rows and update only changed Service
text.

**Limits / open work.** The offscreen toggle measurements do not supersede the
2026-09-07 user-visible readiness baseline under Flight and Deck. A new
end-to-end measurement is needed before claiming that readiness regression is
fixed.

### Taskbar Numbers

#### 2026-10-27 — Enabled cost of independent label windows

**Test.** A local Python 3.13.11 check measured the 7-point taskbar labels with
the taskbar docked left. One warmed diagnostic process used the same shared
TaskbarIndex and Tk renderer as Flight, in off/on/on/off blocks of 15 seconds
each. A 20 ms Tk probe ran throughout; Windows timer scheduling made its normal
extra delay roughly 12 ms. The probe itself adds overhead to both states.

**Results.**

| Metric | Disabled, two blocks | Enabled, two blocks |
| --- | --- | --- |
| Process CPU, total over approximately 30 seconds | 218.75 ms | 562.50 ms |
| Equivalent utilization of one CPU core | 0.73% | 1.87% |
| Tk probe p99 extra delay, per block | 12.31–12.38 ms | 12.47–12.79 ms |
| Largest probe extra delay | 13.30 ms | 14.48 ms |
| Background taskbar scans | 0 | 15 |

Enabling added about 1.14% of one CPU core in this run. Private memory rose
about 0.21 MiB above the warmed disabled baseline, and working set rose about
0.57 MiB. Native style and opacity setup now runs only when label windows are
created; unchanged-label refreshes only restore placement and visibility. Their
measured p95 callback times were 12.48 and 15.95 ms, so a refresh can briefly
delay other Tk work. UI Automation scans run off the UI thread and measured
median/p95 35.90/56.75 ms. Disabling removed the service timer and all label
windows.

**Decision.** Run UI Automation scans off the UI thread, configure native style
and opacity only when creating windows, and remove the timer and windows when
disabled. This entry measures the earlier independent-window renderer; the
shared-overlay change is recorded separately below.

**Limits / open work.** This is a short, isolated overlay measurement, not full
Flight keyboard readiness, physical screen latency, a game benchmark, or a
GPU/power test. It excludes CPU used by Explorer, DWM, and other processes. It
shows a small, measurable background cost rather than proving zero performance
impact, and does not supersede the historical Flight baselines.

#### 2026-11-28 — Group labels in a taskbar-owned overlay

**Test.** Investigate labels briefly disappearing during Windows-key and
taskbar-icon activation. Compare native ownership and renderer idle cost, then
check unchanged-label refresh, foreground focus, and owner destruction.

**Results.** Taskbar activation could briefly cover independent topmost number
windows. A 100 ms stacking poll still allowed a visible gap. The overlay now
uses native taskbar ownership, with all labels grouped in one color-keyed
window. This removes that poll and avoids the idle cost of giving each Tk
window a foreign native owner. A local 13-label renderer check measured 78.125
ms process CPU over five warmed idle seconds with the shared window, versus
656.25 ms with thirteen owned windows. One hundred unchanged-label refreshes of
the shared window measured median/p95 0.574/1.737 ms. The maintainer confirmed
that numbers stayed visible during Windows-key and taskbar-icon activation with
native ownership. Synthetic owner destruction also verified native-window
recovery without restarting Explorer; overlay creation preserved foreground
focus.

**Decision.** Use one color-keyed native overlay owned by the primary taskbar.
Remove the delayed stacking poll and avoid a foreign native owner per Tk label
window.

**Limits / open work.** The five-second renderer samples exclude shared
inventory, Explorer, and DWM. They do not replace the 2026-10-27
enabled/disabled service baseline or establish a complete Flight idle
comparison. Owner-destruction testing used a synthetic owner rather than a real
Explorer restart.

### Configuration

#### 2026-09-04 — Parse TOML once and use in-memory lookups

**Test.** Python 3.13.11 microbenchmarks:

**Results.**

| Operation | Median |
| --- | ---: |
| Previous in-code lookup | 0.076 microseconds |
| Configured in-memory lookup | 0.106 microseconds |
| Unchanged cached command/theme check | 153 microseconds |
| Cold command parse/validation | 411 microseconds |
| Cold theme parse/validation | 334 microseconds |

**Decision.** Flight parses commands once; a Deck with both historical maps was
estimated at under 1 ms of theme configuration work.

**Limits / open work.** No end-to-end before/after claim was made.

### Shared panel rendering

#### 2026-09-05 — Revert native rounded shaping

**Test.** Try native rounded shaping and inspect placement and clipping as well
as construction timing.

**Results.** Native rounded shaping produced clipped pixels and incorrect
placement despite acceptable construction timing.

**Decision.** Panels remain square. Public themes are opaque; lower configured
opacity alone opts into Tk whole-window alpha.

**Limits / open work.** Acceptable construction timing did not compensate for
incorrect visible behavior. No numeric timing samples were retained in this
record.
