"""Shared by the book's checkers (check_*.py, affected.py, drift_report.py):
where things are, and the one test for "is felix-src the tree the book
describes".

Every checker reads felix from felix-src/ at the repo root and expects it to
be checked out at the tag in book/FELIX_REF. Set BOOK_FELIX_ANY_REF=1 to check
the book against whatever felix-src holds instead. The weekly drift job
(.github/workflows/book-drift.yml) does that with felix's default branch.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

BOOK = Path(__file__).resolve().parent
REPO = BOOK.parent
SRC = BOOK / "src"
FELIX = REPO / "felix-src"
REF = (BOOK / "FELIX_REF").read_text(encoding="utf-8").strip()
ANY_REF = os.environ.get("BOOK_FELIX_ANY_REF", "") not in ("", "0")


def git(*args):
    return subprocess.run(
        ["git", "-C", str(FELIX), *args], capture_output=True, text=True, check=False
    ).stdout.strip()


def require_felix():
    """Exit unless felix-src/ is at FELIX_REF. Returns the name of what is
    checked out: the tag, or with BOOK_FELIX_ANY_REF=1 the commit."""
    if not (FELIX / ".git").exists():
        sys.exit(
            "felix-src/ is missing; clone felix at the edition's tag first:\n"
            "  git clone --depth 1 --branch %s https://github.com/GetFelix/felix felix-src" % REF
        )
    head = git("rev-parse", "HEAD")
    if ANY_REF:
        return "commit %s" % head[:12]
    tagged = git("rev-parse", "%s^{commit}" % REF)
    if not tagged or head != tagged:
        sys.exit(
            "felix-src/ is not checked out at %s (FELIX_REF); check out that tag first:\n"
            "  git -C felix-src fetch --depth 1 origin tag %s && git -C felix-src checkout %s\n"
            "(BOOK_FELIX_ANY_REF=1 checks against whatever is there.)" % (REF, REF, REF)
        )
    return REF


def chapter_files():
    """Every Markdown file of the book, sorted."""
    return sorted(SRC.rglob("*.md"))


def rel(path):
    return path.relative_to(REPO).as_posix()


SUMMARY_ENTRY = re.compile(r"^\s*(?:[-*]\s+)?\[([^\]]+)\]\(([^)]*)\)\s*$")


def summary():
    """(published, drafts): {path under src: title} for entries with a file,
    and the titles of draft entries, "[Title]()"."""
    published, drafts = {}, []
    for line in (SRC / "SUMMARY.md").read_text(encoding="utf-8").splitlines():
        m = SUMMARY_ENTRY.match(line)
        if m and m[2]:
            published[m[2]] = m[1]
        elif m:
            drafts.append(m[1])
    return published, drafts


def pins_file(chapter):
    """book/pins/part8-tokens-and-rbac.toml for book/src/part8/tokens-and-rbac.md."""
    return BOOK / "pins" / ("-".join(chapter.relative_to(SRC).with_suffix("").parts) + ".toml")


def pins_chapter(pins):
    """The chapter a pins file is named for, or None if the name has no part."""
    part, _, slug = pins.stem.partition("-")
    return SRC / part / (slug + ".md") if slug else None


def blank_fences(text):
    """The text with fenced code blanked out, line numbers kept."""
    return re.sub(r"^(```|~~~).*?^\1[^\n]*$", lambda m: "\n" * m[0].count("\n"), text, flags=re.S | re.M)
