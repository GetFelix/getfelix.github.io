"""Fail if a chapter quotes or names felix source that is not there at the tag
in FELIX_REF. It reads felix from felix-src/ at the repo root, checked out at
that tag (the CI clone, or the one in the README's "Book" section).

For every Markdown file under book/src/, and for book/chapter-template.md:

- Each {{#include}} of felix-src must use a line range, path:start:end, and
  sit in a fence directly under an <!-- expect: TEXT --> comment, which sits
  directly under an <!-- expect-end: TEXT --> comment. The file must exist, the
  range must be inside it, line `start` must contain the expect text and line
  `end` the expect-end text. A range that moved at either end when FELIX_REF
  was bumped fails here instead of quoting the wrong lines. A Rust excerpt
  must also be a complete piece of code: every brace, bracket and
  parenthesis it opens is closed, and it does not start inside a block. The fence must be followed by a "Listing: ..." caption line,
  which felix_book.py numbers.
- An {{#include}} from book/labs/ (a lab's commands and samples, see
  book/labs/README.md) needs no expect comment and no caption. A script is
  included by anchor, steps.sh:NAME, and the anchor must exist in it; a
  sample is included whole. Each lab.toml must name a chapter that includes
  its steps.sh, and each of its steps must have an anchor in steps.sh.
- Each felix path written in backticks (`crates/...`, `services/...`,
  `docs/...`, `docs-site/...`, `scripts/...`) must exist. `*` globs are
  allowed; a path containing "..." is a placeholder and is skipped.
- Each link into github.com/GetFelix/felix/blob|tree/ must use {{felix_ref}}
  rather than a typed-in tag or branch, and the path it names must exist.

Usage: python3 book/check_excerpts.py

Set BOOK_FELIX_ANY_REF=1 to check against whatever felix-src/ holds rather
than insisting on the tag (the weekly drift job does; see common.py).
"""

import re
import sys

from common import BOOK, FELIX, REPO, require_felix

