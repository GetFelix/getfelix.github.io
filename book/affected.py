"""The worklist for a felix version bump: which chapters rest on felix code
that changed between two tags, and which sentences to reread.

    python3 book/affected.py OLD NEW      # e.g. v0.8.0-preview.2 v0.8.0

OLD and NEW are felix tags (or any commit felix-src/ already has, such as
HEAD). It fetches a tag into felix-src/ if it is not there (one commit),
diffs them, and for every chapter lists:

- listings: each excerpt whose file changed, and whether the quoted lines
  themselves changed or only moved (with the new line range to use);
- pins (book/pins/): each pinned fact whose file changed, and whether the
  pinned text is still in the file at NEW;
- other felix paths the chapter names in backticks or links, that changed,
  were renamed or were deleted.

It reads felix with git only and never checks anything out, so it is safe to
run at any time. Chapters are read as they are on disk, which describe
FELIX_REF: give FELIX_REF as OLD (what book/bump.sh does) or as NEW (to look
back at the last bump), or the line ranges will not line up.

How to read its output. Chapters come in three groups, most work first:

- "reread fully": lines the chapter quotes changed, or a file it quotes or
  pins was deleted or renamed. The mechanism it explains probably changed.
- "check these listings and pins": files it rests on changed, but not the
  lines it quotes. Check each line listed; reread the section around a pin
  whose text is gone.
- "untouched": nothing the chapter names changed.

Within a group, chapters are sorted by how many lines changed in the source
files they quote, pin or name. A final section lists the felix docs pages that
changed and the chapters that link them. What this cannot see is behaviour a
chapter describes without quoting, pinning or naming the file it lives in.

--all prints every item; by default a chapter shows its first 12.
"""

import re
import subprocess
import sys
import tomllib

from common import FELIX, REF, SRC, chapter_files, git, pins_file, rel, summary

INCLUDE = re.compile(r"\{\{#include\s+[./]*felix-src/([^}\s:]+):(\d+):(\d+)\s*\}\}")
NAMED = re.compile(r"`((?:crates|services|docs|docs-site|scripts)/[^`\s]*)`"
                   r"|github\.com/GetFelix/felix/(?:blob|tree)/[^/\s)]+/([^\s)#?]+)")
DOCS_LINK = re.compile(r"https://docs\.getfelix\.dev/([^\s)>\"'`\]#]+)")
DOCS_ROOT = "docs-site/src/content/docs/"
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


def have(ref):
    return bool(git("rev-parse", "-q", "--verify", "%s^{commit}" % ref))


