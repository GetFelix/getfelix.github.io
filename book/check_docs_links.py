"""Fail if the book links a page or heading of felix's docs site that is not
there at FELIX_REF.

The docs at https://docs.getfelix.dev/ are built from
felix-src/docs-site/src/content/docs/. For every link
https://docs.getfelix.dev/<path>/#<anchor> in book/src, this checks that
<path>.md, <path>.mdx or <path>/index.md(x) exists there (or a page whose
front matter sets that slug), and, when the link has an anchor, that the page
has a heading whose slug is the anchor. Slugs are made the way the docs site
makes them: lower case, punctuation dropped, spaces to hyphens, and -1, -2 on
a repeated heading.

When to run it: before a pull request, and after bumping FELIX_REF
(book/check.sh and book/bump.sh both run it). The site itself shows the
latest release, so a link can also break there before the book moves; the
weekly drift job does not cover that.

How to read its output: one line per broken link, as file:line: link, then
whether the page or the heading is missing. For a heading it suggests the
closest ones on the page. Felix renamed or moved it: find the new place, and
reread the sentence that cites it, because the advice may have changed too.

Usage: python3 book/check_docs_links.py
"""

import difflib
import re
import sys

from common import FELIX, chapter_files, rel, require_felix

REF = require_felix()
DOCS = FELIX / "docs-site" / "src" / "content" / "docs"
LINK = re.compile(r"https://docs\.getfelix\.dev(/[^\s)>\"'`\]#]*)?(?:#([^\s)>\"'`\]]*))?")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")


def slug(heading):
    text = re.sub(r"<[^>]+>", "", heading)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text).replace("`", "").replace("*", "")
    text = "".join(c for c in text.strip().lower() if c.isalnum() or c in " -_")
    return text.replace(" ", "-")


def anchors(page):
    found, seen, fenced = set(), {}, False
    for line in page.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        found.update(re.findall(r"""\bid=["']([^"']+)["']""", line))
        m = None if fenced else HEADING.match(line)
        if m:
            s = slug(m[1])
            n = seen.get(s, 0)
            seen[s] = n + 1
            found.add(s if n == 0 else "%s-%d" % (s, n))
    return found


def pages():
    """{url path without slashes at the ends: file} for every docs page."""
    out = {}
    for page in sorted(DOCS.rglob("*.md")) + sorted(DOCS.rglob("*.mdx")):
        path = page.relative_to(DOCS).with_suffix("").as_posix().lower()
        path = re.sub(r"(^|/)index$", "", path).strip("/")
        head = page.read_text(encoding="utf-8", errors="replace")[:2000]
        front = re.match(r"---\n(.*?)\n---", head, re.S)
        named = re.search(r"^slug:\s*['\"]?([^'\"\n]+)", front[1], re.M) if front else None
        out[named[1].strip().strip("/") if named else path] = page
    return out


if not DOCS.is_dir():
    sys.exit("felix-src/docs-site/src/content/docs/ is missing at %s; felix moved its docs site, "
             "so update DOCS in check_docs_links.py" % REF)
site, cache, problems, checked = pages(), {}, [], 0
for md in chapter_files():
    for i, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
        for m in LINK.finditer(line):
            path, anchor = (m[1] or "").rstrip(".,;:").strip("/"), m[2]
            checked += 1
            where = "%s:%d: %s" % (rel(md), i, m[0])
            page = site.get(path.lower())
            if page is None:
                problems.append("%s names a page that is not in felix's docs at %s" % (where, REF))
                continue
            if anchor:
                if page not in cache:
                    cache[page] = anchors(page)
                if anchor not in cache[page]:
                    near = difflib.get_close_matches(anchor, cache[page], 3, 0.5)
                    problems.append(
                        "%s names a heading that is not on %s at %s%s"
                        % (where, page.relative_to(FELIX).as_posix(), REF,
                           "; closest: " + ", ".join("#" + n for n in near) if near else "")
                    )

for p in problems:
    print(p)
print("%d links to docs.getfelix.dev checked against felix's docs at %s: %d broken." % (checked, REF, len(problems)))
sys.exit(1 if problems else 0)
