"""Fail if the book names something felix no longer has: a test, a FELIX_*
setting, a felix_* metric, an error code or a felixctl command.

The names are found by felix_book.names(), the same function that fills the
appendix tables, so this check and the tables cannot disagree. A name exists
when:

- test: a backticked name with two or more underscores in a "Proving it"
  section; felix-src has `fn <name>` in some .rs file.
- setting: the literal FELIX_* name is in a file under crates/ or services/
  that is not Markdown. A name written as a family (`FELIX_RAFT_*`) needs one
  setting that starts with it. A name found only elsewhere in felix (docs,
  deploy files) is listed separately as "only in docs": weaker, because
  felix's docs can lag its code, and it does not fail the check.
- metric: the literal felix_* name is in a .rs file under crates/ or
  services/, as written or without a _total, _bucket, _sum or _count suffix.
- error code: the name is in ErrorCode::as_str in felix-wire
  (crates/protocol/felix-wire/src/client/error_code.rs). A backticked name is
  taken as an error code when felix's docs or code list it as one, or the
  chapter calls it one ("the `x` code", "error code `x`").
- felixctl command: each word is a clap subcommand under crates/tools/felixctl,
  read from the #[derive(Subcommand)] enums. Words after a command that takes
  no subcommand are arguments. `felixctl data ...` is passed to the broker
  and is not checked.

When to run it: before a pull request, and after bumping FELIX_REF
(book/check.sh and book/bump.sh both run it).

How to read its output: one line per name, at the place the book uses it:

    book/src/part5/x.md:120: test leader_steps_down not found in felix

Find what felix renamed it to (git -C felix-src log -S<name> on a full clone,
or search for part of the name), then fix the sentence around it: a renamed
test or setting often means changed behaviour. A name that is right although
felix does not have it goes in book/names-allow.txt with the reason.

Usage: python3 book/check_names.py
"""

import re
import sys

import felix_book
from common import BOOK, FELIX, chapter_files, git, rel, require_felix

REF = require_felix()
ERROR_TABLE = "crates/protocol/felix-wire/src/client/error_code.rs"
FELIXCTL = "crates/tools/felixctl/"
ERROR_CONTEXT = r"(?:error code|code|codes) `%s`|`%s` (?:error code|code\b)"


def read(path):
    try:
        return (FELIX / path).read_text(encoding="utf-8", errors="replace")
    except OSError:  # a symlink that leads nowhere, or a submodule
        return ""


def felix_names():
    """What felix has: function names, setting and metric literals in code,
    setting literals anywhere else, and the error codes."""
    fns, settings, metrics, elsewhere = set(), set(), set(), set()
    for path in git("ls-files").splitlines():
        code = path.startswith(("crates/", "services/")) and not path.endswith((".md", ".mdx"))
        if not code and not path.endswith((".md", ".mdx", ".toml", ".yaml", ".yml", ".sh", ".env", ".json")):
            continue
        text = read(path)
        (settings if code else elsewhere).update(re.findall(r"FELIX_[A-Z0-9_]+", text))
        if path.endswith(".rs"):
            fns.update(re.findall(r"\bfn\s+(\w+)", text))
            if code:
                metrics.update(re.findall(r"felix_[a-z0-9_]+", text))
    table = re.search(r"pub fn as_str\(&self\) -> &str \{.*?\n    \}", read(ERROR_TABLE), re.S)
    errors = set(re.findall(r'=> "([a-z_]+)"', table[0])) if table else set()
    return fns, settings, metrics, elsewhere, errors


def skip_string(text, i):
    """The index after the string literal that starts at text[i]."""
    i += 1
    while i < len(text) and text[i] != '"':
        i += 2 if text[i] == "\\" else 1
    return i + 1


def matching(text, i):
    """The index after the bracket that closes the one at text[i], skipping
    strings and comments."""
    pairs, depth = {"{": "}", "(": ")", "[": "]"}, []
    while i < len(text):
        c = text[i]
        if c == '"':
            i = skip_string(text, i)
            continue
        if text.startswith("//", i):
            i = text.find("\n", i)
            if i < 0:
                break
            continue
        if c in pairs:
            depth.append(pairs[c])
        elif depth and c == depth[-1]:
            depth.pop()
            if not depth:
                return i + 1
        i += 1
    return len(text)


def kebab(name):
    return re.sub(r"(?<!^)(?=[A-Z])", "-", name).lower()


