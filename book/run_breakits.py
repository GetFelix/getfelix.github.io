"""Run the book's "Try breaking it" exercises against felix and check each
chapter's prediction still holds.

Each exercise asks the reader to break felix on purpose and watch tests fail.
The breakage is stored as a patch in book/breakits/, and breakits.toml says
what the chapter predicts. A felix release can move code, rename tests or
change a message. Any of those turns an exercise into a false promise.

When to run it: after bumping FELIX_REF, once felix-src/ is checked out at
the new tag. Run it again after editing an exercise or its patch.

How to run it, from the repo root:

    python3 book/run_breakits.py          # every exercise
    python3 book/run_breakits.py 2.5      # one exercise, by its id
    python3 book/run_breakits.py --list   # the ids, with their chapters

For each exercise it checks that felix-src/ is clean and at FELIX_REF. It
applies the patch, builds, then runs the chapter's command with a timeout.
It always reverts felix-src/ afterwards, whatever happened. It then compares
the failing tests and the output with the prediction.

It prints one line per exercise: OK, or MISMATCH with expected and actual.
It exits non-zero if any exercise mismatched or could not run. The full
output of each run is kept in a log file, whose path a mismatch prints.

A patch that no longer applies means the code it changes has moved. Redo
the change by hand as the chapter describes it. Then save the result with
`git -C felix-src diff > book/breakits/<name>.patch` and revert felix-src/.

The fields of an entry in breakits.toml:

- id, chapter, patch: the exercise's number, its chapter file under
  book/src/, and its patch file under book/breakits/.
- build: an optional command that compiles first, without the timeout.
  This keeps compile time out of the timeout, so a hang is a real hang.
- command: the command the chapter runs, inside felix-src/.
- timeout: seconds the command may run. The default is 600.
- expect: "fail" for a command that must exit non-zero, or "hang" for one
  that must still be running when the timeout ends.
- failing: tests that must fail. A name matches a full cargo path that
  ends with it.
- fail_count: how many tests must fail, when the chapter states a number.
- contains: text that must appear in the output.
- matches: regular expressions that must match the output.

The top-level ignore list names tests that fail on some machines with no
patch applied. They are left out of the failing set before comparing.

It needs Python 3.11 or later, for tomllib.
"""

import argparse
import json
import os
import shutil
import re
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

BOOK = Path(__file__).resolve().parent
REPO = BOOK.parent
FELIX = REPO / "felix-src"
BREAKITS = BOOK / "breakits"
REF = (BOOK / "FELIX_REF").read_text(encoding="utf-8").strip()
LOGS = Path(tempfile.gettempdir()) / "felix-breakits"
DEFAULT_TIMEOUT = 600
# Stop when the volume cargo builds into has less than this much free.
MIN_FREE_GIB = int(os.environ.get("BOOK_MIN_FREE_GIB", "20"))

FAILED_LINE = re.compile(r"^test (\S+) \.\.\. FAILED", re.M)


def git(*args, check=True):
    return subprocess.run(
        ["git", "-C", str(FELIX), *args], capture_output=True, text=True, check=check
    )


def check_felix():
    """Return a reason felix-src/ is not usable, or None."""
    if not (FELIX / ".git").exists():
        return "felix-src/ is missing; clone felix at %s first" % REF
    want = git("rev-parse", REF + "^{commit}", check=False)
    if want.returncode != 0:
        return "felix-src/ has no %s (FELIX_REF); fetch that tag first" % REF
    head = git("rev-parse", "HEAD").stdout.strip()
    if head != want.stdout.strip():
        return "felix-src/ is at %s, not %s (FELIX_REF)" % (head[:12], REF)
    dirty = git("status", "--short").stdout.strip()
    if dirty:
        return "felix-src/ has local changes:\n" + dirty
    return None


def revert(patch):
    """Undo the patch, and anything the run rewrote, such as Cargo.lock."""
    git("apply", "-R", str(patch), check=False)
    if git("status", "--short").stdout.strip():
        git("checkout", "--", ".")
    left = git("status", "--short").stdout.strip()
    if left:
        raise SystemExit("felix-src/ is still dirty after reverting:\n" + left)


_TARGET = None


def target_dir():
    """Where cargo writes felix's build output (it may be outside felix-src/)."""
    global _TARGET
    if _TARGET is None:
        out = subprocess.run(
            ["cargo", "metadata", "--no-deps", "--format-version", "1"],
            cwd=FELIX, capture_output=True, text=True, check=False,
        )
        try:
            _TARGET = Path(json.loads(out.stdout)["target_directory"])
        except (ValueError, KeyError):
            _TARGET = FELIX / "target"
    return _TARGET


def free_gib():
    """Free space on the volume cargo builds into, in GiB."""
    where = target_dir()
    while not where.exists():
        where = where.parent
    return shutil.disk_usage(where).free / 2**30


def guard_disk():
    """Stop before a build if the build volume is nearly full.

    Each exercise recompiles a patched felix, and cargo's build directory
    only grows. Running out of disk in the middle of a build is worse than
    stopping early, so every command checks first.
    """
    free = free_gib()
    if free < MIN_FREE_GIB:
        raise SystemExit(
            "only %.1f GiB free on the volume holding %s (the limit is %d GiB; "
            "set BOOK_MIN_FREE_GIB to change it). Free space, or run `cargo clean` "
            "in felix-src/, then run this again." % (free, target_dir(), MIN_FREE_GIB)
        )


