# Performance

## Diagnose first

Before building scenarios, ask the user which interactions feel slowest; the first
router run's harness missed resizing until the user raised it. Profile the real
interaction before proposing fixes. Separate pickup, continuous
motion, drop and deferred settling; steady frame rate can hide a slow release.
Identify the hot path with trace stacks and source locations. A cost is an
addressable budget, not a promised saving. Record what the fixture does not cover.

The first router run expected chart redraws during drag. The trace instead showed
roughly 60 fps motion, no chart SVG replacements during motion, and expensive
pickup/drop work. Natural-height probing accounted for 51 forced layouts and
271.151 ms of synchronous drop layout/style work. Measure before guessing.

## Harness preparation

Have a worker build/reuse the harness in the target project, not in this skill.
It must run the same scenarios against arbitrary source snapshots, including
uncommitted changes, without installing or starting production services.

- Use Playwright + CDP for isolated benchmark automation. This is an instrumented
  runner, not a replacement for the host's required interactive browser checks;
  follow [AGENTS.md](../../../instructions/AGENTS.md) and
  [delegate-work](../../delegate-work/SKILL.md) for those routes.
- Pin the Playwright package and actual Chromium executable/version. Support an
  explicit `PLAYWRIGHT_CHROMIUM` path to an installed Chromium headless-shell:
  the first run's default package expected a missing revision. Fail clearly;
  do not silently download a browser or change revisions between arms.
- Pin viewport, scale, locale, timezone, theme, motion preference, fixture seed,
  cache policy and CPU throttle. Start calibration at **4× CDP CPU throttling**
  when suitable; record the actual host/browser and preserve normal animations.
- Drive the real controls and event path. Schedule pointer moves against an
  absolute cadence; record delivered event count and duration. Per-step sleeps
  plus CDP overhead can silently lengthen the workload.
- Reset storage, fixture state and relevant caches equally for each run. Define
  warm/cold browser and OS cache limits; prohibit cross-run cache contamination.
- Produce machine-readable per-run metrics, gates, errors and environment/source
  fingerprints; retain compressed traces and a readable summary in
  `~/.cache/agent-scratch/<project>/hill-climb/<name>/`. Link them from the climb log.
- Run benchmarks through `~/.local/bin/heavy`; wait for admission. Record owned
  PIDs, ports and temporary comparison worktrees; clean them on success, error
  and signals. Skipped checks or a failed gate must fail the overall run.

## Synthetic fixture

If no safe fake-data mode exists, budget for it before optimization. It was most
of phase 1 in the first run. Make it dev-only, explicitly opt-in and loopback-only.
Use synthetic identities and deterministic data; reset mutations in memory or an
isolated disposable store. Serve the real application assets in both arms.

Prove isolation: no real credentials/databases, production imports with side
effects, outbound provider calls or live-service reads/writes. Restrict browser
requests to the fixture origin; enforce Host/origin checks and static containment;
reject unknown mutations. Test these boundaries before freezing the fixture.
Keep timers, polling, render volume, data updates and visible animations active.
Use realistic data shapes and permissions; disclose synthetic coverage and follow
the [real-flow checks](../../delegate-work/SKILL.md#user-facing-features) before handback.

## Metrics

Define windows and units before calibration. Keep deterministic work counters
primary where stable; long-task count is useful only if A/A verifies its stability.
Retain the requested interaction latency as a goal/guard even when a counter is
the exploratory score. A counter reduction alone cannot prove "under 400 ms".

| Metric | Definition and traps |
| --- | --- |
| Frame times | rAF timestamp intervals within the interaction phase: median, p95, max, count and duration. They are not compositor presentation times. Strict >16.7 ms counts are quantization-sensitive; also retain >33 ms intervals. |
| Long tasks | PerformanceObserver tasks >50 ms: count and total duration, split by phase. Do not infer responsiveness from FPS alone. |
| Forced layouts | Renderer-main-thread `Layout` events synchronously nested under script; retain initiator stacks. Count forced `UpdateLayoutTree` style recalculations separately. A geometry getter or callback is not proof of a layout/redraw. |
| Script/layout/style/paint | Exclusive CDP timeline durations per phase; include PrePaint explicitly if used. Clip enclosing events across phase markers, preserve ancestry, subtract nested work, and disclose GPU/raster/compositor exclusions. |
| Interaction-to-settled | From the actual input event, before its handler, through required renders, pending requests, relevant glides and an agreed quiet window. For drop, start at capture-phase pointerup. |
| Mechanism | A separate counter such as natural-size probes, SVG replacements, cache misses or geometry flushes. Explain why its movement should improve the target. |

Define settled on committed UI state, not sleeps or "all animations finished".
A **150 ms quiet window** worked in the first fixture, with no pending requests,
active board glide or lifted item. State whether that window is included in the
reported latency; choose it before freezing. Periodic decorative animation must
remain active without making the settled predicate hang. For polling, wait for
the real callback/promise, request drain and a changed data generation; an early
manual refresh can hit a cache and a quiet frame can precede the real result.

Track relevant animation objects and observe positive time/progress; calling
`animate()` alone does not pass. Avoid `document.getAnimations()` every rAF:
it caused style resolution in the first instrumentation. Check analyzer boundary
clipping with a small known trace. Keep heavy CPU sampling in a separate unscored
diagnostic pass; sampling self time, timeline time and handler time overlap.

## Noise, scoring and confirmation

Start A/A with **5 scored runs per arm and 1 discarded warmup per arm**, alternating
A/B; predeclare any increase. Run A/B vs the last kept snapshot with the same
schedule. Report each arm's median [min,max], full/relative spread, paired deltas
and sample count. A range is not a confidence interval; name the method if the
harness computes one. Freeze a keep rule before seeing candidate scores.

The shared-desktop A/A run still had **12.83% and 16.37%** timing spread
(roughly **13–16%**) at **5 runs/arm and 4× CPU throttle**, with an identical-code
delta of **5.50%**. A preliminary calibration showed a false **7.21%** gain.
Neither was an optimization win. `heavy` manages admission, not dedicated CPU.
Do not universalize 16% as a threshold; calibrate this project and metric.

Refuse to climb if noise exceeds the minimum useful effect. Improve measurement
or use an approved stable counter; keep latency confirmation mandatory. Do not
stop other tasks to quiet the host. A timing win must clear the agreed evidence
rule on fresh runs, with secondary metrics and visible-work gates passing.
Final confirmation compares the original baseline with the kept state using
more iterations than a round. Report only confirmed deltas and supported scope.

## Gates against gaming

Check actual output/order, persistence, cancellation, keyboard/touch behavior
where applicable, data freshness, console/HTTP errors and render completeness.
Gate on visible animations progressing and on the work users expect still
happening. Removing animations, chart content, timers or deferred work to make
the score smaller fails. Never shorten settling, reduce the fixture or weaken
checks mid-climb. A required frozen-path repair needs a decision and re-baseline.
