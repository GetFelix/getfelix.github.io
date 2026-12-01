# Caches and watches from a client

> How does a client read, write and follow a cache that is spread over many brokers?

*Terms used here:* [cache](../appendices/glossary.md#cache), [counter](../appendices/glossary.md#counter), [shard](../appendices/glossary.md#shard), [leader](../appendices/glossary.md#leader), [Raft group](../appendices/glossary.md#raft-group), [cluster client](../appendices/glossary.md#cluster-client), [event stream](../appendices/glossary.md#event-stream), [retry class](../appendices/glossary.md#retry-class), [unknown outcome](../appendices/glossary.md#unknown-outcome).

## The short answer

A cache key is hashed to one of the cache's shards, and that shard's leader applies every write to it.
Any broker takes a cache request and forwards it to the leader, so a client is correct whichever broker it asks.
The cluster client asks once which broker leads each shard, and then sends each request straight there.

A read may always be sent again.
A write whose answer was lost is never sent again by the client, because a cache write carries nothing a broker could recognise a resend by.
The application reads the key to find out what happened.

A **watch** delivers each change to a key, or to every key under a prefix, in the order the shard applied them.
Every change carries an offset, and the cluster client uses it to reopen a watch on another broker with no gap.

## How it works

[One kind of log, many semantics](../part1/one-log.md) explained the cache on the broker.
Each cache shard is a Raft group with one log of puts, deletes and counter adds.
Every member applies the log to a table in memory, and a value's version is the offset of the put that wrote it.
This chapter is the same cache from the client's side.

### From a key to a broker

A cache is created with a shard count, as a stream is.
A key finds its shard by the hash from [Keys and shards](../part1/keys-and-shards.md), taken modulo the shard count.
A cache always uses the modulo mapping, whatever a stream on the same cluster uses.

The broker a request arrives at makes that calculation itself.
If it leads the shard, it applies the request.
If another broker does, it forwards the request there over the brokers' own connections, as [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed for a publish.
A cache request through any broker is therefore correct, and costs one extra hop when the broker is the wrong one.

The cluster client removes the hop.
The first time it meets a cache, it sends a `shard_owners` request to the broker it is using.
The answer lists each shard's leader and its client address, in shard order.
The length of that list is the shard count, so the client can hash a key itself and connect to the right broker.

```mermaid
flowchart TD
    R["cache request for a key"] --> K{"owners of this cache<br/>already asked for?"}
    K -->|"no"| A["ask shard_owners, once"] --> H
    K -->|"yes"| H["hash the key, modulo<br/>the number of shards"]
    H --> O{"that shard's leader<br/>known and reachable?"}
    O -->|"yes"| D["send it to the leader"]
    O -->|"no"| E["send it through the broker in use,<br/>which forwards"]
    D -->|"refused, nothing applied"| F["forget the owners,<br/>and go through the broker in use"]
    F --> E
```

<p class="figure-caption">How the cluster client routes one cache request. Every path that fails falls back to a broker that forwards.</p>

A publish learns its shard's leader from the owner hint in its acknowledgement, which [Event and ack frames](../part4/event-and-ack-frames.md) described.
A cache answer carries no such hint, which is why the client asks.

The list is kept until it is shown to be wrong.
A request to a leader that fails, or a leader that cannot be connected to, drops the whole list for that cache.
The next request asks again and finds the shard's new leader.

### Reads, writes and their answers

The requests are few, and each has one answer:

| Request | What it does | The answer |
| --- | --- | --- |
| `cache_get` | Reads a key | The value, or nothing |
| `cache_get_versioned` | Reads a key and its version | The value and version, or nothing |
| `cache_put` | Stores a value, with an optional time to live | Success |
| `cache_delete` | Removes a key | The value it held, or nothing |
| `cache_put_if` | Stores a value if a condition holds | Applied or not, and a version |
| `cache_delete_if` | Removes a key if it is at a version | Applied or not, and a version |

"Nothing" is an answer, not an error.
A get of a missing key and a delete of a missing key both succeed.

A put may name a **time to live** in milliseconds.
The value expires that long after the time the leader stamped on the put's record.
Each put sets the time to live again, and a put without one never expires.
A read never returns an expired value.
The leader also writes a delete for it, so a watcher sees the expiry as a delete.

Each request is one round trip on a stream the client keeps for cache traffic.
A cache stream carries one request at a time, so the client opens several, on a small pool of connections, and spreads its requests over them.

### Versions and conditional writes

A **conditional write** is applied only if the key is in the state the client expects.
There are three:

- **Put if absent.** The key has no value, because it was never written, was deleted, or expired.
- **Put if at a version.** The key's value is still the one written at that version.
- **Delete if at a version.** The same test, for a delete.

The check and the write are one record in the shard's log, so two clients racing for a key cannot both pass.

The answer has two fields, `applied` and `version`.
A condition that did not hold is not an error.
It is an answer with `applied` false, and `version` is the version the key holds now, or none if it has no value.
When a put applied, `version` is the version it wrote.

An application builds **compare and swap** from two requests.
It reads the value with its version, computes the new value, and writes it on the condition that the key is still at that version.
If the write is refused, another writer got there first, and the application reads again.
Put-if-absent takes a key exactly once, which is how a lease is taken.
Putting again at the held version renews it, and deleting at that version releases it only if nobody took it over.

A version is an offset in the shard's log, so it only grows and is never reused.
Reading the same version twice means nothing was written to the key in between.

### Counters

A counter is a sum the shard keeps beside its values.
`counter_add` sends a signed delta, and the answer is the sum including it, so adding and learning the total is one round trip.
`counter_get` reads the sum, and answers nothing for a counter never written, which is not the same as zero.

A counter is routed exactly as a key is: same cache, same hash, same leader.
A counter and a value may share a name and are unrelated, and a watch does not report counter changes.

### When a write's answer is lost

[Unknown outcomes and retries](unknown-outcomes.md) covered what the cluster client does with each retry class.
Cache requests go through the same loop, with one distinction: whether the request is a read.

| What happened | A read | A write |
| --- | --- | --- |
| Refused with `retry`, `retry_after` or `redirect` | Sent again | Sent again: the broker applied nothing |
| Refused with `outcome_unknown`, such as `quorum_timeout` | Not sent again | Not sent again |
| No answer: the connection broke, or the request timed out | Sent again | Returned to the application |

A read changes nothing, so asking twice is harmless.
A write is sent again only when a broker said, with its retry class, that nothing was applied.

A lost answer is different for a write.
[Idempotent producers](../part4/idempotent-producers.md) showed how a publish can be sent again safely: it carries a producer id and a sequence, and the leader recognises the resend.
A cache write from a client carries neither at this release.
The shard's leader writes it under an id of the broker's own, so a second copy of the same request is a second write.

What that means depends on the request:

- **A plain put** sent twice stores the same value twice. That is harmless, unless another writer wrote the key in between, in which case the resend overwrites it.
- **A counter add** sent twice counts twice.
- **A conditional write** sent twice is refused the second time, by the version the first one wrote. The answer would say "not applied" for a write that was.
- **A delete** sent twice reports nothing removed, for a key the first one removed.

So the client returns the error, and the application decides.
For a put or a conditional write, the way to find out is to read the key with its version.
For a counter, there is no way to tell from the sum alone, which the Operating notes return to.

### Watches

A watch is a subscription to a cache shard's changes.
It names one key, or a prefix, and an empty prefix is every key in the shard.

The request goes out on the control stream, and the broker confirms it there.
The changes arrive on an event stream of the watch's own, opened by the broker, as a subscription's records do.
Each change carries the key, the new value, the time it expires, and an offset.
A delete, or an expiry, is a change with no value.

The offset is the position of the change's record in the shard's log.
On a filtered watch the offsets are sparse, because other keys' records take the offsets between.
So a jump in offsets does not mean a change was missed, as it would for a stream subscriber.

A watch can start in three ways.

**From now.**
It delivers only changes applied after it joined.

**Retained.**
It first delivers the current value of every matching key, then live changes.
The confirmation says how many values are coming, so a watcher knows the moment it holds the whole state.
A count of zero is a definite answer: the key or prefix was empty.

**From an offset.**
It resumes at the first change the watcher has not seen.
A watcher saves the offset of the last change it handled, plus one.
The broker replays the changes from there, then joins live delivery with no gap and no repeat.

A broker keeps only recent changes to replay.
When the offset is older than what it kept, the confirmation says `resnapshot`.
The watch then begins with each matching key's current value, as a retained watch does, and carries on live.
The watcher misses intermediate values, and never the final state.

```mermaid
sequenceDiagram
    participant A as Application
    participant C as Cluster client
    participant B1 as Broker 1
    participant B2 as Broker 2
    A->>C: watch prefix "room:7:", retained
    C->>B1: cache_watch
    B1-->>C: started: 2 retained values, live from offset 40
    B1->>C: room:7:ann at 31, room:7:bo at 38
    B1->>C: room:7:cy at 41
    Note over B1: stops
    Note over C: connection lost, resume from 42
    C->>B2: cache_watch, from offset 42
    B2-->>C: started, live from offset 44
    B2->>C: room:7:bo deleted, at 43
    C->>A: the same watch, carrying on
```

<p class="figure-caption">A retained watch that loses its broker. The cluster client reopens it from the offset after the last change it handed out.</p>

### A watch across brokers

A watch is served by any broker that holds a copy of the shard and knows the shard's leader.
A broker with no copy answers `not_leader` and names the leader.
The cluster client follows that answer, up to three times, and refuses to visit the same broker twice.

A watch ends in one of four ways, and the cluster client handles each:

| How it ends | What the cluster client does |
| --- | --- |
| `shard_moved`: the broker stopped serving the shard | Hands the application a notice, then reopens the watch on the broker now serving it |
| The connection broke | Reopens the watch on another broker, with no notice |
| `cache_watch_lagged`: the watcher fell behind | Hands over the notice and ends the watch |
| An error, such as a revoked credential | Ends the watch |

A reopen starts from the offset after the last change the application was given.
The shard's log is the same on every member, so the offset means the same thing on the new broker.
Nothing is repeated and nothing is skipped.

A retained watch that is still delivering its current values is the exception.
Those values arrive in key order, not log order, so no offset says how far the watch got.
The reopen asks for the values again, and the application may see some twice before the state is complete.

A lagged watch is not reopened by itself.
The broker queues 1,024 changes for each watcher, and ends a watch whose queue overflows.
The notice names the offset to resume from, and a new watch from there is gapless.
[Slow consumers](slow-consumers.md) covers why the client leaves that choice to the application.

A prefix on a cache with several shards needs one watch per shard, because keys with one prefix hash to different shards.
The cluster client's sharded watch opens them all and merges them.
It promises order per key, since a key lives on one shard.
Its resume position is one offset per shard.

### What a reader can rely on

A get is answered by the shard's leader, after a round with a majority has confirmed that it still leads.
So a get never returns a value older than a write the application was already told succeeded.

A watch may be served by a follower, from what that follower has applied.
Only committed records are applied, so a watch is never handed a change that a later leader takes back.
A follower can be a little behind, though.
A retained watch there can hand over a value older than one the application just read with a get.
The newer value is committed, and arrives as a change once the follower applies it.

An application that reads with a get and then follows with a watch should therefore let the watch win.
The watch's last change for a key is that key's state.

## The code

### Routing one request

This is the body of `Client::cache_attempt`, in `crates/sdk/felix-client/src/cluster/cache.rs`.
It makes one try at a cache request:

<!-- expect-end: self.through_entry(request).await -->
<!-- expect: if let Some((shard, node_id, owner)) = self.cache_owner(cache_key, key).await { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/cache.rs:294:320}}
```

Listing: One try at a cache request: at the shard's leader when it is known, else through a broker that forwards.

What to notice:

- `cache_owner` returns nothing when the owners are unknown or the leader is unreachable. The request then goes through the broker in use, which is always correct.
- The owners are forgotten on any failure, before the error is examined. The next request asks again.
- `!read && next_step(...) != Next::Reroute` is the rule for a write. Only a refusal that says nothing was applied may fall through to another broker. Anything else returns the error.
- A read falls through on any failure. Asking twice cannot change anything.

### A refused condition is an answer

This is `CacheConditionResult`, in `crates/sdk/felix-client/src/cache/versioned.rs`:

<!-- expect-end: } -->
<!-- expect: #[derive(Debug, Clone, Copy, PartialEq, Eq)] -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cache/versioned.rs:7:14}}
```

