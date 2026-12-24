"""Fill in the measured figures of static/performance.html and static/index.html.

Every figure from the 0.8.0 measurement run is a span with a data-n id, and
every bar an element with a data-bar id. MARKERS below says which cell of the
run each one comes from.

    fill_performance.py --table                     the mapping, as Markdown
    fill_performance.py <one> <three-small> <three-large> <gate>          write the figures
    fill_performance.py --check <one> <three-small> <three-large> <gate>  fail if any differs

The arguments are results directories of the benchmark harness
(scripts/perf/cloud in GetFelix/felix): one 8-vCPU broker
(<session>-final-results), three 4-vCPU brokers and three 16-vCPU brokers (both
<session>-rf3-results). Run summarize.py on each first: it writes the cells.csv
read here. <gate> is the release gate's run directory (run.env, verdict.json,
results.jsonl), where 0.7.3 and 0.8.0 took turns on the same VMs.

A Felix rate counts message data only: acked messages a second, summed over the
load generators' result lines, times the message size. The harness's MB/s
columns for Felix include headers. A figure is the mean of trials t1 and t2
unless its id names one, and nothing is written unless both trials are valid
and had no failed sends.
"""

import csv
import json
import re
import sys
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "static"
PAGES = (STATIC / "performance.html", STATIC / "index.html")
TODO = "TODO-08"
BASELINE_BUILD = "cf8c400e34c4"  # v0.6.2
TRIALS = ("t1", "t2")
GENERATORS = 4

# Message data acked, MB/s, from the load generators' result lines.
ACKED = "acked"
# NATS: records its streams stored a second, times the message size.
STORED = "ss_payload_mb_s"


def cell(run, name, column, client):
    return {"run": run, "cell": name, "column": column, "client": client}


# The measured rates and latencies: cell name without its -t1 or -t2.
SOURCES = {}
for shape, name in (
    ("mem-4k", "mem-p4096-b64"),
    ("mem-256", "mem-p256-b64"),
    ("mem-256-b1", "mem-p256-b1"),
    ("dur-4k", "dur-p4096-b64"),
    ("dur-256", "dur-p256-b64"),
):
    SOURCES["one-" + shape] = cell("one", "v080-m-%s-ack-spread" % name, ACKED, "cluster")
    SOURCES["one-%s-old" % shape] = cell("one", "v062-m-%s-ack-spread" % name, ACKED, "plain")
for pair, felix, nats in (
    ("dur-4k", "dur-a64-p4096", "dur-a64-p4096"),
    ("dur-256", "dur-a64-p256", "dur-a64-p256"),
    ("mem-4k", "inmem-b64-p4096", "inmem-b64-p4096"),
    ("mem-256", "inmem-b64-p256", "inmem-b64-p256"),
):
    SOURCES["nats-%s-felix" % pair] = cell("one", "ab-felix-v080-%s-k48" % felix, ACKED, "cluster")
    SOURCES["nats-%s-nats" % pair] = cell("one", "ab-nats-%s-s48" % nats, STORED, None)
for shape, name in (
    ("dur-4k", "dur-p4096"),
    ("dur-256", "dur-p256"),
    ("mem-4k", "mem-p4096"),
    ("mem-256", "mem-p256"),
):
    SOURCES["three-" + shape] = cell("three", "v080-rf3-q-%s-b64-ack" % name, ACKED, "cluster")
for side in ("felix-v080-inmem-b64-p256-k48", "nats-inmem-b64-p256-s48"):
    who = "felix" if side.startswith("felix") else "nats"
    SOURCES["nats-mem-256-%s-cpu" % who] = cell("one", "ab-" + side, "broker_cpu_busy_max", None)
# The 16-vCPU cluster measured durable streams only.
for shape, name in (("dur-4k", "dur-p4096"), ("dur-256", "dur-p256")):
    SOURCES["big-" + shape] = cell("big", "v080-rf3-q-%s-b64-ack" % name, ACKED, "cluster")
SOURCES["three-lat-p50"] = cell("three", "v080-rf3-lat-dur-p256", "lat_p50_us", None)
SOURCES["three-lat-p99"] = cell("three", "v080-rf3-lat-dur-p256", "lat_p99_us", None)

