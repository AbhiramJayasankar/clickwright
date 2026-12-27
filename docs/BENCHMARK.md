# Benchmark

23 tasks that show whether a change made Clickwright better, and not only smaller. Each is judged by
what it leaves behind: files, a picture, the state of a scene. The agent's word counts for nothing. Where
a task asks a question, the answer must hold a fact that can be looked up.

**13 simulator scenes** (`sim.py`), drawn offscreen, so they need no desktop and run anywhere on Windows.
The last four are the hard ones:

| scene | what goes wrong there |
|---|---|
| `form`, `targets`, `scroll`, `slider`, `menu` | the basics: typing, aim, a long list, dragging, menus |
| `paint`, `apply` | the work is done and the agent goes on |
| `shapes`, `stepper` | repeating is the task, and must not be taken for a loop |
| `wizard` | seven pages, and defaults that have to be changed; nothing says so if one was missed |
| `popup` | a dialog opens in the middle of the typing and swallows the rest |
| `slow` | loading takes four seconds, an old figure is on show, and asking again starts over |
| `order` | the shop answers late, and pressing again orders twice |

**10 tasks in real apps** (`tasks/desktop.toml`): Notepad, Explorer, Calculator, Settings and Paint. The
last four are new: a file that has to be replaced (the question's default is No), a fact far down a log,
three files to add up, and a folder to tidy with a name that only looks like the others.

## Run it

```powershell
clickwright eval -p deepseek-flash-free --which sim                          # no screen use
clickwright eval -p deepseek-flash-free --which desktop --protect-existing   # moves the mouse
clickwright eval -p deepseek-flash-free --which all --repeats 3 --protect-existing
```

`runs/eval-<time>/results.json` has a row for every task run: passed, steps, model requests, input, cached
and output tokens, seconds in the model and seconds in all. Requests are the ones that were answered;
a retry is not counted, but its time is.

## Compare two versions

```powershell
python -m clickwright.compare before\results.json after\results.json
```

It prints every number with the change and whether that is larger than the noise. If both sides were the
same build, it would be chance which side a run is on, so the script deals the runs out again at random,
10,000 times, and says yes when fewer than 5% of the deals give as large a difference. Eight numbers are
tested, so now and then one is a yes by chance. Several files of one build can be joined with commas. Let the
two builds take turns, so that a slow spell at the provider falls on both.

## Without a model: scripted routes

`python tests/routes.py all` does every task by script. A small server on the same machine plays the
model, so the whole program runs as it does with a real one. That proves each task can be solved and its
check judges right, and it runs on GitHub for every pull request. It says nothing about a model.

Its token counts are estimates from the size of the real requests (4 characters a token, pictures
counted in 42 px squares as DeepSeek does, cached is the part that starts like the request before). "Seconds in the model" is the time the
script waits for windows. So the routes show what a version sends for the same steps, not how many
steps a model would need.

`tests/test_bench.py` tries wrong ways too: the right answer without the work, a second order, a part left
ticked, a file saved as `note1.txt.txt`. All of them must fail.

When the agent's tools change, only `as_calls` in `tests/routes.py` has to change.

## GitHub's Windows machines

Tried on 2026-12-27, all GitHub-hosted:

| machine | usable? | what is there |
|---|---|---|
| `windows-2025` | **yes** | a real 1024x768 desktop at 100%: screen capture, mouse, keyboard and UI Automation work. Classic Notepad and Paint, the classic Calculator, Explorer, Settings |
| `windows-2022` | yes | the same, and WordPad |
| `windows-11-arm` | no | a full-screen Microsoft account page lies over the desktop, and the click test fails. No Paint |

Edge didn't open a window within 12 seconds on any of them. What only a real PC can show: the new Notepad and
Paint of Windows 11, display scaling such as 150%, a large or second screen, and windows of your own in the way.

## With a real model on GitHub

`.github/workflows/benchmark.yml` runs the tasks with a model on GitHub's machine. It is only ever started by
hand and does nothing until the repository has a secret `TOKENHARBOR_API_KEY`. The key is passed to one step,
and no pull request can reach it. The repository is public, so the log, the screenshots of GitHub's
desktop and the model's replies are public too.
