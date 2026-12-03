# Introduction

<!-- Revisit before v0.8.0. "This edition" says the book is written against a preview of 0.8, and "Conventions" shows an example "Changing before 0.8.0" box: about 3 lines here. Update them at the release, and remove the example box once no chapter carries one. -->

<p class="book-cover"><img src="images/felix-cover.png" alt="The Felix logo, a black cat reaching for a ball of teal yarn, beside the words: One system for your events, state and work. Streams, caches, queues and counters, all on one replicated log. The yarn trails off into a dashed line, like records in a log." width="1280" height="640"></p>

*Felix: Design and Internals* explains how [Felix](https://github.com/GetFelix/felix) works and why it is built the way it is.
It follows the broker from one record's life to a cluster of brokers, and it quotes the real code.
It also explains the way that I think about distributed systems.
That includes how I approach the problems, with insights into safety, reliability, and performance.

## Who it is for

It is written for engineers evaluating Felix, for new contributors, and for anyone who wants to read the broker's source with a guide.
It assumes you know Rust.
It assumes nothing about Felix, and Part 1 introduces the ideas from distributed systems that the rest of the book uses.

## How it relates to the docs

[docs.getfelix.dev](https://docs.getfelix.dev) says how to use Felix and states its exact guarantees.
This book says how those guarantees are met, and why.
Where a chapter depends on a guarantee, it links to the docs instead of restating it.

## How to use this book

The book has ten parts, and each part opens with a short page saying what it covers.
Read Parts 1 and 2 first, in order.
Part 1 sets up the vocabulary the rest uses, and Part 2 follows one record through a broker, a stage per chapter.
From Part 3 on, you can enter the book anywhere and go straight to the part you need.
If you came for one question, the table on each part's opening page says which chapter answers it.
Each chapter's short answer is written so that you can stop there.

Two pages have a different shape from the rest.
The epilogue and 2.7 are summary pages: the epilogue, after the appendices, gathers the design rules the book keeps returning to, and 2.7 puts the stages of a record's path back together on one page, with the rules that keep its order.

## How each chapter works

Every chapter opens with one question and a *Terms used here* line, which links each term the chapter relies on to its entry in the [glossary](appendices/glossary.md).
It then answers the question in the same order:

- **The short answer**, in a few sentences.
- **How it works**: the mechanism, with a diagram where its shape matters.
- **Try it**, in some chapters: a lab, in which you run a local cluster and watch the mechanism happen.
- **The code**: short excerpts from the source, each followed by what to notice.
- **What goes wrong if you get this wrong**: the failure the design prevents.
- **Proving it**: the test that guards the behaviour, and a change you can make to watch that test fail. Where the change would show on a running cluster, a short paragraph, **What an operator would see**, says how.
- **Operating notes**, in some chapters: Felix's production advice on the chapter's topics, each note under its own heading, kept out of the explanation so it does not interrupt it.
- **Further reading** in the reference docs.
- **What comes next**: where the next chapter picks up.

## Conventions

<div class="in-production">

**In production:** a box like this one opens a section whose mechanism is a setting you choose. It says what Felix recommends you run. A chapter has at most two; its other advice is under "Operating notes", and [Appendix H](appendices/production-checklist.md) collects every box.

**Why:** The second half gives Felix's reason. Both come from Felix's own deployment docs, never from the book's judgment.

</div>

Code from Felix is shown as a numbered listing.
The caption under each one links to the exact lines it quotes, at the release this edition describes:

```rust
pub fn shard_for(shards: u32, routing_key: Option<&[u8]>) -> u32
```

<p class="listing-caption"><a class="listing-number">Listing 1.3.1</a>: A listing's number is its chapter, then its place in the chapter. <a class="listing-source">crates/…/routing.rs, lines 54 to 65</a></p>

The "Try breaking it" exercises ask you to change Felix on purpose and watch a test fail.
Code written for one of them is marked, so that you do not mistake it for the real thing:

```rust,broken
self.committed = self.committed.max(offset + 1);
```

Diagrams have their captions underneath, as listings do.

<div class="coming-change">

**Changing before 0.8.0:** a box like this one sits at the top of a chapter that describes something Felix has decided to change before the 0.8.0 release. It says what will change, and links to the Felix issue that decides it. The chapter still describes the release this edition is written against, and will be rewritten when the change lands.

</div>

## Running the code

Every excerpt is real Felix code, and every exercise runs against a checkout of Felix.
To follow along, clone Felix at the release this edition describes:

```sh
git clone --depth 1 --branch {{felix_ref}} https://github.com/GetFelix/felix
cd felix
cargo test -p felix-broker --lib
```

You need the Rust toolchain that Felix's `rust-toolchain.toml` names.

The book has two kinds of exercise.
A **Try breaking it** exercise, under "Proving it", asks you to change Felix on purpose and run one crate's tests, or one of Felix's own check scripts.
It needs no cluster and no network.
A **lab**, under "Try it", runs a small cluster on your machine and uses it with `felixctl`, Felix's command line.
Where a chapter is about the client, a lab may also run a short Rust program, which the chapter shows in full.
You build it in a new crate of your own, with Felix as a git dependency at the same release.
Every lab is checked against a real cluster at the release this edition describes, so its commands and outputs are the ones Felix prints.

### Running the labs

A lab needs Felix's broker, its local cluster tool `felix-cluster`, and `felixctl`, built from the same checkout.
It also needs `jq`, which reads the file the cluster tool writes, and a few labs use `curl`, `openssl` and `xxd`, which they say.
Build them once, from the root of the checkout.
The first build compiles all of Felix's dependencies and takes several minutes:

```sh
{{#include ../labs/setup.sh:build}}
```

Put the binaries on your `PATH`, in each terminal you use.
Cargo reports where it builds, so this works whatever your target directory is.
Run it from inside the checkout, because `cargo metadata` looks for Felix's manifest in the current directory:

```sh
{{#include ../labs/setup.sh:path}}
```

In one terminal, start a cluster and leave it running.
Both lines belong to that terminal, because the brokers read the two settings from its environment:

```sh
{{#include ../labs/setup.sh:up}}
```

`felix-cluster up` starts a control plane and the brokers on free local ports.
It creates a tenant `t1` with a namespace `ns`, and in it a durable stream, `orders`, and a cache, `users`.
The labs use these: `felix-cluster` places shards only while it starts, so a stream created later has no broker to serve it.
It keeps the brokers' data in a temporary directory, which it deletes when it stops.
The first line makes each log segment 1 MiB and stops Felix reserving a segment's disk space up front.
A default segment is 256 MiB, and a lab writes a few kilobytes.
A lab that needs more brokers, shards or copies says so, and gives the flags to add, such as `--nodes 3`.
When the cluster is up, `felix-cluster` prints the control plane's address, each broker's addresses, and the path of a session file that holds a token for the cluster.

In a second terminal, point `felixctl` at the cluster.
Set `PATH` there as well.
Run these lines in a directory of your choice, which need not be the checkout: they write two files there, and a lab's commands run from the same directory.
These commands come from Felix's own [felixctl guide](https://docs.getfelix.dev/getting-started/felixctl/):

```sh
{{#include ../labs/setup.sh:context}}
```

They save a `felixctl` context named `lab` and make it the current one, so the lab's commands need no connection flags.
The tokens last an hour; if a command stops authenticating, run these lines again.

When you are done, press Ctrl-C in the first terminal.
`felix-cluster` stops the brokers and deletes their data.
Then, in the directory where you ran them, remove the context and the two files:

```sh
{{#include ../labs/setup.sh:clean}}
```

Each lab starts from a fresh cluster, so stop the cluster between labs and start it again.

## This edition

This is the first edition, written for Felix 0.8.0.
Until 0.8.0 is released, it tracks the newest preview, Felix [{{felix_ref}}](https://github.com/GetFelix/felix/tree/{{felix_ref}}).
Every code excerpt and source link points at that preview.
Where Felix has decided to change something before 0.8.0, the chapter that describes it carries a "Changing before 0.8.0" box, like the one under [Conventions](#conventions).

## The appendices

The appendices are for looking things up.
[Appendix C](appendices/glossary.md), the glossary, defines every term the book uses and links each to the chapter that explains it.
[Appendix G](appendices/files-on-disk.md) lays out the files a broker keeps on disk.
The others are indexes built from the chapters each time the book is built: the tests the book cites, the source files it quotes, the settings, metrics, error codes and `felixctl` commands it names, the production checklist of every "In production" box, and every listing and figure.
Only the glossary and the file layout are written by hand.

## About the author

I'm Gabriel Loewen, and I designed and built Felix and maintain it.
I hold a Ph.D. in computer science, with research focused on cloud and distributed systems.
I have spent more than 25 years building software and systems that scale.
Felix started from a premise I wanted to test: that one append-only log can replace a separate system for each kind of data.
More about me, and how to get in touch, is on the [About page](https://getfelix.dev/about.html).

If something in this book is wrong, every page has an "edit this page" link, and corrections are welcome.

## Licence

Copyright © 2026 Gabriel Loewen.

The text of this book is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
Code excerpts are taken from Felix and stay under Felix's own licences: see [LICENSING.md](https://github.com/GetFelix/felix/blob/{{felix_ref}}/LICENSING.md).
