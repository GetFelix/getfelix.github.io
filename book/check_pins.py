"""Fail if a fact a chapter states is no longer what felix's source says.

A pin ties one sentence of a chapter to one line of felix. Each chapter's pins
are in book/pins/<part>-<slug>.toml (book/pins/part8-tokens-and-rbac.toml is
for book/src/part8/tokens-and-rbac.md):

    [[pin]]
    claim = "new subscriptions drop the newest event when their queue is full"
    file = "crates/server/felix-broker/src/broker.rs"
    pattern = "const DEFAULT_SUB_QUEUE_POLICY: SubQueuePolicy = SubQueuePolicy::DropNew;"

`claim` must be a literal substring of one line of the chapter, and `pattern`
a literal substring of one line of felix-src/<file>. Pin what goes stale
without anyone noticing: defaults, limits, timeouts, counts, flag bits, file
names, error-code names. Do not pin prose.

When to run it: before a pull request that touches a chapter or its pins, and
after bumping FELIX_REF (book/check.sh and book/bump.sh both run it).

How to read its output: one line per failed pin, starting with the chapter
and line of the sentence to reread:

    book/src/part8/x.md:41: <claim> — felix-src/<file> no longer contains <pattern>

Felix changed there. Read the file, correct the sentence if the fact changed,
then update the pin's claim and pattern to match. A line saying the chapter
"no longer states" a claim means the sentence was edited and the pin was not:
update or delete the pin. The last line counts the pins checked and the
chapters with no pins file; --missing lists those chapters.

Usage: python3 book/check_pins.py [--missing]
"""

import sys
import tomllib

from common import BOOK, FELIX, SRC, pins_chapter, pins_file, rel, require_felix, summary

REF = require_felix()
problems, checked = [], 0

for pins in sorted((BOOK / "pins").glob("*.toml")):
    name = rel(pins)
    chapter = pins_chapter(pins)
    if chapter is None or not chapter.is_file():
        problems.append("%s: no chapter with this name (expected <part>-<slug>.toml for book/src/<part>/<slug>.md)" % name)
        continue
    try:
        entries = tomllib.loads(pins.read_text(encoding="utf-8")).get("pin", [])
    except tomllib.TOMLDecodeError as err:
        problems.append("%s: not valid TOML: %s" % (name, err))
        continue
    lines = chapter.read_text(encoding="utf-8").splitlines()
    for n, pin in enumerate(entries, 1):
        checked += 1
        claim, path, pattern = (pin.get(k) for k in ("claim", "file", "pattern"))
        if not all(isinstance(v, str) and v for v in (claim, path, pattern)):
            problems.append("%s: pin %d needs claim, file and pattern, each a non-empty string" % (name, n))
            continue
        at = next((i for i, line in enumerate(lines, 1) if claim in line), None)
        if at is None:
            problems.append(
                "%s:1: the chapter no longer states %r on one line (pin %d of %s)"
                % (rel(chapter), claim, n, name)
            )
        where = "%s:%d" % (rel(chapter), at or 1)
        source = FELIX / path
        if not source.is_file():
            problems.append("%s: %s — felix-src/%s no longer exists" % (where, claim, path))
        elif not any(pattern in line for line in source.read_text(encoding="utf-8", errors="replace").splitlines()):
            problems.append("%s: %s — felix-src/%s no longer contains %s" % (where, claim, path, pattern))

published, _drafts = summary()
without = [
    p for p in published
    if "/" in p and not p.endswith("/index.md") and not p.startswith("appendices/")
    and not pins_file(SRC / p).exists()
]
for p in problems:
    print(p)
if "--missing" in sys.argv[1:]:
    for p in without:
        print("no pins file: book/src/%s (%s)" % (p, rel(pins_file(SRC / p))))
print(
    "%d pins checked against felix at %s, %d problems; %d published chapters have no pins file%s."
    % (checked, REF, len(problems), len(without), "" if "--missing" in sys.argv[1:] or not without else " (--missing lists them)")
)
sys.exit(1 if problems else 0)
