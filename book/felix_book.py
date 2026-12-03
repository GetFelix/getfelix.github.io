"""mdBook preprocessor for Felix: Design and Internals. mdBook runs it from the book
directory, before the include step (see book.toml). It does two things.

1. Replaces {{felix_ref}} with the felix tag in FELIX_REF, so a link such as
   https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/... always
   points at the release the edition describes.

2. Numbers code listings. A felix excerpt is written as a fence holding one
   include, then a caption line straight after the fence:

       ```rust
       {{#include ../../../felix-src/crates/server/felix-storage/src/commit_order.rs:168:177}}
       ```

       Listing: `SequenceState::resolve` moves over a run of finished places.

   The caption becomes "Listing 2.2.3: ...", numbered by chapter, with an
   anchor (#listing-2-2-3) and a link to those lines of the source at
   FELIX_REF. Inline `code` in the caption is kept. Numbers follow the
   order of listings in the chapter, so adding one renumbers those after it;
   link to a listing by its anchor, not by writing its number.

3. Numbers figures. Each <p class="figure-caption"> becomes "Figure 2.3.1: ...",
   with an anchor (#figure-2-3-1), in the order they appear in the chapter.

4. Builds the lookup appendices. A page holding a line {{felix_index NAME}}
   gets a table generated from every numbered chapter, so the tables can
   never fall behind the text:

       settings    every FELIX_* setting, and the chapters that name it
       metrics     every felix_* metric
       errors      every error code from Felix's client error reference
       tests       every test named in a "Proving it" section
       files       every felix file a listing quotes or the prose names
       checklist   every "In production" box, by chapter and section
       listings    every listing and figure, with its caption
       commands    every felixctl command the book uses, linked to Felix's reference
       labs        every chapter's "Try it" lab, from its lab.toml

An include from book/labs/ (a lab's steps or sample, in a "Try it" section)
is not a listing: it gets no number and no caption, and mdBook's include
step fills it in. The felixctl commands in the lab steps a chapter includes
count as commands that chapter uses.

check_names.py imports names() from here, the one place that decides what in a
chapter is a setting, a metric, an error code, a test, a file or a command, so
the appendix tables and that check cannot disagree.
"""

import html
import json
import re
import sys
import tomllib
from pathlib import Path

REF = (Path(__file__).resolve().parent / "FELIX_REF").read_text(encoding="utf-8").strip()
SOURCE = "https://github.com/GetFelix/felix/blob/%s/" % REF

LISTING = re.compile(
    r"(?P<fence>^```[^\n]*\n\{\{#include [./]*felix-src/(?P<path>[^:}\s]+):(?P<start>\d+):(?P<end>\d+)\}\}\n```\n)"
    r"\n?Listing: (?P<caption>[^\n]+)\n",
    re.M,
)


def inline(text):
    parts = text.split("`")
    return "".join(
        "<code>%s</code>" % html.escape(p) if i % 2 else html.escape(p, quote=False)
        for i, p in enumerate(parts)
    )


def number_listings(content, number):
    if not number:
        return content
    label = ".".join(str(n) for n in number)
    count = 0

    def caption(m):
        nonlocal count
        count += 1
        anchor = "listing-%s-%d" % (label.replace(".", "-"), count)
        path, start, end = m["path"], m["start"], m["end"]
        lines = "line %s" % start if start == end else "lines %s to %s" % (start, end)
        lines += " at %s" % REF
        INDEX["listings"].append((number, anchor, "Listing %s.%d" % (label, count), m["caption"]))
        INDEX["files"].setdefault(path, []).append((number, anchor, "Listing %s.%d" % (label, count)))
        return (
            '%s\n<p class="listing-caption" id="%s"><a class="listing-number" href="#%s">'
            "Listing %s.%d</a>: %s "
            '<a class="listing-source" href="%s%s#L%s-L%s"><code>%s</code>, %s</a></p>\n'
            % (m["fence"], anchor, anchor, label, count, inline(m["caption"]),
               SOURCE, path, start, end, html.escape(path), lines)
        )

    return LISTING.sub(caption, content)


