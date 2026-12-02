# Caches

> How does a key-value cache live entirely in a log?

*Terms used here:* [projection](../appendices/glossary.md#projection), [cache](../appendices/glossary.md#cache), [Raft group](../appendices/glossary.md#raft-group), [committed](../appendices/glossary.md#committed), [open term](../appendices/glossary.md#open-term), [read index](../appendices/glossary.md#read-index), [snapshot](../appendices/glossary.md#snapshot), [conditional write](../appendices/glossary.md#conditional-write), [time to live](../appendices/glossary.md#time-to-live).

## The short answer

A cache shard is a Raft group whose log holds commands: put, delete, add and a few of the group's own.
Every member applies the committed commands, in order, to a table in memory.
Nothing a member does while applying depends on anything but the command, its place in the log and the time its leader stamped on it.
So every member holds the same table, and a new leader answers exactly as the old one would have.

Time to live, conditional writes and "apply this request once" are all rules of that one function.
None of them needs a clock, a lock or a second store.

## How it works

[What Felix is for](../part1/what-felix-is-for.md) called every semantic a projection: a view computed from a log.
In the code a projection is a **state machine**.
It is a value in memory with one way to change it, a function that takes the next committed entry and updates the value.
[A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md) called running that function **applying** an entry.

The function has to be deterministic.
Two members that apply the same entries must end with the same value, or a change of leader would change the answers.
This part looks at each projection as such a function: what its entries are, what it keeps, and what it may not look at.
The cache is the plainest one, so it comes first.
[One kind of log, many semantics](../part1/one-log.md) showed its put and its read in a few lines each, and this chapter is the rest.

### The commands in the log

A cache shard's log holds six kinds of command.
Each is one entry, and so one record of the segment store.

| Command | Written by | What applying it does |
| --- | --- | --- |
| `Put` | A client's put | Sets a key's value, if its condition holds |
| `Delete` | A client's delete | Removes a key, or one version of it |
| `Add` | A counter add | Adds a signed number to a counter. [Counters](counters.md) covers it |
| `Expire` | The leader | Removes one version of a key whose time ran out |
| `Retire` | A producer that is done | Drops the answers kept for that producer |
| `Watched` | The leader, while the shard is watched | Changes no key. [Cache watches](cache-watches.md) covers it |

The entry's payload is a version byte, a kind byte, then the command's fields at fixed widths, with the value last.
The layout is explicit because the bytes are durable.
A member that meets a version or a kind it does not know stops with an error.
It never skips the entry, because a member that skipped one would hold a different table from a member that applied it.

One field is not in the payload: the time.
It is the record's own timestamp, the one every segment record has.

### The table

The state is four ordered maps:

- **Values.** Each key maps to its value, a **version** and an expiry time.
- **Expiring.** Every value that expires, ordered by when, so the next one due is always first.
- **Counters.** Each counter's sum.
- **Producers.** For each writer, the answers its recent requests got.

A value's version is the index of the `Put` entry that wrote it.
That choice costs nothing and gives three things.
A later put always has a higher version.
Every member assigns the same version, because the index is the entry's place in the one log.
And the version is also the offset a watch reports for the change.

### Time without clocks

A value with a time to live has to expire at the same moment on every member.
Members' clocks disagree, so apply cannot ask one.

Instead the leader **stamps** each entry as it writes it.
The stamp is the leader's clock, held up so that it never goes back along the log.
A put's expiry is its stamp plus its time to live, worked out once, by the leader, and stored in the entry.
The **log's time** is the stamp of the last stamped entry a member has applied.
Apply judges every expiry by the entry's stamp and never by a clock.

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
Its first stamp starts from the later of the last stamp it issued and the log's time, so it cannot stamp below an entry already in the log.
A member that restarted from a snapshot takes the log's time from the snapshot, for the same reason.

### Expiry is a delete the leader proposes

Nothing in apply removes a value because time passed.
An expired value stays in the table until an entry removes it.

The leader runs an **expiry task** for each cache shard it has open.
The task sleeps until the first value in the expiring set is due.
It then proposes an `Expire` command for each value that is due, up to 256 at a time.
It wakes when an entry is applied and when leadership changes, so an idle shard with nothing to expire costs nothing.

An `Expire` names the version the leader saw expire.
Applying it removes the key only if the key still holds that version.
A put can reach the log ahead of the delete, and the new value must survive it.

That leaves a gap between the moment a value expires and the moment its delete commits.
Two rules close it.

**A read never serves an expired value.**
The leader judges a read at the later of its own clock and the log's time.
If only the clock says the value has expired, the leader commits the `Expire` first and answers afterwards.
A later leader with a slower clock then cannot find the key again.

**An expired value is absent to every write.**
A put-if-absent takes the key, and a put or delete that names a version finds none.
Each judges expiry at its own entry's stamp.
A snapshot leaves out values that had expired at the log's time, so a member restored from one lacks records that a member replaying the log still holds.
Because no write treats an expired value as present, both give the same answers.

### Applying a write once

Every `Put`, `Delete` and `Add` carries a **request**: a producer id, a sequence number, and a floor.
The table keeps the answer each request got.
When the same request commits a second time, apply returns the kept answer and changes nothing.

That matters inside the cluster even before a client is involved.
A leader can lose its term with a write in flight, and the write can commit under the next leader after the client was told the outcome is unknown.

The answers cannot be kept for ever.
The **floor** is the lowest sequence the producer still has no answer for.
Applying a request drops that producer's answers below its floor.
A request that arrives below the floor is answered `Forgotten` and not applied: it was applied once already, and its answer is gone.
A producer that is finished sends `Retire`, which drops its answers and keeps its floor, raised past its last sequence.
A copy of an old request still on the network can commit after the retire, and the floor is what stops it from being applied.

At 0.8 a client's cache request carries no producer id.
The broker writes as one producer per start, with an id drawn at random and marked so that it can never collide with a client's.
So the guarantee covers a write that commits twice inside the cluster.
It does not cover a client that sends the request again, as [Caches and watches from a client](../part7/cache-and-watches.md), in Part 7, explains.

### One wait, and five answers

A write waits once: for its entry to commit and be applied on the leader.
The leader then reads the kept answer for the request, which is how the caller learns what the write did.

| Answer | Meaning |
| --- | --- |
| `Written` | A put wrote this version |
| `Removed` | A delete removed this version |
| `Absent` | A delete found no unexpired value |
| `Refused` | The condition did not hold. It carries the key's current version, if it has one |
| `Full` | The shard is at its size bound. Nothing was written |

A refused write is still an entry in the log, with an answer kept.
Its retry is answered `Refused` too, even if the key has changed since.

### The bound

Every member holds the whole table in memory, and a member that falls far behind catches up from a snapshot of it.
A member takes no snapshot over 1 GiB, so a shard's values and counters are held under that.
A put or an add that would pass the bound is answered `Full`.

The bound counts the bytes a snapshot would write for each value and counter.
A value counts only while it is unexpired at the write's stamp, so a member that restored a snapshot and one that replayed the log judge the same write alike.
A sixteenth of the cap is left for the producers' floors and kept answers.

The bound is a constant, not a setting.
Two members with different bounds would give different answers to the same entry.

Deletes and expiries always apply, and free the bytes of what they remove.
Nothing frees a counter at 0.8, so a shard filled with counters stays full.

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

A request reaches the group by the same two paths as a publish.
A broker that leads the key's shard serves it, and any other broker forwards it to the one that does.
A request served locally must have been routed at the term the broker has open now, or it is refused as not ready.
A forwarded request is proposed at the term the leader leads when it arrives, as [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed for a publish.

A read does not rely on the leader's lease.
It takes a read index, the round with a majority that [Reading safely](../part5/reading-safely.md) covered, and waits until the leader has applied everything committed by then.
Only then does it look at the table.

A conditional put can also ask for a **lease token**: a token the broker mints for whoever wins the write to a key, good at most until the value expires.
Winning the write is the check, so the broker mints the token only after the put has applied.
It takes the token's expiry from its clock before the write.
The leader stamps the entry later, so the token never outlives the value.

### Compaction is a snapshot

A cache shard's log would grow for ever if nothing dropped it.
Each member, by itself, writes a snapshot of its table from time to time and drops the log the snapshot covers.
The snapshot writes nothing to the log, so offsets never differ between members.
[Snapshots and catching up](../part5/snapshots-and-catching-up.md) covers when and how.

Writing a table of up to 1 GiB takes time, and apply must not wait for it.
So the build takes the maps as a frozen **base**, and apply writes to a **delta** laid over it.
Reads look in the delta first.
When the build is done, the delta is folded back into the base a piece at a time.
Outside a build there is no delta, and the table costs what plain maps cost.

A broker with no storage directory holds no cache shard in a cluster, and sends cache requests on to the shard's group.
A standalone broker with no disk keeps its cache in a plain map, which is lost when it stops.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.
`felix-cluster up` has already created a cache for you, `users`.
`felixctl` can put, get and delete, but it does not show a version or take a condition, so this lab adds a small Rust program for those.
Its source is below.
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

The write was answered `Refused`.
The answer carries the key's current version, which is the one the overwrite just wrote.
The chapter says a refused write is still an entry in the log, with its answer kept.
The lab cannot show that, because `felixctl` has no command that reads a cache shard's log.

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
The read after the wait finds none, though you did not delete it.
A read never serves an expired value.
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
- `floor.min(sequence)` never raises the floor past the request being applied. Its own answer was just stored, and has to stay.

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

- A member with no open term returns `None`, and nothing is written. Only a leader that is serving stamps.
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

**Apply reads a clock.**
Two members apply the same put-if-absent a few milliseconds apart, on either side of a value's expiry.
One finds the key free and the other does not.
Their tables now differ, and which answer a client gets depends on who leads.

**An expiry that names no version.**
The leader sees `k` expire and proposes its delete.
A put of `k` reaches the log first.
A delete that named no version would remove the new value, which a client was just told is written.
The exercise below makes this change.

**Answers that are never trimmed, or trimmed too soon.**
Kept for ever, the answers grow without bound.
Dropped without a floor, a copy of an old request that commits late is applied a second time.

**A bound that is a setting.**
One member configured with a larger bound applies a put that the others answer `Full`.
From that entry on, its table is not theirs.

## Proving it

The table's tests are in `crates/server/felix-replication/src/raft/cache/tests.rs`.
They call `apply` directly, with no group and no network:

```sh
cargo test -p felix-replication --features raft --lib raft::cache::tests::
```

`a_retry_of_each_write_kind_is_applied_once_and_gets_its_first_answer` commits a put, a delete, a conditional put and an add twice each, most with another writer's change in between.
`an_answer_below_the_floor_is_forgotten_not_applied_again` and `a_copy_that_commits_after_a_retire_is_not_applied_again` cover the floor.
`a_get_on_an_idle_group_never_returns_an_expired_key` covers a read on a shard whose log's time has stopped moving.
`a_write_past_the_bound_answers_full_on_every_member_alike` covers the bound.

Each test's doc comment names the invariant it stands for in Felix's TLA+ model of the cache, `docs/formal/FelixRaftCache.tla`.
The model is run in many configurations, and some of them break one rule on purpose to show that the model checker notices.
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
[Cache watches](cache-watches.md) covers the other question a cache answers: "tell me each time it changes", from any member, across a change of leader.
