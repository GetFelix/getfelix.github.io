# Caches

> How does a key-value cache live entirely in a log?

*Terms used here:* [projection](../appendices/glossary.md#projection), [cache](../appendices/glossary.md#cache), [Raft group](../appendices/glossary.md#raft-group), [committed](../appendices/glossary.md#committed), [open term](../appendices/glossary.md#open-term), [read index](../appendices/glossary.md#read-index), [snapshot](../appendices/glossary.md#snapshot), [conditional write](../appendices/glossary.md#conditional-write), [time to live](../appendices/glossary.md#time-to-live).

## The short answer

A cache shard is a Raft group whose log holds commands: put, delete, add and a few of the group's own.
Every member applies the committed commands, in order, to a table in memory.
Applying depends on nothing but the command, its place in the log and the time its leader stamped on it.
So every member holds the same table, and a new leader answers exactly as the old one would have.

Time to live, conditional writes and "apply this request once" are all rules of that one function, and none of them needs a clock, a lock or a second store.

## How it works

[What Felix is for](../part1/what-felix-is-for.md) called every semantic a projection: a view computed from a log.
In the code a projection is a **state machine**, a value in memory with only one way to change it, a function that takes the next committed entry and updates the value.
[A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md) called running that function **applying** an entry.

If two members applied the same entries and ended with different values, a change of leader would change the answers you get.
So the function has to be deterministic.
This part looks at each projection as such a function, asking what its entries are, what it keeps, and what it may not look at.
The cache comes first because it is the plainest one.
You saw its put and its read, a few lines each, in [One kind of log, many semantics](../part1/one-log.md), and this chapter is the rest.

### The commands in the log

A cache shard's log holds six kinds of command.
Each command is one entry, which makes it one record of the segment store.

| Command | Written by | What applying it does |
| --- | --- | --- |
| `Put` | A client's put | Sets a key's value, if its condition holds |
| `Delete` | A client's delete | Removes a key, or one version of it |
| `Add` | A counter add | Adds a signed number to a counter. [Counters](counters.md) covers it |
| `Expire` | The leader | Removes one version of a key whose time ran out |
| `Retire` | A producer that is done | Drops the answers kept for that producer |
| `Watched` | The leader, while the shard is watched | Changes no key. [Cache watches](cache-watches.md) covers it |

The entry's payload is a version byte, a kind byte, then the command's fields at fixed widths, with the value last.
We spell the layout out explicitly because these bytes are durable.
A member that meets a version or a kind it does not know stops with an error.
Skipping the entry is never an option, since a member that skipped one would hold a different table from a member that applied it.

One field, the time, is not in the payload.
It is the record's own timestamp, the one every segment record has.

### The table

The state is four ordered maps.
The first holds the values, mapping each key to its value, a **version** and an expiry time.
A second, the expiring set, orders every value that expires by when, so the next one due is always first.
The other two are the counters, which hold each counter's sum, and the producers, which keep for each writer the answers its recent requests got.

We make a value's version the index of the `Put` entry that wrote it.
That choice costs nothing, and a later put always has a higher version.
Every member also assigns the same version, because the index is the entry's place in the one log, and that same number is the offset a watch reports for the change.

### Time without clocks

Members' clocks disagree, yet a value with a time to live has to expire at the same moment on every one of them.
That rules out asking a clock during apply.

Instead the leader **stamps** each entry as it writes it, using its own clock, held up so that the stamp never goes back along the log.
A put's expiry is its stamp plus its time to live, and the leader works that out once and stores it in the entry.
The **log's time** is the stamp of the last stamped entry a member has applied.
When apply judges an expiry, it goes by the entry's stamp and never by a clock.

```mermaid
sequenceDiagram
    participant C as Client
    participant L as Leader
    participant F as Followers
    C->>L: put k, time to live 30 s
    Note over L: stamp = later of my clock<br/>and the last stamp in the log
    L->>F: entry 41: put k, stamp 1000, expires at 1030
    Note over L,F: each member applies entry 41:<br/>k has version 41, and the log's time is 1000
    L-->>C: written, version 41
```

<p class="figure-caption">The leader reads its clock once, when it writes the entry. Every member then applies the same numbers.</p>

A new leader may have a slower clock than the one it replaced.
That is why its first stamp starts from the later of the last stamp it issued and the log's time, so it cannot stamp below an entry already in the log.
For the same reason, a member that restarted from a snapshot takes the log's time from the snapshot.

### Expiry is a delete the leader proposes

Nothing in apply removes a value just because time passed, so an expired value stays in the table until an entry removes it.

Getting that entry written is the leader's job, and it runs an **expiry task** for each cache shard it has open.
The task sleeps until the first value in the expiring set is due.
It then proposes an `Expire` command for each value that is due, up to 256 at a time.
It wakes when an entry is applied and when leadership changes, so an idle shard with nothing to expire costs nothing.

A put can reach the log ahead of the delete, and the new value must survive it.
So an `Expire` names the version the leader saw expire, and applying it removes the key only if the key still holds that version.

That still leaves a gap between the moment a value expires and the moment its delete commits, which we close with two rules.

The first is that a read never serves an expired value.
The leader judges a read at the later of its own clock and the log's time.
If only the clock says the value has expired, the leader commits the `Expire` first and answers afterwards, so that a later leader with a slower clock cannot find the key again.

The second is that an expired value is absent to every write: a put-if-absent takes the key, and a put or delete that names a version finds none.
Each of them judges expiry at its own entry's stamp.
This matters because a snapshot leaves out values that had expired at the log's time, which means a member restored from one lacks records that a member replaying the log still holds.
Both still give the same answers, since no write treats an expired value as present.

### Applying a write once

A leader can lose its term with a write in flight, and the write can commit under the next leader after the client was told the outcome is unknown.
That matters inside the cluster even before a client is involved, so every `Put`, `Delete` and `Add` carries a **request**: a producer id, a sequence number, and a floor.
The table keeps the answer each request got.
When the same request commits a second time, apply returns the kept answer and changes nothing.

Kept for ever, those answers would pile up without end.
The **floor**, which is the lowest sequence the producer still has no answer for, is how they get trimmed: applying a request drops that producer's answers below its floor.
A request that arrives below the floor was applied once already and its answer is gone, so it is answered `Forgotten` and not applied.
A producer that is finished sends `Retire`, which drops its answers and keeps its floor, raised past its last sequence.
A copy of an old request still on the network can commit after the retire, and the floor is what stops it from being applied.

At 0.8 a client's cache request carries no producer id.
The broker writes as one producer per start, with an id drawn at random and marked so that it can never collide with a client's.
So the guarantee you get covers a write that commits twice inside the cluster, but not a client that sends the request again, as [Caches and watches from a client](../part7/cache-and-watches.md), in Part 7, explains.

### One wait, and five answers

The caller needs to learn what its write did, and a write waits only once for that: for its entry to commit and be applied on the leader.
The leader then reads the kept answer for the request.

| Answer | Meaning |
| --- | --- |
| `Written` | A put wrote this version |
| `Removed` | A delete removed this version |
| `Absent` | A delete found no unexpired value |
| `Refused` | The condition did not hold. It carries the key's current version, if it has one |
| `Full` | The shard is at its size bound. Nothing was written |

A refused write is still an entry in the log, with an answer kept, so its retry is answered `Refused` too, even if the key has changed since.

### The bound

Every member holds the whole table in memory, and a member that falls far behind catches up from a snapshot of it, so the table can't be allowed to grow without limit.
A member takes no snapshot over 1 GiB, so a shard's values and counters are held under that.
A put or an add that would pass the bound is answered `Full`.

What counts against the bound is the bytes a snapshot would write for each value and counter.
A value counts only while it is unexpired at the write's stamp, so a member that restored a snapshot and one that replayed the log judge the same write alike.
We leave a sixteenth of the cap for the producers' floors and kept answers.

We made the bound a constant, not a setting, because two members with different bounds would give different answers to the same entry.

Deletes and expiries always apply, and they free the bytes of what they remove.
Counters are different: nothing frees a counter at 0.8, so a shard filled with counters stays full.

### Serving a request

```mermaid
flowchart TD
    R["cache request at a broker"] --> O{"does this broker lead<br/>the key's shard?"}
    O -->|"no"| F["forwarded to the leader"]
    O -->|"yes"| T{"is the term it was routed at<br/>the term open here now?"}
    F --> T
    T -->|"no"| N["refused as not ready:<br/>the client retries"]
    T -->|"yes, a write"| W["stamped, proposed,<br/>answered once applied"]
    T -->|"yes, a read"| X["read index round,<br/>then read the table"]
```

<p class="figure-caption">A cache request on the broker. Writes and reads both go to the shard's leader.</p>

A request reaches the group by the same two paths as a publish: a broker that leads the key's shard serves it, and any other broker forwards it to the one that does.
A request served locally must have been routed at the term the broker has open now, or it is refused as not ready.
A forwarded request is proposed at the term the leader leads when it arrives, as [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed for a publish.

A read does not rely on the leader's lease.
A read takes a read index, the round with a majority that [Reading safely](../part5/reading-safely.md) covered, waits until the leader has applied everything committed by then, and only then looks at the table.

A conditional put can also ask for a **lease token**, which the broker mints for whoever wins the write to a key and which is good at most until the value expires.
Winning the write is the check, so the broker mints the token only after the put has applied.
It takes the token's expiry from its clock before the write.
Since the leader stamps the entry later, the token never outlives the value.

### Compaction is a snapshot

A cache shard's log would grow for ever if nothing dropped it.
So each member, by itself, writes a snapshot of its table from time to time and drops the log the snapshot covers.
Because the snapshot writes nothing to the log, offsets never differ between members.
[Snapshots and catching up](../part5/snapshots-and-catching-up.md) covers when and how.

Writing a table of up to 1 GiB takes time, and apply must not wait for it.
So the build takes the maps as a frozen **base** while apply writes to a **delta** laid over it, and reads look in the delta first.
When the build is done, the delta is folded back into the base a piece at a time.
Outside a build there is no delta, so the table costs what plain maps cost.

In a cluster, a broker with no storage directory holds no cache shard and sends cache requests on to the shard's group.
A standalone broker with no disk keeps its cache in a plain map, which you lose when it stops.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
`felix-cluster up` has already created a cache for you, `users`.
`felixctl` can put, get and delete, but it does not show a version or take a condition, so this lab adds a small Rust program for those, with its source below.
Make a new crate with `cargo new cache-lab`, add these dependencies to its `Cargo.toml`, and save the program as `src/bin/cache-versions-and-conditions.rs`:

```toml
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread"] }
anyhow = "1"
```

Build it with `cargo build --release` and put `target/release` on `PATH`.

```rust
{{#include ../../labs/6.1-cache-versions-and-conditions/../rust/src/bin/cache-versions-and-conditions.rs}}
```

The program reads its connection settings from `lab.conf`, which this step writes next to the `brokers.pem` and `token.jwt` that the setup made:

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:connect}}
```

Put a value, then read it with its version:

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:put}}
```

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:get}}
```

You should see something like:

```text
{{#include ../../labs/6.1-cache-versions-and-conditions/sample/get.txt}}
```

The version is the index of the `Put` entry in the shard's log.
Yours will differ, because the log already holds entries from the cluster's start.
Write it down; the program saved it in a file called `first`.

Overwrite the key, and read it again:

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:overwrite}}
```

You should see something like:

```text
{{#include ../../labs/6.1-cache-versions-and-conditions/sample/overwrite.txt}}
```

The new value has a higher version, as the chapter says a later put always does.

Now try a conditional put that names the old version, the one you wrote down:

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:stale-put}}
```

You should see something like:

```text
{{#include ../../labs/6.1-cache-versions-and-conditions/sample/stale-put.txt}}
```

The write was answered `Refused`, and the answer carries the key's current version, which is the one the overwrite just wrote.
The chapter says a refused write is still an entry in the log, with its answer kept, but the lab cannot show you that, because `felixctl` has no command that reads a cache shard's log.

Put-if-absent is a condition too, and the key exists:

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:put-if-absent}}
```

You should see something like:

```text
{{#include ../../labs/6.1-cache-versions-and-conditions/sample/put-if-absent.txt}}
```

Delete the key, check that it is gone, and try again:

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:delete}}
```

You should see something like:

```text
{{#include ../../labs/6.1-cache-versions-and-conditions/sample/delete.txt}}
```

With no live value, the same put-if-absent is `Written`, at a version higher than any before it.

Last, write a key with a time to live of two seconds, and read it before and after it runs out:

```sh
{{#include ../../labs/6.1-cache-versions-and-conditions/steps.sh:ttl}}
```

You should see something like:

```text
{{#include ../../labs/6.1-cache-versions-and-conditions/sample/ttl.txt}}
```

The first read, a moment after the put, finds the value.
The read after the wait finds none, though you did not delete it: a read never serves an expired value.
Whether the leader's `Expire` had committed by then, or the read committed it, the output does not say.

What you saw is the chapter's table at work.
Every version is a position in one log, a condition is checked when the entry is applied, and expiry is an entry like any other.
## The code

### A request is applied once

This is the end of `CacheState::fold_in`, in `crates/server/felix-replication/src/raft/cache/state.rs`.
The lines above it handled the three commands that carry no request:

<!-- expect-end: Some(answer) -->
<!-- expect: let Request { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/cache/state.rs:292:305}}
```

Listing: A write is looked up before it is applied, and its answer is kept after.

What to notice:

- `seen` returns the kept answer, or `Forgotten` for a sequence below the producer's floor. Either way the function returns before `write`, so the table does not change.
- The answer is stored whatever it was. A `Refused` or a `Full` is kept like a `Written`, so a retry cannot succeed where the first attempt was refused.
- `floor.min(sequence)` never raises the floor past the request being applied, because that request's own answer was just stored and has to stay.

### Stamping

This is `Stamper::stamp`, in `crates/server/felix-replication/src/raft/propose.rs`.
The leader calls it as it hands a cache shard's commands to openraft:

<!-- expect-end: } -->
<!-- expect: pub(super) fn stamp( -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/propose.rs:370:385}}
```

Listing: Each command gets a stamp that never goes back, and a put's expiry is worked out from it.

What to notice:

- A member with no open term returns `None`, and nothing is written, since only a leader that is serving stamps.
- `at` starts from the later of the last stamp issued and the log's time. `cache::stamp` then takes the later of that and the clock.
- `unstamped.encode(at)` is where a put's time to live becomes an expiry time. From here on the entry holds only numbers that every member reads the same way.

### A read that finds an expired value

This is the loop in `Group::cache_read`, in `crates/server/felix-replication/src/raft/group.rs`:

<!-- expect-end: } -->
<!-- expect: loop { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group.rs:3028:3046}}
```

Listing: A read loops until the table holds a value or no value, committing an expiry in between if it has to.

What to notice:

- `cache_fresh` is the read index: it returns once this member is known to lead and has applied everything committed at that point.
- `Read::Expire` is the case where the leader's clock says the value is gone and the log's time does not. The read commits the delete and goes round again.
- The second pass takes a new read index. If this broker lost its term while the delete was committing, the read fails and does not answer from a table that is now behind.

## What goes wrong if you get this wrong

Suppose apply read a clock.
Two members apply the same put-if-absent a few milliseconds apart, on either side of a value's expiry, and one finds the key free while the other does not.
Their tables now differ, and which answer a client gets depends on who leads.

Or suppose an expiry named no version.
The leader sees `k` expire and proposes its delete, but a put of `k` reaches the log first.
That delete would then remove the new value, which a client was just told is written.
You make this change in the exercise below.

Answers that are never trimmed grow without bound.
Answers trimmed too soon cause trouble of their own: dropped without a floor, they let a copy of an old request that commits late be applied a second time.

And if the bound were a setting, one member configured with a larger one would apply a put that the others answer `Full`.
From that entry on, its table is not theirs.

## Proving it

The table's tests are in `crates/server/felix-replication/src/raft/cache/tests.rs`.
They call `apply` directly, so they need no group and no network:

```sh
cargo test -p felix-replication --features raft --lib raft::cache::tests::
```

`a_retry_of_each_write_kind_is_applied_once_and_gets_its_first_answer` commits a put, a delete, a conditional put and an add twice each, most with another writer's change in between.
`an_answer_below_the_floor_is_forgotten_not_applied_again` and `a_copy_that_commits_after_a_retire_is_not_applied_again` cover the floor.
`a_get_on_an_idle_group_never_returns_an_expired_key` covers a read on a shard whose log's time has stopped moving.
`a_write_past_the_bound_answers_full_on_every_member_alike` covers the bound.

Each test's doc comment names the invariant it stands for in Felix's TLA+ model of the cache, `docs/formal/FelixRaftCache.tla`.
The model is run in many configurations, some of which break one rule on purpose to show that the model checker notices.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

**Try breaking it.**
In `fold_in`, make an expiry remove whatever the key holds:

```rust,broken
let _ = version;
if self.entry(key).is_some() {
    self.remove(key);
}
```

Before you run it, predict what happens to a value written between the moment the leader sees a key expire and the moment its delete commits.

Run the tests again.
`a_refreshed_key_survives_its_expiry_delete` fails.
It writes `k` with a short life, lets the timer see version 1 expire, then puts `k` again before the delete arrives:

```text
  left: None
 right: Some(("new", 2))
```

The delete named version 1, and removed version 2.
The model has a configuration for exactly this mistake, `FelixRaftCacheExpiryUnconditional.cfg`.
Revert the change when you are done.

**What an operator would see.** Nothing on the brokers. A key refreshed just as it expired would be gone on the next read, though its put was acknowledged.

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Cache and counters", "How big a cache group gets" and "Serving a cache shard from its group": every rule in this chapter, with the model configuration behind each. Parts of this page are out of date at this release.
- [Cache](https://docs.getfelix.dev/features/cache/): the client's view of time to live, conditional writes and consistency.
- [One kind of log, many semantics](../part1/one-log.md) and [Caches and watches from a client](../part7/cache-and-watches.md): the put and the read in code, and the requests a client makes.

## What comes next

The table answers "what is the value now".
A cache also has to answer "tell me each time it changes", from any member and across a change of leader, and [Cache watches](cache-watches.md) covers that.
