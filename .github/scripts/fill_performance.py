"""Fill in the measured figures of static/performance.html and static/index.html.

Every figure from the 0.8.0 measurement run is a span with a data-n id, every
graph position an element with a data-bar id, and every line a path with a
data-path id. MARKERS below says which cell of the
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

import bisect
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


# The 0.7.3 comparison: gate cell, metric, end of its axis in the metric's unit,
# and whether verdict.json's ratios are baseline over head for it.
GATE = {
    "g-paced": ("rf3-1k-paced", "p99_us", 15000, False),
    "g-tput": ("rf3-1k", "msg_s", 400000, False),
    "g-p50": ("rf3-1k-b1", "p50_us", 1600, True),
    "g-p99": ("rf3-1k-b1", "p99_us", 1600, False),
    "g-one50": ("rf1-1k-b1", "p50_us", 1600, True),
    "g-one99": ("rf1-1k-b1", "p99_us", 1600, False),
    "g-onet": ("rf1-1k", "msg_s", 500000, False),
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
    "ms": ("us / 1000", lambda a: f"{a / 1000:.2f}"),
    "times": ("first / second", lambda a, b: f"{a / b:.1f}"),
    "change": ("first against second", lambda a, b: signed(100 * (a / b - 1))),
    "ahead": ("first against second, percent", lambda a, b: f"{100 * (a / b - 1):.0f}"),
    "whole": ("percent", lambda a: f"{a:.0f}"),
    "listed": ("MB/s / 1000", lambda a: f"{a / 1000:.2f}"),
    "pct": ("first / second, percent", lambda a, b: f"{100 * a / b:.0f}"),
    "kmsg256": ("MB/s / 256 B, thousands a second", lambda a: f"{a / 256 * 1000:,.0f}"),
    "kmsg4k": ("MB/s / 4096 B, thousands a second", lambda a: f"{a / 4096 * 1000:,.0f}"),
    "gms": ("us / 1000", lambda a: f"{a / 1000:.1f}"),
    "gms2": ("us / 1000", lambda a: f"{a / 1000:.2f}"),
    "gk": ("msg/s / 1000", lambda a: f"{a / 1000:.0f}k"),
    "at": ("percent of the axis", lambda a, top: f"{100 * a / top:.2f}"),
    "behind": ("how far the first is behind the second, percent", lambda a, b: f"{100 * (1 - a / b):.0f}"),
    "plain": ("as published", lambda a: f"{a:.2f}"),
    "floor": ("first / second, rounded down", lambda a, b: f"{int(a / b)}"),
}
# Where a value sits on a graph's axis, as a percentage. The number is the far
# end of the axis, in the measurement's own unit, and matches the page's ticks.
AXES = {"x3200": 3200, "x6000": 6000, "x2560": 2560, "x5000": 5000, "x200": 200, "x1500": 1500, "x500": 500}
for axis, top in AXES.items():
    FORMATS[axis] = ("percent of an axis ending at %d" % top, lambda a, top=top: f"{100 * a / top:.2f}")

# Marker on a page -> how it is written, and from which measurements.
MARKERS = {
    "one-dur-4k-gbs": ("gbs2", "one-dur-4k"),
    "one-fio-mbs": ("mbs", "one-fio"),
    "one-fio-at": ("x5000", "one-fio"),
    "one-disk-pct": ("pct", "one-dur-4k", "one-fio"),
    "nats-mem-4k-felix-mmsg": ("mmsg4k", "nats-mem-4k-felix"),
    "one-dur-4k-kmsg": ("kmsg4k", "one-dur-4k"),
    "one-mem-256-gbs": ("gbs", "one-mem-256"),
    "one-mem-256-mmsg": ("mmsg", "one-mem-256"),
    "one-dur-256-gbs": ("gbs2", "one-dur-256"),
    "one-dur-256-mmsg": ("mmsg", "one-dur-256"),
    "one-mem-256-b1-gbs": ("gbs2", "one-mem-256-b1"),
    "one-mem-256-b1-kmsg": ("kmsg256", "one-mem-256-b1"),
    # The same rate on the one-broker graph's 0 to 5 GB/s axis.
    "one-mem-256-b1-wide-at": ("x5000", "one-mem-256-b1"),
    "nats-mem-4k-felix-gbs": ("gbs", "nats-mem-4k-felix"),
    "big-net-in-pct": ("whole", "big-net-in"),
    "big-net-out-pct": ("whole", "big-net-out"),
    "big-net-listed-gbs": ("listed", "big-net-listed"),
    "big-cpu-pct": ("whole", "big-cpu"),
    "three-lat-p50": ("ms", "three-lat-p50"),
    "three-lat-p99": ("ms", "three-lat-p99"),
    "three-mem-4k-gbs": ("gbs", "three-mem-4k"),
    "three-mem-4k-at": ("x6000", "three-mem-4k"),
    "three-mem-256-mmsg": ("mmsg", "three-mem-256"),
    "three-mem-256-gbs": ("gbs", "three-mem-256"),
    "three-mem-256-at": ("x2560", "three-mem-256"),
    "g-paced-times": ("floor", "g-paced-old", "g-paced-new"),
    "g-tput-ahead": ("ahead", "g-tput-new", "g-tput-old"),
    "lat-one50-at": ("x1500", "g-one50-new"),
    "lat-one99-at": ("x1500", "g-one99-new"),
    "lat-rf3-50-at": ("x1500", "g-p50-new"),
    "lat-rf3-99-at": ("x1500", "g-p99-new"),
    "lat-zone50-at": ("x1500", "three-lat-p50"),
    "lat-zone99-at": ("x1500", "three-lat-p99"),
    # The home page leads with the best result of each kind.
    "home-mem-gbs": ("gbs", "three-mem-4k"),
    "home-dur-gbs": ("gbs2", "big-dur-4k"),
    "home-rf3-mmsg": ("mmsg", "big-dur-256"),
    "home-disk-gbs": ("gbs2", "big-fio"),
}
# The clusters: the opening graph, its figures and the cluster bars.
for run in ("three", "big"):
    MARKERS[run + "-dur-4k-gbs"] = ("gbs2", run + "-dur-4k")
    MARKERS[run + "-dur-4k-kmsg"] = ("kmsg4k", run + "-dur-4k")
    MARKERS[run + "-dur-4k-at"] = ("x6000", run + "-dur-4k")
    MARKERS[run + "-mean-at"] = ("x3200", run + "-dur-4k")
    MARKERS[run + "-fio-gbs"] = ("gbs2", run + "-fio")
    MARKERS[run + "-limit-at"] = ("x3200", run + "-fio")
    MARKERS[run + "-disk-pct"] = ("pct", run + "-dur-4k", run + "-fio")
    MARKERS[run + "-low-gbs"] = ("gbs2", run + "-low")
    for t in TRIALS:
        MARKERS["%s-%s-gbs" % (run, t)] = ("gbs2", "%s-dur-4k#%s" % (run, t))
    MARKERS[run + "-dur-256-mmsg"] = ("mmsg", run + "-dur-256")
    MARKERS[run + "-dur-256-gbs"] = ("gbs2", run + "-dur-256")
    MARKERS[run + "-dur-256-at"] = ("x2560", run + "-dur-256")
# One broker, 0.8.0 beside 0.6.2.
for shape in ("one-mem-4k", "one-mem-256", "one-mem-256-b1", "one-dur-256"):
    old = shape + "-old"
    axis = "x200" if shape.endswith("-b1") else "x5000"
    for name in (shape, old):
        MARKERS[name + "-mbs"] = ("mbs", name)
        MARKERS[name + "-at"] = (axis, name)
    if shape in ("one-mem-256", "one-dur-256"):
        MARKERS[shape + "-behind"] = ("behind", shape, old)
    else:
        MARKERS[shape + "-change"] = ("change", shape, old)
# 0.6.2's durable 4 KiB runs are too far apart to average, so both are shown.
for name, source in (("one-dur-4k", "one-dur-4k"), ("one-dur-4k-old-t1", "one-dur-4k-old#t1"),
                     ("one-dur-4k-old-t2", "one-dur-4k-old#t2")):
    MARKERS[name + "-mbs"] = ("mbs", source)
    MARKERS[name + "-at"] = ("x5000", source)
MARKERS["one-dur-4k-old-t2-ahead"] = ("ahead", "one-dur-4k-old#t2", "one-dur-4k")
for t in TRIALS:
    MARKERS["one-dur-256-%s-mbs" % t] = ("mbs", "one-dur-256#" + t)
    MARKERS["nats-dur-256-nats-%s-mbs" % t] = ("mbs", "nats-dur-256-nats#" + t)
for who in ("felix", "nats"):
    MARKERS["nats-mem-256-%s-cpu" % who] = ("whole", "nats-mem-256-%s-cpu" % who)
for pair in ("nats-dur-4k", "nats-dur-256", "nats-mem-4k", "nats-mem-256"):
    for name in (pair + "-felix", pair + "-nats"):
        MARKERS[name + "-mbs"] = ("mbs", name)
        MARKERS[name + "-at"] = ("x5000", name)
    MARKERS[pair + "-x"] = ("times", pair + "-felix", pair + "-nats")
# The opening graph's lines, one path per cluster and trial.
PATHS = {}
for run in ("three", "big"):
    PATHS[run + "-area"] = ("area", run + "-trace#t1")
    for t in TRIALS:
        PATHS["%s-line-%s" % (run, t)] = ("line", "%s-trace#%s" % (run, t))
TRACE_SECONDS = 90
for key, (cell_id, metric, _, _) in GATE.items():
    how = "gk" if metric == "msg_s" else "gms" if key == "g-paced" else "gms2"
    if key != "g-onet":
        MARKERS[key + "-old"] = (how, key + "-old")
        MARKERS[key + "-new"] = (how, key + "-new")
    if cell_id.startswith("rf1-"):
        continue
    MARKERS[key + "-change"] = ("change", key + "-new", key + "-old")
    for end in ("lo", "hi"):
        MARKERS["%s-%s" % (key, end)] = ("change", "%s-%s" % (key, end), key + "-old")
    places = ["old", "new"] + ["%s-r%d" % (s, r) for s in ("old", "new") for r in range(1, GATE_ROUNDS + 1)]
    for place in places:
        MARKERS["%s-%s-at" % (key, place)] = ("at", "%s-%s" % (key, place), key + "-top")
    MARKERS[key + "-link-from"] = ("at", key + "-from", key + "-top")
    MARKERS[key + "-link-to"] = ("at", key + "-to", key + "-top")
MARKERS.update({
    "g-onet-change": ("change", "g-onet-new", "g-onet-old"),
    "g-void": ("whole", "g-void"),
    "g-results": ("whole", "g-results"),
    "home-since-times": ("floor", "g-paced-old", "g-paced-new"),
    "home-since-ahead": ("ahead", "g-tput-new", "g-tput-old"),
})
# Latency from one trial each, and from 0.6.0's published table.
for key, source in (("smoke080", "smoke080"), ("fold080", "smoke080"), ("fold062", "smoke062"),
                    ("v060-commit", "v060-commit"), ("v060-periodic", "v060-periodic"), ("v060-mem", "v060-mem")):
    for p in ("p50", "p99"):
        MARKERS["%s-%s" % (key, p)] = ("ms", "%s-%s" % (source, p))
    if key == "smoke080":
        for p in ("50", "99"):
            MARKERS["lat-smoke%s-at" % p] = ("x1500", "smoke080-p" + p)
    else:
        for p in ("50", "99"):
            MARKERS["%s-%s-at" % (key, p)] = ("x500", "%s-p%s" % (source, p))
for name in ("v060-core-4k", "v060-core-256"):
    MARKERS[name] = ("plain", name)
BUILD = "build-080"  # the commit, from build_sha of every v080 cell

SPAN = re.compile(r'<span (?:class="todo" )?data-n="([^"]+)">([^<]*)</span>')
BAR = re.compile(r'(data-bar="([^"]+)" style="--v:)([^;"]+)')
PATH = re.compile(r'(data-path="([^"]+)" d=")([^"]*)')


def where(source):
    if source in V060:
        return "0.6.0 write-up: `%s`" % source
    if source.startswith("smoke"):
        return "one: `%s`, ack latency" % SMOKE[source.split("-")[0]]
    if source in ("g-void", "g-results"):
        return "gate: every result in `verdict.json`"
    if "-trace" in source:
        return "%s: `publish_bytes` in the 4 KiB trials' broker series" % source.split("-")[0]
    if source.endswith("-low"):
        return "%s: lowest second of those traces after the first two" % source.split("-")[0]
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
    for name, (kind, source) in PATHS.items():
        lines.append("| `%s` | %s | SVG %s |" % (name, where(source), kind))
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


def path_d(kind, rates):
    """An SVG path over the opening graph: 10 units a second, 100 a GB/s."""
    points = " ".join("%s%d,%.1f" % ("L" if i else "M", i * 10, 320 - r / 10) for i, r in enumerate(rates))
    return points + (" L%d,320 L0,320 Z" % ((len(rates) - 1) * 10) if kind == "area" else "")


def trace(folder):
    """Message data the three leaders accepted in each second of a trial, MB/s,
    from their publish_bytes counters. Rates between samples are interpolated."""
    start = int(re.search(r"^start_at=(\d+)", (folder / "meta.env").read_text(), re.M)[1])
    total, found = [0.0] * (TRACE_SECONDS + 10), 0
    for path in folder.glob("*broker-*.series.tsv"):
        rows = [line.split("\t") for line in path.read_text().splitlines() if not line.startswith("#")]
        column = rows[0].index("publish_bytes")
        times = [float(r[0]) for r in rows[1:]]
        counts = [float(r[column]) for r in rows[1:]]

        def at(when):
            i = min(max(bisect.bisect_right(times, when), 1), len(times) - 1)
            share = (when - times[i - 1]) / (times[i] - times[i - 1])
            return counts[i - 1] + (counts[i] - counts[i - 1]) * share

        for second in range(len(total)):
            total[second] += (at(start + second + 1) - at(start + second)) / 1e6
        found += 1
    if found != 3:
        raise ValueError("%d of 3 brokers have a series" % found)
    acked = sum(json.loads(line[line.index("{"):])["acked_records"] * json.loads(line[line.index("{"):])["payload_bytes"]
                for p in folder.glob("*.run.txt") for line in p.read_text(errors="replace").splitlines()
                if '"acked_throughput_msg_s"' in line) / 1e6
    # The counters and the load generators must be counting the same bytes.
    if abs(sum(total) - acked) > 0.005 * acked:
        raise ValueError("brokers counted %.0f MB published and the generators %.0f MB acked" % (sum(total), acked))
    return total[:TRACE_SECONDS]


def read_traces(roots, values, problems):
    for run in roots:
        low = []
        for t in TRIALS:
            cid = "%s-%s" % (SOURCES[run + "-dur-4k"]["cell"], t)
            try:
                rates = trace(roots[run] / "cells" / cid)
            except (OSError, ValueError) as e:
                problems.append("%s: %s" % (cid, e))
                continue
            values["%s-trace#%s" % (run, t)] = rates
            low.append(min(rates[2:]))
        if len(low) == len(TRIALS):
            values[run + "-low"] = min(low)


# Figures from earlier runs that the page quotes and no results directory here
# holds: GetFelix/felix, docs-site/src/content/docs/features/v060-performance.md,
# "Unloaded latency" (ack p50 and p99, us) and the fire-and-forget rows of the
# NATS table (core NATS over Felix).
V060 = {
    "v060-commit-p50": 312, "v060-commit-p99": 393,
    "v060-periodic-p50": 180, "v060-periodic-p99": 220,
    "v060-mem-p50": 163, "v060-mem-p99": 202,
    "v060-core-4k": 1.34, "v060-core-256": 1.39,
}
# One publish in flight on one broker: a single trial of each version.
SMOKE = {"smoke080": "v080-smoke-lat-dur-p256", "smoke062": "v062-smoke-lat-dur-p256"}


def read_smoke(root, values, problems):
    for key, cid in SMOKE.items():
        found = [json.loads(line[line.index("{"):])["ack_latency_us"]
                 for path in (root / "cells" / cid).glob("*.run.txt")
                 for line in path.read_text(errors="replace").splitlines() if '"ack_latency_us"' in line]
        if len(found) != 1:
            problems.append("%s: %d latency results, not 1" % (cid, len(found)))
            continue
        values[key + "-p50"], values[key + "-p99"] = found[0]["p50"], found[0]["p99"]


def read_gate(root, problems):
    """Medians, interval and rounds of each cell the 0.7.3 comparison shows."""
    values = {}
    env = (root / "run.env").read_text()
    if not re.search(r"^baseline v0\.7\.3$", env, re.M) or "Standard_D16ls_v6 x3" not in env:
        problems.append("%s: not v0.7.3 on three 16-vCPU VMs" % root)
    head = re.search(r"^head ([0-9a-f]+)$", env, re.M)
    verdicts = {(v["cell"], v["metric"]): v for v in json.loads((root / "verdict.json").read_text())["verdicts"]}
    rows = [json.loads(line) for line in (root / "results.jsonl").read_text().splitlines()]
    # The page says 0.8.0 was nowhere slower among the results that count.
    counted = [v for v in verdicts.values() if v["status"] == "pass" and not v.get("informational")]
    values["g-results"], values["g-void"] = len(verdicts), len(verdicts) - len(counted)
    for v in counted:
        worse = v["head"] / v["baseline"]
        if (worse < 0.999) if v["metric"] == "msg_s" else (worse > 1.001):
            problems.append("gate: %s %s is worse than 0.7.3" % (v["cell"], v["metric"]))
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
    values.update(V060)
    read_smoke(roots["one"], values, problems)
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
    read_traces({run: roots[run] for run in BROKERS}, values, problems)
    for name, (how, *sources) in MARKERS.items():
        if how in AXES and values.get(sources[0], 0) > AXES[how]:
            problems.append("%s: %s is off its graph's axis" % (name, sources[0]))
    for name, (_, source) in PATHS.items():
        if max(values.get(source, [0])) > AXES["x3200"]:
            problems.append("%s is off the opening graph's axis" % name)
    # The NATS heading says Felix is ahead in all four tests.
    for test in ("dur-4k", "dur-256", "mem-4k", "mem-256"):
        felix, nats = values.get("nats-%s-felix" % test), values.get("nats-%s-nats" % test)
        if felix and nats and felix <= nats:
            problems.append("nats-%s: Felix is not ahead, as the heading says" % test)
    # The one-broker text counts two shapes faster than 0.6.2 and two slower.
    for shape, faster in (("mem-4k", True), ("mem-256-b1", True), ("mem-256", False), ("dur-256", False)):
        new, old = values.get("one-" + shape), values.get("one-%s-old" % shape)
        if new and old and (new > old) != faster:
            problems.append("one-%s is not %s than 0.6.2, as the heading says" % (shape, "faster" if faster else "slower"))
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
        on_pages |= {m[0] for m in SPAN.findall(page)} | {m[1] for m in BAR.findall(page) + PATH.findall(page)}
    known = set(MARKERS) | set(PATHS) | {BUILD}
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
        out = PATH.sub(lambda m: m[1] + path_d(PATHS[m[2]][0], values[PATHS[m[2]][1]]), out)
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