INCLUDE = re.compile(r"\{\{#(?:include|rustdoc_include)\s+([^}\s]+)\s*\}\}")
EXPECT = re.compile(r"^\s*<!--\s*expect:\s*(.*?)\s*-->\s*$")
EXPECT_END = re.compile(r"^\s*<!--\s*expect-end:\s*(.*?)\s*-->\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
PROSE_PATH = re.compile(r"`((?:crates|services|docs|docs-site|scripts)/[^`\s]*)`")
SOURCE_LINK = re.compile(r"https://github\.com/GetFelix/felix/(?:blob|tree)/([^/\s)]+)(/[^\s)#?]*)?")

# The tag in FELIX_REF, or with BOOK_FELIX_ANY_REF=1 whatever is checked out.
REF = require_felix()


def felix_path_exists(path):
    path = re.sub(r":\d+(?::\d+|-\d+)?$", "", path).rstrip("/")
    if "*" in path:
        return any(FELIX.glob(path))
    return (FELIX / path).exists()


def excerpt_shape(quoted):
    """Why a Rust excerpt is not a complete piece of code, or None if it is.

    An excerpt must close every brace, bracket and parenthesis it opens, and
    close none it did not open, and must not start deeper than it goes later:
    otherwise it starts inside a block or stops partway through one.
    """
    depth = {"{": 0, "(": 0, "[": 0}
    closers = {"}": "{", ")": "(", "]": "["}
    for line in quoted:
        code = re.sub(r'"(?:\\.|[^"\\])*"', '""', line)
        code = re.sub(r"'(?:\\.|[^'\\])'", "''", code)
        code = code.split("//", 1)[0]
        for ch in code:
            if ch in depth:
                depth[ch] += 1
            elif ch in closers:
                depth[closers[ch]] -= 1
                if depth[closers[ch]] < 0:
                    return "closes a %r it did not open" % ch
    for opener, n in depth.items():
        if n:
            return "leaves %d %r unclosed" % (n, opener)
    indents = [len(l) - len(l.lstrip()) for l in quoted if l.strip()]
    if indents and indents[0] > min(indents):
        return "starts deeper than a later line, inside a block"
    return None


LABS = BOOK / "labs"
LAB_ANCHOR = re.compile(r"^\s*#\s*ANCHOR(?:_END)?:\s*(\S+)\s*$", re.M)
# Lab directory -> the chapters that include its steps.sh.
lab_includes = {}


def lab_include(where, resolved, spec):
    """Problems with an include from book/labs/: a lab's steps by anchor, or a whole sample."""
    lab = resolved.relative_to(LABS).parts[0]
    if resolved.name == "steps.sh" or resolved.suffix == ".sh":
        if not spec or spec.isdigit() or ":" in spec:
            return ["%s: include of %s needs an anchor name (steps.sh:NAME)" % (where, resolved.name)]
        names = LAB_ANCHOR.findall(resolved.read_text(encoding="utf-8"))
        if names.count(spec) != 2:
            return ["%s: %s has no anchor %r (# ANCHOR: %s ... # ANCHOR_END: %s)"
                    % (where, resolved.relative_to(REPO).as_posix(), spec, spec, spec)]
        if resolved.name == "steps.sh":
            lab_includes.setdefault(lab, set()).add(where.split(":")[0])
    elif spec:
        return ["%s: include of %s takes the whole file, not %r" % (where, resolved.name, spec)]
    return []


def check_labs():
    """Each lab.toml names a chapter that includes its steps, and each step has an anchor."""
    found = []
    for toml in sorted(LABS.glob("*/lab.toml")):
        lab = toml.parent.name
        name = toml.relative_to(REPO).as_posix()
        text = toml.read_text(encoding="utf-8")
        chapter = re.search(r'^chapter\s*=\s*"([^"]+)"', text, re.M)
        if not chapter:
            found.append("%s: names no chapter" % name)
            continue
        md = "book/src/" + chapter[1]
        if not (REPO / md).is_file():
            found.append("%s: names chapter %s, which does not exist" % (name, chapter[1]))
        elif md not in lab_includes.get(lab, set()):
            found.append("%s: names chapter %s, which includes none of its steps.sh" % (name, chapter[1]))
        steps = toml.parent / "steps.sh"
        anchors = LAB_ANCHOR.findall(steps.read_text(encoding="utf-8")) if steps.is_file() else []
        for step in re.findall(r'^name\s*=\s*"([^"]+)"', text, re.M):
            if anchors.count(step) != 2:
                found.append("%s: step %r has no anchor in %s/steps.sh" % (name, step, lab))
    for lab, chapters in sorted(lab_includes.items()):
        if not (LABS / lab / "lab.toml").is_file():
            found.append("%s: includes book/labs/%s, which has no lab.toml" % (sorted(chapters)[0], lab))
    return found


problems = []
files = sorted((BOOK / "src").rglob("*.md")) + [BOOK / "chapter-template.md"]
for md in files:
    name = md.relative_to(REPO).as_posix()
    lines = md.read_text(encoding="utf-8").splitlines()
    # The template is written as if it were a chapter in book/src/<part>/.
    base = md.parent if md.parent != BOOK else BOOK / "src" / "part1"
    in_fence = False
    for i, line in enumerate(lines):
        where = "%s:%d" % (name, i + 1)
        if FENCE.match(line):
            in_fence = not in_fence

        for target in INCLUDE.findall(line):
            path, _, spec = target.partition(":")
            resolved = (base / path).resolve()
            try:
                rel = resolved.relative_to(FELIX).as_posix()
            except ValueError:
                if not resolved.exists():
                    problems.append("%s: includes %s, which does not exist" % (where, path))
                elif LABS in resolved.parents:
                    problems.extend(lab_include(where, resolved, spec))
                continue
            m = re.fullmatch(r"(\d+):(\d+)", spec)
            if not m:
                problems.append(
                    "%s: include of %s needs a line range (path:start:end), not %r"
                    % (where, rel, spec or "the whole file")
                )
                continue
            start, end = int(m.group(1)), int(m.group(2))
            if not resolved.is_file():
                problems.append("%s: %s does not exist at %s" % (where, rel, REF))
                continue
            source = resolved.read_text(encoding="utf-8").splitlines()
            if not 1 <= start <= end <= len(source):
                problems.append(
                    "%s: %s:%d:%d is outside the file (%d lines at %s)"
                    % (where, rel, start, end, len(source), REF)
                )
                continue
            j = i - 1
            if j >= 0 and FENCE.match(lines[j]):
                j -= 1
            expect = EXPECT.match(lines[j]) if j >= 0 else None
            if not expect:
                problems.append(
                    "%s: include of %s has no <!-- expect: ... --> comment above its fence"
                    % (where, rel)
                )
            else:
                k = i + 1
                if k < len(lines) and FENCE.match(lines[k]):
                    k += 1
                while k < len(lines) and not lines[k].strip():
                    k += 1
                if k >= len(lines) or not lines[k].startswith("Listing: "):
                    problems.append(
                        "%s: include of %s needs a \"Listing: ...\" caption line after its fence"
                        % (where, rel)
                    )
            end_expect = EXPECT_END.match(lines[j - 1]) if expect and j >= 1 else None
            if expect and not end_expect:
                problems.append(
                    "%s: include of %s has no <!-- expect-end: ... --> comment above its expect comment"
                    % (where, rel)
                )
            elif end_expect and not any(
                end_expect.group(1) in tail for tail in source[max(start, end - 3) - 1 : end]
            ):
                problems.append(
                    "%s: %s lines %d to %d no longer contain %r at %s; line %d is now %r"
                    % (where, rel, max(start, end - 3), end, end_expect.group(1), REF, end,
                       source[end - 1].strip())
                )
            if rel.endswith(".rs"):
                shape = excerpt_shape(source[start - 1 : end])
                if shape:
                    problems.append(
                        "%s: %s:%d:%d %s; widen the range to a whole item, statement or block"
                        % (where, rel, start, end, shape)
                    )
            if expect and expect.group(1) not in source[start - 1]:
                problems.append(
                    "%s: %s line %d no longer contains %r at %s; it is now %r"
                    % (where, rel, start, expect.group(1), REF, source[start - 1].strip())
                )

        if in_fence or FENCE.match(line):
            continue
        for path in PROSE_PATH.findall(line):
            if "..." not in path and not felix_path_exists(path):
                problems.append("%s: `%s` does not exist in felix at %s" % (where, path, REF))
        for ref, path in SOURCE_LINK.findall(line):
            if ref != "{{felix_ref}}":
                problems.append(
                    "%s: a felix source link names %r; use {{felix_ref}} so it follows FELIX_REF"
                    % (where, ref)
                )
            elif path and "..." not in path and not felix_path_exists(path.lstrip("/")):
                problems.append("%s: link to %s, which does not exist in felix at %s" % (where, path, REF))

problems += check_labs()
for p in problems:
    print(p)
if problems:
    sys.exit(1)
print("Every excerpt and felix path in the book resolves at %s (%d files)." % (REF, len(files)))