# fio's 256 KiB writes with an fdatasync after each. The disk's limit is the
# best of 1, 4 and 8 jobs; the figure is the mean over the brokers.
FIO_FILES = "system/felixperf-broker-*.fio.txt"
FIO_KEY = r"fio\.seq256k-j[148]\.mb_s"
FIO = {"one-fio": ("one", 1), "three-fio": ("three", 3), "big-fio": ("big", 3)}

# The page describes these brokers: run -> vCPUs, zones, number of VM types.
BROKERS = {"three": (4, {"1", "2", "3"}, 1), "big": (16, {"1"}, 3)}

# limits.py's report of the 16-vCPU 4 KiB trials: what the brokers were using.
LIMITS = ("big-net-in", "big-net-out", "big-cpu", "big-net-listed")
LIMIT_LINE = re.compile(
    r"felixperf-broker-\d: drive \d+ of fio \d+ MB/s \((\d+)%\), CPU (\d+)%, "
    r"network in \d+ \((\d+)%\) out \d+ \((\d+)%\) of (\d+) MB/s listed")


# The hero chart's fixed scale, 3.5 GB/s, matching its axis in the page.
HERO_SCALE_MB_S = 3500

# The 0.7.3 comparison: gate cell, metric, end of its axis in the metric's unit,
# and whether verdict.json's ratios are baseline over head for it.
GATE = {
    "g-paced": ("rf3-1k-paced", "p99_us", 15000, False),
    "g-tput": ("rf3-1k", "msg_s", 400000, False),
    "g-p50": ("rf3-1k-b1", "p50_us", 1600, True),
    "g-p99": ("rf3-1k-b1", "p99_us", 1600, False),
}
GATE_ROUNDS = 6


def signed(pct):
    return "0%" if round(pct) == 0 else f"{pct:+.0f}%".replace("-", "\u2212")


# How a value is written. The arguments are SOURCES or FIO ids, with "#t1" or
# "#t2" for a single trial.
FORMATS = {
    "mbs": ("MB/s", lambda a: f"{a:,.0f}"),
    "gbs": ("MB/s / 1000", lambda a: f"{a / 1000:.1f}"),
    "gbs2": ("MB/s / 1000", lambda a: f"{a / 1000:.2f}"),
    "mmsg": ("MB/s / 256 B, millions a second", lambda a: f"{a / 256:.1f}"),
    "mmsg4k": ("MB/s / 4096 B, millions a second", lambda a: f"{a / 4096:.1f}"),
    "kmsg256": ("MB/s / 256 B, thousands a second", lambda a: f"{a / 256 * 1000:,.0f}"),
    "ms": ("us / 1000", lambda a: f"{a / 1000:.2f}"),
    "times": ("first / second", lambda a, b: f"{a / b:.1f}"),
    "change": ("first against second", lambda a, b: signed(100 * (a / b - 1))),
    "ahead": ("first against second, percent", lambda a, b: f"{100 * (a / b - 1):.0f}"),
    "whole": ("percent", lambda a: f"{a:.0f}"),
    "listed": ("MB/s / 1000", lambda a: f"{a / 1000:.2f}"),
    "pct": ("first / second, percent", lambda a, b: f"{100 * a / b:.0f}"),
    "bar": ("percent of the largest of them", lambda a, *rest: f"{100 * a / max(a, *rest):.1f}"),
    "kmsg4k": ("MB/s / 4096 B, thousands a second", lambda a: f"{a / 4096 * 1000:,.0f}"),
    "hero": ("MB/s on the chart's 3.5 GB/s scale", lambda a: f"{100 * a / HERO_SCALE_MB_S:.2f}"),
    "gms": ("us / 1000", lambda a: f"{a / 1000:.1f}"),
    "gms2": ("us / 1000", lambda a: f"{a / 1000:.2f}"),
    "gk": ("msg/s / 1000", lambda a: f"{a / 1000:.0f}k"),
    "at": ("percent of the axis", lambda a, top: f"{100 * a / top:.2f}"),
    "meter": ("first / second, percent, 100 at most", lambda a, b: f"{min(100, 100 * a / b):.1f}"),
}

