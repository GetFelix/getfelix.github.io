# getfelix.dev

<p align="center">
  <a href="https://github.com/GetFelix/getfelix.github.io/actions/workflows/pages.yml">
    <img src="https://github.com/GetFelix/getfelix.github.io/actions/workflows/pages.yml/badge.svg?branch=main&event=push" alt="Pages deploy" />
  </a>
  <a href="https://github.com/GetFelix/getfelix.github.io/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT" />
  </a>
  <a href="https://getfelix.dev">
    <img src="https://img.shields.io/badge/Website-8A2BE2" alt="Website" />
  </a>
</p>

The site for [Felix](https://github.com/GetFelix/felix). The blog is built with
[Zola](https://www.getzola.org/), the book at `/book/` with
[mdBook](https://rust-lang.github.io/mdBook/); every other page is a plain HTML
file.

## Layout

| Path | What it is |
| --- | --- |
| `static/` | Copied to the site root as is: the pages (`index.html`, `features.html`, ...), `assets/`, icons, `CNAME`. `.github/scripts/release_versions.py` keeps the release markers in `static/index.html` and `static/projects.html` current. |
| `content/blog/` | One Markdown file per post, plus `_index.md` for the blog index. |
| `book/` | *Felix: Design and Internals*, the book: `book.toml`, the chapters in `src/` (`SUMMARY.md` is the table of contents), the theme overrides in `theme/`, and `FELIX_REF`, the felix tag the edition describes. See [The book](#the-book). |
| `cards/` | The illustration shown on each post's card in the list. |
| `templates/` | The blog's page shell, header, footer, cards, feed and sitemap. |
| `static/assets/img/felix-yarn.svg` | The full logo: the cat batting a ball of yarn, with the wordmark. The home page hero carries an animated inline copy of it (styles in `static/assets/home.css`; it plays once, then the arm and yarn ball swing every 7 to 11 s while the logo is on screen); the PNG and WebP files beside it are exports for places that can't use SVG. The nav and favicon keep the head mark. |
| `.github/scripts/notfound_art.py` | Writes the animated figure into `static/404.html`. Change the drawing or its timing there and rerun it; don't edit the generated markup by hand. |

## Preview

Install Zola (`brew install zola`; CI uses the version pinned in
`.github/workflows/pages.yml`), then:

```sh
zola serve
```

and open http://127.0.0.1:1111/blog/. To build the output that gets deployed,
including the `blog/<slug>.html` flattening and the book, run
`.github/scripts/build.sh` and then `python3 .github/scripts/check_links.py`.
The output is in `public/`. The build needs `mdbook` and `mdbook-mermaid` too;
see [The book](#the-book).

## Writing a post

Create `content/blog/<slug>.md`. The slug is the URL: the post is served at
`/blog/<slug>.html`.

```toml
+++
title = "How we catch a 1% regression"
description = "One sentence. Shown under the title, on the card, in search and in the feed."
date = 2026-10-17
slug = "catching-a-one-percent-regression"
path = "blog/catching-a-one-percent-regression.html"

[taxonomies]
topics = ["performance", "testing"]

[extra]
read_minutes = 7
card = "cards/catching-a-one-percent-regression.svg"
+++
```

- `date` sets the order, the byline and the feed's `pubDate`. Posts on the same
  day are ordered by a time in the date (`2026-10-17T12:00:00`, later first);
  the time is not shown.
- `path` must be `blog/<slug>.html`. Keep the `.html`: it is the address
  readers and the feed already use.
- `read_minutes` is the word count divided by 230, rounded.
- `topics` takes one to three names. Use the existing ones where they fit
  (architecture, compatibility, durability, networking, performance,
  replication, testing); a new name creates a topic page and a topic feed.
- `card` is an inline `<svg>` file for the list page: the post's first figure
  with `role`, `<title>` and `aria-labelledby` dropped, `aria-hidden="true"`
  added, and every `id` (and its `url(#...)` / `href="#..."` references)
  prefixed so ids stay unique on the list.

Write the body in Markdown: paragraphs, `##` and `###` headings, lists, links and
`` `code` ``. Headings get an id from their text; to keep a shorter one, write
`## Title {#short-id}`. Anything Markdown cannot express stays as raw HTML in the
file:

- Figures: `<figure class="fig ck">` with an inline SVG, and `class="fig ck wide"`
  for a figure wider than the text. The shared illustration colours and text
  styles are in `static/assets/ck.css`. Do not leave a blank line inside a raw
  HTML block; Markdown ends the block there.
- Highlighted code: `<pre class="code" tabindex="0"><code>` with `tok-*` spans
  (`class="code tla"` for TLA+). Plain fenced code blocks also work.
- Callouts and tables: `<aside class="callout">`, `<div class="table-wrap">`.

`content/style-sample.md` (served at `/blog/style-sample.html`, `noindex`, not in
the list, feed or sitemap) shows each of these.

The `<head>`, header, footer, topic chips, the feed and the sitemap come from the
templates, and asset URLs get their `?v=` cache key from the file's content.
Nothing else needs editing when a post is added.

## The book

*Felix: Design and Internals* explains how Felix works and why, chapter by chapter, quoting the
felix source. It is an mdBook project in `book/`, built into `public/book/` after
Zola and served at https://getfelix.dev/book/. The plan (outline, chapter shape,
style, review) is in the book's plan doc.

Install the versions CI pins in `.github/workflows/pages.yml` (mdBook 0.5.4 and
mdbook-mermaid 0.17.1, from their GitHub release tarballs), check out felix at
the edition's tag, and serve the book:

```sh
git clone --depth 1 --branch "$(cat book/FELIX_REF)" https://github.com/GetFelix/felix felix-src
python3 book/check_excerpts.py
mdbook serve book
```

`book/serve.sh [port]` does all three: it clones `felix-src/` if it is missing,
stops if it is at another tag, runs the excerpt check and serves the book at
http://127.0.0.1:3939/.

`felix-src/` is gitignored. Under `mdbook serve` the book uses system fonts; on
the site it loads Inter and JetBrains Mono from `/assets/fonts/`.

- **Parts and chapters.** Each part has a short landing page,
  `book/src/part<N>/index.md`, with its chapters nested under it in
  `SUMMARY.md`, so chapters are numbered 2.1, 2.2 and so on. Every chapter has a
  skeleton at `book/src/part<N>/<slug>.md`, with its question and where to start
  reading in felix; the shape is in `book/chapter-template.md`, ending with a
  "What comes next" bridge. A page stays a draft entry in `SUMMARY.md`,
  `- [Title]()`, until it is signed off: it shows greyed out and is not built.
  Publishing it means giving the entry its file path, and linking it from its
  part's table and the previous chapter's bridge.
- **Production recommendations.** A section whose mechanism is a setting
  opens with an "In production" box: what felix recommends, and why that is
  the recommended or default setting, both taken from felix's docs. At most
  two per chapter; other advice goes in an "Operating notes" section before
  "Further reading". The markup is in `book/chapter-template.md`.
- **Changes coming before the release.** The book targets a felix release, and
  is written against a preview of it. When felix has decided to change
  something a chapter describes before that release, the chapter says so: a
  `<div class="coming-change">` box under its "Terms used here" line, for
  readers, and a `<!-- Revisit before v0.8.0. ... -->` comment under its
  title, naming the felix issue. `grep -rl "Revisit before" book/src` lists
  them. Rewrite those chapters, and remove both, before the book is merged.
- **Excerpts.** Quote felix with a line range from `felix-src/`, under an
  `expect` comment holding text from the first line, under an `expect-end`
  comment holding text from the last:

  ````markdown
  <!-- expect-end: .expect("a plain append always claims")) -->
  <!-- expect: pub async fn claim_publish( -->
  ```rust
  {{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish.rs:133:144}}
  ```

  Listing: `claim_publish` takes the batch's offsets.
  ````

  The `Listing:` line becomes a numbered caption with a link to the quoted
  lines (`book/felix_book.py`). Line ranges keep book markers out of felix's source. `book/check_excerpts.py`
  fails when a range has moved at either end, or an excerpt has no caption. Code written wrong on purpose
  for an exercise goes in a ` ```rust,broken ` fence, which labels it.
- **Figures, appendices and glossary.** `book/felix_book.py` also numbers
  each `<p class="figure-caption">` as "Figure 2.3.1". It fills the appendix
  pages that hold a `{{felix_index NAME}}` line with tables built from the
  chapters at build time: tests, source files, settings, metrics, error codes,
  the production checklist, listings and figures, and `felixctl` commands. Only the glossary
  (`book/src/appendices/glossary.md`) and the file layout are written by hand.
  Each chapter opens with a "Terms used here" line linking glossary entries.
- **Break-it exercises.** Each "Try breaking it" change is kept as a patch in
  `book/breakits/`, with what the chapter predicts in `breakits.toml`.
- **Source links.** Write `https://github.com/GetFelix/felix/blob/{{felix_ref}}/<path>#L133-L144`;
  the `book/felix_book.py` preprocessor fills in the tag at build time.
- **Diagrams.** Mermaid, in ` ```mermaid ` fences. `book/mermaid.min.js` and
  `book/mermaid-init.js` are written by `mdbook-mermaid install book`; rerun it
  when bumping mdbook-mermaid.
- **Licence.** The book's text is CC BY 4.0 (stated on its introduction page);
  quoted felix code keeps felix's licences. The rest of this repo is MIT.

Pull requests upload the rendered book as the `book` artifact of the Pages run.

### Keeping the book current

The book states facts about one felix tag, `book/FELIX_REF`. Each kind of fact
has a check that fails when felix no longer agrees, and names the line to reread:

| Check | What it catches |
| --- | --- |
| `check_excerpts.py` | Quoted code moved or changed; a felix path no longer exists; a source link names a tag instead of `{{felix_ref}}`. |
| `check_pins.py` | A number, default or limit a chapter states changed. Each is a "pin" in `book/pins/<part>-<slug>.toml`: the chapter's words, a felix file, and the line that proves them. |
| `check_names.py` | A test, `FELIX_*` setting, metric, error code or `felixctl` command was renamed or removed. |
| `check_docs_links.py` | A linked docs.getfelix.dev page or heading is gone. |
| `check_style.py` | House rules: banned words, chapter shape, glossary links, a coming-change box without its comment (`--words` counts words). |
| `run_breakits.py` | An exercise's promised test failure changed. Slow: it compiles felix. |
| `run_labs.py` | A lab's command no longer works, or Felix no longer prints what the chapter shows. Slow: it builds felix and starts local clusters. |

Before a pull request, run `book/check.sh`. It runs the first five in a few
seconds and prints PASS or FAIL for each; `--full` also builds the site and
checks its links, `--breakits` also runs the exercises, and `--labs` runs the
labs. CI runs the same quick checks on pull requests. Each script's docstring
says how to read its output.

**The labs.** A chapter's "Try it" section is a lab: commands the reader runs
against a local cluster, in `book/labs/<chapter id>-<slug>/steps.sh`, with the
output the chapter shows in `sample/`. The chapter includes both, so the book
shows exactly what the checker runs. The reader's setup (build, `PATH`, start,
`felixctl` context, clean up) is `book/labs/setup.sh`, which the introduction
quotes and the checker runs. A lab about the client or about tokens may use a
short Rust program, `book/labs/rust/src/bin/<lab>.rs`, which the chapter
includes too. `python3 book/run_labs.py` (or
`book/check.sh --labs`) builds felix's broker, `felix-cluster` and `felixctl`,
starts a fresh cluster per lab, runs its steps, and fails when a step exits
non-zero or its output, or its sample, no longer matches the lab's patterns.
It catches a renamed command or flag, a changed output, and a mechanism that
no longer behaves as the chapter says. It is not in CI, because it builds
felix in release and runs a cluster; run it after a bump and after editing a
lab. `book/labs/README.md` says how to write a lab, and where a run keeps its
data. The quick checks still cover the labs' wiring without a cluster:
`check_excerpts.py` fails an included anchor that `steps.sh` lacks, and a lab
whose chapter does not include it; `check_style.py` fails a chapter a lab
names that has no "Try it" section, or whose "Try it" does not directly follow
"How it works".

**A new felix release.** With `book/` committed, run:

```sh
book/bump.sh v0.8.0
```

It fetches the tag, writes the worklist `book/bump-worklist.txt`, moves
`felix-src/` and `FELIX_REF` to the tag, and runs `book/check.sh`. It does not
commit. The worklist comes from `python3 book/affected.py OLD NEW`, which
diffs the two tags and sorts the chapters: "reread fully" (lines they quote
changed), "check these listings and pins" (their files changed elsewhere, with
each excerpt's new line range), and "untouched". Reread the first group whole,
fix what `check.sh` reports, run `python3 book/run_breakits.py` and
`python3 book/run_labs.py`, and rewrite
any chapter whose coming-change box (above) the release has made true.
Reread around a moved excerpt before changing its numbers. Commit `FELIX_REF`
and the fixes as one pull request.

**Between releases.** The "Book drift" workflow runs the checks every Monday
against felix's default branch. It never fails; its job summary lists what
has drifted since `FELIX_REF`, so the work for the next bump is visible early.

**What the checks cannot see.** Behaviour a chapter describes in prose, with no
number, name or quoted line. Only a reread finds that, and `affected.py` says
which chapters need one. When you write such a sentence, pin a line of felix
that would change if it stopped being true.

## Search

The blog index searches title, summary and text in the browser, using Zola's
`search_index.en.js` and the vendored `static/assets/elasticlunr.min.js`
(elasticlunr 0.9.6, from
`https://cdnjs.cloudflare.com/ajax/libs/elasticlunr/0.9.6/elasticlunr.min.js`).
Both load when the search box is first focused.

## Deploy

`.github/workflows/pages.yml` builds the site on every push and pull request,
checks the links in the built output, and on `main` deploys it with
`actions/deploy-pages`. The repository's Pages source must be set to
"GitHub Actions".