def fetch(ref):
    if have(ref):
        return
    print("fetching %s into felix-src/ ..." % ref, file=sys.stderr)
    subprocess.run(["git", "-C", str(FELIX), "fetch", "--quiet", "--depth", "1", "origin", "tag", ref], check=False)
    if not have(ref):
        sys.exit("felix has no tag %s (git -C felix-src fetch --depth 1 origin tag %s failed)" % (ref, ref))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__.strip())
    old, new = args
    show_all = "--all" in sys.argv
    if not (FELIX / ".git").exists():
        sys.exit("felix-src/ is missing; clone felix first:\n"
                 "  git clone --depth 1 --branch %s https://github.com/GetFelix/felix felix-src" % REF)
    fetch(old)
    fetch(new)
    # Which side of the diff the chapters' line ranges are numbered in.
    book_is_new = new == REF and old != REF
    if REF not in (old, new):
        print("note: neither tag is FELIX_REF (%s), which the chapters' line ranges are written for.\n" % REF)

    lines = {}      # path at the book's side: lines added + deleted
    status = {}     # path at the book's side: "deleted", "added" or "renamed to/from X"
    renames = {}
    for row in git("diff", "--name-status", "-M", old, new).splitlines():
        parts = row.split("\t")
        if parts[0].startswith("R"):
            renames[parts[1]] = parts[2]
            here, there = (parts[2], parts[1]) if book_is_new else (parts[1], parts[2])
            status[here] = "renamed %s %s" % ("from" if book_is_new else "to", there)
        elif parts[0] == ("A" if book_is_new else "D"):
            status[parts[1]] = "added since %s" % old if book_is_new else "deleted in %s" % new
    for row in git("diff", "--numstat", "--no-renames", old, new).splitlines():
        added, deleted, path = row.split("\t")
        n = (int(added) if added.isdigit() else 1) + (int(deleted) if deleted.isdigit() else 1)
        lines[path] = n
    # A renamed file shows as its old path deleted and its new path added.
    changed = set(lines)
    total = len(changed)

    hunks = {}

    def file_hunks(path):
        """[(first line, last line, lines added - lines removed)] on the book's side."""
        if path not in hunks:
            other = renames.get(path, path) if not book_is_new else next(
                (o for o, n in renames.items() if n == path), path)
            a, b = (other, path) if book_is_new else (path, other)
            out = git("diff", "-U0", "-M", old, new, "--", a, b)
            found = []
            for m in HUNK.finditer(out):
                o_at, o_n = int(m[1]), int(m[2] or 1)
                n_at, n_n = int(m[3]), int(m[4] or 1)
                at, n = (n_at, n_n) if book_is_new else (o_at, o_n)
                # An insertion with no lines on this side sits after line `at`.
                found.append((at if n else at + 0.5, at + n - 1 if n else at + 0.5, n_n - o_n))
            hunks[path] = found
        return hunks[path]

    texts = {}

    def at_new(path):
        key = renames.get(path, path)
        if key not in texts:
            done = subprocess.run(["git", "-C", str(FELIX), "show", "%s:%s" % (new, key)],
                                  capture_output=True, text=True, errors="replace", check=False)
            texts[key] = done.stdout.splitlines() if done.returncode == 0 else None
        return texts[key]

    def under(path):
        """Changed lines in the changed files a named path covers (a file, a directory or a glob)."""
        path = re.sub(r":\d+(?::\d+|-\d+)?$", "", path).rstrip("/")
        if "..." in path:
            return 0, 0
        if "*" in path:
            pattern = re.compile(re.escape(path).replace(r"\*\*", ".*").replace(r"\*", "[^/]*") + "(/.*)?$")
            hit = [p for p in changed if pattern.match(p)]
        else:
            hit = [p for p in changed if p == path or p.startswith(path + "/")]
        return len(hit), sum(lines[p] for p in hit)

    published, _drafts = summary()
    reports, docs_pages = [], {}
    for md in chapter_files():
        path = md.relative_to(SRC).as_posix()
        if md.name == "SUMMARY.md" or path.startswith("appendices/"):
            continue
        text = md.read_text(encoding="utf-8").splitlines()
        items, rested, full = [], set(), False
        quotes = {m[0] for line in text for m in INCLUDE.findall(line)}
        for i, line in enumerate(text, 1):
            where = "%s:%d" % (rel(md), i)
            for file, start, end in INCLUDE.findall(line):
                start, end = int(start), int(end)
                if file not in changed and file not in status:
                    continue
                rested.add(file)
                quote = "listing %s:%d:%d" % (file, start, end)
                if file in status:
                    full = True
                    items.append("%s: %s: file %s" % (where, quote, status[file]))
                    if "renamed" not in status[file]:
                        continue
                inside = [h for h in file_hunks(file) if h[0] <= end and h[1] >= start]
                shift = sum(h[2] for h in file_hunks(file) if h[1] < start)
                if inside:
                    full = True
                    items.append("%s: %s: the quoted lines CHANGED (%d hunks); reread what the chapter says about them"
                                 % (where, quote, len(inside)))
                elif shift and not book_is_new:
                    items.append("%s: %s: same lines, moved to %d:%d" % (where, quote, start + shift, end + shift))
                elif file not in status:
                    items.append("%s: %s: file changed elsewhere, quoted lines %s"
                                 % (where, quote, "did not change" if book_is_new else "did not move"))
            for a, b in NAMED.findall(line):
                named = a or b
                key = re.sub(r":\d+(?::\d+|-\d+)?$", "", named).rstrip("/")
                # A file the chapter also quotes is reported once, by its listings.
                if INCLUDE.search(line) or "{{" in named or key in quotes:
                    continue
                if key in status:
                    full = full or (key.endswith(".rs") and not book_is_new)
                    rested.add(key)
                    items.append("%s: names %s: %s" % (where, named, status[key]))
                    continue
                files, n = under(named)
                if files:
                    if key in changed:
                        rested.add(key)
                    if key.startswith(("docs/", "docs-site/")):
                        docs_pages.setdefault(key, set()).add(rel(md))
                    items.append("%s: names %s: %s" % (
                        where, named, "%d lines changed" % n if key in changed
                        else "%d files changed under it" % files))
            for page in DOCS_LINK.findall(line):
                page = page.rstrip(".,;:").strip("/")
                for candidate in (page + ".md", page + ".mdx", page + "/index.md", page + "/index.mdx"):
                    if DOCS_ROOT + candidate in changed:
                        docs_pages.setdefault(DOCS_ROOT + candidate, set()).add(rel(md))
        pins = pins_file(md)
        if pins.exists():
            try:
                entries = tomllib.loads(pins.read_text(encoding="utf-8")).get("pin", [])
            except tomllib.TOMLDecodeError:
                entries = []
                items.append("%s: not valid TOML; run check_pins.py" % rel(pins))
            for pin in entries:
                file, claim, pattern = pin.get("file", ""), pin.get("claim", ""), pin.get("pattern", "")
                if file not in changed and file not in status:
                    continue
                rested.add(file)
                at = next((i for i, l in enumerate(text, 1) if claim and claim in l), 1)
                source = at_new(file)
                if source is None:
                    full = True
                    fate = "file %s" % status.get(file, "gone")
                elif any(pattern in l for l in source):
                    fate = "file changed, pinned text still there"
                else:
                    fate = "pinned text GONE from %s (%s); reread this sentence" % (file, pattern)
                items.append("%s:%d: pin \"%s\": %s" % (rel(md), at, claim, fate))
        # Deduplicate, keeping order: a chapter often names one file many times.
        seen, unique = set(), []
        for item in items:
            key = item.split(": ", 1)[1]
            if key not in seen:
                seen.add(key)
                unique.append(item)
        # Docs are left out of the score: one long page would outweigh the code.
        score = sum(lines.get(f, 0) for f in rested if not f.startswith(("docs/", "docs-site/")))
        group = 0 if full else 1 if unique else 2
        reports.append((group, -score, rel(md), unique, path in published))

    reports.sort()
    groups = [[r for r in reports if r[0] == g] for g in (0, 1, 2)]
    print("felix %s -> %s: %d files changed." % (old, new, total))
    print("%d chapters to reread fully, %d with listings and pins to check, %d untouched.\n"
          % tuple(len(g) for g in groups))

    def urgent(item):
        return 0 if ("CHANGED" in item or "GONE" in item or "deleted" in item or "renamed" in item) else 1

    for g, title in ((0, "REREAD FULLY"), (1, "CHECK THESE LISTINGS AND PINS")):
        if groups[g]:
            print("== %s ==" % title)
        for _g, score, name, items, is_published in groups[g]:
            print("\n%s%s  (%d lines changed in the source it quotes, pins or names)"
                  % (name, "" if is_published else " [draft]", -score))
            items = sorted(items, key=urgent)
            for item in items if show_all else items[:12]:
                print("  " + item)
            if len(items) > 12 and not show_all:
                print("  ... and %d more (--all)" % (len(items) - 12))
        if groups[g]:
            print()
    if groups[2]:
        print("== UNTOUCHED ==")
        for r in groups[2]:
            print("  " + r[2])
        print()
    if docs_pages:
        print("== FELIX DOCS PAGES THAT CHANGED, AND THE CHAPTERS THAT LINK THEM ==")
        for page in sorted(docs_pages):
            print("  %s (%s): %s" % (page, "%d lines" % lines[page] if page in lines else "a directory", ", ".join(
                sorted(c.replace("book/src/", "") for c in docs_pages[page]))))


if __name__ == "__main__":
    main()
