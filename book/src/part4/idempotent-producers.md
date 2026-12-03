# Idempotent producers

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 20 lines here rest on the mechanism it replaces. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does a resent batch land exactly once, across a leader change?

*Terms used here:* [idempotent producer](../appendices/glossary.md#idempotent-producer), [unknown outcome](../appendices/glossary.md#unknown-outcome), [Raft](../appendices/glossary.md#raft), [leader](../appendices/glossary.md#leader), [term](../appendices/glossary.md#term), [committed](../appendices/glossary.md#committed), [purge](../appendices/glossary.md#purge), [sequence](../appendices/glossary.md#sequence), [producer mark](../appendices/glossary.md#producer-mark), [producer state](../appendices/glossary.md#producer-state), [cut batch](../appendices/glossary.md#cut-batch), [lane](../appendices/glossary.md#lane).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

An idempotent producer takes an id from a broker and numbers its batches on each shard, from zero.
Every batch carries the id and its number, the **sequence**, and both are stored in the log with the batch's records.
Before the shard's leader writes a batch, it looks the producer up in its own log.
If the log already holds that sequence, the leader writes nothing and answers with the offsets the batch got the first time.
Because the answer comes from the log, and Raft gives every leader the same committed log, a new leader answers as the old one would.

## How it works

### The problem: a retry that lands twice

[Brokers talking to brokers](brokers-talking-to-brokers.md) ended with a client told that its batch's outcome is unknown, and [The kind of system Felix is](../part1/distributed-systems-primer.md#an-error-is-not-a-no) said that an error is not a "no".
When the answer to your publish never arrives, its outcome is unknown.
The connection may have dropped after the leader wrote the batch, or the leader may have stopped before a majority confirmed it in time.
So the batch may be in the log and it may not.

That leaves a plain publisher with two bad choices.
If it gives up, a batch that was not written is lost.
But if it sends the batch again, a batch that was written is now in the stream twice.
No reader can tell the copies apart.

An idempotent producer removes the choice, because it can send the same batch again under the same sequence and the shard writes it at most once.

### An id and a sequence

For the shard to recognise a resend, every batch needs a name that says who sent it and which of their batches it is.
The "who" is a **producer id**, which a producer asks a broker for before anything else, with a `producer_init` message.
The broker answers with 64 random bits.
We make ids random so that producers created on different brokers, or before and after a restart, do not collide.

The producer then counts its batches on each shard, starting at zero, and that count is the batch's sequence.
A publish carries both numbers: [Frames and flags](frames-and-flags.md) showed `FLAG_BINARY_PUBLISH_IDEMPOTENT`, which adds them to a binary batch.

The producer follows four rules:

- It sends a batch it got no answer for again under the **same** sequence.
- It never sends a different batch under a sequence it has used.
- It moves to the next sequence only when the broker answers `publish_ok`.
- It sends to the shard's leader. An idempotent publish is never forwarded.

The last rule is the one place this chapter departs from [A publish arrives](../part2/a-publish-arrives.md).
If a broker forwarded these publishes, one batch could reach the leader through two brokers at once.
So a broker that does not lead the shard refuses an idempotent publish with `not_leader`, and names the leader and, when it knows it, the leader's client address.

### The sequences live in the log

Suppose the leader kept each producer's numbers in a table in its memory.
The next leader would start without that table, and a resend of a batch the old leader had already committed would be written a second time.
What lets the scheme survive a failure is that we keep the numbers in the records themselves.

Each record of an idempotent batch is stored with a **producer mark**.
The mark on a batch's first record names the producer id, the sequence and how many records the batch has, and each later record names the same batch and its own position in it.
[Segments and the byte format](../part3/segments-and-the-byte-format.md#the-record) showed the kind bits in a record's header that say a mark is there.

On a Raft shard each record is a log entry and the mark is part of the entry, which means it is replicated with the record and every member's log holds it.
Each member reads the marks in its own log and derives a small table from them, the **producer state**.
For every producer, it says the newest sequence the log holds and where its recent batches landed.

Because the table comes from the log, a restarted broker rebuilds it by reading its log, and a log that a later leader cuts back forgets exactly the batches that were cut.

Reading a whole log on every open would be slow, though, so the table is saved to a `producers` file each time a segment is sealed.
That file, the **producer snapshot**, only saves rereading sealed segments: if it is lost or damaged, the open takes longer and reaches the same table.

### What the leader does with a batch

A batch arriving at the leader may be new, may be a resend of one already written, or may show that the producer and the log have lost track of each other.
To tell these apart, the leader checks it against its producer state before it proposes anything to the Raft group.

```mermaid
flowchart TD
    B["batch from producer 7,<br/>sequence n"] --> K{"does the log know<br/>producer 7?"}
    K -->|"no, and n is 0"| W["written"]
    K -->|"no, and n is not 0"| U["refused: unknown_producer"]
    K -->|"yes"| S{"how does n compare with<br/>the newest sequence held?"}
    S -->|"one past it"| W
    S -->|"further past it"| G["refused: sequence_gap"]
    S -->|"one of the last 64"| D{"same payloads?"}
    S -->|"older than that"| X["refused: sequence_expired"]
    D -->|"yes"| A["answered with the first offsets,<br/>nothing written"]
    D -->|"no"| R["refused: sequence_reused"]
```

<p class="figure-caption">How a leader places an idempotent batch. Only two paths write anything.</p>

| The sequence is | The leader | What the producer does |
| --- | --- | --- |
| The next one expected | Writes the batch and answers `publish_ok` | Moves to the next sequence |
| One it remembers, with the same payloads | Answers `publish_ok` with the first arrival's offsets, and writes nothing | Moves on: the batch is in the log once |
| One it remembers, with different payloads | Refuses with `sequence_reused` | Stops. It broke the second rule |
| Past the next expected | Refuses with `sequence_gap`, naming the one expected | Stops. A batch in between never arrived |
| Older than it remembers | Refuses with `sequence_expired` | Stops. Whether the batch was written cannot be told |
| Not zero, from a producer the log does not know | Refuses with `unknown_producer` | Stops, and starts again under a new id |

A refusal reaches the client as a `publish_refused` message.
Every refusal means the producer and the log no longer agree about what was sent, so it ends the producer on that shard.
`not_leader` is the exception, and there the producer sends the same batch to the broker named.

A producer that reused a sequence for different records would, if the leader compared only numbers, be told they were written when they were not.
So the leader also compares a **digest**, a CRC-64 over the batch's record lengths and bytes.
We don't store it in the records.
Each member computes it from the records its log holds, and every member arrives at the same value.

A resend is answered only once the batch it repeats is committed, so if the leader wrote the batch in this term and it has not committed yet, the answer waits for that commit.
For the same reason an idempotent batch is never answered early on a `Leader` stream ([Making it durable](../part2/making-it-durable.md)): it always waits for its commit.

### Across a leader change

A leader can write your batch, replicate it, and stop before its answer reaches you.
You then resend to a leader that was elected afterwards.

```mermaid
sequenceDiagram
    participant P as Producer
    participant A as Leader A
    participant B as Leader B, elected later
    P->>A: producer 7, sequence 4
    A->>B: entry at offset 20, marked producer 7, sequence 4
    Note over A: stops before its answer reaches the producer
    P->>B: producer 7, sequence 4, again
    Note over B: its log holds sequence 4 at offset 20
    B-->>P: publish_ok at offset 20, nothing written
    P->>B: producer 7, sequence 5
    B-->>P: publish_ok, written
```

<p class="figure-caption">A resend to a new leader. Leader B never saw the first send, and answers it from the entry it replicated.</p>

The resend in that picture lands on a leader that never saw the first send, so its check is only as good as what its own log holds at that moment.
Two rules make the check safe.

First, a leader serves a term only once the blank entry of that term has committed.
By then its log holds everything earlier leaders committed, so the check sees every batch that could have been acknowledged.

Second, one producer's batches take turns, because the log learns a batch when openraft writes it, not when the batch is handed over.
The next batch is checked only once the one before it has been written to this leader's log, or given up on, so two sends of the same sequence cannot both find it missing.
A batch that waits for its producer's turn waits off the shard's [lane](../part2/a-publish-arrives.md), so other connections' publishes go ahead.

### A batch cut in half

A leader can stop with only the start of a batch replicated, since a batch of several records is several entries and nothing in Raft commits several entries all or none.
If the resend were then written again whole, that start would be in the stream twice.

So we have the next leader finish the batch instead.
Its log remembers the batch as **cut**, with, say, two records held of four.
When the producer resends, the leader checks the first two records against what it holds, writes only the last two, and answers with the first record's original offset and the last record's new one.

This has two consequences for you as a client.
Other entries, such as the new leader's blank entry, can lie between the two parts, so the batch's offsets are not always one run.
And the start of a batch can reach subscribers before the batch is acknowledged, because a batch is not an atomic unit for readers.

When a log cannot tell what it holds of a cut batch, it refuses the resend with `sequence_expired`, since writing the batch again would repeat whatever records are still there.

### How long a producer is remembered

We bound the producer state, so a log can't recognise every resend you might send it, and each bound is a way to be refused.

| What is remembered | For how long |
| --- | --- |
| A producer | While any of its batches is still in the log |
| A producer's recent batches | The newest 64 |
| Producers per shard | 4,096. Past that, the one written longest ago is forgotten |
| A producer whose batches a purge removed | Its newest sequence only, as a tombstone |

The window of 64 covers a producer's batches in flight, not its history, which is why we have the Rust client keep at most 64 batches unanswered.

Retention would also open a gap.
Suppose every batch of a producer has been purged, and it then resends its first batch, sequence 0.
A log that had forgotten the producer would take that as a new producer's first batch and write it again, so we keep a tombstone, and the log refuses the resend as expired.

### What the guarantee does not cover

The guarantee is about one producer id and one shard.

A new producer is a new id, so an application that restarts and sends the same records under a new producer id has them written again.

On an in-memory stream the sequences are kept in the leader's memory.
A new leader answers `unknown_producer`.
Such a stream loses its records with its leader too.

Nor is the guarantee exactly-once delivery.
A consumer can still receive a record twice, for example when a queue hands it out again, and deduplication on the reading side belongs to the application.

## The code

### Placing a batch

This is where the leader acts on what its log says.
It is the middle of `Broker::propose_idempotent`, in `crates/server/felix-broker/src/broker/publish/proposed.rs`, for a batch the log holds no unfinished part of:

<!-- expect-end: ProducerSequence::Unknown | ProducerSequence::Next => {} -->
<!-- expect: match log.producer_sequence(producer_id, sequence) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish/proposed.rs:397:421}}
```

Listing: A batch placed against the log: answered, refused, or let through to be proposed.

What to notice:

- `log.producer_sequence` asks this broker's own log, and there is no other source, which is why any leader gives the same answer.
- `Held` returns before anything is handed to the Raft group. The caller answers with `first` and `last` once that record is committed.
- `Unknown` is refused unless the sequence is 0. A new producer's first batch is the only one a log can take on trust.
- `Retired` is the tombstone, and it is refused as expired. So is `Partial`, because a batch the log holds part of was dealt with just above this `match`, and the producer's turn keeps one from opening in between.
- Only the last arm falls out of the `match`, and everything after it proposes the batch.

### Where a sequence stands

The log's answer comes from `ProducerState::classify`, in `crates/server/felix-storage/src/disk_log/producers.rs`.
This is its second half, once the producer is known:

<!-- expect-end: None => ProducerSequence::Expired, -->
<!-- expect: let expected = producer.last_sequence + 1; -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/disk_log/producers.rs:364:382}}
```

