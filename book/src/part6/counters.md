# Counters

> How is a counter kept consistent across failover, and when can it count twice?

*Terms used here:* [counter](../appendices/glossary.md#counter), [cache](../appendices/glossary.md#cache), [Raft group](../appendices/glossary.md#raft-group), [committed](../appendices/glossary.md#committed), [read index](../appendices/glossary.md#read-index), [snapshot](../appendices/glossary.md#snapshot), [unknown outcome](../appendices/glossary.md#unknown-outcome).

## The short answer

A counter is a signed sum kept in a cache shard's state.
An add is one entry in that shard's log, and every member of the shard's Raft group applies the committed adds in the same order.
So every member holds the same sum, and a new leader holds every add that was acknowledged before it serves.
No add that was answered is ever lost or applied twice by the group.

A counter can still count twice, in one case.
A client whose add ended with an unknown outcome may send it again, and the shard has no way to tell the second from a new add.
A counter is consistent, and its adds are at least once.

## How it works

[One kind of log, many semantics](../part1/one-log.md) showed the cache: a log of puts and deletes, applied to a table that every member keeps in memory.
[Caches](caches.md) covers that table in depth.
A counter lives in the same state and the same log, and this chapter covers what is different about it.

### A sum, not a value

A cache value is replaced by each put.
A counter is changed by each **add**, which carries a signed 64-bit **delta**.
The shard keeps one signed 64-bit sum for each counter key, starting from zero at the first add.

An add is answered with the sum after it.
Adding and learning the total is therefore one request, and no reader can see a state between the two.
That is what a rate limit needs: "add one, and tell me whether I am over" has no gap for another caller to slip into.

Three details follow from the code.

- **A sum saturates.** An add that would pass the largest or smallest 64-bit value stops there. It does not wrap round to the other end.
- **A counter that was never added to is absent.** A read answers nothing for it, which is a different answer from a sum of zero.
- **A counter and a cache value are separate.** They may share a key, and neither affects the other. They are kept in two maps of the same state.

A counter key is routed as a cache key is.
It hashes to one of its cache's shards with the modulo mapping, and that shard's leader takes the add.
A broker that does not lead the shard forwards the add there, as it forwards a put.

### One log for values and sums

A cache shard's Raft group has one log.
It holds puts, deletes and adds, in the order the leader proposed them.

```mermaid
flowchart LR
    L0["4: put a = 1"] --> L1["5: add n, +1"] --> L2["6: add n, +2"] --> L3["7: delete a"] --> L4["8: add n, -1"]
    L4 -.->|"applied in order<br/>on every member"| S["state:<br/>values: none<br/>counters: n = 2"]
```

<p class="figure-caption">A cache shard's log, with adds among its puts and deletes. Every member applies the same entries and holds the same sum.</p>

A sum is a **fold** over the adds: start at zero, and apply each delta in log order.
Folding is what makes a counter safe to replicate.
The members do not exchange sums.
They agree on the log, as [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md) showed, and each one works the sum out for itself.
Two members that have applied the same entries hold the same sum, exactly.

An add reads no clock and nothing outside the state, so there is nothing for two members to disagree about.
Saturation is part of that: every member stops at the same bound, at the same entry.

### Across a failover

A leader answers an add only once its entry is committed and applied.
A committed entry is on a majority, and any later leader has it.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as Leader A
    participant B as Follower B
    participant D as Follower D
    C->>A: add n, +5
    A->>B: entry 9: add n, +5
    A->>D: entry 9: add n, +5
    B-->>A: written
    Note over A: committed on A and B: apply, n = 5
    A-->>C: sum 5
    Note over A: fails
    Note over B,D: B is elected, and holds entry 9
    C->>B: read n
    B-->>C: 5
```

<p class="figure-caption">An answered add survives its leader. The new leader was elected with the entry in its log, and applies it before it serves.</p>

[Terms, leases and fences](../part5/terms-leases-and-fences.md) showed that a new leader does not serve until the blank entry of its term has committed.
By then it has applied every entry earlier leaders committed, the adds among them.
So the sum a new leader answers with includes every add that was ever answered.

An add that was proposed and never committed is a different matter.
Its client was not answered.
A later leader may cut the entry from the log, and then the add never happened.
Or the entry may survive and commit under the new leader, and then it did.
Either way every member agrees, because they agree on the log.
What the client does not know is which, and that is where a double count comes from.

### When an add counts twice

The cache's state can recognise a write it has already applied.
Every entry carries a **request id**, a producer id and a sequence, and the state keeps the answer each one got.
A second entry with the same request id is not applied again, and is answered with the first answer.
[Caches](caches.md) covers that table.

For a counter add, the protection is there and no client can reach it.
The `counter_add` message carries a key and a delta, and no producer id.
When the broker hands the add to the shard's group, it passes no producer, so the engine gives the write a request id of its own.
That id is new for every call.

So the request id protects one call to the group, and nothing wider:

| What is sent twice | Counted |
| --- | --- |
| The same entry, applied by every member of the group | Once |
| A client's second `counter_add` after an error or a lost answer | Twice, if the first one committed |

Felix's client knows this, and does not resend.
The cluster client retries an add only when the answer says nothing was applied, as it does for a put.
An add whose answer was lost is returned to the application as an unknown outcome, as [Caches and watches from a client](../part7/cache-and-watches.md#when-a-writes-answer-is-lost) showed.

The application then has no good way to find out.
After a put, it can read the key and compare.
After an add, a read returns a sum that other callers have been adding to, and it cannot tell whether its own delta is in it.

That is the honest limit of a counter at this release.
The sum is durable and replicated, and an add is at least once.
Use a counter where an occasional extra count is acceptable: a rate limit, a quota, a tally of views.
Do not use one for money, or for anything that has to balance.

### Reading a sum

A counter read is confirmed the way a cache get is.
The leader takes a [read index](../part5/reading-safely.md): a round with a majority confirms it still leads, and it waits until it has applied everything committed by then.
Only then does it read the sum.
A leader that has been replaced cannot complete the round, so it cannot answer with a stale sum.

A follower does not answer a counter read from its own state.
The request is forwarded to the leader, like any other cache request.

### Counters and the size bound

Every member holds the whole state in memory, and a member that falls far behind catches up from a snapshot of it.
[Snapshots and catching up](../part5/snapshots-and-catching-up.md) covered the consequence: a cache group's values and counters have a fixed bound, a little under 1 GiB.

A counter counts toward the bound by its key and its 8-byte sum.
The first add to a new counter key grows the state, and is refused with `cache_full` when the group is at the bound.
An add to a counter that already exists grows nothing, so it is never refused.
A full group's existing counters keep counting.

Nothing removes a counter.
A delete removes a cache value, and an expiry removes a value whose time has run out, but a counter has no delete and no time to live.
So a group that was filled by counter keys stays full until that changes ([#3243](https://github.com/GetFelix/felix/issues/3243)).
Give counters keys from a set that is bounded, or that you can afford to keep.
A counter per user per minute, kept for ever, is neither.

The sums are part of the group's snapshot, next to the values.
A member that restores a snapshot starts from the sums it holds and applies the adds after it.
The request ids and their kept answers are in the snapshot too, so a snapshot never makes the group forget an add it has applied.

### Counters and watches

A cache watch reports puts, deletes and expiries.
It does not report adds.
A reader that wants a sum pushed to it can have the writer put the sum into a cache key, and watch that key.
[Cache watches](cache-watches.md) covers what a watch does report.

## The code

### Applying an add

This is the add arm of `CacheState::write`, in `crates/server/felix-replication/src/raft/cache/state.rs`.
Every member runs it for each committed add:

<!-- expect-end: } -->
<!-- expect: CacheCommand::Add { key, delta, .. } => { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/cache/state.rs:378:389}}
```

Listing: A committed add applied to the shard's state.

What to notice:

- `grows` is zero for a counter that exists. Only a new counter key can be refused as `Full`.
- `saturating_add` stops at the 64-bit bounds. Every member computes the same result, so saturation cannot make them differ.
- The answer is `Sum`, the total after this delta. The leader sends it back, and the state keeps it under the entry's request id.
- Nothing here reads a clock. An add has no stamp-dependent behaviour at all.

### The broker names no producer

This is where the broker hands a client's add to the shard's group.
It is the `CounterAdd` arm in `services/felix-broker-service/src/serving/cache_routing/raft.rs`:

<!-- expect-end: } -->
<!-- expect: CacheRequest::CounterAdd { delta } => { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/cache_routing/raft.rs:192:204}}
```

Listing: A client's add reaches the group with no producer of its own.

What to notice:

- The third argument to `write_cache` is `None`. That is the producer, and with none the engine draws a request id for this one call.
- `write_cache`'s doc comment states the result: without a producer, the write is applied at most once per call, and a retry after an error may apply it again.
- Any answer but `Sum` goes to `unexpected`. A `Full` answer becomes the client's `cache_full` there.

### A read waits for the group

This is `Group::counter_read`, in `crates/server/felix-replication/src/raft/group.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) async fn counter_read( -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/group.rs:3050:3058}}
```

Listing: A counter read is taken only from a state known to be fresh.

`cache_fresh` returns once this member is known to lead and has applied everything that was committed when a majority said so.
The same call stands in front of a cache get.
`sum` returns `None` for a counter that was never added to.

## What goes wrong if you get this wrong

**Replicating the sum in place of the adds.**
If a leader sent its followers "n is now 7", a follower that missed one message would hold an old sum with no way to know.
Sending the adds, in a log, lets every member check that it has all of them: an entry is at an index, and a missing index is a gap Raft fills.

**Applying an add before it commits.**
A leader that added to its sum when it proposed the entry would answer with a total that a failover could take back.
The next leader would never have had the entry, and a client would hold a sum that no member agrees with.

**Calling the adds exactly once.**
A client told that adds are exactly once would retry after a timeout without a thought.
Some of those first attempts committed, and each retry counts again.
Saying "at least once" is what makes the application decide.

**Counting an existing counter against the bound.**
If every add were treated as growing the state, a full group would refuse adds to counters it already holds.
A rate limiter would then stop counting the moment an unrelated cache filled the shard.
The exercise below makes that change.

## Proving it

The state's tests are in `crates/server/felix-replication/src/raft/cache/tests.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::cache::
```

`a_retry_of_each_write_kind_is_applied_once_and_gets_its_first_answer` applies the same add twice under one request id.
It checks that both answers are `Sum(2)`: the second did not add again.
`members_agree_at_every_index` applies random puts, deletes and adds to two states, one restored from a snapshot part way.
It checks that both give the same answer to every write and hold the same state after it.
`a_full_group_takes_deletes_and_expiries` fills a small group, then checks that a new counter is refused and an existing one still adds.

The group's tests, in `crates/server/felix-replication/src/raft/tests/cache.rs`, run three members in one process.
`a_producers_retry_after_a_leader_change_applies_once` adds 5 under a producer's request id, cuts the leader off, and sends the same request to the next leader.
It expects the answer 5 again, and a sum of 5.
That test shows the guarantee the state can give.
No client request reaches it yet.

**Try breaking it.**
In the add arm of `CacheState::write`, count every add as a new counter:

```rust,broken
let grows = size::counter(key);
```

Before you run it, predict which add a full group will now refuse that it used to take.

Run the state's tests again.
`a_full_group_takes_deletes_and_expiries` fails where it adds to the counter `n`, which the group already holds:

```text
  left: Some(Full)
 right: Some(Sum(2))