Listing: What a conditional write returns, applied or not.

The type has no error case.
A caller that lost a race gets `applied: false` and the winner's version, and can read again or give up without parsing an error.

### Where a watch resumes

This is `WatchProgress::observe_change`, in `crates/sdk/felix-client/src/cluster/follow/cache_watch.rs`.
The cluster client calls it for every change it hands to the application:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn observe_change(&mut self, offset: u64) -> bool { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/follow/cache_watch.rs:370:383}}
```

Listing: The resume position moves only on changes that arrive in log order.

What to notice:

- `resume_from` is the offset a reopened watch will ask for. It only moves forward.
- While retained values are still coming, the position does not move at all. It jumps to `live_from` when the last one is handed out.
- `offset >= self.live_from || self.in_log_order` is the guard for a resnapshot. Its values arrive in key order with offsets below `live_from`, so they must not move the position either.
- A replay from an offset is in log order, so each replayed change does move it.

## What goes wrong if you get this wrong

**Resending a write whose answer was lost.**
A counter add would count twice.
A conditional put that had applied would come back as refused, and a client taking a lease would conclude that somebody else holds it.
The lease would then sit unowned until it expired.

**Treating a jump in offsets as a missed change.**
On a filtered watch nearly every pair of changes has a jump between them.
A client that reopened the watch at each one would never stop reopening.
That is why falling behind is reported with its own message.

**Moving the resume position on a value that is not in log order.**
Suppose a watch is delivering current values after a resnapshot, and the first one happens to carry offset 90.
A client that set its position to 91 and then lost its connection would resume from 91.
Every key whose current value sits below offset 90, and was not yet delivered, would never arrive.
The exercise below makes this change.

**Watching one shard of a prefix.**
A prefix watch on shard 0 of a four-shard cache sees a quarter of the keys and looks complete.
The broker refuses a prefix watch that names no shard on such a cache, and the sharded watch fails if any shard cannot be opened.

## Proving it

The cluster client's cache tests run against a stub broker inside the test process, in `crates/sdk/felix-client/src/cluster/tests/`:

```sh
cargo test -p felix-client --lib cluster::tests::cache_routing::
cargo test -p felix-client --lib cluster::tests::policy_bounds::
```

`a_cache_request_goes_to_the_owner` starts two stubs, and checks that a put and a get both reach the owner and the entry broker carries neither.
`an_owner_that_lost_the_shard_sends_the_put_through_the_entry` has the owner refuse with `shard_unavailable`, and checks the put is sent once more, through the entry broker.
`a_cache_write_with_an_unknown_outcome_is_sent_once` refuses a put with `quorum_timeout`, allows five attempts, and checks the broker saw one request.

The resume position has unit tests of its own:

```sh
cargo test -p felix-client --lib cluster::follow::cache_watch::
```

**Try breaking it.**
In `WatchProgress::observe_change`, make the guard always pass, so that every change moves the position, in log order or not:

```rust,broken
if offset >= self.live_from || self.in_log_order || true {
```

Before you run it, predict which kinds of watch are still safe: one from now, a retained one, or one that was resnapshotted.

Run the position's tests again.
Two fail.
`a_resnapshot_only_moves_the_position_once_live` hands the watch two resnapshot values, at offsets 90 and 40, and expects the position to stay where the watch asked to resume:

```text
  left: 91
 right: 5
```

`a_resnapshot_after_a_move_only_moves_the_position_once_live` fails the same way after a reopen.
The retained tests still pass, because the state phase returns before this line.
A watch built this way that lost its connection during a resnapshot would resume from 91, and never deliver the keys it had not reached.
Revert the change when you are done.

**What an operator would see.** Nothing on any broker. An application holding a local copy of a prefix would be missing keys after a reconnect, with no lag notice and no error.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Counters count at least once

<div class="in-production">

**In production:** where a double count is unacceptable, keep an idempotency key of your own outside the counter. See [Counters](https://docs.getfelix.dev/features/cache/#8-counters).

**Why:** A `counter_add` sent again after a lost acknowledgement counts twice, because a delta carries nothing to recognise it by. The sum is durable and replicated, but an add is not exactly once.

</div>

### After a conditional write's answer is lost

<div class="in-production">

**In production:** when a conditional write fails with an unknown outcome, read the key before doing anything else. See [Conditional writes](https://docs.getfelix.dev/features/cache/#9-conditional-writes).

**Why:** The client never sends a conditional write again. If the first one applied, a second would be refused by the version the first wrote. Reading the key and its version says which happened.

</div>

## Further reading

- [Caches](../part6/caches.md), [Cache watches](../part6/cache-watches.md) and [Counters](../part6/counters.md): the broker's side of a cache shard.
- [Cache](https://docs.getfelix.dev/features/cache/): time to live, conditional writes, keyed and retained watches, counters, and choosing between them.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "CacheWatch", "CacheWatchStarted", "CacheWatchLagged" and "ShardMoved": every field of a watch's messages.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Serving a cache shard from its group": reads, watches on followers, and what a member keeps for a resume.

## What comes next

Every request in this part was made under a token, and a watch can be ended because its token was revoked or ran out.
[Staying authenticated](staying-authenticated.md) covers how a client keeps a long-lived connection authorized.