# Marker on a page -> how it is written, and from which measurements.
MARKERS = {
    "one-mem-4k-mmsg": ("mmsg4k", "nats-mem-4k-felix"),
    "one-mem-256-mmsg": ("mmsg", "one-mem-256"),
    "one-mem-256-gbs": ("gbs", "one-mem-256"),
    "one-mem-256-old-gbs": ("gbs", "one-mem-256-old"),
    "one-mem-256-b1-kmsg": ("kmsg256", "one-mem-256-b1"),
    "one-batching-x": ("times", "one-mem-256", "one-mem-256-b1"),
    "one-dur-4k-gbs": ("gbs2", "one-dur-4k"),
    "one-fio-mbs": ("mbs", "one-fio"),
    "one-disk-pct": ("pct", "one-dur-4k", "one-fio"),
    "one-disk-bar": ("meter", "one-dur-4k", "one-fio"),
    "three-dur-4k-gbs": ("gbs2", "three-dur-4k"),
    "three-fio-gbs": ("gbs2", "three-fio"),
    "three-disk-pct": ("pct", "three-dur-4k", "three-fio"),
    "three-dur-256-mmsg": ("mmsg", "three-dur-256"),
    "three-dur-256-gbs": ("gbs2", "three-dur-256"),
    "three-mem-4k-gbs": ("gbs", "three-mem-4k"),
    "three-mem-256-mmsg": ("mmsg", "three-mem-256"),
    "three-mem-256-gbs": ("gbs", "three-mem-256"),
    "three-lat-p50": ("ms", "three-lat-p50"),
    "three-lat-p99": ("ms", "three-lat-p99"),
    "nats-mem-4k-felix-gbs": ("gbs", "nats-mem-4k-felix"),
    "big-dur-4k-gbs": ("gbs2", "big-dur-4k"),
    "big-dur-4k-mbs": ("mbs", "big-dur-4k"),
    "big-fio-mbs": ("mbs", "big-fio"),
    "big-fio-gbs": ("gbs2", "big-fio"),
    "big-disk-pct": ("pct", "big-dur-4k", "big-fio"),
    "big-disk-bar": ("meter", "big-dur-4k", "big-fio"),
    "big-dur-256-mmsg": ("mmsg", "big-dur-256"),
    "big-dur-256-gbs": ("gbs2", "big-dur-256"),
    "big-net-in-pct": ("whole", "big-net-in"),
    "big-net-out-pct": ("whole", "big-net-out"),
    "big-net-listed-gbs": ("listed", "big-net-listed"),
    "big-cpu-pct": ("whole", "big-cpu"),
    # The home page leads with the best result of each kind.
    "home-mem-gbs": ("gbs", "three-mem-4k"),
    "home-dur-gbs": ("gbs2", "big-dur-4k"),
    "home-rf3-mmsg": ("mmsg", "big-dur-256"),
    "home-disk-gbs": ("gbs2", "big-fio"),
}
for shape in ("one-mem-4k", "one-mem-256", "one-mem-256-b1", "one-dur-256"):
    old = shape + "-old"
    MARKERS[shape + "-mbs"] = ("mbs", shape)
    MARKERS[old + "-mbs"] = ("mbs", old)
    MARKERS[shape + "-bar"] = ("bar", shape, old)
    MARKERS[old + "-bar"] = ("bar", old, shape)
    MARKERS[shape + "-change"] = ("change", shape, old)
# 0.6.2's durable 4 KiB runs are too far apart to average, so both are shown.
runs = ("one-dur-4k", "one-dur-4k-old#t1", "one-dur-4k-old#t2")
MARKERS["one-dur-4k-mbs"] = ("mbs", runs[0])
MARKERS["one-dur-4k-bar"] = ("bar", *runs)
for i, t in ((1, "t1"), (2, "t2")):
    old = "one-dur-4k-old-%s" % t
    MARKERS[old + "-mbs"] = ("mbs", runs[i])
    MARKERS[old + "-bar"] = ("bar", runs[i], *(r for r in runs if r != runs[i]))
    MARKERS["one-dur-256-%s-mbs" % t] = ("mbs", "one-dur-256#" + t)
    MARKERS["nats-dur-256-nats-%s-mbs" % t] = ("mbs", "nats-dur-256-nats#" + t)
MARKERS["one-dur-4k-old-t2-ahead"] = ("ahead", runs[2], runs[0])
for who in ("felix", "nats"):
    MARKERS["nats-mem-256-%s-cpu" % who] = ("whole", "nats-mem-256-%s-cpu" % who)
for pair in ("nats-dur-4k", "nats-dur-256", "nats-mem-4k", "nats-mem-256"):
    felix, nats = pair + "-felix", pair + "-nats"
    MARKERS[felix + "-mbs"] = ("mbs", felix)
    MARKERS[nats + "-mbs"] = ("mbs", nats)
    MARKERS[felix + "-bar"] = ("bar", felix, nats)
    MARKERS[nats + "-bar"] = ("bar", nats, felix)
    MARKERS[pair + "-x"] = ("times", felix, nats)