FIGURE = re.compile(r'<p class="figure-caption">(.*?)</p>', re.S)
HEADING = re.compile(r"^(#{2,4}) (.+)$", re.M)
SETTING = re.compile(r"`(FELIX_[A-Z0-9_]+)")
METRIC = re.compile(r"`(felix_[a-z0-9_]+)`")
TICKED = re.compile(r"`([a-z][a-z0-9_]*)`")
PROSE_PATH = re.compile(r"`((?:crates|services)/[^`\s]+\.rs)`")
ERRORS_DOC = Path(__file__).resolve().parent.parent / "felix-src/docs-site/src/content/docs/clients/errors.md"
ERROR_ROW = re.compile(r"^\| `([a-z_]+)` \| `([a-z_]+)` \|", re.M)
ERROR_CLASSES = dict(ERROR_ROW.findall(ERRORS_DOC.read_text(encoding="utf-8"))) if ERRORS_DOC.exists() else {}
MARKER = re.compile(r"^\{\{felix_index (\w+)\}\}$", re.M)
COMMAND = re.compile(r"(?:`|^)felixctl((?: [a-z][a-z-]*)+)", re.M)
FELIXCTL_DOC = Path(__file__).resolve().parent.parent / "felix-src/docs-site/src/content/docs/reference/felixctl.md"
FELIXCTL_HEADINGS = (
    set(re.findall(r"^#{2,4} `(felixctl[^`]*)`", FELIXCTL_DOC.read_text(encoding="utf-8"), re.M))
    if FELIXCTL_DOC.exists() else set()
)
FELIXCTL_PAGE = "https://docs.getfelix.dev/reference/felixctl/"

INDEX = {"listings": [], "figures": [], "files": {}, "settings": {}, "metrics": {},
         "errors": {}, "tests": {}, "checklist": [], "commands": {}, "labs": []}
CHAPTERS = {}


_TESTS = None


def felix_tests():
    """Names of the test functions in felix-src, so prose that names a helper is not listed as a test."""
    global _TESTS
    if _TESTS is None:
        _TESTS = set()
        root = Path(__file__).resolve().parent.parent / "felix-src"
        attr = re.compile(r"#\[(?:tokio::)?test[^\]]*\]\s*(?:#\[[^\]]*\]\s*)*(?:async\s+)?fn\s+(\w+)")
        for rs in root.glob("**/*.rs"):
            if "test" not in rs.as_posix() and "sim" not in rs.as_posix():
                continue
            try:
                _TESTS.update(attr.findall(rs.read_text(encoding="utf-8", errors="replace")))
            except OSError:
                pass
    return _TESTS


def heading_id(text):
    text = re.sub(r"<[^>]+>", "", text).replace("`", "").strip().lower()
    text = "".join(c for c in text if c.isalnum() or c in " _-")
    return re.sub(r"\s", "-", text)


def number_figures(content, number):
    label = ".".join(str(n) for n in number)
    count = 0

    def caption(m):
        nonlocal count
        count += 1
        anchor = "figure-%s-%d" % (label.replace(".", "-"), count)
        INDEX["figures"].append((number, anchor, "Figure %s.%d" % (label, count), m[1]))
        return ('<p class="figure-caption" id="%s"><a class="figure-number" href="#%s">'
                "Figure %s.%d</a>: %s</p>" % (anchor, anchor, label, count, m[1]))

    return FIGURE.sub(caption, content)


HEADING_LEVEL = {}


def sections(content):
    """Yield (heading id or None, heading text or None, text, offset of text) for each part of a chapter."""
    last, title, at = None, None, 0
    for m in HEADING.finditer(content):
        HEADING_LEVEL[m[2]] = len(m[1])
        yield last, title, content[at:m.start()], at
        last, title, at = heading_id(m[2]), m[2], m.end()
    yield last, title, content[at:], at


def note(table, key, number, anchor=None):
    places = table.setdefault(key, [])
    if not any(n == number for n, _ in places):
        places.append((number, anchor))


def names(content):
    """Yield (kind, name, heading id, line number) for each name a chapter takes from felix.

    The kinds are "settings", "metrics", "errors", "files" and "commands", and
    "ticked": any other `snake_case` name in backticks, as (name, True if it
    is in a "Proving it" section), which is a test if felix has one by that name.
    """
    # Blank fenced code out, so a test's own body or a shell line does not
    # count, and keep its newlines, so line numbers are the file's.
    prose = re.sub(r"^```.*?^```", lambda m: "\n" * m[0].count("\n"), content, flags=re.S | re.M)
    proving = False
    for anchor, title, text, at in sections(prose):
        # A "Proving it" section runs until the next level-2 heading.
        if title is not None and HEADING_LEVEL.get(title) == 2:
            proving = title.startswith("Proving it")
        found = [("settings", m) for m in SETTING.finditer(text)]
        found += [("metrics", m) for m in METRIC.finditer(text) if m[1] != "felix_ref"]
        found += [("ticked", m) for m in TICKED.finditer(text)]
        found += [("files", m) for m in PROSE_PATH.finditer(text)]
        for kind, m in found:
            line = prose.count("\n", 0, at + m.start()) + 1
            if kind != "ticked":
                yield kind, m[1], anchor, line
            elif m[1] in ERROR_CLASSES:
                yield "errors", m[1], anchor, line
            else:
                yield kind, (m[1], proving), anchor, line
    # Commands count in fenced shell blocks too, where most of them are shown,
    # and in the lab steps a chapter includes, at the line of the include.
    for anchor, title, text, at in sections(content):
        for m in COMMAND.finditer(text):
            command = "felixctl" + " ".join([""] + m[1].split()[:3])
            yield "commands", command, anchor, content.count("\n", 0, at + m.start()) + 1
        for inc in LAB_INCLUDE.finditer(text):
            line = content.count("\n", 0, at + inc.start()) + 1
            for m in COMMAND.finditer(lab_text(inc[1], inc[2])):
                yield "commands", "felixctl" + " ".join([""] + m[1].split()[:3]), anchor, line


