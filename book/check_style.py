"""Fail on the house rules a machine can check. It reads only book/src, so it
runs without felix-src (with it, it also reads the lines each excerpt quotes).

What it checks, in every Markdown file under book/src:

- Banned words, in any case: "hybrid", "earlier engine", "removed engine",
  "previous engine", "before per-shard Raft". Raft is the only replication
  engine the book describes. The lines an excerpt quotes from felix are
  checked too, because a quoted comment is part of the page.
- Em dashes. Use a comma, a colon or two sentences.
- A `<div class="coming-change">` box with no `<!-- Revisit before` comment
  in the same file, or the comment with no box (README, "Keeping the book
  current").
- A link from a published page to a page that is still a draft entry,
  "[Title]()", in SUMMARY.md: the built book would have a dead link.
- A published chapter's title in plain italics, *Title*, outside a link. That
  is how a chapter names one that is not published yet; once it is, link it.

And in each published chapter (a page of a part, other than its index.md):

- The question line ("> ...") under the title, and the "Terms used here"
  line. Each "Terms used here" link must name a heading in the glossary.
- The template's sections: The short answer, How it works, The code, What
  goes wrong if you get this wrong, Proving it, Further reading, What comes
  next (book/chapter-template.md). The chapters in RECAPS below close a part
  by summing it up and have their own sections, so only this rule skips them.
- The optional "## Try it" section, which holds the chapter's lab, comes
  directly after "## How it works". A chapter that a book/labs/*/lab.toml
  names must have it.

check_excerpts.py already fails a felix link that names a tag or branch
instead of {{felix_ref}}, so that is not repeated here.

When to run it: before a pull request (book/check.sh runs it).

How to read its output: one line per problem, as file:line: what is wrong.
Fix the chapter. Nothing here depends on the felix release.

Usage: python3 book/check_style.py [--words]

--words also prints each published chapter's word count, counting quoted
code and tables, and marks those outside the 2,400 to 3,400 the book aims for.
It does not change the exit status.
"""

import re
import sys

import felix_book
from common import SRC, blank_fences, chapter_files, rel, summary

BANNED = re.compile(r"hybrid|earlier engine|removed engine|previous engine|before per-shard raft", re.I)
SECTIONS = ["The short answer", "How it works", "The code", "What goes wrong if you get this wrong",
            "Proving it", "Further reading", "What comes next"]
# Chapters that sum up a part instead of explaining one mechanism.
RECAPS = {"closing/design-rules.md", "part2/the-whole-path.md"}
# The optional section holding a chapter's lab (book/labs/README.md).
TRY_IT = "Try it"
LAB_CHAPTERS = {}
for _toml in sorted((SRC.parent / "labs").glob("*/lab.toml")):
    _m = re.search(r'^chapter\s*=\s*"([^"]+)"', _toml.read_text(encoding="utf-8"), re.M)
    if _m:
        LAB_CHAPTERS.setdefault(_m[1], []).append(_toml.parent.name)
INCLUDE = re.compile(r"\{\{#include\s+([^}\s:]+):(\d+):(\d+)\s*\}\}")
LAB_INCLUDE = re.compile(r"\{\{#include\s+([^}\s:]*labs/[^}\s:]+)")
LINK = re.compile(r"\[((?:[^\]\\]|\\.)*)\]\(([^)\s]*)\)")
ITALIC = re.compile(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])|(?<![_\w])_([^_\n]+)_(?![_\w])")

published, _drafts = summary()
titles = {title: path for path, title in published.items()
          if "/" in path and not path.endswith("/index.md") and not path.startswith("appendices/")}
glossary = SRC / "appendices" / "glossary.md"
anchors = {felix_book.heading_id(h) for _, h in felix_book.HEADING.findall(glossary.read_text(encoding="utf-8"))} \
    if glossary.exists() else set()
problems, words = [], []


def quoted(md, line):
    """(felix path, line number, text) for each felix line an include on this line quotes."""
    for path, start, end in INCLUDE.findall(line):
        source = (md.parent / path).resolve()
        if "felix-src" in source.parts and source.is_file():
            text = source.read_text(encoding="utf-8", errors="replace").splitlines()
            for n in range(int(start), min(int(end), len(text)) + 1):
                yield path.split("felix-src/", 1)[-1], n, text[n - 1]