for run in ("three", "big"):
    MARKERS[run + "-hero-bar"] = ("hero", run + "-dur-4k")
    MARKERS[run + "-limit-bar"] = ("hero", run + "-fio")
    MARKERS[run + "-dur-4k-kmsg"] = ("kmsg4k", run + "-dur-4k")
for key, (_, metric, _, _) in GATE.items():
    how = "gk" if metric == "msg_s" else "gms" if key == "g-paced" else "gms2"
    MARKERS[key + "-old"] = (how, key + "-old")
    MARKERS[key + "-new"] = (how, key + "-new")
    MARKERS[key + "-change"] = ("change", key + "-new", key + "-old")
    for end in ("lo", "hi"):
        MARKERS["%s-%s" % (key, end)] = ("change", "%s-%s" % (key, end), key + "-old")
    places = ["old", "new", "lo", "hi"] + ["%s-r%d" % (s, r) for s in ("old", "new") for r in range(1, GATE_ROUNDS + 1)]
    for place in places:
        MARKERS["%s-%s-at" % (key, place)] = ("at", "%s-%s" % (key, place), key + "-top")
    MARKERS[key + "-link-from"] = ("at", key + "-from", key + "-top")
    MARKERS[key + "-link-to"] = ("at", key + "-to", key + "-top")
BUILD = "build-080"  # the commit, from build_sha of every v080 cell

SPAN = re.compile(r'<span (?:class="todo" )?data-n="([^"]+)">([^<]*)</span>')
BAR = re.compile(r'(data-bar="([^"]+)" style="--v:)([^;"]+)')


def where(source):
    if source.startswith("g-"):
        cell_id, metric, _, _ = GATE[source[:source.index("-", 2)]]
        return "gate: `%s` %s, 0.7.3 and 0.8.0" % (cell_id, metric)
    source, _, trial = source.partition("#")
    trials = " " + trial if trial else ""
    if source in LIMITS:
        return "big: `rf3/limits-*.txt` of the 4 KiB trials, highest over the brokers"
    if source in FIO:
        return "%s: `%s`, best of j1, j4, j8" % (FIO[source][0], FIO_FILES)
    s = SOURCES[source]
    what = "acked msg/s x message size" if s["column"] == ACKED else "`%s`" % s["column"]
    return "%s: `%s`%s, %s" % (s["run"], s["cell"], trials, what)


def table():
    lines = ["| Marker | Session and cell, measure | Written as |", "|---|---|---|",
             "| `%s` | every session: every `v080` cell, `build_sha` | commit |" % BUILD]
    for name, (how, *sources) in MARKERS.items():
        lines.append("| `%s` | %s | %s |" % (name, "; ".join(where(s) for s in sources), FORMATS[how][0]))
    return "\n".join(lines)


def acked_mb_s(folder):
    """Message data acked a second over a cell's generators, in MB/s."""
    found = []
    for path in sorted(folder.glob("*.run.txt")):
        for line in path.read_text(errors="replace").splitlines():
            if '"acked_throughput_msg_s"' in line:
                result = json.loads(line[line.index("{"):])
                if result["failed_sends"]:
                    raise ValueError("%s: %d failed sends" % (path.name, result["failed_sends"]))
                found.append(result["acked_throughput_msg_s"] * result["payload_bytes"] / 1e6)
    if len(found) != GENERATORS:
        raise ValueError("%d of %d generators have a result" % (len(found), GENERATORS))
    return sum(found)


def read_limits(root, problems):
    """The 16-vCPU figures behind the page's account of what limited the run."""
    seen = []
    for t in TRIALS:
        path = root / "rf3" / ("limits-%s-%s.txt" % (SOURCES["big-dur-4k"]["cell"], t))
        rows = [tuple(map(int, m)) for m in LIMIT_LINE.findall(path.read_text())] if path.exists() else []
        if len(rows) != 3:
            problems.append("%s: %d of 3 broker lines" % (path, len(rows)))
            continue
        drive, cpu, net_in, net_out, listed = zip(*rows)
        over = [rate for pct, rate in zip(net_in, listed) if pct > 100]
        # The page says: two brokers took in more than their listed rate and sent
        # near it, while drives and CPUs had room.
        if len(over) != 2 or len(set(over)) != 1 or max(net_out) < 75 or max(drive) >= 85 or max(cpu) >= 85:
            problems.append("%s: does not show what the page says limited the run" % path)
        else:
            seen.append((max(net_in), max(net_out), max(cpu), over[0]))
    return dict(zip(LIMITS, map(max, zip(*seen)))) if len(seen) == len(TRIALS) else {}