LAB_INCLUDE = re.compile(r"\{\{#include\s+(?:\.\./)+labs/([^}\s:]+)(?::([\w-]+))?\s*\}\}")
LABS = Path(__file__).resolve().parent / "labs"


def lab_text(path, anchor):
    """The text a chapter includes from book/labs/: a whole file, or one anchor of it."""
    file = LABS / path
    if not file.is_file():
        return ""
    text = file.read_text(encoding="utf-8")
    if not anchor:
        return text
    m = re.search(r"^\s*#\s*ANCHOR:\s*%s\s*$(.*?)^\s*#\s*ANCHOR_END:\s*%s\s*$" % (re.escape(anchor), re.escape(anchor)),
                  text, re.S | re.M)
    return m[1] if m else ""


def lab(content):
    """(heading id, lab directory, lab.toml) for a chapter's "Try it" section, or None."""
    for anchor, title, text, _at in sections(content):
        if title == "Try it":
            # The lab's own directory; a Rust lab also includes its program from labs/rust/.
            for inc in LAB_INCLUDE.finditer(text):
                spec = LABS / inc[1].split("/")[0] / "lab.toml"
                if spec.is_file():
                    return anchor, spec.parent.name, tomllib.loads(spec.read_text(encoding="utf-8"))
    return None


def lab_cluster(spec):
    """The cluster a lab starts: its own words in `cluster`, or the size `felix-cluster up` is given."""
    if "cluster" in spec:
        return spec["cluster"]
    brokers = spec.get("brokers", 1)
    words = ["%d broker%s" % (brokers, "" if brokers == 1 else "s")]
    flags = spec.get("cluster_args", [])
    for flag, noun in (("--shards", "shard"), ("--replication-factor", "copy")):
        if flag in flags:
            count = int(flags[flags.index(flag) + 1])
            words.append("%d %s" % (count, noun if count == 1 else noun.replace("copy", "copie") + "s"))
    return ", ".join(words)


def collect(content, number):
    found = lab(content)
    if found:
        INDEX["labs"].append((number,) + found)
    for kind, name, anchor, _line in names(content):
        if kind == "files":
            places = INDEX["files"].setdefault(name, [])
            if not any(n == number for n, _, _ in places):
                places.append((number, anchor, None))
        elif kind != "ticked":
            note(INDEX[kind], name, number, anchor)
        elif name[1] and name[0] in felix_tests():
            note(INDEX["tests"], name[0], number, anchor)
    for box in re.finditer(r'<div class="in-production">(.*?)</div>', content, re.S):
        before = content[:box.start()]
        heads = HEADING.findall(before)
        title = heads[-1][1] if heads else None
        advice = re.search(r"\*\*In production:\*\*\s*(.+?)(?:\n\s*\n|\Z)", box[1], re.S)
        if advice:
            INDEX["checklist"].append((number, heading_id(title) if title else None, title, " ".join(advice[1].split())))


def link(number, anchor=None, label=None):
    path, name = CHAPTERS[tuple(number)]
    text = label or "%s %s" % (".".join(map(str, number)), name)
    return "[%s](../%s%s)" % (text, path, "#" + anchor if anchor else "")


def places(entries):
    return ", ".join(link(n, a, ".".join(map(str, n))) for n, a in sorted(entries, key=lambda e: e[0]))


