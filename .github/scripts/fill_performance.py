"""Fill in the measured figures of static/performance.html and static/index.html.

Every figure from the 0.8.0 measurement run is a span with a data-n id, and
every bar an element with a data-bar id. MARKERS below says which cell of the
run each one comes from.

    fill_performance.py --table                     the mapping, as Markdown
    fill_performance.py <one-broker> <three-brokers>          write the figures
    fill_performance.py --check <one-broker> <three-brokers>  fail if any differs

The two arguments are the results directories of the benchmark harness
(scripts/perf/cloud in GetFelix/felix), <session>-final-results and
<session>-rf3-results. Run summarize.py on each first: it writes the cells.csv
read here.

A Felix rate counts message data only: acked messages a second, summed over the
load generators' result lines, times the message size. The harness's MB/s
columns for Felix include headers. A figure is the mean of trials t1 and t2
unless its id names one, and nothing is written unless both trials are valid.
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
SOURCES["three-lat-p50"] = cell("three", "v080-rf3-lat-dur-p256", "lat_p50_us", None)
SOURCES["three-lat-p99"] = cell("three", "v080-rf3-lat-dur-p256", "lat_p99_us", None)

# fio's 256 KiB writes with an fdatasync after each. The disk's limit is the
# best of 1, 4 and 8 jobs; the figure is the mean over the brokers.
FIO_FILES = "system/felixperf-broker-*.fio.txt"
FIO_KEY = r"fio\.seq256k-j[148]\.mb_s"
FIO = {"one-fio": ("one", 1), "three-fio": ("three", 3)}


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
    "pct": ("first / second, percent", lambda a, b: f"{100 * a / b:.0f}"),
    "bar": ("percent of the largest of them", lambda a, *rest: f"{100 * a / max(a, *rest):.1f}"),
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
    "one-fio-gbs": ("gbs2", "one-fio"),
    "one-disk-pct": ("pct", "one-dur-4k", "one-fio"),
    "one-disk-bar": ("meter", "one-dur-4k", "one-fio"),
    "three-dur-4k-gbs": ("gbs2", "three-dur-4k"),
    "three-dur-4k-mbs": ("mbs", "three-dur-4k"),
    "three-fio-mbs": ("mbs", "three-fio"),
    "three-fio-gbs": ("gbs2", "three-fio"),
    "three-disk-pct": ("pct", "three-dur-4k", "three-fio"),
    "three-disk-bar": ("meter", "three-dur-4k", "three-fio"),
    "three-dur-256-mmsg": ("mmsg", "three-dur-256"),
    "three-dur-256-gbs": ("gbs2", "three-dur-256"),
    "three-mem-4k-gbs": ("gbs", "three-mem-4k"),
    "three-mem-256-mmsg": ("mmsg", "three-mem-256"),
    "three-mem-256-gbs": ("gbs", "three-mem-256"),
    "three-lat-p50": ("ms", "three-lat-p50"),
    "three-lat-p99": ("ms", "three-lat-p99"),
    "nats-mem-4k-felix-gbs": ("gbs", "nats-mem-4k-felix"),
    # The in-memory 4 KiB headline is the run the Felix film quotes, on both pages.
    "home-mem-gbs": ("gbs", "nats-mem-4k-felix"),
    "home-dur-gbs": ("gbs2", "one-dur-4k"),
    "home-rf3-mmsg": ("mmsg", "three-dur-256"),
    "home-disk-gbs": ("gbs2", "one-fio"),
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
BUILD = "build-080"  # the commit, from build_sha of every v080 cell

SPAN = re.compile(r'<span (?:class="todo" )?data-n="([^"]+)">([^<]*)</span>')
BAR = re.compile(r'(data-bar="([^"]+)" style="--v:)([^;"]+)')


def where(source):
    source, _, trial = source.partition("#")
    trials = " " + trial if trial else ""
    if source in FIO:
        return "%s: `%s`, best of j1, j4, j8" % (FIO[source][0], FIO_FILES)
    s = SOURCES[source]
    what = "acked msg/s x message size" if s["column"] == ACKED else "`%s`" % s["column"]
    return "%s: `%s`%s, %s" % (s["run"], s["cell"], trials, what)


def table():
    lines = ["| Marker | Session and cell, measure | Written as |", "|---|---|---|",
             "| `%s` | one and three: every `v080` cell, `build_sha` | commit |" % BUILD]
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
                found.append(result["acked_throughput_msg_s"] * result["payload_bytes"] / 1e6)
    if len(found) != GENERATORS:
        raise ValueError("%d of %d generators have a result" % (len(found), GENERATORS))
    return sum(found)


def read_values(roots):
    """Every measured value, or exit with all the reasons there are none."""
    problems, notes, values, builds = [], [], {}, set()
    rows = {}
    for run, root in roots.items():
        path = root / "cells.csv"
        if not path.exists():
            sys.exit("%s is missing; run summarize.py on %s first" % (path, root))
        with open(path, newline="") as f:
            rows[run] = {r["cell"]: r for r in csv.DictReader(f)}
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
    if len(args) != 2 or args[0].startswith("-"):
        sys.exit(__doc__)
    values, build = read_values(dict(zip(("one", "three"), map(Path, args))))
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
