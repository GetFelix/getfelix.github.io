"""Run the book's hands-on labs against a real local Felix cluster, and check
that what Felix prints still matches what each chapter shows.

A lab is a directory under book/labs/, named <chapter id>-<slug>:

    steps.sh         the commands the reader runs, in named steps marked
                     with mdBook anchors (# ANCHOR: name ... # ANCHOR_END: name)
    lab.toml         its title, chapter, the cluster it needs, and each step
    sample/<step>.txt  the output the chapter shows for that step

A chapter quotes the steps and samples with {{#include}}, so the book shows
the very commands this script runs. A felix release that renames a flag or
changes an output fails here, not in front of a reader.

When to run it: after bumping FELIX_REF, once felix-src/ is at the new tag,
and after writing or editing a lab. It is not in CI: it builds felix and
starts clusters.

How to run it, from the repo root:

    python3 book/run_labs.py              # every lab
    python3 book/run_labs.py 1.1          # one lab, by chapter id or directory
    python3 book/run_labs.py --list       # the labs, with their chapters
    python3 book/run_labs.py 1.1 --keep   # keep the cluster's data afterwards

For each lab it:

1. builds felix's broker, felix-cluster and felixctl once, with the `build`
   step of book/labs/setup.sh (a release build), and the
   lab's Rust program if it names one (book/labs/rust/);
2. makes a run directory under the labs root (below), and starts a fresh
   `felix-cluster up --nodes N` in its own process group. TMPDIR points into
   the run directory, so the cluster's data and its session file live there
   and several runs can work at once without meeting: each cluster takes free
   ports, and each run has its own felixctl config (FELIX_CLI_CONFIG);
3. runs the `context` step of book/labs/setup.sh, the setup the reader
   runs (the book quotes it), so felixctl talks to this cluster;
4. runs each step's lines from steps.sh, in order, with bash, in the run's
   work directory. A background step keeps running while the next steps run:
   a subscriber that a later step publishes to. Its `ready` pattern must
   appear before the next step starts. It is stopped when the lab ends, or
   ends by itself first (with --count);
5. checks every `expect` pattern of each step against the step's output and
   against sample/<step>.txt, so the sample in the book cannot drift either;
6. always stops the cluster (Ctrl-C to felix-cluster, then SIGKILL to its
   process group) and deletes the run directory, on success, failure, timeout
   or Ctrl-C.

The labs root is $BOOK_LABS_ROOT, or /Volumes/External/felix-book-labs if
/Volumes/External exists, or felix-book-labs in the system temp directory.
The brokers use 1 MiB segments that are not preallocated
(FELIX_DURABLE_SEGMENT_BYTES, FELIX_DURABLE_PREALLOCATE), so a lab's cluster
holds megabytes, not the 256 MiB a default segment reserves.

It prints one line per lab: OK, or MISMATCH with the step, the pattern and
the first lines of the output. The full output of each run is kept under
felix-labs/ in the system temp directory, as <lab>-<pid>.log; a mismatch
prints the path.
It exits non-zero if any lab mismatched or could not run.

The fields of lab.toml:

- title, chapter: the lab's title, and its chapter's path under book/src/.
  The chapter must include the lab's steps (check_excerpts.py checks it).
- brokers: 1 or 3, the cluster's size. Default 1.
- cluster_args: more arguments for `felix-cluster up`, such as
  ["--shards", "4", "--replication-factor", "3"]. `up` creates one durable
  stream, `orders` (--stream renames it), and a cache, `users`, in tenant
  t1, namespace ns. Placement runs only while it starts, so a stream or
  cache created later with felixctl is never placed and refuses publishes.
- env: optional, a table of FELIX_* settings for the brokers and the
  control plane, such as { FELIX_DURABLE_RETENTION_INTERVAL_SECONDS = "2" }.
  The chapter must tell the reader to set the same, in its setup step.
- Every step sees CHECKOUT, the path of the felix checkout at FELIX_REF,
  for a lab whose steps run cargo there (the reader sets it by hand).
- rust: optional, a program in book/labs/rust/src/bin/<name>.rs. It is built
  before the cluster starts, and its directory is put first on PATH.
- [[step]]: one per anchor in steps.sh, in the order they run:
  - name: the anchor's name.
  - timeout: seconds the step may run. Default 30.
  - background: true for a step that keeps running (default false).
  - ready: for a background step, a pattern its output must match before
    the next step starts.
  - expect: regular expressions that must each match the step's output
    (Python re, MULTILINE). The step must also exit 0 unless it is a
    background step the lab stopped.

It needs Python 3.11 or later, for tomllib.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from pathlib import Path

from run_breakits import check_felix, free_gib, guard_disk, target_dir, MIN_FREE_GIB

BOOK = Path(__file__).resolve().parent
REPO = BOOK.parent
FELIX = REPO / "felix-src"
LABS = BOOK / "labs"
RUST = LABS / "rust"
SETUP = LABS / "setup.sh"
LOGS = Path(tempfile.gettempdir()) / "felix-labs"
DEFAULT_TIMEOUT = 30
CLUSTER_TIMEOUT = 180
BINARIES = ["felix-broker", "felix-cluster", "felixctl"]
# Small segments, not preallocated: a lab writes kilobytes.
BROKER_ENV = {"FELIX_DURABLE_SEGMENT_BYTES": "1048576", "FELIX_DURABLE_PREALLOCATE": "false"}
ANCHOR = re.compile(r"^\s*#\s*ANCHOR:\s*(\S+)\s*$")
ANCHOR_END = re.compile(r"^\s*#\s*ANCHOR_END:\s*(\S+)\s*$")
FIRST_LINES = 12


def labs_root():
    if os.environ.get("BOOK_LABS_ROOT"):
        return Path(os.environ["BOOK_LABS_ROOT"])
    if Path("/Volumes/External").is_dir():
        return Path("/Volumes/External/felix-book-labs")
    return Path(tempfile.gettempdir()) / "felix-book-labs"


def guard_labs_disk(root):
    where = root
    while not where.exists():
        where = where.parent
    free = shutil.disk_usage(where).free / 2**30
    if free < MIN_FREE_GIB:
        raise SystemExit("only %.1f GiB free on the volume holding %s (the limit is %d GiB; "
                         "set BOOK_MIN_FREE_GIB to change it)" % (free, root, MIN_FREE_GIB))


def anchors(steps_sh):
    """{anchor name: its lines} for every anchored region of a steps.sh."""
    found, open_ = {}, {}
    for line in steps_sh.read_text(encoding="utf-8").splitlines():
        m = ANCHOR.match(line)
        if m:
            open_[m[1]] = []
            continue
        m = ANCHOR_END.match(line)
        if m:
            found[m[1]] = open_.pop(m[1], [])
            continue
        for lines in open_.values():
            lines.append(line)
    return found


def load(directory):
    lab = tomllib.loads((directory / "lab.toml").read_text(encoding="utf-8"))
    lab["dir"] = directory
    lab["id"] = directory.name.split("-", 1)[0]
    return lab


def all_labs():
    return [load(d) for d in sorted(LABS.iterdir()) if (d / "lab.toml").is_file()]


def cargo_bin_dir(manifest=None):
    """The release directory cargo writes to for felix (or for the manifest given)."""
    if manifest is None:
        return target_dir() / "release"
    out = subprocess.run(["cargo", "metadata", "--no-deps", "--format-version", "1",
                          "--manifest-path", str(manifest)],
                         capture_output=True, text=True, check=True)
    return Path(json.loads(out.stdout)["target_directory"]) / "release"


def build(command, log, cwd):
    guard_disk()
    with open(log, "a", encoding="utf-8") as out:
        out.write("$ %s\n" % " ".join(command))
        out.flush()
        return subprocess.run(command, cwd=cwd, stdout=out, stderr=subprocess.STDOUT).returncode == 0


def stop_group(proc, grace):
    """Interrupt a process group, wait up to `grace` seconds, then kill it."""
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    # Children (the brokers) share the group, so kill whatever is left of it.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


class Mismatch(Exception):
    pass


def first_lines(text):
    lines = text.strip().splitlines()
    shown = "\n    ".join(lines[:FIRST_LINES]) or "(no output)"
    more = "\n    ... %d more lines" % (len(lines) - FIRST_LINES) if len(lines) > FIRST_LINES else ""
    return "    " + shown + more


def check_patterns(lab, step, output):
    for pattern in step.get("expect", []):
        if not re.search(pattern, output, re.M):
            raise Mismatch("step %s: output does not match %r\n%s"
                           % (step["name"], pattern, first_lines(output)))
    sample = lab["dir"] / "sample" / ("%s.txt" % step["name"])
    if sample.is_file():
        text = sample.read_text(encoding="utf-8")
        for pattern in step.get("expect", []):
            if not re.search(pattern, text, re.M):
                raise Mismatch("step %s: sample/%s does not match %r"
                               % (step["name"], sample.name, pattern))


class Run:
    """One lab's cluster, run directory and background steps."""

    def __init__(self, lab, bins, rust_bins):
        self.lab = lab
        self.root = labs_root() / ("%s-%d-%s" % (lab["dir"].name, os.getpid(), uuid.uuid4().hex[:6]))
        self.tmp = self.root / "tmp"
        self.work = self.root / "work"
        self.log = log_path(lab)
        self.cluster = None
        self.noted = 0
        self.background = []
        path = [str(bins)] + ([str(rust_bins)] if rust_bins else []) + [os.environ.get("PATH", "")]
        self.env = dict(os.environ, TMPDIR=str(self.tmp), PATH=os.pathsep.join(path),
                        FELIX_CLI_CONFIG=str(self.root / "felixctl" / "config.toml"), NO_COLOR="1",
                        **BROKER_ENV)
        # The reader's felix checkout, for a lab whose steps run cargo there.
        self.env["CHECKOUT"] = str(FELIX)
        # Settings a lab gives the cluster, such as a short retention interval.
        # felix-cluster passes its environment on to the brokers it starts.
        for name, value in self.lab.get("env", {}).items():
            if not name.startswith("FELIX_"):
                raise SystemExit("%s: env may only set FELIX_* settings, not %s" % (self.lab.get("title", "a lab"), name))
            self.env[name] = str(value)
        # Connection settings from the caller's shell would override the context.
        for name in list(self.env):
            if name.startswith(("FELIX_CONTEXT", "FELIX_BROKERS", "FELIX_AUTH_", "FELIX_CONTROLPLANE_",
                                "FELIX_CA_FILE", "FELIX_NAMESPACE")):
                del self.env[name]

    def note(self, text):
        with open(self.log, "a", encoding="utf-8") as out:
            out.write(text)

    def start_cluster(self):
        guard_labs_disk(self.root)
        self.tmp.mkdir(parents=True)
        self.work.mkdir()
        out = open(self.root / "cluster.out", "w", encoding="utf-8")
        command = ["felix-cluster", "up", "--nodes", str(self.lab.get("brokers", 1)),
                   *self.lab.get("cluster_args", [])]
        self.note("$ %s   (TMPDIR=%s)\n" % (" ".join(command), self.tmp))
        started = time.monotonic()
        self.cluster = subprocess.Popen(command, cwd=self.work, env=self.env, stdout=out,
                                        stderr=subprocess.STDOUT, start_new_session=True)
        session = self.tmp / "felix-cluster.json"
        while True:
            text = (self.root / "cluster.out").read_text(encoding="utf-8", errors="replace")
            if session.is_file() and "holding the cluster" in text:
                self.noted = len(text)
                self.note(text + "\n[run_labs: cluster up in %.1fs]\n" % (time.monotonic() - started))
                return time.monotonic() - started
            if self.cluster.poll() is not None:
                raise Mismatch("the cluster exited with code %s before it was up\n%s"
                               % (self.cluster.returncode, first_lines(text)))
            if time.monotonic() - started > CLUSTER_TIMEOUT:
                raise Mismatch("the cluster was not up after %ds\n%s" % (CLUSTER_TIMEOUT, first_lines(text)))
            time.sleep(0.2)

    def shell(self, name, script, background=False):
        """Start `script` with bash in the work directory; its output goes to a file."""
        out_path = self.root / ("step-%s.out" % name)
        out = open(out_path, "w", encoding="utf-8")
        proc = subprocess.Popen(["bash", "-c", "set -eo pipefail\n" + script], cwd=self.work,
                                env=self.env, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        return proc, out_path

    def run_step(self, step, script):
        name, timeout = step["name"], step.get("timeout", DEFAULT_TIMEOUT)
        self.note("\n== step %s%s\n%s\n" % (name, " (background)" if step.get("background") else "", script))
        proc, out_path = self.shell(name, script)
        if step.get("background"):
            self.background.append((step, proc, out_path, time.monotonic()))
            ready = step.get("ready")
            deadline = time.monotonic() + timeout
            while ready:
                text = out_path.read_text(encoding="utf-8", errors="replace")
                if re.search(ready, text, re.M):
                    break
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise Mismatch("step %s: never printed its ready pattern %r\n%s"
                                   % (name, ready, first_lines(text)))
                time.sleep(0.1)
            return
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            stop_group(proc, 2)
            output = out_path.read_text(encoding="utf-8", errors="replace")
            self.note(output)
            raise Mismatch("step %s: still running after %ds\n%s" % (name, timeout, first_lines(output)))
        output = out_path.read_text(encoding="utf-8", errors="replace")
        self.note(output + "[exit %d]\n" % code)
        if code != 0:
            raise Mismatch("step %s: exited with code %d\n%s" % (name, code, first_lines(output)))
        check_patterns(self.lab, step, output)

    def finish_background(self):
        """Let each background step end by itself within its timeout, then check it."""
        while self.background:
            step, proc, out_path, started = self.background.pop(0)
            left = step.get("timeout", DEFAULT_TIMEOUT) - (time.monotonic() - started)
            try:
                proc.wait(timeout=max(left, 0.1))
            except subprocess.TimeoutExpired:
                stop_group(proc, 2)
            output = out_path.read_text(encoding="utf-8", errors="replace")
            self.note("\n== background step %s ended (exit %s)\n%s" % (step["name"], proc.returncode, output))
            check_patterns(self.lab, step, output)

    def stop_stragglers(self):
        """Stop anything a step started outside the cluster's process group.

        A lab that restarts a broker by hand (nohup ... &) leaves it in the
        step's group, which ends with the step, so the broker outlives the
        lab. Anything still holding a file in the run directory is the lab's.
        """
        for pid in processes_using(self.root):
            self.note("[run_labs: stopping process %d, which still held files in the run directory]\n" % pid)
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    break
                time.sleep(2)

    def teardown(self, keep):
        for _step, proc, _out, _started in self.background:
            stop_group(proc, 2)
        self.background = []
        if self.cluster is not None:
            stop_group(self.cluster, 20)
            out = self.root / "cluster.out"
            if out.is_file():
                text = out.read_text(encoding="utf-8", errors="replace")
                self.note("\n== the cluster's output after the lab\n" + text[self.noted:])
            if group_alive(self.cluster.pid):
                self.note("[run_labs: the cluster's process group is still alive]\n")
        if self.root.exists() and not keep:
            self.stop_stragglers()
        if self.root.exists():
            if keep:
                print("  kept %s" % self.root)
            else:
                shutil.rmtree(self.root, ignore_errors=True)


def processes_using(root):
    """PIDs of processes with a file or their working directory under `root`."""
    try:
        out = subprocess.run(["lsof", "-t", "+D", str(root)], capture_output=True, text=True, check=False)
    except FileNotFoundError:
        return []
    return sorted({int(pid) for pid in out.stdout.split() if pid.isdigit() and int(pid) != os.getpid()})


def log_path(lab):
    """The lab's log, named for this process so runs at the same time keep apart."""
    return LOGS / ("%s-%d.log" % (lab["dir"].name, os.getpid()))


def du(path):
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_blocks * 512
        except OSError:
            pass
    return total


def run_lab(lab, bins, keep):
    label = "%s %s" % (lab["dir"].name, lab["chapter"])
    log = log_path(lab)
    log.write_text("", encoding="utf-8")
    rust_bins = None
    if lab.get("rust"):
        if not build(["cargo", "build", "--release", "--manifest-path", str(RUST / "Cargo.toml"),
                      "--bin", lab["rust"]], log, RUST):
            print("%s: MISMATCH\n  the Rust program %s did not build; see %s" % (label, lab["rust"], log))
            return False
        rust_bins = cargo_bin_dir(RUST / "Cargo.toml")
    regions = anchors(lab["dir"] / "steps.sh")
    run = Run(lab, bins, rust_bins)
    start = time.monotonic()
    stats = ""
    try:
        up = run.start_cluster()
        setup = {"name": "setup", "timeout": 30}
        run.run_step(setup, "\n".join(anchors(SETUP)["context"]))
        for step in lab.get("step", []):
            if step["name"] not in regions:
                raise Mismatch("step %s: steps.sh has no anchor %r" % (step["name"], step["name"]))
            run.run_step(step, "\n".join(regions[step["name"]]))
        run.finish_background()
        used = du(run.root) / 2**20
        run.note("\n[run_labs: the run directory holds %.1f MiB]\n" % used)
        stats = " (cluster up in %.0fs; the run directory held %.1f MiB)" % (up, used)
    except Mismatch as problem:
        print("%s: MISMATCH (%.0fs)\n  %s\n  log: %s" % (label, time.monotonic() - start, problem, log))
        return False
    finally:
        run.teardown(keep)
    print("%s: OK (%.0fs)%s" % (label, time.monotonic() - start, stats))
    return True


def interrupted(*_):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("ids", nargs="*", help="labs to run, by chapter id (1.1) or directory; all if none")
    parser.add_argument("--list", action="store_true", help="list the labs and exit")
    parser.add_argument("--keep", action="store_true", help="keep each run's directory")
    args = parser.parse_args()

    labs = all_labs()
    if args.list:
        for lab in labs:
            print("%-28s %s" % (lab["dir"].name, lab["chapter"]))
        return 0
    chosen = [l for l in labs if not args.ids or l["id"] in args.ids or l["dir"].name in args.ids]
    unknown = [i for i in args.ids if not any(i in (l["id"], l["dir"].name) for l in labs)]
    if unknown:
        parser.error("no lab %s" % ", ".join(unknown))

    reason = check_felix()
    if reason:
        raise SystemExit("cannot run the labs: " + reason)
    # SIGTERM tears down as Ctrl-C does.
    signal.signal(signal.SIGTERM, interrupted)
    LOGS.mkdir(parents=True, exist_ok=True)
    build_log = LOGS / ("build-%d.log" % os.getpid())
    build_log.write_text("", encoding="utf-8")
    if not build(["bash", "-c", "\n".join(anchors(SETUP)["build"])], build_log, FELIX):
        raise SystemExit("building felix failed; see %s" % build_log)
    bins = cargo_bin_dir()
    missing = [b for b in BINARIES if not (bins / b).is_file()]
    if missing:
        raise SystemExit("the build left no %s in %s" % (", ".join(missing), bins))
    labs_root().mkdir(parents=True, exist_ok=True)
    results = [run_lab(lab, bins, args.keep) for lab in chosen]
    print("cargo builds into %s (%.1f GiB free); lab data goes to %s."
          % (target_dir(), free_gib(), labs_root()))
    bad = results.count(False)
    print("%d of %d labs OK" % (len(results) - bad, len(results)))
    return 1 if bad else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        # Each lab's teardown has already run, in its finally block.
        print("interrupted: the cluster was stopped and its run directory deleted", file=sys.stderr)
        sys.exit(130)