def run(command, log, timeout):
    """Run `command` in felix-src/, appending to `log`. Return (exit code, timed out)."""
    guard_disk()
    with open(log, "a", encoding="utf-8") as out:
        out.write("$ %s\n" % command)
        out.flush()
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=FELIX,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            return proc.wait(timeout=timeout), False
        except subprocess.TimeoutExpired:
            # Cargo runs the tests in a child process, so kill the whole group.
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            out.write("\n[run_breakits: killed after %d seconds]\n" % timeout)
            return None, True
        except BaseException:
            # On Ctrl-C, stop the tests before the caller reverts the patch.
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise


def failing_tests(output):
    """Failing test names, from "test X ... FAILED" lines and the "failures:" list."""
    names = set(FAILED_LINE.findall(output))
    lines = output.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == "failures:"]
    if starts:
        # The last "failures:" block is the plain list of names.
        for line in lines[starts[-1] + 1 :]:
            if not line.strip():
                if names:
                    break
                continue
            if not line.startswith("    "):
                break
            names.add(line.strip())
    return names


def named(full, short):
    return full == short or full.endswith("::" + short)


def judge(entry, code, timed_out, output, ignore):
    """Return a list of differences from the prediction; empty means OK."""
    problems = []
    actual = sorted(
        t for t in failing_tests(output) if not any(named(t, i) for i in ignore)
    )
    if entry["expect"] == "hang":
        if not timed_out:
            problems.append("expected a hang, but it exited with code %s" % code)
    else:
        if timed_out:
            problems.append("expected a failure, but it was still running at the timeout")
        elif code == 0:
            problems.append("expected a failure, but it exited with code 0")
    for want in entry.get("failing", []):
        if not any(named(t, want) for t in actual):
            problems.append("expected %s to fail" % want)
    count = entry.get("fail_count")
    if count is not None and len(actual) != count:
        problems.append("expected %d failing tests, got %d" % (count, len(actual)))
    for text in entry.get("contains", []):
        if text not in output:
            problems.append("expected output containing %r" % text)
    for pattern in entry.get("matches", []):
        if not re.search(pattern, output):
            problems.append("expected output matching %r" % pattern)
    return problems, actual


def exercise(entry, ignore):
    """Run one exercise. Return True if it matched its prediction."""
    ident = entry["id"]
    label = "%s %s" % (ident, entry["chapter"])
    reason = check_felix()
    if reason:
        print("%s: MISMATCH\n  cannot run: %s" % (label, reason))
        return False
    patch = BREAKITS / entry["patch"]
    log = LOGS / ("%s.log" % ident)
    log.write_text("", encoding="utf-8")
    applied = git("apply", str(patch), check=False)
    if applied.returncode != 0:
        print("%s: MISMATCH\n  the patch no longer applies:\n  %s"
              % (label, applied.stderr.strip().replace("\n", "\n  ")))
        return False
    start = time.monotonic()
    try:
        if entry.get("build"):
            code, _ = run(entry["build"], log, None)
            if code != 0:
                print("%s: MISMATCH\n  the build failed; see %s" % (label, log))
                return False
        code, timed_out = run(entry["command"], log, entry.get("timeout", DEFAULT_TIMEOUT))
    finally:
        revert(patch)
    output = log.read_text(encoding="utf-8", errors="replace")
    problems, actual = judge(entry, code, timed_out, output, ignore)
    took = time.monotonic() - start
    if not problems:
        print("%s: OK (%.0fs)" % (label, took))
        return True
    print("%s: MISMATCH (%.0fs)" % (label, took))
    for problem in problems:
        print("  " + problem)
    print("  actual failing tests (%d): %s" % (len(actual), ", ".join(actual) or "none"))
    print("  log: %s" % log)
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("ids", nargs="*", help="exercise ids to run, such as 2.5; all if none")
    parser.add_argument("--list", action="store_true", help="list the exercises and exit")
    args = parser.parse_args()

    manifest = tomllib.loads((BREAKITS / "breakits.toml").read_text(encoding="utf-8"))
    entries = manifest["breakit"]
    ignore = manifest.get("ignore", [])
    if args.list:
        for entry in entries:
            print("%s  %s" % (entry["id"], entry["chapter"]))
        return 0
    known = {entry["id"] for entry in entries}
    unknown = [i for i in args.ids if i not in known]
    if unknown:
        parser.error("no exercise with id %s" % ", ".join(unknown))
    chosen = [e for e in entries if not args.ids or e["id"] in args.ids]

    LOGS.mkdir(parents=True, exist_ok=True)
    free_before = free_gib()
    results = [exercise(entry, ignore) for entry in chosen]
    print("cargo's build directory is %s; the run used %.1f GiB of that volume, and %.1f GiB is free."
          % (target_dir(), max(0.0, free_before - free_gib()), free_gib()))
    bad = results.count(False)
    print("%d of %d exercises OK" % (len(results) - bad, len(results)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
