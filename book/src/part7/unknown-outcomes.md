# Unknown outcomes and retries

> What should a client do with a publish it never heard back about?

*Terms used here:* [unknown outcome](../appendices/glossary.md#unknown-outcome), [retry class](../appendices/glossary.md#retry-class), [error code](../appendices/glossary.md#error-code), [cluster client](../appendices/glossary.md#cluster-client), [idempotent producer](../appendices/glossary.md#idempotent-producer), [sequence](../appendices/glossary.md#sequence), [entry broker](../appendices/glossary.md#entry-broker), [leader](../appendices/glossary.md#leader).

## The short answer

When a request fails, the client asks one question: could the broker have applied it?
If it couldn't, the client sends it again by itself, with a backoff, until it succeeds or a budget runs out.
If the answer is "maybe", we don't let the client resend it.
It returns an error that says the outcome is unknown, and your application decides.

Your application has one way to resend safely without having to decide anything, which is an idempotent producer.
It keeps the batch and sends it again under the same sequence until a leader answers.

## How it works

[Event and ack frames](../part4/event-and-ack-frames.md) defined the five retry classes a broker sends with an error, and [Idempotent producers](../part4/idempotent-producers.md) showed what a shard's leader does with a batch it has seen before.
This chapter is about the Rust client that sits between the two.

### Two kinds of failure

What the client can safely do after a failed request depends on how much it was told, and a request can fail in two ways that tell it very different amounts.

In the first, the broker answers with a refusal, which carries an error code and a retry class.
The class is the broker's own statement of whether anything was applied, so the client acts on it and on nothing else.
In Rust such an answer is a `BrokerError`.

In the second, no answer comes: the connection drops, the stream is reset, or nothing arrives in time.
With no statement from the broker, the client has to go by what it knows about itself, which is whether the request was written to the stream.
A request still waiting in the client's own queue when the stream broke was never sent, so it fails with a plain error and nothing can have been applied.
One that was written and not answered is different, because the broker may have applied it a moment before the connection failed.

### What the client retries by itself

A request that applied nothing is safe to send again, but the retrying still needs limits on how many times it tries and how long it takes.

<div class="in-production">

**In production:** leave the reconnect policy's deadline off if you want to wait out a failover, or set it to cover at least one attempt plus the backoff you can afford. See [Reconnection](https://docs.getfelix.dev/clients/resilient-clients/#reconnection).

**Why:** Attempts alone do not bound time, because one attempt can last as long as its own timeout. A deadline shorter than one attempt spends the whole budget on the first try, so no retry happens at all. The defaults are 5 attempts, a 200 ms backoff and a 2 second cap, with no deadline.

</div>

Every retrying call in the cluster client runs under the **reconnect policy** that [The cluster client](the-cluster-client.md#when-what-it-knows-is-wrong) introduced:

| Setting | Default | What it bounds |
| --- | --- | --- |
| `attempts` | 5 | How many times a call tries |
| `backoff` | 200 ms | The ceiling of the first wait. It doubles on each attempt |
| `max_backoff` | 2 s | The longest any one wait may be |
| `deadline` | none | The whole call, across every attempt and every wait |

We don't want clients retrying in step after a failover, so each wait is a random time between zero and the ceiling.

After a refusal, what the client does next follows from the class:

```mermaid
flowchart TD
    F["a publish failed"] --> A{"did the broker answer<br/>with a retry class?"}
    A -->|"no"| W{"was the publish written<br/>to the stream?"}
    W -->|"no"| P["plain error:<br/>nothing was sent"]
    W -->|"yes"| U["AckLost:<br/>outcome unknown"]
    A -->|"fatal"| X["returned at once"]
    A -->|"outcome_unknown"| U2["returned at once:<br/>outcome unknown"]
    A -->|"retry or redirect"| R{"sent to a remembered leader?"}
    R -->|"yes"| E["forget it, and send again now<br/>through the entry broker"]
    R -->|"no"| B["back off, then send again"]
    A -->|"retry_after"| B2["back off for at least<br/>as long as the broker asked"]
```

<p class="figure-caption">What the cluster client does with a failed plain publish. Only the two "outcome unknown" boxes may have written a record.</p>

Three details shape those branches.

The first concerns the leader the client remembers for a shard, which can go stale.
A `retry` or a `redirect` from that broker means the client's memory is wrong, so it forgets the leader and sends again at once through the entry broker.
The same refusal from the entry broker means the cluster has not settled, and there the client backs off, as [The cluster client](the-cluster-client.md#when-what-it-knows-is-wrong) described.

The second is that a `retry_after` refusal may say how long to wait, in `retry_after_ms`, and the client waits at least that long.
We put a limit on that.
If the broker asks for more than `max_backoff`, the client returns the refusal instead of sleeping on it, because sleeping for less would only be refused again.
And you should not find a call sleeping far longer than its policy says.

The third is `not_found`.
A broker learns its streams from the control plane, so one that has just taken over a shard can answer `not_found` for a stream it is about to serve.
The client retries that for 5 seconds, counted from the first such answer.
After that the stream really is missing, and the client stops there, because retrying on would hide a typo behind the attempt budget.

When the budget runs out, you get the last refusal, with a note of how many attempts were made and how long they took.

A retried publish can also land after one your application made later.
If two publishes need to stay in order, wait for the first before you send the second.

### The ways a publish ends unknown

As the client sees it, a publish has an unknown outcome in exactly two shapes.

In one, the broker says so itself, with a refusal whose class is `outcome_unknown`.
These are the codes that usually carry that class:

| Code | What happened |
| --- | --- |
| `quorum_timeout` | The leader wrote the batch, and a majority did not confirm it in time |
| `leadership_lost` | Leadership moved after the leader wrote the batch and before a majority held it |
| `unacknowledged` | The broker stopped waiting for the write's outcome, as when a forward's answer was lost between two brokers |
| `storage` | The storage layer failed, or a forwarded write did not commit in time |
| `internal` | Something failed inside the broker, at a point it cannot place |

[Brokers talking to brokers](../part4/brokers-talking-to-brokers.md#when-the-answer-does-not-come) showed where `unacknowledged` and `storage` come from on a forwarded publish.
The class decides, not the code, so `internal` sent with the class `retry` is retried like any other refusal before a write.

In the other shape, a publish was written and never answered, and the client reports it as `AckLost`.
It covers a connection that dropped, a stream that was reset, and an acknowledgement that did not arrive within 30 seconds.
We set that timeout well above the broker's own, so that the broker's answer normally arrives first and says why.
The client's timeout is there for a broker that answers nothing at all.

Both shapes pass one test, `outcome_unknown(&err)`, so your application does not have to tell them apart.

After an uncoded failure, the broker on the other end of the connection may be dead.
The cluster client therefore replaces its connection before it returns the error, and your next publish goes to a live broker instead of failing the same way again.

### Why a plain publish is never sent again

If you send a record again when it may already be in the log, it may end up there twice.
The two copies have different offsets and the same bytes, so neither the broker nor a reader can tell them apart.
Only your application knows whether its records carry an identity that makes a duplicate harmless.

That is why we don't let the client choose.
`publish` returns the error, and you pick one of three answers.
When a duplicate must not happen, use an idempotent producer, which the rest of this chapter covers.
A conditional publish is for a single writer that must not append after it has been replaced.
And if your consumers tolerate a duplicate, there is `publish_at_least_once`, which resends an unknown outcome under the same policy; its name says what that costs.

### The idempotent producer in the client

A plain publish has to stop at an unknown outcome because a second copy would be a second record.
To get past that, an idempotent producer gives the leader a way to recognise the copy.
It starts by asking a broker for a producer id, with `producer_init`, and from then on it numbers its batches on each shard from zero, as [Idempotent producers](../part4/idempotent-producers.md) described.
A batch of any size takes one sequence.

The producer sends from a task of its own, and each of your calls is a request to that task.
The task owns a **cursor** for every shard the producer has written, and the cursor is in one of three states:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Next: first batch on the shard
    Next --> Next: acknowledged, sequence moves on
    Next --> InDoubt: failed with no definite answer
    InDoubt --> Next: the same batch, sent again, is acknowledged
    InDoubt --> InDoubt: sent again, still no answer
    Next --> Ended: refused by the leader
    InDoubt --> Ended: refused by the leader
```

<p class="figure-caption">A producer's cursor on one shard. The sequence moves only on an acknowledgement.</p>

In `Next`, the cursor holds the sequence the next batch will take.

`InDoubt` holds a sequence and the batches that went out from it with no definite answer.
The sequence has not moved, because the batch may be in the log under it, so your next call on that shard must carry the same batch with the same routing key.
The producer sends it under the same sequence, and the leader either writes it or answers that it already holds it.
A different batch is refused in the client and nothing is sent, since a leader that held the first batch would have to refuse the second as `sequence_reused`, which ends the producer.

`Ended` holds a refusal from the leader, such as `sequence_gap` or `unknown_producer`.
Every later call on that shard fails with the same reason, because a resend cannot mend a gap, and a producer the log has forgotten cannot learn whether its last batch landed.
You start a new producer, and accept that the batch in question may be written again.

Through a cluster client, you don't have to do the resending, because the producer does it.
An unknown outcome is the one case it was built for, so where a plain publish would stop, it retries under the reconnect policy.
The broker it remembered as leader may be the one that just failed, so after each backoff it reconnects and forgets that leader.
A `not_leader` refusal names the shard's leader and its address, and the producer connects there and sends the same batch.
It follows one such hop per attempt: a second refusal means the answer is still moving.
The call fails only when the policy is spent, and it leaves the cursor `InDoubt`.

Two more rules govern the cursor.

The first covers a caller that gives up.
Dropping a call does not cancel it: once a batch has been handed to the producer's task, it is sent and answered whether or not anyone is waiting.
If you stopped waiting and the batch ended in doubt, nobody is left to resend it, so the producer resends it itself, before the next batch on that shard.

The second limits how far ahead `publish_batches`, which sends several batches without waiting for each answer, can run.
A leader remembers a producer's newest 64 sequences.
A resend after a failure has to find the whole unanswered run still remembered, or it would be refused as expired.
So the client never has more than that unanswered, and at most 64 batches are in flight on a shard.

### Conditional publishes, and other requests

A writer that must not append after it has been replaced needs the leader to check where its batch will land.
A **conditional publish**, `publish_if`, does this by naming the offset the writer expects its batch to take.
The leader writes it there or refuses it, and a refusal is an answer, not an error: it carries the shard's next offset.

It cannot duplicate a record, because a second copy would find the expected offset already taken.
That is also why you must not resend it blindly after a lost answer.
The resend would be refused by the very write it repeats, and you could not tell that from another writer having taken your place.
Read the shard from the expected offset instead, to see what landed.
After an unknown outcome on a batch of several records, any prefix of the batch may be there.

We apply the same split to every other write.
A cache write and a consumer group call are sent again only after a coded refusal that says nothing was applied.
An atomic commit and a conditional publish are narrower still: only `not_leader` sends them again, because the broker checks that it leads before it applies anything.
A lost answer to any of them is returned, not resent, as an `AckLost` for a commit or a conditional publish and as a plain error for a cache write or a group call.
Reading twice does no harm, though, so a read is retried after any error that is not final, such as a refused credential.

One code is made final in the client whatever class it arrives with.
`stale_claim` means a consumer group no longer knows the claim an acknowledgement named.
Sending the acknowledgement again cannot succeed, and the record will be handed out again anyway.

## Try it

Start a one-broker cluster and point `felixctl` at it, as [Running the labs](../introduction.md#running-the-labs) shows.

An idempotent producer's safety rests on one answer from the leader, which is that a batch it already holds, sent again under the same sequence, is not written again.
You cannot lose an acknowledgement on demand, and `IdempotentProducer` keeps the sequence to itself, so it gives you no way to send an acknowledged batch twice.
This short program therefore uses the low-level send under it, `publish_idempotent_batch`, where the caller chooses the sequence.
It asks for a producer id with `producer_init`, sends a batch of two records under sequence 0, and then sends the same batch under sequence 0 again, as a resend after a lost answer would.
After that it sends a different batch under sequence 0, and a last one under sequence 1.

Make a crate named `idempotent-resend` with these dependencies, and `src/main.rs` below:

```toml
[dependencies]
felix-client = { git = "https://github.com/GetFelix/felix", tag = "{{felix_ref}}" }
tokio = { version = "1", features = ["macros", "rt-multi-thread"] }
anyhow = "1"
```

```rust
{{#include ../../labs/rust/src/bin/idempotent-resend.rs}}
```

Build it with `cargo build --release`, put its `target/release` directory on your `PATH`, and run it from the directory that holds `token.jwt` and `brokers.pem`:

```sh
{{#include ../../labs/7.4-idempotent-resend/steps.sh:resend}}
```

You should see something like:

```text
{{#include ../../labs/7.4-idempotent-resend/sample/resend.txt}}
```

Your producer id and offsets will differ.
The two sends under sequence 0 report the same first offset, because the second send was a success and its answer says where the batch landed the first time.

The third line is a refusal.
The leader holds other records under sequence 0, so this batch is not a resend, and nothing of it was written.
`outcome_unknown` says `false`: you know what happened to this batch.
Sequence 1 is then written as usual.
This program carries on after the refusal only because it keeps no cursor, whereas an `IdempotentProducer` refused this way would move its cursor to `Ended`.

Now read the stream from the start of its log:

```sh
{{#include ../../labs/7.4-idempotent-resend/steps.sh:read}}
```

You should see something like:

```text
{{#include ../../labs/7.4-idempotent-resend/sample/read.txt}}
```

After the record `felix-cluster` published while starting, you see `order-1` to `order-4`, each once.
Four batches were sent and two were written, and `order-8` and `order-9` are nowhere.

This is why the producer's cursor can stay `InDoubt` and send again for as long as its policy allows.
Whether or not the first send landed, the same batch under the same sequence leaves one copy in the log.
What you haven't seen is the cursor itself, which only moves to `InDoubt` when a send gets no definite answer.
The tests under [Proving it](#proving-it) drive that case against a stub broker.

## The code

### One test for "maybe"

This is `outcome_unknown`, in `crates/sdk/felix-client/src/error.rs`:

<!-- expect-end: } -->
<!-- expect: pub fn outcome_unknown(err: &anyhow::Error) -> bool { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/error.rs:237:244}}
```

Listing: A failed write may have been applied in two cases, and no others.

What to notice:

- The client adds context to errors as they travel up. `err.chain()` walks the error and everything it wraps, so the test still finds the cause.
- `AckLost` is the client's own knowledge: the request was written and not answered.
- The second arm reads the broker's class and ignores its code, which means a code this client has never seen still gives the right answer.

### The decision table

This is the heart of `next_step`, in `crates/sdk/felix-client/src/cluster/retry.rs`.
`broker` is the refusal, and `attempt` says how the request was sent:

<!-- expect-end: } -->
<!-- expect: match broker.retry { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/cluster/retry.rs:320:349}}
```

Listing: What follows a coded refusal: fail, reroute or back off.

What to notice:

- There are two arms for `OutcomeUnknown`. The first applies only when the caller set `resend_ambiguous`, which an idempotent producer and `publish_at_least_once` do. Everyone else falls to `Next::Fail`.
- `Reroute` needs `attempt.routed`, meaning the refusal came from a broker the client had remembered as the leader. It waits for nothing, because the fault is the client's memory.
- `stale_width` is excluded from the reroute. It says the stream's shard count has changed, and that is about the stream, whichever broker you ask.
- `RetryAfter` passes the broker's `retry_after_ms` on as the least the next wait may be.

### The producer's cursor

This is the cursor, in `crates/sdk/felix-client/src/publish/idempotent.rs`:

<!-- expect-end: } -->
<!-- expect: enum Cursor { -->
```rust
{{#include ../../../felix-src/crates/sdk/felix-client/src/publish/idempotent.rs:1122:1139}}
```

Listing: Where a producer stands on one shard.

What to notice:

- `InDoubt` keeps the batches themselves as well as their sequence, because that is how the producer can check that a resend is the same batch, and resend one whose caller went away.
- We keep `routing_key` too, since another key on the same shard is a different record, however alike the payloads.
- `settled` holds the batches of the failed call that were acknowledged, so the same call made again sends only the rest.
- `Ended` keeps the refusal, so every later call can report why.

## What goes wrong if you get this wrong

Suppose a client treated `quorum_timeout` as retryable.
It would write a second copy of every batch whose majority was slow, and your application would see one success while the stream held the record twice, with no error reported anywhere.

Treating a lost answer as a failure goes wrong too.
If your application reads `AckLost` as "not written" and moves on, it may later meet the record in the stream.
If it reads `AckLost` that way and publishes again, it has made the duplicate itself.
We gave the error its own type so that neither reading is the easy one.

The last mistake is moving the sequence on a failure.
Suppose the producer gave a failed batch's sequence up and numbered the next batch one higher.
If the failed batch never landed, the leader refuses the next one as a gap.
Reusing the sequence for a different batch is no better, because a leader that held the first one would answer the second as written when it was not.
Holding the batch and the sequence together until a leader answers is the only state that is right in both cases.

## Proving it

The decision table is tested without a broker, in `crates/sdk/felix-client/src/cluster/tests/decisions.rs`:

```sh
cargo test -p felix-client --lib cluster::tests::decisions::
```

`every_code_from_the_entry_broker` lists all twenty codes with what follows each, and fails if a code is added without a row.
`outcome_unknown_is_resent_only_on_request` checks the five unknown-outcome codes three ways: from the entry broker, from a remembered leader, and with a resend allowed.
`an_unknown_code_follows_its_class` gives the client a code it does not know with each of three classes.

Tests in the same directory run the client against a stub broker inside the test process:

```sh
cargo test -p felix-client --lib cluster::tests::
```

`an_outcome_unknown_publish_is_surfaced` answers a publish with `quorum_timeout`, and checks that the stub received exactly one publish.
`an_abandoned_batch_in_doubt_is_re_sent_before_the_next` drops a producer's call, fails its batch, and checks the sequences the stub saw: 0, then 0 again, then 1.
`a_batch_in_doubt_is_not_re_sent_under_another_key` checks that a different key is refused without anything being sent.

**Try breaking it.**
In `next_step`, make an unknown outcome retryable for every caller:

```rust,broken
RetryClass::OutcomeUnknown => backoff,
```

Before you run it, predict how many of the twenty codes in the first test now get the wrong answer.
Run the decision tests again.
Three fail.
`every_code_from_the_entry_broker` stops at the first code it meets with that class:

```text
  left: Backoff { at_least: 0ns }
 right: Fail
```

The assertion's message names the code, `quorum_timeout`.
`outcome_unknown_is_resent_only_on_request` and `an_unknown_code_follows_its_class` fail the same way.
Five of the twenty codes now lead to a resend: every one whose usual class is `outcome_unknown`.
Revert the change when you are done.

**What an operator would see.** Nothing on the broker, and no errors in the application, but after a slow commit or a failover some records would be in a stream twice, at different offsets.

## Operating notes

### A lost answer to a conditional publish

<div class="in-production">

**In production:** do not resend a conditional publish whose answer was lost. Read the shard at the expected offset to find out whether it landed. See [Conditional publish](https://docs.getfelix.dev/clients/resilient-clients/#conditional-publish).

**Why:** If the first send landed, it refuses the resend, and that looks the same as another writer having taken over. Only a read tells the two apart.

</div>

## Further reading

- [Building resilient clients](https://docs.getfelix.dev/clients/resilient-clients/), "Reconnection", "Errors and retry classes" and "Writes whose outcome is unknown": the same rules in every client language, with examples.
- [Errors across clients](https://docs.getfelix.dev/clients/errors/#errors-that-do-not-come-from-a-code): what each client calls a lost acknowledgement and a refused producer.
- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Error codes": each code, its usual class and when a broker sends another.

## What comes next

A write can end without the client knowing whether it landed.
Reads are easier on this point, because the log holds whatever the reader missed.
[Subscribing across brokers](subscribing-across-brokers.md) covers where a subscription goes, and how it survives its shard moving or its broker failing.