```

The group was full, and the add grew nothing, but it was judged as if it did.
Revert the change when you are done.

**What an operator would see.** Clients adding to existing counters on a full shard would start getting `limit_exceeded` with the reason `cache_full`, where before only new keys were refused.

The cache's state machine has a TLA+ model, `docs/formal/FelixRaftCache.tla`.
Its `FelixRaftCacheNoRequestId` configuration applies an add again on a retry, and the model checker finds a sum that counted twice.
*TLA+ models*, in Part 9, explains what such a model checks.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Push a sum to readers through a cache key

<div class="in-production">

**In production:** when readers need a tally pushed to them, add to the counter and put the sum it answers into a cache key that they watch. See [Choosing a feature](https://docs.getfelix.dev/features/cache/#10-choosing-a-feature).

**Why:** A cache watch does not report counter changes. The add folds the delta on the shard and answers the new sum in one round trip, and the put is what a watch delivers.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Cache and counters" and "How big a cache group gets": the one log, request ids and kept answers, and the bound.
- [Cache](https://docs.getfelix.dev/features/cache/#8-counters): the counter API, and the at-least-once caution.
- [One core log, many semantics](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/projections.md): why a counter is a fold. Its counter section is out of date at this release.

## What comes next

A cache and a counter are both folds over a log of their own.
[Queues: claims and the cursor](queues.md) turns to a projection that has no log of its own: a consumer group, which reads a stream's log and writes its progress back into it.
