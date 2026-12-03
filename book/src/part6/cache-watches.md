# Cache watches

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 2 lines here rest on the mechanism it replaces. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does a broker deliver every change to a key, in order, to a watcher that may reconnect anywhere?

*Terms used here:* [watch](../appendices/glossary.md#watch), [retained watch](../appendices/glossary.md#retained-watch), [resnapshot](../appendices/glossary.md#resnapshot), [cache](../appendices/glossary.md#cache), [member](../appendices/glossary.md#member), [snapshot](../appendices/glossary.md#snapshot), [read barrier](../appendices/glossary.md#read-barrier), [overflow policy](../appendices/glossary.md#overflow-policy).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A watcher that reconnects may land on any member of the cache shard's Raft group, so the members have to agree on what each change is and what it is numbered.
We get that from the log: a change is what one applied entry did to one key, and its offset is that entry's index.
Every member applies the same entries, so every member produces the same changes at the same offsets.
A member reports each change to the broker's **watch hub** while it still holds the lock on the cache's table, and the hub puts it on the queue of each watch that matches.

A watch joins by registering first and reading second, under that same lock, so that the values it is handed and the changes on its queue meet exactly, with nothing between them.
A watch that resumes from an offset is replayed the changes it missed, from a short memory the member keeps while a shard is watched or else from the member's own log.
When neither reaches back far enough, it is handed every current value again.

## How it works

[Caches](caches.md) covered the table a cache shard's members keep and the commands that change it, and here we take the broker's side of a watch.
What a client does with one is in [Caches and watches from a client](../part7/cache-and-watches.md), in Part 7.

### A change is an applied entry

A watch can stop on one member and carry on from the same offset on another only if both number the changes alike.
They do, because a change comes out of applying the log.
A member applies a cache shard's log one entry at a time, and applying a put, a delete or an expiry may change one key.
That is a **change**: the key, its new value or nothing for a removal, when the value expires, and an offset.

The offset is the index of the entry, which is also the version the put wrote, as [Caches](caches.md) showed.
One consequence may surprise you: offsets are sparse.
A watch on one key sees offsets 12, 40 and 41, because other keys, counter adds and Raft's own entries took the ones between, so a jump in a watch's offsets means nothing.
The other consequence is that offsets are the same everywhere.
Applying is deterministic, which means a follower makes the change at offset 40 that the leader made.

Not every entry makes a change.
A retry of a write already applied, a conditional write whose condition did not hold, and a delete of a key that has no value all leave the table as it was.
So they report nothing.
Neither does a counter add, which changes no key.

Only committed entries are applied, so a watch is never handed a change that a later leader could take back, whether it is served by a leader or a follower.

### The hub

Each change has to find the watches that want it, and it has to do so while the member is in the middle of applying an entry.
For that the broker has one **watch hub** for every cache watch it serves.
It keeps a list of watchers per cache shard, and each watcher has a filter and a bounded queue.

```mermaid
flowchart LR
    A["member applies entry 41:<br/>put user/7"] -->|"under the table's lock"| H["watch hub,<br/>shard 2's watchers"]
    H --> K["watch on key user/7<br/>queue"]
    H --> P["watch on prefix user/<br/>queue"]
    H -. "no match" .-> O["watch on key order/3"]
    K --> EK["event stream"]
    P --> EP["event stream"]
```

<p class="figure-caption">One applied entry, offered to the watchers of its shard. A watch on another key is never looked at.</p>

A filter is one exact key or one prefix.
The watchers of an exact key are indexed by that key, so a write is offered to the watchers of its own key and to the prefix watchers, and to nobody else.

A watch belongs to one shard.
Since a prefix can span every shard of a cache, a client that watches a prefix opens one watch per shard, as [Caches and watches from a client](../part7/cache-and-watches.md) explains.

The member reports with the table's write lock still held.
The join depends on that, and it puts a duty on the hub: it must never wait.
So every enqueue is a try, as in [Fanout](../part2/fanout.md).

### A slow watcher is ended

<div class="in-production">

**In production:** set `FELIX_CACHE_WATCH_MAX_BYTES_TOTAL` along with the other broker-wide totals, and size the memory limit above their sum. See [Memory](https://docs.getfelix.dev/deployment/production/#memory).

**Why:** Each watch may queue 1,024 changes and 64 MiB of keys and values (`FELIX_CACHE_WATCH_MAX_BYTES`), so the worst case grows with the number of watches. The total is unset by default. If you set it, a memory spike becomes watches ended as lagged, and each of those resumes without a gap.

</div>

A watcher that reads slowly fills its queue, which we bound twice, by 1,024 changes and by the bytes of the keys and values it holds.
When a change does not fit, a stream's overflow policy would drop it and move on.
A watch cannot do that, because its offsets are sparse and a watcher could not tell a dropped change from another key's traffic.

So the hub ends the watch.
It records the offset of the first change it could not queue and closes the queue.
The task that writes the watch's event stream drains what was queued, then sends `cache_watch_lagged` with that offset.
When the client watches again from there, the resume described below fills the gap.
Meanwhile the writer that applied the entry never waited, and the other watchers got their change.

### Joining without a gap

If a new watch gets wrong where its live changes start, or what it should already know below that point, a write can fall between the two and be lost.
To make them agree we use the same order as [Subscribing](../part2/subscribing.md).

```mermaid
sequenceDiagram
    participant W as Watch handler
    participant H as Watch hub
    participant T as Table, under its lock
    participant A as Apply
    W->>H: 1. register the watcher
    A->>T: apply entry 40
    T->>H: change at 40, queued
    W->>T: 2. read the applied edge and the matching values
    T-->>W: edge 41, values as of 40
    A->>T: apply entry 41
    T->>H: change at 41, queued
    Note over W: 3. hand out the values, then the queue,<br/>skipping queued changes below 41
```

<p class="figure-caption">A join. The change at 40 arrived twice, in the values and on the queue, and the queued copy is dropped by its offset.</p>

1. The watch handler registers the watcher. From here on, every change the member applies is on the queue, or ends the watch as lagged.
2. It reads the **applied edge**, which is one past the last entry the member has applied, under one hold of the table's lock, together with every value the filter takes.
3. It hands out the values first and then follows the queue, skipping any queued change below the edge because that change is already in the values.

An apply holds the write lock while it changes the table and reports, so the join can never catch a change half way.
Every change below the edge is in the values, and every change at or past it is on the queue.

We take the applied edge here and not the commit index.
An entry that is committed and not yet applied is in no value the join hands out.
Its change therefore has to arrive at or past the edge, or it would be skipped as a duplicate and lost.

A plain watch hands out no values and starts at the edge.
A **retained** watch hands out every matching value, oldest version first, and its confirmation tells you how many are coming.

### Any member serves a watch

A group's leader can change while a watch is open.
Nothing about a change needs the leader, though, since a follower applies the same committed entries.
So we let whichever member of the group the client reached serve the watch, as long as that member hears a leader, and the watch keeps going, untouched, when the group's leader changes.

The catch is that a follower can be behind.
Its applied edge may trail a put the leader has already acknowledged, and a retained watch that read the table at once could hand out a value older than one the client just wrote.
That is why a retained watch waits at the read barrier of [Reading safely](../part5/reading-safely.md): the member applies everything that was committed when the watch began, and only then reads the edge.
A plain watch needs no wait, because a change it has not seen yet is committed and will arrive.

A member that hears no leader is another matter.
It cannot say its table is current, a watch on it would go quiet, and a quiet watch looks exactly like a quiet key.
So the broker ends every watch of that shard at the member's edge, reporting the shard as moved with no broker named, and the client carries on from that offset on whichever member answers.

### Resuming from an offset

A watch that ended, for whatever reason, has missed every change since, so it resumes with `from_offset`, the first offset it has not seen.
The member has three ways to answer and tries them in order.

```mermaid
flowchart TD
    R["resume from offset f"] --> K{"kept changes<br/>reach back to f?"}
    K -->|"yes"| P["replay them, then live"]
    K -->|"no"| S{"member's snapshot<br/>already covers f?"}
    S -->|"no"| L["fold the log above the snapshot,<br/>keep the changes from f, then live"]
    S -->|"yes"| N["resnapshot: every current value,<br/>then live"]
```

<p class="figure-caption">The three answers to a resume. Each ends at the edge the join read, where live changes take over.</p>

The cheapest answer comes from the kept changes.
While a shard is watched, each member holds its latest changes in memory: up to 4,096 of them, or 1 MiB counting each change's key, value and slot.
The oldest is dropped to make room, and the offset just past the last one dropped is the **floor**.
Every change from the floor on is held, so a replay from there is exact, and a resume at or above the floor is answered from memory.

A resume from below the floor, or on a member that kept nothing, is replayed from the member's Raft log.
The member reads its stored snapshot into a copy of the table, applies the entries above it to that copy up to the edge, and keeps the changes from `from_offset` on.
Because applying is deterministic, the copy makes the changes the live table made.
At most two such replays run on a group at once, and the rest queue.

The log has a limit too, since a member drops its log below its snapshot, as [Snapshots and catching up](../part5/snapshots-and-catching-up.md) showed.
A resume from at or below the snapshot's entry asks for changes that no longer exist as entries.
What you get then is a resnapshot: the member hands out every matching current value, flagged as such, and then live changes.
The client loses the intermediate values and the deletes, and ends with the right state.

There are two further cases.
A value bigger than the 1 MiB bound is never kept, though it still reaches live watches, and the floor moves past it.
And a resume from past the member's edge names an offset another member gave out, which means this one is behind.
It waits to apply that far, and answers `not_ready` if it cannot in time.

### Making every member remember

A client that lost its broker resumes on a different member, and the resume is cheap only if that member was keeping changes too, though no watch was ever open on it.

A member starts keeping changes by itself in two cases, when a watch on it takes a change and when a watch on it ends or resumes.
It keeps going for five minutes after the last of those.

That does nothing for the other members, so for them we use a log entry, the **watched entry**.
It changes no key, no answer and no version.
Every member that applies it keeps changes from that entry on, until ten minutes past the time the leader stamped on it.

A member serving a watch has the leader append one.
A leader appends it itself.
A follower asks its leader with a peer message, and asks again every 10 seconds until one is applied.
The leader appends another only when the last has less than five minutes left.
The price is about one extra entry every five minutes for a watched shard, and none for an unwatched one.

How long a watched entry lasts is a function of the applied entries.
So we carry it in the snapshot.
A member that restarts or installs a snapshot inside that time keeps changes again from just past the snapshot.

### What ends a watch on the broker

| What happened | What the watch gets | Where it resumes |
| --- | --- | --- |
| Its queue filled | `cache_watch_lagged` | The first change it missed, usually replayed |
| The member installed a snapshot | `cache_watch_lagged`, at the old edge | A resnapshot: the snapshot covers that offset |
| The member stopped hearing a leader | `shard_moved` with no broker named, or `cache_watch_lagged` for a client that does not follow moves | The member's edge, on any member |
| The shard moved off this broker | `shard_moved` | The offset it names |
| Its credential was revoked or expired | An `error` with the code `revoked` | Under a new token |

You won't find a restart in the table, because it closes the connection.
The restarted member has lost the changes it kept, so a resume from below where it starts keeping again comes from its log.

An unwatched shard pays only one check per applied entry.
The hub counts the broker's watchers, and while there are none and the member is not keeping changes, apply builds no change at all.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.

`felixctl` can watch a prefix, but its `--from` flag needs `--key`, so it can only resume a watch of one exact key.
To resume the prefix watch, this lab uses a small Rust program.
Make a new crate with `cargo new watch-lab`, add these dependencies to its `Cargo.toml`, and save the program as `src/bin/watch-a-prefix.rs`:

```toml
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread"] }
anyhow = "1"
```

Build it with `cargo build --release` and put `target/release` on `PATH`.

```rust
{{#include ../../labs/6.2-watch-a-prefix/../rust/src/bin/watch-a-prefix.rs}}
```

Put two values in the `users` cache, so there is something to hold before the watch begins:

```sh
{{#include ../../labs/6.2-watch-a-prefix/steps.sh:seed}}
```

You should see something like:

```text
{{#include ../../labs/6.2-watch-a-prefix/sample/seed.txt}}
```

In a third terminal, with the same `PATH` and in the directory the setup ran in, start a retained watch on the prefix `user/`.
It stops after five changes, and `tee` saves them in `watch.jsonl`:

```sh
{{#include ../../labs/6.2-watch-a-prefix/steps.sh:watch}}
```

It prints the two current values at once, oldest version first, and waits.
Back in the second terminal, change some keys:

```sh
{{#include ../../labs/6.2-watch-a-prefix/steps.sh:change}}
```

You should see something like:

```text
{{#include ../../labs/6.2-watch-a-prefix/sample/change.txt}}
```

The watch prints each matching change as it arrives, and exits after the fifth.
Look at the third terminal.
You should see something like:

```text
{{#include ../../labs/6.2-watch-a-prefix/sample/watch.txt}}
```

The first two lines are the retained values and the other three are live changes, among them the delete of `user/2`, which is a change with no value.
You won't see the put to `order/1`, which is outside the prefix, or the delete of `user/9`, which had no value and so changed nothing.
The offsets rise with gaps, and yours may differ.

No watch is running now.
Make some changes it will miss:

```sh
{{#include ../../labs/6.2-watch-a-prefix/steps.sh:miss}}
```

You should see something like:

```text
{{#include ../../labs/6.2-watch-a-prefix/sample/miss.txt}}
```

Write the connection settings for the program, next to the `brokers.pem` and `token.jwt` that the setup made:

```sh
{{#include ../../labs/6.2-watch-a-prefix/steps.sh:connect}}
```

Now resume the prefix watch from one past the last offset the first watch printed:

```sh
{{#include ../../labs/6.2-watch-a-prefix/steps.sh:resume}}
```

You should see something like:

```text
{{#include ../../labs/6.2-watch-a-prefix/sample/resume.txt}}
```

All three changes under `user/` arrive, in order, including the delete of `user/3`.
`resnapshot: false` says these are the missed changes themselves, not a copy of the current values.
The put to `order/2` is still filtered out.

`felixctl` can resume a single key from the same offset:

```sh
{{#include ../../labs/6.2-watch-a-prefix/steps.sh:resume-key}}
```

You should see something like:

```text
{{#include ../../labs/6.2-watch-a-prefix/sample/resume-key.txt}}
```

This is [Resuming from an offset](#resuming-from-an-offset) at work.
A member that served a watch keeps the shard's changes for a while after it ends, so if you resume promptly you are replayed from memory, and if you resume later, from the member's log.
The output does not say which answered.
Either way, the offset you saved was enough, because each change sits at the index of the entry that made it.

## The code

### What counts as a change

This is the end of `CacheState::apply_reporting`, in `crates/server/felix-replication/src/raft/cache/state.rs`.
By this point the command is a put, a delete or an expiry, and `key` is the key it names:

<!-- expect-end: answer -->
<!-- expect: let was = self.entry(key).is_some(); -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/cache/state.rs:237:263}}
```

Listing: A change is built from what the entry did to the table, and kept while the shard is watched.

What to notice:

- The change is read from the table after the entry was applied, not from the command. `entry.version == index` says this entry wrote the value, so a refused put and a retry fall to the last arm and report nothing.
- `None if was` is a removal, where the key had a value and now has none. A delete of an absent key had no `was`.
- `report` is the hub, and it answers whether a watch of this shard was there, which is what starts the member keeping changes, with its floor at this entry.
- Nothing here reads a clock. Since `stamp` is the leader's time on the entry, the five minutes a change opens are measured in the log's time.

### Never waiting on a watcher

This is `offer`, in `crates/server/felix-broker/src/cache/watch.rs`.
The hub calls it for the watchers of one key, and again for the shard's prefix watchers:

<!-- expect-end: } -->
<!-- expect: fn offer(watchers: &mut Vec<Watcher>, event: &CacheChangeEvent) -> usize { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/cache/watch.rs:377:397}}
```

Listing: One change offered to a list of watchers, with no wait anywhere.

What to notice:

- The caller holds the table's lock, so there is no `.await` anywhere in the function. `try_reserve` takes a slot without waiting, and `try_hold` checks the byte bound.
- A queue that is full, by count or by bytes, calls `lag`, which stores the change's offset as the watch's lag offset and returns `false`, so `retain` drops the watcher and its queue closes.
- If the queue is closed, the client went away, and that watcher is dropped too, with no lag recorded.

### The floor moves with every drop

This is `Recent::push` and `drop_oldest`, in `crates/server/felix-replication/src/raft/cache/recent.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn push(&mut self, change: Change) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/cache/recent.rs:99:122}}
```

Listing: Keeping a change, and moving the floor past each one dropped.

What to notice:

- `push` makes room before adding the change, so the kept changes never pass either bound.
- `drop_oldest` moves `floor` to one past the change it dropped. For any offset under the floor, `since`, just below, answers `None`, and that `None` is what sends a resume to the log.
- A change too big to keep clears everything and puts the floor past itself, so a resume from that change is never answered with a replay that leaves it out.

## What goes wrong if you get this wrong

Suppose a watch read the values before registering.
A put applied between the read and the registration would be in neither the values nor the queue.
If that key never changed again, the watcher would hold a stale value and nothing would tell it.

Dropping from a full queue is no safer.
A watcher sees jumps in its offsets all the time, so a dropped change would be a miss with no sign of it.
A full queue therefore has to end the watch and say where.

The floor can go wrong too.
If the kept changes forgot a change and still claimed to reach back past it, a resume would be replayed with a hole.
The client, believing it had seen every change, would keep a wrong copy of a key until the key was written again.
The exercise below makes this mistake.

## Proving it

The hub's tests are in `crates/server/felix-broker/src/cache/watch/tests.rs`:

```sh
cargo test -p felix-broker --lib cache::watch::
```

`overflow_ends_the_watch_and_names_the_first_missed_offset` fills a watcher's queue and checks the lag offset.
`a_watch_over_its_byte_bound_ends_lagged` does the same by bytes.

The members' side is tested on small Raft groups in one process, in `crates/server/felix-replication/src/raft/tests/cache/watch.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::cache::watch::
```

`a_watch_joins_at_the_applied_edge_and_loses_no_write` joins while writes land, and checks every one arrives once.
`a_resume_on_a_new_leader_after_a_failover_is_replayed` checks that the watched entry made the new leader keep changes.
`a_resume_from_below_the_snapshot_is_resnapshotted` covers the last answer.

`a_mark_records_from_its_entry_for_its_life`, in the same file, checks that a watched entry starts a member keeping changes at its own index, for its whole life.
The watched entry is not in Felix's TLA+ model of the cache, `docs/formal/FelixRaftCache.tla`, so these tests are what check it.

**Try breaking it.**
In `Recent::drop_oldest`, delete the line that moves the floor:

```rust,broken
if let Some(oldest) = self.changes.pop_front() {
    self.bytes -= oldest.cost();
}
```

Before you run it, predict what a resume gets when it asks for a change that was dropped.

Run the tests of the kept changes:

```sh
cargo test -p felix-replication --features raft --lib raft::cache::recent::
```

One fails, `a_replay_from_below_the_floor_is_refused`.
It keeps three changes of five, then asks for a replay from offset 20, which was dropped:

```text
  left: Some([30, 40, 50])
 right: None
```

The replay should have been refused and the resume sent to the log.
Instead it was answered with the changes at 30, 40 and 50, and the change at 20 is missing with no error.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker, though a client that resumed after a busy spell would hold a stale value for some key until that key was written again.

## Operating notes

### Watch for lagged watches

<div class="in-production">

**In production:** chart `felix_cache_watch_lagged_total` and `felix_cache_watch_queue_bytes`. See [Memory](https://docs.getfelix.dev/deployment/production/#memory) and `FELIX_CACHE_WATCH_MAX_BYTES` in the [environment variable reference](https://docs.getfelix.dev/reference/environment-variables/).

**Why:** A watch ended as lagged resumes by itself, so these numbers are the only place a slow watcher shows up. If the rate is steady, some consumer cannot keep up with the keys it watches.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Serving a cache shard from its group": the watch rules in full, with what each member keeps and when. Parts of this page are out of date at this release.
- [Keyed Watch](https://docs.getfelix.dev/features/cache/#7-keyed-watch): the watch from an application's side.

## What comes next

A watch reports what each entry did to a key's value.
[Counters](counters.md) covers the other kind of entry in a cache shard's log: a signed delta, folded into a sum that every member agrees on.
