# Working a queue

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 1 lines here rest on the mechanism it replaces. Also felix #3360 (a consumer group's claim becomes leader-held with a visibility lease, not an entry in the log; a failover redelivers claimed records): about 12 lines here rest on claim entries, including the short answer. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does a worker take records from a consumer group, and what happens to them when it fails?

*Terms used here:* [consumer group](../appendices/glossary.md#consumer-group), [queue](../appendices/glossary.md#queue), [offset](../appendices/glossary.md#offset), [shard](../appendices/glossary.md#shard), [leader](../appendices/glossary.md#leader), [cluster client](../appendices/glossary.md#cluster-client), [retry class](../appendices/glossary.md#retry-class), [unknown outcome](../appendices/glossary.md#unknown-outcome).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will have a shard's leader hold a consumer group's claims itself, under a visibility lease, where today each claim is an entry in the log. A change of leader will then hand claimed records out again ([#3360](https://github.com/GetFelix/felix/issues/3360)). Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Much of this chapter will be rewritten when that lands.

</div>

## The short answer

A worker pulls.
It asks the leader of one shard for records, and each record it gets is **claimed**, which means no other worker receives it while the claim stands.
The worker then settles each record by acknowledging it, handing it back, or giving up on it.
If nobody settles a claim, it lapses after the **visibility timeout** and the record goes to whoever polls next.

On a durable stream every claim and every acknowledgement is written into the shard's own log.
So a claim survives a change of leader, and once an acknowledgement has been answered, that record is never handed out again.
A worker that dies, stalls, or loses the answer to its acknowledgement can still cause a record to be handed out twice.
Delivery is at least once, so your handler has to be safe to run twice.

## How it works

[One kind of log, many semantics](../part1/one-log.md#queues-a-streams-log-read-through-a-shared-cursor) showed a consumer group from the broker's side: a cursor over a stream shard's log, shared by every worker, that moves only over a run of finished records.
[Queues: claims and the cursor](../part6/queues.md) followed its claims and cursor inside the broker.
Here we take the worker's side, through the client.

### What a worker asks for

A poll may sit waiting for work, and an acknowledgement shouldn't have to wait behind it.
So each of a worker's four kinds of request is one question and one answer on a QUIC stream of its own, and a slow poll never holds up an acknowledgement.

| Request | What it does | What comes back |
| --- | --- | --- |
| `group_poll` | Claims up to `max_records` records of one shard for this group | The records, or an empty list when there is nothing to do |
| `group_ack` | Finishes one record, by its offset | Nothing, once the acknowledgement is in the log |
| `group_nack` | Hands a record back, to go out again at once or after a delay | Nothing |
| `group_extend` | Keeps a claim standing for longer | How long the claim now stands |

A fifth, `group_dead_letter`, gives up on a record, and we come to it under dead letters below.

A poll's records each carry four things you'll use in a worker:

- `offset` is the record's place in the shard's log, and it's what the worker passes back to settle the record.
- `payload` holds the record's bytes as published.
- `attempts` counts how many times this record has been handed out, this time included, so `1` is a first delivery and anything higher is a redelivery.
- `skipped_before` says how many offsets just below this one hold nothing a worker will ever get, such as a new leader's blank entry.

An empty answer is not an error.
So that an idle worker costs one open request and not a stream of them, a poll can ask the broker to wait for work, up to 30 seconds by default.

### The loop

```mermaid
sequenceDiagram
    participant W as Worker
    participant L as Shard's leader
    participant G as Shard's log
    W->>L: group_poll, up to 16, wait 5 s
    L->>G: claim entry: offsets 40 and 41, attempt 1
    G-->>L: applied
    L-->>W: records 40 and 41
    W->>W: handle record 40
    W->>L: group_ack 40
    L->>G: ack entry: 40
    G-->>L: applied
    L-->>W: ok
    W->>W: record 41 is slow
    W->>L: group_extend 41, 60 s
    L->>G: claim entry: 41, standing 60 s
    L-->>W: stands for 60 s
```

<p class="figure-caption">A worker's loop on one shard. The leader answers a poll, an acknowledgement and an extension only once the entry for it has been applied.</p>

Only your application knows when its work on a record is done.
That is why we leave this loop to the application: the client has no background task that polls, and it never acknowledges a record by itself.

What the client does is make sure each request reaches the right broker.
The claim and the acknowledgement have to reach the same place, so only a shard's leader serves its groups.
Any other broker answers `not_leader`, and the [cluster client](the-cluster-client.md#forwarding-and-redirects) follows the redirect and remembers the leader, as it does for a subscribe.

When a broker refuses a request before applying anything, the client sends it again under its reconnect policy: five attempts by default, with a jittered backoff that grows from 200 ms to 2 seconds.
[Unknown outcomes and retries](unknown-outcomes.md) covers that policy and the retry classes behind it.

### How long a handler may take

A handler that runs longer than its claim loses the record to the next poll.
The claim stands for the visibility timeout, `FELIX_GROUP_VISIBILITY_TIMEOUT_MS` on the broker, 30 seconds by default, and a worker has three ways to fit its work to that.

- A poll can name its own visibility, and its claims then stand that long.
- A worker part way through slow work can extend, asking for more time before the claim lapses, and the claim then stands for the time asked, counted from now.
- A worker that wants to retry later can hand the record back with a nack and a delay, and the record is owed again only once the delay has passed.

The broker caps all three at `FELIX_GROUP_MAX_VISIBILITY_MS`, 12 hours by default.

By the time a slow worker asks for an extension or sends a nack, its claim may have lapsed and the record may have gone out again.
If it has, the record belongs to another worker by then, and a late nack must not take it away.
So an extension and a nack name the delivery they are for, by the record's `attempts`, and in that case both are refused with the error code `stale_claim`.

We are more forgiving with an acknowledgement.
A worker that finishes after its claim lapsed may still acknowledge, as long as nobody has finished the record first.
The work was done, so the group takes the answer, and the other worker's later acknowledgement is a harmless duplicate.

### A stream with many shards

A stream can have many shards, but a group is bound to one.
Its cursor and its claims live in that shard's log, and nothing in Felix assigns shards to workers.

To work a whole stream, you can use `ShardedGroup` in the Rust client, built by `Client::group_sharded`.
It keeps one group per shard under one name, and finds each shard's leader separately.
Each `poll` starts at the shard after the one the last call started at and returns the first batch it finds.
That gives every shard a turn, so a busy shard cannot starve a quiet one.

Because offset 7 means nothing without saying which shard's 7, a record comes back tagged with its shard.
Records keep the order of their own shard only.

To scale out, have more workers poll the same group.
Two workers that poll one shard each get different records.
We also don't want one worker that never answers to claim the whole backlog, so a group on a shard hands out at most 10,000 unsettled records at once.
On a Raft shard that cap is fixed at this release: `FELIX_GROUP_MAX_IN_FLIGHT` does not reach it.

### When the worker fails

<div class="in-production">

**In production:** give each worker process a stable consumer name, and set `reclaim` when it polls. Extend the claim before a slow step. See [Consumer groups under failure](https://docs.getfelix.dev/clients/resilient-clients/#consumer-groups-under-failure).

**Why:** A claim belongs to the group, not to a process, so a restarted worker would otherwise wait out the visibility timeout for the records it held. A named worker takes them back on its first poll. Taking a record back is the same delivery, so a restart does not push the record toward the dead letters.

</div>

If a claim were tied to a connection, every network blip would take a worker's records away while it was still working on them.
We tie it to the group instead, and that decides what each failure looks like.

| What fails | What happens to the claimed records |
| --- | --- |
| The worker crashes | Each claim lapses after its visibility, and the record goes to the next poll at one more attempt |
| The worker restarts under the same name, with `reclaim` | Its first poll gets its old records back first, at the same attempt |
| The connection drops | Nothing. The claims stand, and the worker settles them on a new connection |
| The shard's leader changes | Nothing is lost. The new leader holds every claim a worker was told about |

The last row depends on the log.
A new leader that knew nothing about what had been handed out would hand every unfinished record out again, to workers still holding them.
So a poll is answered only once a claim entry for its records has been applied, and an extension is treated the same way.
The new leader rebuilds the claims from those entries.
What it cannot tell is how much of a claim's time had passed, so it gives each one its full visibility again from when it takes over.
A claim therefore lapses later than the old leader would have let it, and never sooner.

To the worker, a leader change is a refused request.
The old leader answers `not_leader`, or says the shard is not ready, and the cluster client finds the new one.
When the worker gets there, its records are still its own.

A plain nack and a nack's delay are not written to the log.
Only the leader's memory holds them, so after a leader change such a record is held as claimed until its visibility lapses, and is then handed out again.

### An acknowledgement nobody heard

A worker that sends an acknowledgement and hears nothing back can't know whether the record is finished.
The acknowledgement is an entry in the log too, and the leader answers only once it has applied, so an answered acknowledgement is final: that record is not handed out again, whoever leads next.

Without an answer, repeating the acknowledgement is safe, because acknowledging a finished record changes nothing.
So a leader that proposes an acknowledgement and cannot tell whether it will commit answers with a retryable error, not an unknown outcome, and the client sends the acknowledgement again.

A connection that drops while the acknowledgement is on its way is different.
The client returns the error to you, and it does not resend what a broker never refused.
Your worker can acknowledge again, which is safe.
If it does nothing, and the acknowledgement was lost, the claim lapses and the record is delivered again.

### Dead letters

With no bound on redelivery, one record that always fails would stop the group at that offset for ever.
Every redelivery after a lapse or a nack is one more attempt.
After `FELIX_GROUP_MAX_ATTEMPTS` deliveries, 5 by default, the broker gives up on the record, lists the offset as a **dead letter** and moves the group past it.

A dead letter is a pointer, so nothing is copied: the record is still in the stream's log at that offset, and an ordinary read finds it.
The dead letter is written to the log before the cursor moves over it, so a failure in between leaves the record listed, never lost.

A worker can also give up by itself, with `group_dead_letter`, when it knows a record will never succeed.

The rest belongs to an operator:

- `group_dead_letters` lists a group's dead letters on a shard. It needs only the `group.consume` permission a worker has.
- `group_redrive`, which needs the `group.manage` permission, puts one back in the queue with its attempts reset. The cursor does not move back, so only that record is delivered again.
- `group_discard`, which needs `group.manage` too, stops tracking one. The record itself is untouched.

### Handlers that are safe to run twice

The same record can reach your application more than once, after a lapsed claim, a nack, a lost acknowledgement, or a redrive.
Everything above comes down to one requirement on you: running a handler again has to do no harm.

There are three ways to get there.
You can make the effect idempotent, by setting a value instead of adding to it, or by writing under a key derived from the record.
You can remember what was done, keeping the shard and offset of each finished record with the effect itself, in one transaction, and skipping a record that is already there.
Or the handler can check `attempts` and look before it acts, since a record at attempt 2 or more may have been handled before.

A queue does not keep order either.
Two workers holding adjacent records finish in either order, and a redelivery arrives after newer records.
If your work must stay in order, put it on a stream and read it with a subscription, as [Subscribing across brokers](subscribing-across-brokers.md) covers.

## The code

### Every shard gets a turn

This is `ShardedGroup::poll`, in `crates/sdk/felix-client/src/cluster/sharded/group.rs`:

<!-- expect-end: } -->
<!-- expect: pub async fn poll(&self, max_records: u32) -> Result<Vec<ShardedGroupRecord>> { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/sharded/group.rs:76:103}}
```

Listing: One poll visits the shards in turn and returns the first batch it finds.

What to notice:

- `next` moves on by one with every call, so no shard is always asked first.
- The poll returns at the first shard that has records. Because it does not gather from several, each batch comes from one shard and stays in that shard's order.
- A shard that cannot be polled fails the call, since skipping it would look exactly like a shard with nothing to deliver.
- The poll it makes does not wait. With every shard empty you get an empty list at once, so your loop has to pause before it polls again.

### A lapsed claim is final

This is `refused`, in `crates/sdk/felix-client/src/error.rs`.
Every refusal a broker sends passes through it on the way to the application:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn refused( -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/error.rs:313:337}}
```

Listing: A refusal becomes a typed error, and `stale_claim` is always fatal.

What to notice:

- A coded refusal becomes a `BrokerError`, carrying the code, the retry class and the detail, and the retry loop reads the class.
- `stale_claim` is made `fatal` here, whatever class arrived with it. The group no longer knows the claim, so sending the request again cannot succeed.
- Every other code keeps the broker's class, and falls back to the code's usual class only when the broker sent none.

### An acknowledgement may be sent again

This is `retryable_ack`, in `services/felix-broker-service/src/serving/group_ops/raft.rs`.
Before answering an acknowledgement that failed, the broker passes the error through it:

<!-- expect-end: } -->
<!-- expect: pub(super) fn retryable_ack(err: BrokerError) -> BrokerError { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/group_ops/raft.rs:404:416}}
```

Listing: An acknowledgement that may still commit is answered as retryable.

What to notice:

- `WriteUnsettled` is the broker's name for a write that was proposed and may or may not commit, which for most writes reaches the client as an unknown outcome.
- An acknowledgement's `WriteUnsettled` is turned into the errors a client retries: a stalled shard, or a shard this broker no longer leads.
- The doc comment above the function gives the reason, which is that acknowledging a record again writes nothing new.

## What goes wrong if you get this wrong

**Tying a claim to a connection.**
If a dropped connection released its claims, every network blip would hand a worker's records to someone else while it was still working on them.
A claim that belongs to the group survives the blip, and only time releases it.

**Claims only in the leader's memory.**
A new leader would know the cursor and nothing about what was handed out, so it would hand every unfinished record out again at once, to workers already holding them.
Writing the claim before answering the poll is what lets a leader change pass unnoticed.

**Retrying a stale claim.**
A client that kept retrying a `stale_claim` refusal would spend its whole backoff on a request that cannot succeed, while the worker went on with a record that is no longer its own.

**Treating a lost acknowledgement as a failure of the work.**
A worker that loses the acknowledgement's answer and then undoes its work has made things worse, because the record may be finished in the log.
The safe response is to acknowledge again, or to let the record come back and handle it idempotently.

## Proving it

You can test the client's retry decisions without a broker, with the tests in `crates/sdk/felix-client/src/cluster/tests/decisions.rs`:

```sh
cargo test -p felix-client --lib cluster::tests::decisions::
```

`a_stale_claim_is_never_retried` builds a `stale_claim` refusal that a broker sent with the class `retry`.
It checks that the client fails at once, whether the request went to a remembered leader or not.

For the broker's side, the tests in `crates/server/felix-broker/src/queue/raft/tests.rs` run against a fake Raft group:

```sh
cargo test -p felix-broker --lib queue::raft::
```

`a_claim_survives_a_change_of_leader` hands two records to a named worker, then changes the term.
It checks that the next poll gets only the third record.
It also checks that the holder can still extend and acknowledge on the new leader, and that the claims go out again at attempt 2 once they lapse.
`a_reclaim_on_the_new_leader_takes_the_claims_back` covers a worker that restarts across the change.
`an_ack_above_a_gap_survives_a_change_of_leader` covers an acknowledgement ahead of the cursor.

**Try breaking it.**
In `refused`, in `crates/sdk/felix-client/src/error.rs`, drop the special case, so that `stale_claim` keeps the class the broker sent:

```rust,broken
retry: retry.unwrap_or_else(|| code.default_retry()),
```

Before you run it, predict what the client now does with a `stale_claim` that arrives as `retry`.
Run the first command again.
Three tests fail.
`a_stale_claim_is_never_retried` stops at its first assertion:

```text
  left: Backoff { at_least: 0ns }
 right: Fail