def read_gate(root, problems):
    """Medians, interval and rounds of each cell the 0.7.3 comparison shows."""
    values = {}
    env = (root / "run.env").read_text()
    if not re.search(r"^baseline v0\.7\.3$", env, re.M) or "Standard_D16ls_v6 x3" not in env:
        problems.append("%s: not v0.7.3 on three 16-vCPU VMs" % root)
    head = re.search(r"^head ([0-9a-f]+)$", env, re.M)
    verdicts = {(v["cell"], v["metric"]): v for v in json.loads((root / "verdict.json").read_text())["verdicts"]}
    rows = [json.loads(line) for line in (root / "results.jsonl").read_text().splitlines()]
    for key, (cell_id, metric, top, inverted) in GATE.items():
        v = verdicts.get((cell_id, metric))
        if not v or v["status"] != "pass" or v.get("informational") or v["rounds"] != GATE_ROUNDS:
            problems.append("%s %s: not a passing %d-round result" % (cell_id, metric, GATE_ROUNDS))
            continue
        for side, name in (("baseline", "old"), ("head", "new")):
            found = sorted((r["round"], r[metric], r["failed_sends"]) for r in rows
                           if r["cell"] == cell_id and r["side"] == side)
            if len(found) != GATE_ROUNDS or any(f[2] for f in found):
                problems.append("%s %s: not %d clean rounds" % (cell_id, side, GATE_ROUNDS))
                continue
            for r, value, _ in found:
                values["%s-%s-r%d" % (key, name, r)] = value
        old = values["%s-old" % key] = v["baseline"]
        values[key + "-new"] = v["head"]
        ratios = [v["lo"], v["hi"]]
        if inverted:
            ratios = [1 / v["hi"], 1 / v["lo"]]
        values[key + "-lo"], values[key + "-hi"] = (old * r for r in ratios)
        values[key + "-from"] = min(old, v["head"])
        values[key + "-to"] = max(old, v["head"])
        values[key + "-top"] = top
        if max(x for k, x in values.items() if k.startswith(key + "-") and k != key + "-top") > top:
            problems.append("%s %s: a value is off the chart's axis" % (cell_id, metric))
    return values, head[1] if head else ""


def check_brokers(run, root, problems):
    vcpus, zones, types = BROKERS[run]
    systems = json.loads((root / "session.json").read_text())["systems"]
    brokers = [v for name, v in systems.items() if name.startswith("felixperf-broker-")]
    if (len(brokers) != 3 or {int(b["sys.nproc"]) for b in brokers} != {vcpus}
            or {b["sys.zone"] for b in brokers} != zones or len({b["sys.vm_size"] for b in brokers}) != types):
        problems.append("%s: not the %d-vCPU brokers the page describes" % (root, vcpus))


