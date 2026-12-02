"""Report how far felix has moved from the book, without failing.

The book describes felix at the tag in FELIX_REF. Felix keeps changing, and
the work that makes for the book is only seen at the next bump unless
someone looks sooner. This runs check_excerpts.py, check_pins.py and
check_names.py against whatever felix-src/ holds (BOOK_FELIX_ANY_REF=1, see
common.py), then affected.py from FELIX_REF to that commit, and writes one
Markdown report: how many excerpts, pins and names no longer hold, which
chapters would need a full reread, and the lines behind each number.

When to run it: .github/workflows/book-drift.yml runs it every week against
felix's default branch and puts the report in the job summary. To run it by
hand, check felix-src/ out at the commit to compare with:

    git -C felix-src fetch --depth 1 origin main && git -C felix-src checkout FETCH_HEAD
    python3 book/drift_report.py
    git -C felix-src checkout "$(cat book/FELIX_REF)"

How to read it: nothing here needs fixing now. The chapters are right for
FELIX_REF. The numbers say how much there will be to do at the next bump,
and a number that jumps in one week points at the felix change that did it.

It always exits 0 once it has run the checks; it fails only if felix-src/ is
missing. The report goes to the file named by GITHUB_STEP_SUMMARY when that
is set, and to standard output.

Usage: python3 book/drift_report.py
"""

import os
import subprocess
import sys

from common import BOOK, FELIX, REF, git

if not (FELIX / ".git").exists():
    sys.exit("felix-src/ is missing; clone felix into it first")
env = dict(os.environ, BOOK_FELIX_ANY_REF="1")
head = git("rev-parse", "HEAD")
when = git("log", "-1", "--format=%cs")


def run(*args):
    done = subprocess.run([sys.executable, str(BOOK / args[0]), *args[1:]], env=env,
                          capture_output=True, text=True, check=False)
    return done.returncode, done.stdout.strip().splitlines(), done.stderr.strip()


def block(lines, limit=150):
    more = ["... and %d more lines" % (len(lines) - limit)] if len(lines) > limit else []
    return ["", "```", *lines[:limit], *more, "```", ""]


out = ["# Book drift", "",
       "The book describes felix at `%s`. This compares it with felix at `%s` (%s)." % (REF, head[:12], when),
       "Nothing here fails a build: it is the work waiting at the next `book/bump.sh`.", ""]
table, details = ["| Check | What no longer holds |", "| --- | --- |"], []
for script, what in (("check_excerpts.py", "quoted code and felix paths"),
                     ("check_pins.py", "pinned numbers and defaults"),
                     ("check_names.py", "tests, settings, metrics, error codes, commands")):
    code, lines, err = run(script)
    if code not in (0, 1) or "Traceback" in err:
        table.append("| `%s` | could not run; see below |" % script)
        details += ["## %s could not run" % script, *block((lines + err.splitlines())[-40:])]
        continue
    # Each script prints its problems, then one summary line.
    found = [l for l in lines[:-1] if l.strip()] if code else []
    table.append("| `%s` (%s) | %s |" % (script, what, "%d lines" % len(found) if found else "nothing"))
    if found:
        details += ["<details><summary>%s: %d lines</summary>" % (script, len(found)), *block(found), "</details>", ""]
out += table + [""]

code, lines, err = run("affected.py", REF, head)
if code == 0 and lines:
    stop = next((i for i, l in enumerate(lines) if l.startswith("== CHECK THESE")), len(lines))
    fully = [l.split()[0] for l in lines[:stop] if l.startswith("book/src/")]
    out += ["## What changed under the chapters", "", lines[0], lines[1], ""]
    out += ["Chapters to reread fully (lines they quote changed):", "", *["- `%s`" % c for c in fully], ""] if fully else []
    out += ["<details><summary>The full worklist (affected.py)</summary>", *block(lines, 400), "</details>", ""]
else:
    out += ["## What changed under the chapters", "",
            "`affected.py %s %s` could not run:" % (REF, head[:12]), *block((lines + err.splitlines())[-20:])]
out += details
report = "\n".join(out) + "\n"
if os.environ.get("GITHUB_STEP_SUMMARY"):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(report)
print(report)
