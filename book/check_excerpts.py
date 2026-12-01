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
- Each felix path written in backticks (`crates/...`, `services/...`,
  `docs/...`, `docs-site/...`, `scripts/...`) must exist. `*` globs are
  allowed; a path containing "..." is a placeholder and is skipped.
- Each link into github.com/GetFelix/felix/blob|tree/ must use {{felix_ref}}
  rather than a typed-in tag or branch, and the path it names must exist.

Usage: python3 book/check_excerpts.py
"""

import re
import subprocess
import sys
from pathlib import Path

BOOK = Path(__file__).resolve().parent
REPO = BOOK.parent
FELIX = REPO / "felix-src"
REF = (BOOK / "FELIX_REF").read_text(encoding="utf-8").strip()

INCLUDE = re.compile(r"\{\{#(?:include|rustdoc_include)\s+([^}\s]+)\s*\}\}")
EXPECT = re.compile(r"^\s*<!--\s*expect:\s*(.*?)\s*-->\s*$")
EXPECT_END = re.compile(r"^\s*<!--\s*expect-end:\s*(.*?)\s*-->\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
PROSE_PATH = re.compile(r"`((?:crates|services|docs|docs-site|scripts)/[^`\s]*)`")
SOURCE_LINK = re.compile(r"https://github\.com/GetFelix/felix/(?:blob|tree)/([^/\s)]+)(/[^\s)#?]*)?")


def git(*args):
    return subprocess.run(
        ["git", "-C", str(FELIX), *args], capture_output=True, text=True, check=False
    ).stdout.strip()


if not (FELIX / ".git").exists():
    sys.exit(
        "felix-src/ is missing; clone felix at the edition's tag first:\n"
        "  git clone --depth 1 --branch %s https://github.com/GetFelix/felix felix-src" % REF
    )
head, tagged = git("rev-parse", "HEAD"), git("rev-parse", "%s^{commit}" % REF)
if not tagged or head != tagged:
    sys.exit("felix-src/ is not checked out at %s (FELIX_REF); check out that tag first" % REF)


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

for p in problems:
    print(p)
if problems:
    sys.exit(1)
print("Every excerpt and felix path in the book resolves at %s (%d files)." % (REF, len(files)))
