"""Fill in the measured figures of static/performance.html.

Every figure from the 0.8.0 measurement run is a span with a data-n id, and
every bar an element with a data-bar id. Until it is filled it reads TODO-08.
MARKERS below says which cell and column of the run each one comes from.

    fill_performance.py --table                     the mapping, as Markdown
    fill_performance.py <one-broker> <three-brokers>          write the figures
    fill_performance.py --check <one-broker> <three-brokers>  fail if any differs

The two arguments are the results directories of the benchmark harness
(scripts/perf/cloud in GetFelix/felix), <session>-final-results and
<session>-rf3-results. Run summarize.py on each first: it writes the cells.csv
read here. A figure is the mean of trials t1 and t2, and nothing is written
unless both trials of every cell are valid.
"""

import csv
import re
import sys
from pathlib import Path

PAGE = Path(__file__).resolve().parents[2] / "static" / "performance.html"
TODO = "TODO-08"
BASELINE_BUILD = "cf8c400e34c4"  # v0.6.2
TRIALS = ("t1", "t2")

# Payload the brokers took in, once however many copies are kept.
ACCEPTED = "ss_publish_mb_s"
# Records stored times the payload: how NATS and Felix logs are compared.
STORED = "ss_payload_mb_s"


def cell(run, name, column, client):
    return {"run": run, "cell": name, "column": column, "client": client}


# The measured rates and latencies: cell name without its -t1 or -t2.
SOURCES = {
    "one-mem-4k": cell("one", "v080-m-mem-p4096-b64-ack-spread", ACCEPTED, "cluster"),
    "one-mem-4k-old": cell("one", "v062-m-mem-p4096-b64-ack-spread", ACCEPTED, "plain"),
    "one-mem-256": cell("one", "v080-m-mem-p256-b64-ack-spread", ACCEPTED, "cluster"),
    "one-mem-256-old": cell("one", "v062-m-mem-p256-b64-ack-spread", ACCEPTED, "plain"),
    "one-mem-256-b1": cell("one", "v080-m-mem-p256-b1-ack-spread", ACCEPTED, "cluster"),
    "one-mem-256-b1-old": cell("one", "v062-m-mem-p256-b1-ack-spread", ACCEPTED, "plain"),
    "one-dur-4k": cell("one", "v080-m-dur-p4096-b64-ack-spread", ACCEPTED, "cluster"),
    "one-dur-4k-old": cell("one", "v062-m-dur-p4096-b64-ack-spread", ACCEPTED, "plain"),
    "one-dur-256": cell("one", "v080-m-dur-p256-b64-ack-spread", ACCEPTED, "cluster"),
    "one-dur-256-old": cell("one", "v062-m-dur-p256-b64-ack-spread", ACCEPTED, "plain"),
    "nats-dur-4k-felix": cell("one", "ab-felix-v080-dur-a64-p4096-k48", STORED, "cluster"),
    "nats-dur-4k-nats": cell("one", "ab-nats-dur-a64-p4096-s48", STORED, None),
    "nats-dur-256-felix": cell("one", "ab-felix-v080-dur-a64-p256-k48", STORED, "cluster"),
    "nats-dur-256-nats": cell("one", "ab-nats-dur-a64-p256-s48", STORED, None),
    # An in-memory Felix stream has no log, so its rate is what was accepted.
    "nats-mem-4k-felix": cell("one", "ab-felix-v080-inmem-b64-p4096-k48", ACCEPTED, "cluster"),
    "nats-mem-4k-nats": cell("one", "ab-nats-inmem-b64-p4096-s48", STORED, None),
    "nats-mem-256-felix": cell("one", "ab-felix-v080-inmem-b64-p256-k48", ACCEPTED, "cluster"),
    "nats-mem-256-nats": cell("one", "ab-nats-inmem-b64-p256-s48", STORED, None),
    "three-dur-4k": cell("three", "v080-rf3-q-dur-p4096-b64-ack", ACCEPTED, "cluster"),
    "three-dur-4k-old": cell("three", "v062-rf3-q-dur-p4096-b64-ack", ACCEPTED, "cluster"),
    "three-append": cell("three", "v080-rf3-q-dur-p4096-b64-ack", "ss_append_mb_s", "cluster"),
    "three-dur-256": cell("three", "v080-rf3-q-dur-p256-b64-ack", ACCEPTED, "cluster"),
    "three-dur-256-old": cell("three", "v062-rf3-q-dur-p256-b64-ack", ACCEPTED, "cluster"),
    "three-mem-4k": cell("three", "v080-rf3-q-mem-p4096-b64-ack", ACCEPTED, "cluster"),
    "three-mem-4k-old": cell("three", "v062-rf3-q-mem-p4096-b64-ack", ACCEPTED, "cluster"),
    "three-mem-256": cell("three", "v080-rf3-q-mem-p256-b64-ack", ACCEPTED, "cluster"),
    "three-mem-256-old": cell("three", "v062-rf3-q-mem-p256-b64-ack", ACCEPTED, "cluster"),
    "three-lat-p50": cell("three", "v080-rf3-lat-dur-p256", "lat_p50_us", None),
    "three-lat-p99": cell("three", "v080-rf3-lat-dur-p256", "lat_p99_us", None),
    "three-lat-old-p50": cell("three", "v062-rf3-lat-dur-p256", "lat_p50_us", None),
    "three-lat-old-p99": cell("three", "v062-rf3-lat-dur-p256", "lat_p99_us", None),
}
# fio's 256 KiB writes with an fdatasync after each: the mean over the brokers.
FIO_FILES = "system/felixperf-broker-*.fio.txt"
FIO_KEY = "fio.seq256k-j1.mb_s"
FIO = {"one-fio": ("one", 1), "three-fio": ("three", 3)}