def read_values(roots, gate):
    """Every measured value, or exit with all the reasons there are none."""
    problems, notes, values, builds = [], [], {}, set()
    rows = {}
    for run, root in roots.items():
        path = root / "cells.csv"
        if not path.exists():
            sys.exit("%s is missing; run summarize.py on %s first" % (path, root))
        with open(path, newline="") as f:
            rows[run] = {r["cell"]: r for r in csv.DictReader(f)}
    for run in BROKERS:
        check_brokers(run, roots[run], problems)
    values.update(read_limits(roots["big"], problems))
    gate_values, gate_head = read_gate(gate, problems)
    values.update(gate_values)
    for name, s in SOURCES.items():
        trials = []
        for t in TRIALS:
            cid = "%s-%s" % (s["cell"], t)
            r = rows[s["run"]].get(cid)
            if r is None or r["done"] != "True":
                problems.append("%s: %s" % (cid, "not in cells.csv" if r is None else r["invalid"] or "did not finish"))
                continue
            try:
                if s["column"] == ACKED:
                    trials.append(acked_mb_s(roots[s["run"]] / "cells" / cid))
                else:
                    trials.append(float(r[s["column"]]))
                values["%s#%s" % (name, t)] = trials[-1]
            except ValueError as e:
                problems.append("%s: %s" % (cid, e))
            if s["client"] and r["client_mode"] != s["client"]:
                problems.append("%s: ran the %s client, and the page says %s" % (cid, r["client_mode"] or "unknown", s["client"]))
            if "v062" in cid and r["build_sha"] != BASELINE_BUILD:
                problems.append("%s: build %s is not v0.6.2 (%s)" % (cid, r["build_sha"], BASELINE_BUILD))
            if "v080" in cid:
                builds.add(r["build_sha"])
            if r["paused_s"] not in ("", "-", "0"):
                notes.append("%s: paused for %s s mid-run; read summary.md before publishing it" % (cid, r["paused_s"]))
        if len(trials) == len(TRIALS):
            values[name] = sum(trials) / len(trials)
            gap = 100 * (max(trials) - min(trials)) / values[name] if values[name] else 0
            if gap > 5:
                notes.append("%s: its two trials are %.0f%% apart (%s)" % (s["cell"], gap, ", ".join("%.1f" % v for v in trials)))
    for name, (run, brokers) in FIO.items():
        found = []
        for path in sorted(roots[run].glob(FIO_FILES)):
            rates = re.findall(r"^%s=([0-9.]+)" % FIO_KEY, path.read_text(), re.M)
            if len(rates) == 3:
                found.append(max(map(float, rates)))
        if len(found) != brokers:
            problems.append("%s: %d of %d brokers have all three fio rates" % (roots[run], len(found), brokers))
        else:
            values[name] = sum(found) / len(found)
    # The page leads with these; a slower result would make that untrue.
    for lead, other in (("big-dur-4k", "three-dur-4k"), ("big-dur-256", "three-dur-256"),
                        ("three-mem-4k", "nats-mem-4k-felix")):
        if lead in values and other in values and values[lead] <= values[other]:
            problems.append("%s is not above %s, so it cannot lead" % (lead, other))
    for build in builds:
        if not gate_head.startswith(build):
            problems.append("the gate ran %s, not the page's build %s" % (gate_head[:12], build))
    for run in ("three", "big"):
        for name in (run + "-dur-4k", run + "-fio"):
            if values.get(name, 0) > HERO_SCALE_MB_S:
                problems.append("%s is off the hero chart's scale" % name)
    if len(builds) != 1:
        problems.append("the v080 cells ran more than one build: %s" % ", ".join(sorted(builds)))
    for note in notes:
        print("note: " + note)
    if problems:
        sys.exit("nothing written:\n" + "\n".join("  " + p for p in sorted(set(problems))))
    return values, builds.pop()


def main():
    args = sys.argv[1:]
    pages = {path: path.read_text(encoding="utf-8") for path in PAGES}
    on_pages = set()
    for page in pages.values():
        on_pages |= {m[0] for m in SPAN.findall(page)} | {m[1] for m in BAR.findall(page)}
    known = set(MARKERS) | {BUILD}
    if on_pages != known:
        sys.exit("only on the pages: %s; only in this script: %s" % (sorted(on_pages - known), sorted(known - on_pages)))
    if args == ["--table"]:
        print(table())
        return
    check = args[:1] == ["--check"]
    args = args[check:]
    if len(args) != 4 or args[0].startswith("-"):
        sys.exit(__doc__)
    values, build = read_values(dict(zip(("one", "three", "big"), map(Path, args))), Path(args[3]))
    figures = {BUILD: build}
    for name, (how, *sources) in MARKERS.items():
        figures[name] = FORMATS[how][1](*(values[s] for s in sources))
    filled = {}
    for path, page in pages.items():
        out = SPAN.sub(lambda m: '<span data-n="%s">%s</span>' % (m[1], figures[m[1]]), page)
        out = BAR.sub(lambda m: m[1] + figures[m[2]], out)
        if TODO in out:
            sys.exit("%s is left outside a marker in %s" % (TODO, path.name))
        filled[path] = out
    if check:
        differ = [path.name for path in PAGES if filled[path] != pages[path]]
        if differ:
            sys.exit("%s does not match the results" % " and ".join(differ))
        print("every figure matches the results")
        return
    for path, out in filled.items():
        path.write_text(out, encoding="utf-8")
    print("%d figures written" % len(figures))


if __name__ == "__main__":
    main()