def render(name):
    if name in ("settings", "metrics", "tests"):
        head = {"settings": "Setting", "metrics": "Metric", "tests": "Test"}[name]
        rows = ["| %s | Chapters |" % head, "| --- | --- |"]
        rows += ["| `%s` | %s |" % (k, places(v)) for k, v in sorted(INDEX[name].items())]
        return "\n".join(rows)
    if name == "errors":
        rows = ["| Code | Retry class | Chapters |", "| --- | --- | --- |"]
        rows += ["| `%s` | `%s` | %s |" % (k, ERROR_CLASSES[k], places(v)) for k, v in sorted(INDEX["errors"].items())]
        return "\n".join(rows)
    if name == "files":
        rows = ["| File | Where the book quotes or names it |", "| --- | --- |"]
        for path, uses in sorted(INDEX["files"].items()):
            cells = []
            for n, anchor, label in sorted(uses, key=lambda u: (u[0], u[2] or "")):
                cells.append(link(n, anchor, label or ".".join(map(str, n))))
            rows.append("| [`%s`](%s%s) | %s |" % (path, SOURCE, path, ", ".join(cells)))
        return "\n".join(rows)
    if name == "checklist":
        out, current = [], None
        for n, anchor, title, advice in sorted(INDEX["checklist"], key=lambda e: e[0]):
            if tuple(n) != current:
                current = tuple(n)
                path, title = CHAPTERS[tuple(n)]
                # A plain heading: the sidebar lists a page's headings, and shows a linked one blank.
                out.append("\n### %s %s\n" % (".".join(map(str, n)), title))
                out.append("From [%s](../%s):\n" % (title, path))
            where = link(n, anchor, re.sub(r"^\d+\.\s*", "", title).replace("`", "")) if title else link(n)
            out.append("- **%s:** %s" % (where, advice))
        return "\n".join(out).strip()
    if name == "commands":
        rows = ["| Command | Reference | Chapters |", "| --- | --- | --- |"]
        commands = INDEX["commands"]
        for command, uses in sorted(commands.items()):
            # A bare prefix, such as "felixctl data inspect", adds nothing when
            # longer commands under it already cover every chapter it is in.
            longer = [c for c in commands if c.startswith(command + " ")]
            covered = {tuple(n) for c in longer for n, _ in commands[c]}
            if longer and {tuple(n) for n, _ in uses} <= covered:
                continue
            words = command.split()
            # The most specific heading in Felix's reference that covers it.
            heading = next((" ".join(words[:n]) for n in range(len(words), 0, -1)
                            if " ".join(words[:n]) in FELIXCTL_HEADINGS), None)
            ref = "[`%s`](%s#%s)" % (heading, FELIXCTL_PAGE, heading.replace(" ", "-")) if heading else ""
            rows.append("| `%s` | %s | %s |" % (command, ref, places(uses)))
        return "\n".join(rows)
    if name == "labs":
        rows = ["| Chapter | Lab | Cluster | Uses |", "| --- | --- | --- | --- |"]
        for n, anchor, directory, spec in sorted(INDEX["labs"], key=lambda e: e[0]):
            steps = re.sub(r"^\s*#.*$", "", (LABS / directory / "steps.sh").read_text(encoding="utf-8"), flags=re.M)
            uses = [label for word, label in (("felixctl", "`felixctl`"), ("cargo test", "`cargo test`"), ("curl", "`curl`"))
                    if re.search(r"\b%s\b" % word, steps)]
            if spec.get("rust"):
                uses.append("a Rust program")
            rows.append("| %s | %s | %s | %s |" % (link(n), link(n, anchor, spec["title"]), lab_cluster(spec), ", ".join(uses)))
        return "\n".join(rows)
    if name == "listings":
        rows = ["| Number | Caption |", "| --- | --- |"]
        items = sorted(INDEX["listings"] + INDEX["figures"],
                       key=lambda e: (e[0], e[2].split()[0], int(e[2].rsplit(".", 1)[1])))
        for n, anchor, label, caption in items:
            text = re.sub(r"<[^>]+>", "", caption).replace("|", "\\|").strip()
            rows.append("| %s | %s |" % (link(n, anchor, label), text))
        return "\n".join(rows)
    raise SystemExit("felix_book.py: unknown index %r" % name)


def chapters(items):
    for item in items:
        chapter = item.get("Chapter") if isinstance(item, dict) else None
        if not chapter:
            continue
        yield chapter
        yield from chapters(chapter.get("sub_items", []))


def main():
    _context, book = json.load(sys.stdin)
    every = list(chapters(book.get("items", book.get("sections", []))))
    for chapter in every:
        if isinstance(chapter.get("content"), str):
            content = chapter["content"].replace("{{felix_ref}}", REF)
            number = chapter.get("number")
            if number and chapter.get("path") and not MARKER.search(content):
                CHAPTERS[tuple(number)] = (chapter["path"], chapter["name"])
                if not chapter["path"].startswith("appendices/"):
                    collect(content, number)
                content = number_figures(number_listings(content, number), number)
            chapter["content"] = content
    for chapter in every:
        if isinstance(chapter.get("content"), str) and MARKER.search(chapter["content"]):
            chapter["content"] = MARKER.sub(lambda m: render(m[1]), chapter["content"])
    json.dump(book, sys.stdout)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "supports":
        sys.exit(0)
    main()