def signed(pct):
    return "0%" if round(pct) == 0 else f"{pct:+.0f}%".replace("-", "\u2212")


# How a value is written. The first argument is always a SOURCES or FIO id.
FORMATS = {
    "mbs": ("MB/s", lambda a: f"{a:,.0f}"),
    "gbs": ("MB/s / 1000", lambda a: f"{a / 1000:.1f}"),
    "mmsg256": ("MB/s / 256 B, millions a second", lambda a: f"{a / 256:.2f}"),
    "mmsg4k": ("MB/s / 4096 B, millions a second", lambda a: f"{a / 4096:.2f}"),
    "kmsg256": ("MB/s / 256 B, thousands a second", lambda a: f"{a / 256 * 1000:,.0f}"),
    "third": ("cluster total / 3 brokers", lambda a: f"{a / 3:,.0f}"),
    "ms": ("us / 1000", lambda a: f"{a / 1000:.2f}"),
    "times": ("first / second", lambda a, b: f"{a / b:.1f}" if a / b >= 10 else f"{a / b:.2f}"),
    "change": ("first against second", lambda a, b: signed(100 * (a / b - 1))),
    "pct": ("first / second, percent", lambda a, b: f"{100 * a / b:.0f}"),
    "pct3": ("first / 3 brokers / second, percent", lambda a, b: f"{100 * a / 3 / b:.0f}"),
    "bar": ("percent of the larger of the two", lambda a, b: f"{100 * a / max(a, b):.1f}"),
    "meter": ("first / second, percent, 100 at most", lambda a, b: f"{min(100, 100 * a / b):.1f}"),
    "meter3": ("first / 3 brokers / second, percent, 100 at most", lambda a, b: f"{min(100, 100 * a / 3 / b):.1f}"),
}

# Marker on the page -> how it is written, and from which measurements.
MARKERS = {
    "one-mem-4k-gbs": ("gbs", "one-mem-4k"),
    "one-mem-4k-mmsg": ("mmsg4k", "one-mem-4k"),
    "one-mem-256-mmsg": ("mmsg256", "one-mem-256"),
    "one-mem-256-gbs": ("gbs", "one-mem-256"),
    "one-mem-256-b1-kmsg": ("kmsg256", "one-mem-256-b1"),
    "one-batching-x": ("times", "one-mem-256", "one-mem-256-b1"),
    "one-dur-4k-gbs": ("gbs", "one-dur-4k"),
    "one-fio-mbs": ("mbs", "one-fio"),
    "one-disk-pct": ("pct", "one-dur-4k", "one-fio"),
    "one-disk-bar": ("meter", "one-dur-4k", "one-fio"),
    "three-append-mbs": ("third", "three-append"),
    "three-fio-mbs": ("mbs", "three-fio"),
    "three-disk-pct": ("pct3", "three-append", "three-fio"),
    "three-disk-bar": ("meter3", "three-append", "three-fio"),
    "three-dur-256-mmsg": ("mmsg256", "three-dur-256"),
    "three-mem-4k-gbs": ("gbs", "three-mem-4k"),
    "three-mem-256-mmsg": ("mmsg256", "three-mem-256"),
    "three-mem-256-gbs": ("gbs", "three-mem-256"),
}
for shape in ("one-mem-4k", "one-mem-256", "one-mem-256-b1", "one-dur-4k", "one-dur-256",
              "three-dur-4k", "three-dur-256", "three-mem-4k", "three-mem-256"):
    old = shape + "-old"
    MARKERS[shape + "-mbs"] = ("mbs", shape)
    MARKERS[old + "-mbs"] = ("mbs", old)
    MARKERS[shape + "-bar"] = ("bar", shape, old)
    MARKERS[old + "-bar"] = ("bar", old, shape)
    if shape.startswith("one-"):  # on three brokers the clients differ too much for a ratio
        MARKERS[shape + "-change"] = ("change", shape, old)
