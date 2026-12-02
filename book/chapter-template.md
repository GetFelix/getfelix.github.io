# <Chapter title>

> <The question, one sentence.>

If felix has decided to change what the chapter describes before the release
the book targets, say so here, above the short answer, and put a
`<!-- Revisit before v0.8.0. ... -->` comment under the title naming the issue:

<div class="coming-change">

**Changing before 0.8.0:** what will change, with a link to the felix issue.

</div>

## The short answer

A few short sentences a reader could stop at.

## How it works

Open a section with felix's production recommendation when the setting is
the mechanism the section explains, and say why it is the recommended or
default setting. Take both from felix's docs (deployment/production and
deployment/choosing-a-configuration), not from judgment. Use at most two such
boxes per chapter. Put any other production advice on the chapter's topics in
an "Operating notes" section before "Further reading": a level-3 heading per
note, each holding the same box, so the explanation is not interrupted.

<div class="in-production">

**In production:** what to set or do, with a link to the docs page that says so.

**Why:** the reason felix recommends it, in a sentence or two.

</div>

The mechanism, with one diagram where the shape matters (a flow, an order, a state machine).

## Try it

Optional: the chapter's lab, in which the reader runs a local cluster and sees
the mechanism happen. It comes directly after "How it works", and only when a
lab exists in `book/labs/<chapter id>-<slug>/` (book/labs/README.md says how to
write one). `check_style.py` fails a chapter that a lab's `lab.toml` names but
that has no "Try it" section, and one whose "Try it" is anywhere else.

Open with one sentence that sends the reader to the setup:
"Start a cluster and point `felixctl` at it as [Running the labs](../introduction.md#running-the-labs) shows."
Then alternate a sentence or two of prose with an included step, and under
"You should see something like:" its included sample:

```sh
{{#include ../../labs/1.1-first-stream/steps.sh:publish}}
```

You should see something like:

```text
{{#include ../../labs/1.1-first-stream/sample/publish.txt}}
```

Include a step by its anchor name and a sample whole. Never retype a command
or an output: `run_labs.py` runs the included lines against a real cluster
and tests every `expect` pattern against both the real output and the sample,
so neither can drift from what Felix prints. These includes need no expect
comment and no "Listing:" line; they are not listings. `check_excerpts.py`
fails an anchor that `steps.sh` does not have.

Say what the output shows about the mechanism, in the chapter's terms: the
offset, the leader, the shard. End with what to try next, if anything.

## The code

Short excerpts pulled with an include, each followed by what to notice. Put an
`expect` comment directly above the fence, holding text from the first included
line, and an `expect-end` comment above that, holding text from the last.
`check_excerpts.py` checks both at FELIX_REF, so a range that drifts at either
end fails. Choose a last line with distinctive text, not a lone brace:

<!-- expect-end: .expect("a plain append always claims")) -->
<!-- expect: pub async fn claim_publish( -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish.rs:133:144}}
```

Listing: One sentence on what the excerpt shows.

Follow every excerpt's fence with a "Listing:" line. `felix_book.py` turns it
into a numbered caption ("Listing 2.2.1") with an anchor and a link to the
quoted lines, and `check_excerpts.py` fails an excerpt without one. Refer to a
listing by linking its anchor (`#listing-2-2-1`); numbers move when a listing
is added above it.

Link to source with the tag placeholder, never a typed-in tag or `main`:
`https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/...#L133-L144`.

Pin the facts the chapter states outside its excerpts. For each number,
default, limit, timeout, flag bit, file name or error-code name, add a pin to
`book/pins/<part>-<slug>.toml` (for this chapter in `part2`,
`book/pins/part2-<slug>.toml`):

    [[pin]]
    claim = "drops the newest event when its queue is full"
    file = "crates/server/felix-broker/src/broker.rs"
    pattern = "const DEFAULT_SUB_QUEUE_POLICY: SubQueuePolicy = SubQueuePolicy::DropNew;"

`claim` is the chapter's own words, copied from one line of its source.
`file` is a path under `felix-src/`, and `pattern` is text from one line of
that file that proves the claim. Both are matched literally, so keep each
short and distinctive: the constant's definition, not a comment about it.
`check_pins.py` fails when the chapter no longer says the claim or felix no
longer has the pattern, and names the sentence to reread. Aim for 8 to 20
pins per chapter. Pin what would go stale without anyone noticing, not prose.

## What goes wrong if you get this wrong

The failure the design prevents. A real past bug where one exists, described in words.

## Proving it

The test that guards the invariant, and a "try breaking it" exercise:
what to revert, the command to run, what fails. Mark code written wrong on
purpose with `broken` on its fence, so it is labelled as such:

```rust,broken
self.committed = self.committed.max(offset + 1);
```

## Further reading

Links to the reference docs on docs.getfelix.dev.

## What comes next

One or two sentences that hand the reader to the next chapter: where this one
leaves the story, and the question the next one answers. Link the next chapter
once it is published.