for md in chapter_files():
    if md.name == "SUMMARY.md":
        continue
    name = rel(md)
    path = md.relative_to(SRC).as_posix()
    text = md.read_text(encoding="utf-8")
    lines = text.splitlines()
    prose = blank_fences(text).splitlines()
    count = 0
    for i, line in enumerate(lines, 1):
        where = "%s:%d" % (name, i)
        count += len(re.sub(r"<!--.*?-->|\{\{#include[^}]*\}\}", "", line).split())
        for m in BANNED.finditer(line):
            problems.append("%s: banned word %r" % (where, m[0]))
        if "—" in line:
            problems.append("%s: em dash; use a comma, a colon or two sentences" % where)
        for lab_file in LAB_INCLUDE.findall(line):
            target = (md.parent / lab_file).resolve()
            if target.is_file():
                for m in BANNED.finditer(target.read_text(encoding="utf-8")):
                    problems.append("%s: the included %s has the banned word %r" % (where, lab_file, m[0]))
        for source, n, code in quoted(md, line):
            count += len(code.split())
            for m in BANNED.finditer(code):
                problems.append("%s: the excerpt quotes %s line %d, which has the banned word %r"
                                % (where, source, n, m[0]))
    for i, line in enumerate(prose, 1):
        where = "%s:%d" % (name, i)
        if path in published:
            for _label, target in LINK.findall(line):
                target = target.split("#")[0]
                if target.endswith(".md") and "://" not in target:
                    to = (md.parent / target).resolve()
                    if to.is_file() and SRC in to.parents and to.relative_to(SRC).as_posix() not in published:
                        problems.append("%s: links %s, which is still a draft entry in SUMMARY.md" % (where, target))
        unlinked = LINK.sub("", line)
        for m in ITALIC.finditer(unlinked):
            title = m[1] or m[2]
            if title in titles and titles[title] != path:
                problems.append("%s: *%s* is published; link it (%s) instead of naming it in italics"
                                % (where, title, titles[title]))
    box, note = '<div class="coming-change">' in text, "<!-- Revisit before" in text
    if box != note:
        at = next(i for i, l in enumerate(lines, 1) if 'class="coming-change"' in l or "<!-- Revisit before" in l)
        problems.append("%s:%d: has a %s" % (name, at, "coming-change box but no <!-- Revisit before ... --> comment"
                                              if box else "<!-- Revisit before --> comment but no coming-change box"))
    if path not in titles.values():
        continue
    words.append((count, name))
    body = [l for l in prose[1:] if l.strip() and not l.lstrip().startswith("<!--")]
    if not body or not body[0].startswith("> "):
        problems.append("%s:1: no question line (\"> ...\") under the title" % name)
    terms = next((i for i, l in enumerate(prose, 1) if l.startswith("*Terms used here:*")), None)
    if terms is None:
        problems.append("%s:1: no \"*Terms used here:*\" line" % name)
    else:
        for label, target in LINK.findall(prose[terms - 1]):
            file, _, anchor = target.partition("#")
            if not file.endswith("appendices/glossary.md"):
                problems.append("%s:%d: \"Terms used here\" links %s, not the glossary" % (name, terms, target))
            elif anchor not in anchors:
                problems.append("%s:%d: \"Terms used here\" links [%s] to glossary anchor #%s, which does not exist"
                                % (name, terms, label, anchor))
    order = [(i, l[3:].strip()) for i, l in enumerate(prose, 1) if l.startswith("## ")]
    heads = {h for _, h in order}
    for section in SECTIONS:
        if section not in heads and path not in RECAPS:
            problems.append("%s:1: no \"## %s\" section" % (name, section))
    for k, (at, head) in enumerate(order):
        if head == TRY_IT and (k == 0 or order[k - 1][1] != "How it works"):
            problems.append("%s:%d: \"## %s\" must come directly after \"## How it works\"" % (name, at, TRY_IT))
    for lab in LAB_CHAPTERS.get(path, []):
        if TRY_IT not in heads:
            problems.append("%s:1: book/labs/%s names this chapter, so it needs a \"## %s\" section"
                            % (name, lab, TRY_IT))

for p in problems:
    print(p)
if "--words" in sys.argv[1:]:
    print()
    for count, name in sorted(words, key=lambda w: w[1]):
        mark = "  over 3,400" if count > 3400 else "  under 2,400" if count < 2400 else ""
        print("%6d  %s%s" % (count, name, mark))
    print("%6d  words in %d published chapters" % (sum(c for c, _ in words), len(words)))
print("%d published chapters and %d files checked: %d problems." % (len(words), len(chapter_files()) - 1, len(problems)))
sys.exit(1 if problems else 0)