for pair in ("nats-dur-4k", "nats-dur-256", "nats-mem-4k", "nats-mem-256"):
    felix, nats = pair + "-felix", pair + "-nats"
    MARKERS[felix + "-mbs"] = ("mbs", felix)
    MARKERS[nats + "-mbs"] = ("mbs", nats)
    MARKERS[felix + "-bar"] = ("bar", felix, nats)
    MARKERS[nats + "-bar"] = ("bar", nats, felix)
    MARKERS[pair + "-x"] = ("times", felix, nats)
for lat in ("three-lat-p50", "three-lat-p99", "three-lat-old-p50", "three-lat-old-p99"):
    MARKERS[lat] = ("ms", lat)
BUILD = "build-080"  # the commit, from build_sha of every v080 cell

SPAN = re.compile(r'<span (?:class="todo" )?data-n="([^"]+)">([^<]*)</span>')
BAR = re.compile(r'(data-bar="([^"]+)" style="--v:)([^;"]+)')


def where(source):
    if source in FIO:
        return "%s: `%s` `%s`" % (FIO[source][0], FIO_FILES, FIO_KEY)
    s = SOURCES[source]
    return "%s: `%s` `%s`" % (s["run"], s["cell"], s["column"])


def table():
    lines = ["| Marker | Session and cell (trials t1, t2), column | Written as |", "|---|---|---|",
             "| `%s` | one and three: every `v080` cell, `build_sha` | commit |" % BUILD]
    for name, (how, *sources) in MARKERS.items():
        lines.append("| `%s` | %s | %s |" % (name, "; ".join(where(s) for s in sources), FORMATS[how][0]))
    return "\n".join(lines)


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
                trials.append(float(r[s["column"]]))
            except ValueError:
                problems.append("%s: no %s" % (cid, s["column"]))
            if s["client"] and r["client_mode"] != s["client"]:
                problems.append("%s: ran the %s client, and the page says %s" % (cid, r["client_mode"] or "unknown", s["client"]))
            if "v062" in cid and r["build_sha"] != BASELINE_BUILD:
                problems.append("%s: build %s is not v0.6.2 (%s)" % (cid, r["build_sha"], BASELINE_BUILD))
            if "v080" in cid:
                builds.add(r["build_sha"])
            if s["column"] == STORED and r["append_counter"]:
                notes.append("%s: this build counts no appends, so its rate is what was accepted; say so beside the pair" % cid)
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
            found += [float(v) for v in re.findall(r"^%s=([0-9.]+)" % re.escape(FIO_KEY), path.read_text(), re.M)][-1:]
        if len(found) != brokers:
            problems.append("%s: %d of %d brokers have %s" % (roots[run], len(found), brokers, FIO_KEY))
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
    page = PAGE.read_text(encoding="utf-8")
    on_page = {m[0] for m in SPAN.findall(page)} | {m[1] for m in BAR.findall(page)}
    known = set(MARKERS) | {BUILD}
    if on_page != known:
        sys.exit("only on the page: %s; only in this script: %s" % (sorted(on_page - known), sorted(known - on_page)))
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
    out = SPAN.sub(lambda m: '<span data-n="%s">%s</span>' % (m[1], figures[m[1]]), page)
    out = BAR.sub(lambda m: m[1] + figures[m[2]], out)
    if TODO in out:
        sys.exit("%s is left outside a marker" % TODO)
    if check:
        if out != page:
            sys.exit("the page does not match the results")
        print("every figure matches the results")
        return
    PAGE.write_text(out, encoding="utf-8")
    print("%d figures written to %s" % (len(figures), PAGE))


if __name__ == "__main__":
    main()
