# Caches and watches from a client

> How does a client read, write and follow a cache that is spread over many brokers?

*Terms used here:* [cache](../appendices/glossary.md#cache), [counter](../appendices/glossary.md#counter), [shard](../appendices/glossary.md#shard), [leader](../appendices/glossary.md#leader), [Raft group](../appendices/glossary.md#raft-group), [cluster client](../appendices/glossary.md#cluster-client), [event stream](../appendices/glossary.md#event-stream), [retry class](../appendices/glossary.md#retry-class), [unknown outcome](../appendices/glossary.md#unknown-outcome).

## The short answer

A cache key is hashed to one of the cache's shards, and that shard's leader applies every write to it.
You can ask any broker, because it forwards the request to the leader.
To save that hop, the cluster client asks once which broker leads each shard and then sends each request straight there.

A read may always be sent again.
When the answer to a write is lost, we don't let the client resend it, because a cache write carries nothing a broker could recognise a resend by.
Your application reads the key to find out what happened.

A **watch** delivers each change to a key, or to every key under a prefix, in the order the shard applied them.
Every change carries an offset, which lets the cluster client reopen a watch on another broker with no gap.

## How it works

[Caches](../part6/caches.md), [Cache watches](../part6/cache-watches.md) and [Counters](../part6/counters.md) explained the cache on the broker, after [One kind of log, many semantics](../part1/one-log.md) introduced it.
Each cache shard is a Raft group with one log of puts, deletes and counter adds, and a value's version is the offset of the put that wrote it.
This chapter is the same cache from the client's side.

### From a key to a broker

A cache is spread over shards, with a shard count set when it is created, as a stream's is, so every read or write has to reach the broker that leads its key's shard.
The shard comes from the hash in [Keys and shards](../part1/keys-and-shards.md), taken modulo the shard count.
A cache always uses the modulo mapping, whatever a stream on the same cluster uses.

The broker your request arrives at makes that calculation itself.
If another broker leads the shard, it forwards the request there, as [Brokers talking to brokers](../part4/brokers-talking-to-brokers.md) showed for a publish, which means a request through any broker is correct but costs one extra hop.

The cluster client removes that hop.
The first time it meets a cache, it sends a `shard_owners` request to the broker it is using.
The answer lists each shard's leader and its client address in shard order.
Since the length of that list is the shard count, the client now has what it needs to hash a key itself and connect to the right broker.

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

The client keeps the list until a request to a leader fails or a leader cannot be connected to, and then drops the whole list for that cache, so that the next request asks again.

### Reads, writes and their answers

Each request you send gets one answer:

| Request | What it does | The answer |
| --- | --- | --- |
| `cache_get` | Reads a key | The value, or nothing |
| `cache_get_versioned` | Reads a key and its version | The value and version, or nothing |
| `cache_put` | Stores a value, with an optional time to live | Success |
| `cache_delete` | Removes a key | The value it held, or nothing |
| `cache_put_if` | Stores a value if a condition holds | Applied or not, and a version |
| `cache_delete_if` | Removes a key if it is at a version | Applied or not, and a version |

"Nothing" is an answer, not an error, so a get of a missing key and a delete of a missing key both succeed.

A put may name a **time to live** in milliseconds, which [Caches](../part6/caches.md#time-without-clocks) covered.
The value expires that long after the time the leader stamped on the put's record.
The leader also writes a delete for it, so a watcher sees the expiry as a delete.

Each request is one round trip on a stream the client keeps for cache traffic.
A cache stream carries one request at a time, which is why the client opens several, on a small pool of connections, and spreads its requests over them.

### Versions and conditional writes

When two clients race for a key, a plain put lets the later write overwrite the earlier one.
A **conditional write** is applied only if the key is in the state the client expects.
That means absent for a put if absent, or still at a named version for a put or delete at a version.
We make the check and the write one record in the shard's log, so the two racing clients cannot both pass.

The answer has two fields, `applied` and `version`.
A condition that did not hold comes back as an ordinary answer with `applied` false, where `version` is the version the key holds now, or none if it has no value.
When a put applied, `version` is the version it wrote.

You can build **compare and swap** from two requests.
Read the value with its version, compute the new value, and write it on the condition that the key is still at that version.
If the write is refused, another writer got there first, and you read again.
A lease comes from put-if-absent, since that takes a key exactly once.
Putting again at the held version renews the lease, while deleting at that version releases it only if nobody took it over.


### Counters

A counter, from [Counters](../part6/counters.md), is a sum the shard keeps beside its values.
`counter_add` sends a signed delta and answers with the new sum.
For a counter never written, `counter_get` answers nothing, which is not the same as zero.
Routing a counter works exactly as it does for a key, with the same cache, the same hash and the same leader.
A counter and a value may share a name and still be unrelated, and a watch does not report counter changes.

### When a write's answer is lost

A connection can break, or a request time out, after the broker has already applied a write, and sending that write again may apply it twice.
[Unknown outcomes and retries](unknown-outcomes.md) covered what the cluster client does with each retry class, and cache requests go through the same loop, which here also has to ask whether the request is a read.

| What happened | A read | A write |
| --- | --- | --- |
| Refused with `retry`, `retry_after` or `redirect` | Sent again | Sent again: the broker applied nothing |
| Refused with `outcome_unknown`, such as `quorum_timeout` | Sent once more through the broker in use if the leader refused it, then not again | Not sent again |
| No answer: the connection broke, or the request timed out | Sent again | Returned to the application |

A read changes nothing, so asking twice is harmless.
A write is different, and the client sends one again only when a broker has said, with its retry class, that nothing was applied.
A publish can be sent again safely because it carries a producer id and a sequence by which the leader recognises the resend, as [Idempotent producers](../part4/idempotent-producers.md) showed.
At this release a cache write from a client carries neither.
The shard's leader writes it under an id of the broker's own, so a second copy of the same request is a second write.

How much a second write hurts depends on the request.
A plain put sent twice stores the same value twice, which is harmless unless another writer wrote the key in between, in which case the resend overwrites that writer's value.
A counter add sent twice counts twice.
With a conditional write, the second copy is refused by the version the first one wrote, so the answer would say "not applied" for a write that was.
And a delete sent twice reports nothing removed, for a key the first one removed.

That is why the client hands you the error and leaves the decision to your application.
After a put or a conditional write, you find out what happened by reading the key with its version.
A counter's sum alone can't tell you, and the Operating notes return to that.

### Watches

A watch is a subscription to a cache shard's changes, to one key or a prefix, and [Cache watches](../part6/cache-watches.md) followed it on the broker.
The request goes out on the control stream, but the changes arrive as a subscription's records do, on an event stream of the watch's own that the broker opens.
Each change carries the key, the new value, the time it expires, and an offset, and a delete or an expiry is a change with no value.

The offset is the position of the change's record in the shard's log.
You might read a jump in offsets as a missed change, but on a filtered watch the offsets are sparse because other keys' records take the offsets between, so a jump means no such thing.

A watch starts in one of three ways.
One started from now delivers only changes applied after it joined.
A retained watch first delivers the current value of every matching key and then live changes, and its confirmation says how many values are coming, so you know the moment you hold the whole state.
The third kind starts from an offset, that of the last change the watcher handled plus one, which is the first change it has not seen.
It joins live delivery with no gap and no repeat.

A broker keeps only recent changes to replay, so the offset you ask for may be older than what it kept.
In that case the confirmation says `resnapshot`, and the watch begins with each matching key's current value, as a retained watch does.
The watcher misses intermediate values, but never the final state.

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

Not every broker can serve a given watch, although any broker that holds a copy of the shard and knows the shard's leader can.
One with no copy answers `not_leader` and names the leader.
The cluster client follows that answer, up to three times, and refuses to visit the same broker twice.

A watch can end in one of four ways, and the cluster client handles each:

| How it ends | What the cluster client does |
| --- | --- |
| `shard_moved`: the broker stopped serving the shard | Hands the application a notice, then reopens the watch on the broker now serving it |
| The connection broke | Reopens the watch on another broker, with no notice |
| `cache_watch_lagged`: the watcher fell behind | Hands over the notice and ends the watch |
| An error, such as a revoked credential | Ends the watch |

A reopen starts from the offset after the last change your application was given.
Because the shard's log is the same on every member, that offset means the same thing on the new broker, and nothing is repeated or skipped.

The exception is a retained watch that is still delivering its current values.
Those values arrive in key order, not log order, so no offset says how far the watch got.
The reopen therefore asks for the values again, and you may see some twice before the state is complete.

A watcher can also fall behind.
The broker queues 1,024 changes for each watcher, and ends a watch whose queue overflows.
We don't have the client reopen that one by itself.
The notice names the offset to resume from, a new watch from there is gapless, and [Slow consumers](slow-consumers.md) covers why we leave that choice to your application.

Keys with one prefix hash to different shards, so on a cache with several shards a prefix needs one watch per shard.
The cluster client's sharded watch opens them all and merges them.
The order it promises is per key, since a key lives on one shard, and its resume position is one offset per shard.

### What a reader can rely on

A get and a watch don't make the same promise, and a watch can briefly show you something older than a get just did.
A get is answered by the shard's leader, after a round with a majority has confirmed that it still leads.
So a get never returns a value older than a write your application was already told succeeded.

A watch may be served by a follower, from what that follower has applied.
Only committed records are applied, so a watch is never handed a change that a later leader takes back.
A follower can be a little behind, though, and a retained watch there can hand over a value older than one you just read with a get.
The newer value is committed, and arrives as a change once the follower applies it.

So if you read with a get and then follow with a watch, we recommend letting the watch win: its last change for a key is that key's state.

## The code

### Routing one request

One try at a cache request is the body of `Client::cache_attempt`, in `crates/sdk/felix-client/src/cluster/cache.rs`:

<!-- expect-end: self.through_entry(request).await -->
<!-- expect: if let Some((shard, node_id, owner)) = self.cache_owner(cache_key, key).await { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/cache.rs:294:320}}
```

Listing: One try at a cache request: at the shard's leader when it is known, else through a broker that forwards.

What to notice:

- `cache_owner` asks for the owners when it has none. When the broker in use cannot name the leader, or the leader is unreachable, it returns nothing and the request goes through the broker in use, which is always correct.
- On any failure the owners are forgotten before the error is even examined, so the next request asks again.
- `!read && next_step(...) != Next::Reroute` is the rule for a write. It may fall through to another broker only after a refusal that says nothing was applied, and anything else returns the error.
- A read falls through on any failure, because asking twice cannot change anything.

### A refused condition is an answer

This is `CacheConditionResult`, in `crates/sdk/felix-client/src/cache/versioned.rs`:

<!-- expect-end: } -->
<!-- expect: #[derive(Debug, Clone, Copy, PartialEq, Eq)] -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cache/versioned.rs:7:14}}
```

Listing: What a conditional write returns, applied or not.

What to notice:

- We give the type no error case. If you lose a race you get `applied: false` and the winner's version, and you can read again or give up without parsing an error.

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

- `resume_from` is the offset a reopened watch will ask for, and it only moves forward.
- While retained values are still coming, the position does not move at all, and when the last one is handed out it jumps to `live_from`.
- `offset >= self.live_from || self.in_log_order` is the guard for a resnapshot. Its values arrive in key order with offsets below `live_from`, so they must not move the position either.
- A replay from an offset is in log order, which is why each replayed change does move it.

## What goes wrong if you get this wrong

**Resending a write whose answer was lost.**
A conditional put that had applied would come back as refused, so a client taking a lease would conclude that somebody else holds it, and the lease would then sit unowned until it expired.

**Treating a jump in offsets as a missed change.**
On a filtered watch nearly every pair of changes has a jump between them, and a client that reopened the watch at each one would never stop reopening.
Falling behind has its own message.

**Moving the resume position on a value that is not in log order.**
A resnapshot delivers current values in key order.
So a client that moved its position on each would resume, after a lost connection, past every key whose value sits at a lower offset and was not yet delivered.
The exercise below makes this change.

**Watching one shard of a prefix.**
A prefix watch on shard 0 of a four-shard cache sees a quarter of the keys and looks complete.
The broker refuses a prefix watch that names no shard on such a cache, and we make the sharded watch fail if any shard cannot be opened.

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

Before you run it, predict which kinds of watch are still safe, out of one from now, a retained one and one that was resnapshotted.
Then run the position's tests again.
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

**What an operator would see.** Nothing on any broker. An application holding a local copy of a prefix would be missing keys after a reconnect, and neither a lag notice nor an error would say so.

## Operating notes

### Counters count at least once

<div class="in-production">

**In production:** where a double count is unacceptable, we recommend keeping an idempotency key of your own outside the counter. See [Counters](https://docs.getfelix.dev/features/cache/#8-counters).

**Why:** A delta carries nothing to recognise it by, so a `counter_add` sent again after a lost acknowledgement counts twice. The sum is durable and replicated, but an add is not exactly once.

</div>

### After a conditional write's answer is lost

<div class="in-production">

**In production:** when a conditional write fails with an unknown outcome, read the key before doing anything else. See [Conditional writes](https://docs.getfelix.dev/features/cache/#9-conditional-writes).

**Why:** We never have the client send a conditional write again after its answer is lost, because if the first one applied, a second would be refused by the version the first wrote. Reading the key and its version tells you which happened.

</div>

## Further reading

- [Caches](../part6/caches.md), [Cache watches](../part6/cache-watches.md) and [Counters](../part6/counters.md): the broker's side of a cache shard.
- [Cache](https://docs.getfelix.dev/features/cache/): time to live, conditional writes, keyed and retained watches, counters, and choosing between them.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "CacheWatch", "CacheWatchStarted", "CacheWatchLagged" and "ShardMoved": every field of a watch's messages.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Serving a cache shard from its group": reads, watches on followers, and what a member keeps for a resume.

## What comes next

Every request in this part was made under a token, and a watch can be ended because its token was revoked or ran out.
[Staying authenticated](staying-authenticated.md) covers how a client keeps a long-lived connection authorized.
