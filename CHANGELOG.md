# Changelog

## 0.1.3 — 2026-12-27

The benchmark only; the agent is the same.

### Added
- Real apps on GitHub: every pull request drives Notepad, Paint, Calculator, Explorer and Settings on GitHub's own
  Windows machine with scripted routes, no model and no key. What works there and what doesn't is in docs/BENCHMARK.md.
- Four desktop tasks: replace a file, find the last error in a log, add up three files, tidy a folder.
- Four simulator scenes: `wizard` (long work), `popup` (a dialog in the way), `slow` (late and stale data) and `order`
  (must be done exactly once).
- `python -m clickwright.compare before.json after.json` says which differences are larger than the noise.
- Results record model requests, input, cached and output tokens, and seconds in the model for every task run.
- A workflow that runs the benchmark with a real model. It is started by hand only and needs a repository secret.

### Fixed
- `paint-draw-line` passed for an empty picture: it only looked at the size of the file. Now it needs a drawing.
- `calculator-multiply` passed when Calculator was never used. Its window must show the result now.
- File tasks failed to notice extra text, stray files or changed neighbours. The folder must now hold exactly what
  was asked for.
- The kill switch ended only the current round of an eval with `--repeats`; the next round took the mouse again.
- A crash in one task no longer loses the results of the others, and an unknown task name is an error instead of an
  empty result.

## 0.1.2 — 2026-12-24

### Added
- Repeat watch: a run that goes round in circles gets a goal check. It takes three replies that repeat
  recent actions while the screen stays the same, three rounds of the same actions (draw, save, draw,
  save) or six drags after saving a drawing. The model is told what it repeated, shown the task again
  and asked to answer if it is done. Checks come less and less often while it carries on.
- After six repeats with no visible effect the same action is refused. Five refused replies end the run as
  `stuck`. Actions that change the screen are never refused, and neither is polling with `wait`.
- `repeat_limit` in a profile sets how many repeats it takes (default 3, 0 turns it off).
- Simulator scenes: `paint` and `apply` reproduce work that is finished but goes on. `shapes` and
  `stepper` need repeating, to check that it isn't mistaken for a loop. `eval --which sim` runs all nine.
- Run logs say when the goal was checked (`goal_check` in `steps.jsonl`, `goal_checks` in `summary.json`).

### Changed
- The system prompt asks the model to answer as soon as the screenshot shows the finished task. In runs of
  10 steps or more, it is also told when three replies are left and when one is.

## 0.1.1 — 2026-12-24

### Fixed
- The title of a private window no longer reaches the model. It was blacked out of the screenshot but
  still named in the text beside it when the window had focus, and in the refusal when its title matched
  a private pattern. `--hints` no longer lists the elements of a private window either.
- A drag that ends on a private window is refused. Only its starting point was checked before.
- A connection lost halfway through an answer, an answer that isn't UTF-8 or JSON, and a negative
  `Retry-After` are handled like other passing errors. They used to end the run with a crash.
- Text replies: a stray quote mark before the JSON no longer hides the action, code fences inside typed
  text are kept, `wait(3)` waits 3 seconds, `type('a=1')` types, and prose such as "done (almost)" no
  longer ends the run.
- Infinite numbers and an `action` that is an object are reported to the model instead of crashing the
  run. `left-click` also works inside a `computer` call.
- Tool calls without an id get one, so their results reach the model.
- `max_request_mb` counts text outside ASCII at the size it is sent.

### Added
- Offline tests for reply parsing, coordinates, redaction, private windows, provider errors and retries,
  and the request size cap. GitHub Actions runs all offline tests on Windows with Python 3.11 and 3.14.

## 0.1.0 — 2026-11-20

First public release.

### Added
- Windows driver: per-monitor DPI awareness, GDI capture scaled in the driver with the mouse pointer
  drawn in, SendInput mouse and keyboard (key combos, drag, wheel), window info, optional UI
  Automation hints.
- Typing sends real key presses for characters the keyboard layout has (Shift and Caps Lock aware)
  and Unicode input only for the rest. Windows 11 Notepad garbles fast all-Unicode input.
- Agent loop for any OpenAI-compatible endpoint, with tool calling or JSON in the reply, screenshot
  eviction in cache-friendly batches, zoom, step/budget/token limits and an `answer` tool to finish.
- Model profiles (TOML) with measured coordinate conventions (`calibrate`) and a capability probe.
  Calibration compares the model's unstated habit with how well it follows each stated convention,
  and flags models that switch conventions between answers.
- Redaction: windows of denied apps and titles are blacked out of every screenshot and zoom before
  encoding, using the real window stack (only opaque windows count as covering what's behind them).
- `--protect-existing`: every window open when the run starts, minimised ones included, is hidden and
  locked; the agent works only in windows it opens.
- Safety: Ctrl+Alt+Q kill switch, top-left-corner fail-safe, allow/deny apps and titles, password-box
  check, confirm and dry-run modes. Window-switching shortcuts (Win, Alt+Tab, Ctrl+Esc) are allowed
  even when a protected window has focus; Win+L is not.
- Offline simulator with five self-checking scenes, simulator and desktop evals, real-screen driver test.
- `max_request_mb` profile setting: older screenshots are evicted to keep each request under a
  provider's size cap, and an HTTP 413 is retried once with only the newest screenshot.
- PNG encoding tries the Sub row filter on large, photo-heavy screenshots and keeps the smaller result.
- Desktop eval closes the windows each task opened, and skips a task whose single-instance app
  (Settings) is already open in a protected window instead of failing it.
- Run logs with every screenshot and model reply, plus an HTML replay with click markers.