Listing: A known producer's sequence is the next one, a gap, a remembered batch, or expired.

What to notice:

- `expected` is one past the newest sequence held. Only that exact value is `Next`.
- `recent` holds the newest batches, newest last, at most 64 of them. `back` counts how far behind the newest this sequence is.
- A sequence further back than `recent` reaches is `Expired`. The log may well have held it once, and cannot say.
- A `Held` batch carries its `last` offset separately from `first`. For a batch finished after a cut, the two are not a batch length apart.

### Telling a resend from a reuse

This is `SequenceReuse::check`, in `crates/server/felix-broker/src/broker/publish.rs`:

<!-- expect-end: Ok(()) -->
<!-- expect: fn check(self, sequence: u64, held: Option<PayloadDigest>, payloads: &[Bytes]) -> Result<()> { -->
```rust
{{#include ../../../felix-src/crates/server/felix-broker/src/broker/publish.rs:851:859}}
```

Listing: A batch under a remembered sequence must have the remembered payloads.

`held` is the digest the log derived from the batch it holds, so a batch with a different one is not a resend, and is refused with `SequenceReused`.
`held` is `None` only for a batch known from a producer snapshot written before digests were kept, and such a batch is taken to match.

## What goes wrong if you get this wrong

Suppose each leader kept the producers in memory and started with an empty table when it won a term.
Leader A commits sequence 4 and stops before answering, and leader B knows nothing of producer 7, or believes its newest sequence is 3.
The resend of sequence 4 is written a second time.
Felix's TLA+ model has a configuration, `FelixRaftIdempotentMemory.cfg`, that makes exactly this change, and the model checker finds the duplicate.

The producer's turn guards against a quieter mistake, which is checking a batch before the one ahead of it is written.
If sequence 5 were checked while sequence 4 was still on its way to the log, the log would call 5 a gap.
Or two sends of sequence 4 would both find it missing, and both be written.

A cut batch written again whole fails too, since the records the earlier leader replicated are still in the log.
They would be in the stream twice, which is the failure the producer was created to prevent.

And if a purged producer were forgotten without a trace, a resend of its batch would look like a new producer's first batch, and be written.

## Proving it

The Raft tests for idempotent publishes are in `crates/server/felix-replication/src/raft/tests/idempotent.rs`.
They run small Raft groups inside one process, with no network:

```sh
cargo test -p felix-replication --features raft --lib raft::tests::idempotent::
```

`a_batch_sent_again_is_answered_and_not_written_again` sends sequence 0 twice.
It checks that the second answer names the first one's offset and is marked a duplicate, then checks each refusal in turn.
Across an election, `a_batch_resent_to_the_next_leader_is_not_written_again` does the same, and `a_batch_cut_by_a_leader_change_is_finished_by_its_resend` covers the cut batch.

The producer state has unit tests of its own:

```sh
cargo test -p felix-storage --lib disk_log::producers::
```

`a_held_batch_is_found_and_the_next_is_expected` and `a_sequence_older_than_the_window_is_expired` pin the classification in the second listing.

**Try breaking it.**
In `propose_idempotent`, make the leader forget what `Held` means.
Replace the `Held` arm with one that still checks the payloads, then falls through to propose the batch:

```rust,broken
ProducerSequence::Held { digest, .. } => {
    reuse.check(sequence, digest, &payloads)?;
}
```

Before you run the Raft tests again, predict what the second send of sequence 0 will be answered with, then run them.
Five fail, `a_batch_sent_again_is_answered_and_not_written_again` and `a_batch_resent_to_the_next_leader_is_not_written_again` among them.
The first stops where it compares the resend's answer with the first send's:

```text
  left: ((4, 4), false)
 right: ((3, 3), true)
```

The test expects the first send's offset, 3, marked as a duplicate, and gets a new offset, 4, with no such mark.
The resend was written, so the batch is in the log twice.
Revert the change when you are done.

**What an operator would see.** You would see nothing on the broker, because every publish is answered `publish_ok`.
Consumers, though, would see the same records twice after any failover or lost connection, with different offsets.

The design also has a TLA+ model, `docs/formal/FelixRaftIdempotent.tla`.
It checks, over elections and resends to any leader, that no record is committed twice.
[TLA+ models](../part9/tla-models.md), in Part 9, explains what such a model checks.

## Operating notes

### Resend only through the producer

<div class="in-production">

**In production:** when a publish fails with an unknown outcome, send it again only through an idempotent producer, and send the same batch with the same key. See [Writes whose outcome is unknown](https://docs.getfelix.dev/clients/resilient-clients/#writes-whose-outcome-is-unknown).

**Why:** The resend goes out under the same sequence, so it lands once, across reconnects and leader changes. If you sent a different batch while the first was in doubt, it would reuse or skip a sequence, and a refusal from the broker ends the producer on that shard.

</div>

### Deduplicate on the reading side yourself

<div class="in-production">

**In production:** where a duplicate is unacceptable to a consumer, such as billing, deduplicate in the application, keyed on something the record carries. See [Semantics](https://docs.getfelix.dev/architecture/semantics/).

**Why:** An idempotent producer keeps a publish retry from duplicating a record, but delivery to a consumer is still at least once, and only your application knows what makes two records the same.

</div>

## Further reading

- [Wire protocol](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/protocol.md), "Idempotent producers": the contract, each refusal, and why answers keep their order. Parts of this page are out of date at this release.
- [Per-shard Raft](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/per-shard-raft.md), "Idempotent publishes": turns, cut batches, and what a purge and a snapshot carry. Parts of this page are out of date at this release.
- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md), "Producer marks" and "`producers`: the producer snapshot".
- [Writes whose outcome is unknown](https://docs.getfelix.dev/clients/resilient-clients/#writes-whose-outcome-is-unknown): using an idempotent producer from each client.

## What comes next

This is the end of Part 4, which covered the bytes that travel between clients and brokers, and between brokers.
Part 5, [Many brokers](../part5/index.md), turns to the Raft groups that every chapter so far has leaned on: how a shard's copies elect a leader, fence an old one, and change their members.
