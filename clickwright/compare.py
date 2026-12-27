"""Compare two eval results and say which differences are larger than the noise.

    python -m clickwright.compare before/results.json after/results.json

Either side may be several files of the same build, joined with commas.

How noise is told from a difference: if both sides were the same build, it would be chance which
side a run is on. So each task's runs are dealt out to the two sides again at random, 10,000 times.
A difference counts when fewer than 5% of those deals give one at least as large. With few tasks
and one run each nothing can count, and that is right: nobody could tell.
"""
import json
import random
import sys
from pathlib import Path

# Lower is better, except where marked. Seconds also depend on the machine and the provider that day.
METRICS = (("passed", "tasks passed"), ("steps", "steps"), ("requests", "model requests"),
           ("input_tokens", "input tokens"), ("cached_tokens", "cached tokens"), ("output_tokens", "output tokens"),
           ("model_seconds", "seconds in the model"), ("seconds", "seconds in all"))
DEALS = 10_000


def load(paths):
    """{task: [row, ...]} from comma-joined result files, without skipped tasks."""
    runs, labels = {}, []
    for path in paths.split(","):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        labels.append(f"Clickwright {data.get('clickwright', '?')}, {data['model']}")
        for row in data["rows"]:
            if row["status"] != "skipped":
                runs.setdefault(f"{row['kind']}:{row['task']}", []).append(row)
    return runs, sorted(set(labels))


def _mean(values):
    return sum(values) / len(values)


def chance(pairs, deals=DEALS):
    """How often dealing the runs out at random gives at least the difference seen (0..1).
    pairs: one (before values, after values) per task."""
    seen = abs(sum(_mean(b) - _mean(a) for a, b in pairs))
    if not seen:
        return 1.0
    rng, hits = random.Random(20261227), 0
    for _ in range(deals):
        total = 0.0
        for a, b in pairs:
            pool = [*a, *b]
            rng.shuffle(pool)
            total += _mean(pool[len(a):]) - _mean(pool[:len(a)])
        hits += abs(total) >= seen * (1 - 1e-9)
    return (hits + 1) / (deals + 1)


def compare(before, after):
    """Rows of (metric, before, after, chance) for one round of the tasks both sides ran."""
    tasks = [t for t in before if t in after]
    out = []
    for key, label in METRICS:
        pairs = [([float(r[key]) for r in before[t]], [float(r[key]) for r in after[t]]) for t in tasks]
        out.append((label, sum(_mean(a) for a, _ in pairs), sum(_mean(b) for _, b in pairs), chance(pairs)))
    return tasks, out


def _table(rows):
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(c.rjust(w) if i else c.ljust(w) for i, (c, w) in enumerate(zip(r, widths))).rstrip()
                     for r in rows)


def _num(x):
    return f"{x:,.0f}" if x == int(x) or abs(x) >= 100 else f"{x:,.1f}"


def report(before, after):
    tasks, totals = compare(before, after)
    out = [f"{len(tasks)} tasks in both, one round of each."]
    for name, only in (("before", set(before) - set(after)), ("after", set(after) - set(before))):
        if only:
            out.append(f"Left out, only in {name}: {', '.join(sorted(only))}")
    if not tasks:
        return "\n".join(out)
    rows = [("", "before", "after", "change", "larger than noise?")]
    for label, a, b, p in totals:
        verdict = "same" if a == b else f"yes, {'higher' if b > a else 'lower'}" if p < 0.05 else "no"
        rows.append((label, _num(a), _num(b), f"{(b - a) / a:+.0%}" if a else "", verdict))
    out += ["", _table(rows), ""]
    rows = [("task", "passed", "steps", "input tokens", "seconds")]
    for t in tasks:
        a, b = before[t], after[t]
        rows.append((t, f"{sum(r['passed'] for r in a)}/{len(a)} > {sum(r['passed'] for r in b)}/{len(b)}",
                     *(f"{_num(_mean([r[k] for r in a]))} > {_num(_mean([r[k] for r in b]))}"
                       for k in ("steps", "input_tokens", "seconds"))))
    out += [_table(rows), "", "A failed task can be short, so read steps and tokens together with tasks passed.",
            "Seconds also change with the machine and the provider: let the two builds take turns."]
    return "\n".join(out)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print(__doc__)
        return 2
    (before, names_a), (after, names_b) = map(load, args)
    print(f"before: {'; '.join(names_a)}\nafter:  {'; '.join(names_b)}")
    print(report(before, after))
    return 0


if __name__ == "__main__":
    sys.exit(main())
