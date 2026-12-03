# Counters

> How is a counter kept consistent across failover, and when can it count twice?

*Terms used here:* [counter](../appendices/glossary.md#counter), [cache](../appendices/glossary.md#cache), [Raft group](../appendices/glossary.md#raft-group), [committed](../appendices/glossary.md#committed), [read index](../appendices/glossary.md#read-index), [snapshot](../appendices/glossary.md#snapshot), [unknown outcome](../appendices/glossary.md#unknown-outcome).

## The short answer

A counter is a signed sum kept in a cache shard's state.
Each add is one entry in that shard's log, and every member of the shard's Raft group applies the committed adds in the same order, so they all hold the same sum.
A new leader holds every acknowledged add before it serves, and the group never loses an answered add or applies it twice.

A counter can still count twice, in one case.
If your add ends with an unknown outcome and you send it again, the shard has no way to tell the second from a new add.
A counter is consistent, but its adds are at least once.

## How it works

[Caches](caches.md) covered a cache shard's log of puts and deletes and the table every member applies it to, and [Cache watches](cache-watches.md) showed how changes to that table reach a watcher.
A counter lives in the same state and the same log, so this chapter covers only what is different about it.

### A sum, not a value

A rate limit has to say "add one, and tell me whether I am over" without leaving a gap for another caller to slip into.
A cache value is replaced by each put.
A counter is changed by each **add**, which carries a signed 64-bit **delta**.
The shard keeps one signed 64-bit sum for each counter key, starting from zero at the first add, and every add is answered with the sum after it.
Adding and learning the total is therefore one request, and no reader can see a state between the two.

A sum saturates: an add that would pass the largest or smallest 64-bit value stops there instead of wrapping round to the other end.
A counter that was never added to is absent, so a read answers nothing for it, which is a different answer from a sum of zero.
And a counter is separate from a cache value.
The two may share a key without affecting each other, because they are kept in two maps of the same state.

A counter key is routed as a cache key is.
It hashes to one of its cache's shards with the modulo mapping, and that shard's leader takes the add.
If your add reaches a broker that does not lead the shard, that broker forwards it there, as it forwards a put.

### One log for values and sums

Several members each keep a copy of a counter, and the copies must not drift apart.
A cache shard's Raft group has one log, holding puts, deletes and adds in the order the leader proposed them.

```mermaid
flowchart LR
    L0["4: put a = 1"] --> L1["5: add n, +1"] --> L2["6: add n, +2"] --> L3["7: delete a"] --> L4["8: add n, -1"]
    L4 -.->|"applied in order<br/>on every member"| S["state:<br/>values: none<br/>counters: n = 2"]
```

<p class="figure-caption">A cache shard's log, with adds among its puts and deletes. Every member applies the same entries and holds the same sum.</p>

A sum is a **fold** over the adds: start at zero, and apply each delta in log order.
Folding is what makes a counter safe to replicate, because the members never have to exchange sums.
They agree on the log, as [A Raft group on the segment store](../part5/a-raft-group-on-the-segment-store.md) showed, and each one works the sum out for itself.
Two members that have applied the same entries hold the same sum, exactly.

An add reads no clock and nothing outside the state, which leaves two members nothing to disagree about.
Even saturation is safe, since every member stops at the same bound, at the same entry.

### Across a failover

A leader can fail right after it has answered your add, and the sum you were told has to survive that.
This is why a leader answers an add only once its entry is committed and applied.
A committed entry is on a majority, so any later leader has it.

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
By then it has applied every entry earlier leaders committed, the adds among them, so the sum it answers with includes every add that was ever answered.

An add that was proposed and never committed is a different matter, because its client was not answered.
A later leader may cut the entry from the log, in which case the add never happened, or the entry may survive and commit under the new leader, in which case it did.
Either way every member agrees, because they agree on the log.
The client, though, does not know which of the two happened, and that is where a double count comes from.

### When an add counts twice

Suppose your add times out and you send it again.
If the first one committed, your delta is now in the sum twice.

The state can recognise a write it has already applied, as [Caches](caches.md) showed.
Every put, delete and add carries a **request**, a producer id and a sequence.
The state keeps the answer each request got.
So a second entry with the same request is not applied again and gets the first answer.

For a counter add, the protection is there but no client can reach it.
The `counter_add` message carries a key and a delta, and no producer id.
When the broker hands the add to the shard's group, it passes no producer, so the engine gives the write a request of its own, with an id that is new for every call.

That means the request protects one call to the group, and nothing wider:

| What is sent twice | Counted |
| --- | --- |
| The same entry, applied by every member of the group | Once |
| A client's second `counter_add` after an error or a lost answer | Twice, if the first one committed |

So Felix's client knows this, and does not resend.
As with a put, the cluster client retries an add only when the answer says nothing was applied.
An add whose answer was lost comes back to your application as an unknown outcome, as [Caches and watches from a client](../part7/cache-and-watches.md#when-a-writes-answer-is-lost), in Part 7, explains.

Your application then has no good way to find out what happened.
After a put, it can read the key and compare.
After an add, a read returns a sum that other callers have been adding to, and you can't tell whether your own delta is in it.

That is the limit of a counter at this release: the sum is durable and replicated, but an add is at least once.
We recommend a counter where an occasional extra count is acceptable, such as a rate limit, a quota or a tally of views.
We don't recommend one for money, or for anything that has to balance.

### Reading a sum

A leader that has been replaced must not answer your read with a stale sum, so a counter read is confirmed the way a cache get is.
The leader takes a [read index](../part5/reading-safely.md): a round with a majority confirms it still leads, and it waits until it has applied everything committed by then.
Only then does it read the sum, and a replaced leader never gets that far, because it cannot complete the round.

A follower does not answer a counter read from its own state.
It forwards the request to the leader, like any other cache request.

### Counters and the size bound

Counters take up room that you can't get back, in a group that has only so much of it.
As [Snapshots and catching up](../part5/snapshots-and-catching-up.md) covered, a cache group's values and counters have a fixed bound, a little under 1 GiB.
Nothing removes a counter.
A delete removes a cache value, and an expiry removes a value whose time has run out, but a counter has no delete and no time to live.
So a group that was filled by counter keys stays full until that changes ([#3243](https://github.com/GetFelix/felix/issues/3243)).

A counter counts toward the bound by its key and its 8-byte sum.
The first add to a new counter key grows the state, and is refused with `cache_full` when the group is at the bound.
An add to a counter that already exists grows nothing and is never refused, which means a full group's existing counters keep counting.
We recommend giving counters keys from a set that is bounded, or that you can afford to keep.
A counter per user per minute, kept for ever, is neither.

The sums are part of the group's snapshot, next to the values, and a member that restores a snapshot starts from the sums it holds and applies the adds after it.
The requests and their kept answers are in the snapshot too, so a snapshot never makes the group forget an add it has applied.

### Counters and watches

If you watch a counter's key and wait to hear about new adds, you will hear nothing, because a cache watch reports puts, deletes and expiries but not adds.
To have a sum pushed to a reader, have the writer put the sum into a cache key, and watch that key.
[Cache watches](cache-watches.md) covers what a watch does report.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.

A counter lives in a cache, so you can use the cache `users` that `felix-cluster up` created.
Read a counter that nothing has added to:

```sh
{{#include ../../labs/6.3-count-something/steps.sh:absent}}
```

You should see something like:

```text
{{#include ../../labs/6.3-count-something/sample/absent.txt}}
```

The counter is absent, so the read prints an error and `felixctl` exits with status 5.

Now add to it three times:

```sh
{{#include ../../labs/6.3-count-something/steps.sh:add}}
```

You should see something like:

```text
{{#include ../../labs/6.3-count-something/sample/add.txt}}
```

The first add created the counter, starting from zero.
Each one prints the sum after it, so you did not need a second request to learn a total.

A delta is signed.
Take 3 away, then read the sum:

```sh
{{#include ../../labs/6.3-count-something/steps.sh:subtract}}
```

You should see something like:

```text
{{#include ../../labs/6.3-count-something/sample/subtract.txt}}
```

The add and the read agree.
The read is the confirmed read from [Reading a sum](#reading-a-sum), where the leader checks that it still leads before it answers.
`felixctl` sends an add once and does not retry it, for the reason in [When an add counts twice](#when-an-add-counts-twice).
So if one of your adds ever ends in an error, do not assume that running it again is safe.

Bring the sum down to zero:

```sh
{{#include ../../labs/6.3-count-something/steps.sh:zero}}
```

You should see something like:

```text
{{#include ../../labs/6.3-count-something/sample/zero.txt}}
```

This read prints `0` and succeeds.
Compare it with your first read: a counter at zero exists, and a counter that was never added to does not.

Add to the counter, put a cache value under the same key, add again, and read both:

```sh
{{#include ../../labs/6.3-count-something/steps.sh:value}}
```

You should see something like:

```text
{{#include ../../labs/6.3-count-something/sample/value.txt}}
```

The key `page-views` holds the value `hello` and the sum 7.
The put did not reset the 3, or the second add would have printed 4, and the add did not touch the value, since the two live in separate maps.

Delete the key from the cache, then read both again:

```sh
{{#include ../../labs/6.3-count-something/steps.sh:delete}}
```

You should see something like:

```text
{{#include ../../labs/6.3-count-something/sample/delete.txt}}
```

The value is gone and the counter still holds 7, because a delete removes a cache value only.
As the chapter says under [Counters and the size bound](#counters-and-the-size-bound), a counter has no delete and no time to live.

Last, push a second counter to the largest signed 64-bit value, add one more, then take one away:

```sh
{{#include ../../labs/6.3-count-something/steps.sh:saturate}}
```

You should see something like:

```text
{{#include ../../labs/6.3-count-something/sample/saturate.txt}}
```

The second add left the sum where it was, saturated, where wrapping round would have made it negative.
The third counts down from the bound, so the extra 1 is not remembered anywhere.

Every add you ran was one entry in the `users` shard's log, among the put and the delete.
The sums you read are the fold of those deltas in log order, kept apart from the cache values.
With one broker you saw the fold but not a failover.
What keeps these sums when a leader changes is the [sequence above](#across-a-failover).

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

- `grows` is zero for a counter that exists, so only a new counter key can be refused as `Full`.
- `saturating_add` stops at the 64-bit bounds. Every member computes the same result, so saturation cannot make them differ.
- The answer is `Sum`, the total after this delta, which the leader sends back and the state keeps under the entry's request.
- Nothing here reads a clock, so an add does not depend on its entry's stamp.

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

- The third argument to `write_cache`, the producer, is `None`, so the engine makes a new request for this one call.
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
Sending the adds in a log instead means every member can check that it has all of them, because each entry is at an index and a missing index is a gap Raft fills.

**Applying an add before it commits.**
A leader that added to its sum when it proposed the entry would answer with a total that a failover could take back.
If the next leader never had the entry, your client would be holding a sum that no member agrees with.

**Calling the adds exactly once.**
A client told that adds are exactly once would retry after every timeout, and wherever the first attempt had committed, the retry would count again.
When we say "at least once", the application is the one that has to decide.

**Counting an existing counter against the bound.**
If every add were treated as growing the state, a full group would refuse adds to counters it already holds, and a rate limiter would stop counting the moment an unrelated cache filled the shard.
The exercise below makes that change.

## Proving it

The state's tests are in `crates/server/felix-replication/src/raft/cache/tests.rs`:

```sh
cargo test -p felix-replication --features raft --lib raft::cache::
```

`a_retry_of_each_write_kind_is_applied_once_and_gets_its_first_answer` applies the same add twice under one request and checks that both answers are `Sum(2)`, so the second did not add again.
`members_agree_at_every_index` applies random puts, deletes and adds to two states, one restored from a snapshot part way, and checks that both give the same answer to every write and hold the same state after it.
`a_full_group_takes_deletes_and_expiries` fills a small group, then checks that a new counter is refused and an existing one still adds.

The group's tests, in `crates/server/felix-replication/src/raft/tests/cache.rs`, run three members in one process.
`a_producers_retry_after_a_leader_change_applies_once` adds 5 under a producer's request, cuts the leader off, and sends the same request to the next leader, expecting the answer 5 again and a sum of 5.
That test shows the guarantee the state can give, though no client request reaches it yet.

The cache's state machine has a TLA+ model, `docs/formal/FelixRaftCache.tla`.
Its `FelixRaftCacheNoRequestId` configuration applies an add again on a retry, and the model checker finds a sum that counted twice.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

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

The group was full and the add grew nothing, but it was judged as if it did.
Revert the change when you are done.

**What an operator would see.** Where before only new keys were refused, clients adding to existing counters on a full shard would start getting `limit_exceeded` with the reason `cache_full`.

## Operating notes

### Push a sum to readers through a cache key

<div class="in-production">

**In production:** when readers need a tally pushed to them, add to the counter and put the sum it answers into a cache key that they watch. See [Choosing a feature](https://docs.getfelix.dev/features/cache/#10-choosing-a-feature).

**Why:** A cache watch does not report counter changes. The add folds the delta on the shard and answers the new sum in one round trip, and the put is what a watch delivers.

</div>

## Further reading

- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Cache and counters" and "How big a cache group gets": the one log, requests and kept answers, and the bound. Parts of this page are out of date at this release.
- [Cache](https://docs.getfelix.dev/features/cache/#8-counters): the counter API, and the at-least-once caution.
- [One core log, many semantics](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/projections.md): why a counter is a fold. Parts of this page are out of date at this release.

## What comes next

A cache and a counter are both folds over a log of their own.
A consumer group is a projection that has no log of its own, since it reads a stream's log and writes its progress back into it.
[Queues: claims and the cursor](queues.md) turns to it next.