def clap_tree():
    """{enum: {word: what follows}} for felixctl's subcommand enums.

    What follows a word is the name of the enum its own subcommands come
    from, with "?" in front when they are optional, "*" when clap passes the
    rest on unread, or None when it takes arguments only.
    """
    source = "\n".join(read(p) for p in git("ls-files", FELIXCTL).splitlines()
                       if p.endswith(".rs") and "/src/" in p)
    # The type of the field a struct marks #[command(subcommand)], if any.
    holder = re.compile(r"#\[command\(subcommand\)\]\s*(?:pub(?:\([a-z]+\))?\s+)?\w+:\s*(Option<)?(\w+)")
    structs = {}
    for m in re.finditer(r"\bstruct (\w+)\s*\{", source):
        held = holder.search(source[m.end():matching(source, m.end() - 1)])
        if held:
            structs[m[1]] = ("?" if held[1] else "") + held[2]
    enums = {}
    for m in re.finditer(r"#\[derive\([^)]*\bSubcommand\b[^)]*\)\]\s*(?:#\[[^\n]*\]\s*)*(?:pub(?:\([a-z]+\))?\s+)?enum (\w+)\s*\{", source):
        body = source[m.end():matching(source, m.end() - 1) - 1]
        words, i, attrs = {}, 0, ""
        while i < len(body):
            if body.startswith("//", i):
                i = body.find("\n", i) % (len(body) + 1)
            elif body.startswith("#[", i):
                end = matching(body, i + 1)
                attrs += body[i:end]
                i = end
            elif body[i].isalpha():
                variant = re.match(r"\w+", body[i:])[0]
                i += len(variant)
                payload = ""
                if i < len(body) and body[i:].lstrip()[:1] in "({" and body[i:].lstrip()[:1]:
                    i += len(body[i:]) - len(body[i:].lstrip())
                    end = matching(body, i)
                    payload = body[i:end]
                    i = end
                named = re.search(r'\bname\s*=\s*"([^"]+)"', attrs)
                aliases = re.findall(r'\b(?:visible_)?alias\s*=\s*"([^"]+)"', attrs)
                kind = re.match(r"\((\w+)\)", payload)
                if "external_subcommand" in attrs:
                    follows = "*"
                elif re.search(r"#\[command\(\s*subcommand\b", attrs) and kind:
                    follows = kind[1]
                elif kind and kind[1] in structs:
                    follows = structs[kind[1]]
                else:
                    held = holder.search(payload)
                    follows = ("?" if held[1] else "") + held[2] if held else None
                if follows == "*":
                    words["*"] = "*"
                else:
                    for word in [named[1] if named else kebab(variant), *aliases]:
                        words[word] = follows
                attrs = ""
            else:
                i += 1
        enums[m[1]] = words
    return enums


def command_problem(command, tree):
    """Why `felixctl a b c` is not a command, or None."""
    node, optional, said = "Command", False, "felixctl"
    for word in command.split()[1:]:
        words = tree.get(node, {})
        if "*" in words:
            return None
        if word in words:
            follows = words[word]
            said += " " + word
            if follows is None:
                return None
            optional, node = follows.startswith("?"), follows.lstrip("?")
        elif optional:
            return None
        else:
            return "`%s` has no subcommand `%s`" % (said, word)
    return None


def main():
    fns, settings, metrics, elsewhere, errors = felix_names()
    tree = clap_tree()
    if "Command" not in tree or not errors or not fns:
        sys.exit("check_names.py could not read felix's command enums, error codes or functions; "
                 "felix moved them, so update ERROR_TABLE, FELIXCTL or clap_tree() here")
    allow_file = BOOK / "names-allow.txt"
    allowed = {line.split("#")[0].strip() for line in allow_file.read_text(encoding="utf-8").splitlines()} - {""} \
        if allow_file.exists() else set()
    used, problems, weak, counts = set(), [], [], {}

    def missing(where, kind, name, why="not found in felix"):
        if name in allowed:
            used.add(name)
        else:
            (weak if "only in" in why else problems).append("%s: %s %s %s" % (where, kind, name, why))

    for md in chapter_files():
        if md.name == "SUMMARY.md":
            continue
        text = md.read_text(encoding="utf-8")
        lines = text.splitlines()
        seen = set()
        for kind, name, _anchor, line in felix_book.names(text):
            where = "%s:%d" % (rel(md), line)
            if kind == "ticked":
                name, proving = name
                context = lines[line - 1] if line <= len(lines) else ""
                if name in errors or re.search(ERROR_CONTEXT.replace("%s", re.escape(name)), context):
                    kind = "errors"
                elif proving and name.count("_") >= 2 and not name.startswith("felix_"):
                    kind = "tests"
                else:
                    continue
            if (kind, name) in seen or kind == "files":  # check_excerpts.py checks files
                continue
            seen.add((kind, name))
            counts[kind] = counts.get(kind, 0) + 1
            if kind == "tests" and name not in fns:
                missing(where, "test", name)
            elif kind == "settings":
                family = name.endswith("_")
                if not (any(s.startswith(name) for s in settings) if family else name in settings):
                    if any(s.startswith(name) for s in elsewhere) if family else name in elsewhere:
                        missing(where, "setting", name, "is only in felix's docs or deploy files, not in code under crates/ or services/")
                    else:
                        missing(where, "setting", name)
            elif kind == "metrics" and not ({name, re.sub(r"_(total|bucket|sum|count)$", "", name)} & metrics):
                missing(where, "metric", name)
            elif kind == "errors" and name not in errors:
                missing(where, "error code", name)
            elif kind == "commands":
                why = command_problem(name, tree)
                if why:
                    missing(where, "command", name, "not found in felix: " + why)

    for p in problems:
        print(p)
    if weak:
        print("\nWeaker (not failures): named in felix, but not in its code.")
        for p in weak:
            print(p)
    for name in sorted(allowed - used):
        print("book/names-allow.txt: %s is allowed but no chapter uses it, or felix has it now; remove it" % name)
    print(
        "%d tests, %d settings, %d metrics, %d error codes and %d felixctl commands checked against felix at %s: "
        "%d not found, %d only in docs, %d allowed."
        % (*(counts.get(k, 0) for k in ("tests", "settings", "metrics", "errors", "commands")),
           REF, len(problems), len(weak), len(used))
    )
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