```

The client would now wait out its backoff and send the request again, up to its attempt limit, only to be refused the same way every time, because the claim is gone.
The other two, `every_code_from_the_entry_broker` and `a_routed_retry_or_redirect_reroutes`, fail on the same code: each checks `stale_claim` as one row of the client's decision table.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker but repeated `stale_claim` refusals from one worker. That worker would be slow to notice it had lost a record, and would go on working on it for seconds longer.

## Operating notes

### Sizing a group

<div class="in-production">

**In production:** set `FELIX_GROUP_VISIBILITY_TIMEOUT_MS` a little above the longest a handler normally takes, and extend for the rare slow record. See [Configuration](https://docs.getfelix.dev/features/queues/#configuration). Parts of this page are out of date at this release.

**Why:** Too short a timeout redelivers work that is still being done, and too long a one leaves a dead worker's records stuck. A poll past the in-flight cap answers empty until records are settled.

</div>

### Groups need a disk

<div class="in-production">

**In production:** run consumer groups only on brokers started with `FELIX_DURABLE_STORAGE_DIR`. See [Upgrades](https://docs.getfelix.dev/deployment/upgrades/#raft_consumer_groups). Parts of this page are out of date at this release.

**Why:** A broker with no durable storage does not offer groups at all, because a position lost at every restart would redeliver everything. Groups also wait for the fleet feature `raft_consumer_groups`, because a group's write is a log entry that an older broker refuses. Every 0.8 cluster finalizes it by itself when its first broker registers.

</div>

## Further reading

- [Queues: claims and the cursor](../part6/queues.md) and [Dead letters and redrive](../part6/dead-letters.md): the broker's side of a consumer group.
- [Queues and consumer groups](https://docs.getfelix.dev/features/queues/): the loop, claims, dead letters, creating and moving a group, and every setting.
- [Consumer groups under failure](https://docs.getfelix.dev/clients/resilient-clients/#consumer-groups-under-failure): the same failures, with a worker loop in each client language.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), the passage that begins "Consumer groups": the entries a group writes, and the rules a leader follows.
- [Error codes reference](https://docs.getfelix.dev/reference/error-codes/): `stale_claim`, and what a worker should do with it.

## What comes next

A queue hands each record to one worker.
[Caches and watches from a client](cache-and-watches.md) turns to the other log a client reads, a cache, where every reader wants the latest value of a key and every change to it.
