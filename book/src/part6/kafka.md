# Kafka over the same log

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 45 lines here rest on the mechanism it replaces, including the whole code half: the first listing, the tests and the exercise. Also felix #3361 (an in-memory stream shard becomes a one-member Raft group over a log held in memory; its control-plane-assigned owner, lease and generation go): about 1 lines here rest on an in-memory shard having no log and one placed owner. The issue does not say whether such a stream gains offsets. Both are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> How does a Kafka client produce to and fetch from a Felix stream?

*Terms used here:* [durable stream](../appendices/glossary.md#durable-stream), [shard](../appendices/glossary.md#shard), [offset](../appendices/glossary.md#offset), [leader](../appendices/glossary.md#leader), [read bound](../appendices/glossary.md#read-bound), [idempotent producer](../appendices/glossary.md#idempotent-producer), [sequence](../appendices/glossary.md#sequence), [record headers](../appendices/glossary.md#record-headers), [fleet feature](../appendices/glossary.md#fleet-feature).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will run each shard of an in-memory stream as a Raft group of one member, over a log held in memory. Today such a shard has no log, and one owner placed by the control plane ([#3361](https://github.com/GetFelix/felix/issues/3361)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

A broker can open a second listener that speaks part of the Kafka protocol.
We map a Kafka topic to a durable Felix stream and a partition to a shard, and a Kafka offset is simply the shard's own offset, with no table in between.
A produce goes through the broker's publish path on the shard's leader, and a fetch reads the shard's log up to what is committed.
That makes a record the same record whichever protocol wrote it, which a Kafka consumer and a Felix subscriber both see at the same offset.

The listener serves producers, and consumers that assign their own partitions.
Consumer groups and transactions are missing, and a client that asks for either is refused with an error it prints.

## How it works

The earlier chapters of this part each showed one way of reading a log.
A protocol that isn't Felix's own is one more way in and out of the same stream shards, at the edge of the broker.
So nothing is copied into a second store and nothing Kafka-shaped is kept on disk.

```mermaid
flowchart LR
    KP["Kafka producer"] -->|"Produce"| KL["Kafka listener"]
    FP["Felix publisher"] -->|"binary batch"| QL["QUIC listener"]
    KL --> PUB["the broker's publish path,<br/>on the shard's leader"]
    QL --> PUB
    PUB --> LOG[("stream shard's log")]
    LOG -->|"read up to the commit"| KF["Kafka listener:<br/>Fetch"]
    LOG -->|"fanout"| FS["Felix subscriber"]
    KF --> KC["Kafka consumer"]
```

<p class="figure-caption">Two protocols, one log. The Kafka listener writes through the same publish path and reads the same records.</p>

### A second listener

<div class="in-production">

**In production:** leave `FELIX_KAFKA_TLS` on, and leave `FELIX_KAFKA_ANONYMOUS_TENANT` unset. See [Certificates and TLS](https://docs.getfelix.dev/security/hardening/#certificates-and-tls) and [Tokens](https://docs.getfelix.dev/security/hardening/#tokens).

**Why:** A Kafka client authenticates with a Felix token as its SASL password, so without TLS that token crosses the network in clear text. And the anonymous switch gives anyone who can reach the port read and write access to a whole tenant.

</div>

The listener is off unless `FELIX_KAFKA_LISTEN` names an address.
It is a plain TCP listener, with TLS by default, and it sits beside the broker's QUIC listener for Felix clients.
We keep the protocol code in its own crate, `felix-kafka`, which reaches the rest of the broker through a single trait, `Cluster`.
The broker service implements that trait, and through it the crate can check a credential, ask who leads a shard and have a write admitted.

The listener speaks only part of Kafka, so it advertises nine request types, each at a bounded range of versions:

| Request | What it does here |
| --- | --- |
| `ApiVersions` | Says which requests and versions the listener speaks |
| `SaslHandshake`, `SaslAuthenticate` | Authenticate the connection, with SASL/PLAIN |
| `Metadata` | Lists topics, partitions, and each partition's leader |
| `ListOffsets` | Earliest, latest, and the offset for a time |
| `Fetch` | Reads records, and waits when there are too few |
| `Produce` | Writes record batches |
| `InitProducerId` | Hands an idempotent producer its id |
| `FindCoordinator` | Answered only to refuse it |

Send anything else and the connection closes, except for the group and transaction requests, which get the refusals described below.
That includes admin requests, so you can't create a topic from a Kafka client.
A topic is a durable stream that you create through the control plane, and its partition count is its shard count.

### Who the connection is

A Kafka client proves who it is with SASL/PLAIN.
The username is the tenant id, and the password is a Felix token, the same token a Felix client sends when a stream authenticates, checked by the same code.
Permissions carry over too: you need what a Felix subscribe needs to read a topic, and what a Felix publish needs to produce to it.

Because the tenant comes from the credential and never appears in a topic name, one tenant cannot name another's streams by spelling them out.

A connection never outlasts its credential.
When the token expires or is revoked, the connection is closed, idle or not, and the same holds for a client certificate where the broker asks for one.

`FELIX_KAFKA_ANONYMOUS_TENANT` is a switch for a developer's laptop.
With it, a connection that never authenticates acts as that tenant and may read and write every one of its streams.
Even then, a connection whose client presented a certificate ends when that certificate does, and a certificate that has already ended is refused.

### Names and numbers

| Kafka | Felix |
| --- | --- |
| Topic `orders.created` | Stream `created` in namespace `orders`, split at the first dot |
| Partition `n` | Shard `n` |
| Offset | The shard's own offset |
| High watermark | Where readers stop: the commit, or the log's tail if that is lower |
| Log start offset | The oldest offset retention has kept |
| Broker id | A hash of the Felix node id, the same on every broker |
| Record value | The Felix payload |
| Record timestamp | The broker's append time |

A Kafka consumer addresses records by offset and expects them to be there later, but an in-memory stream keeps only its replay ring.
That is why we offer only durable streams.
A stream whose name cannot make the round trip is left out too, such as one in a namespace that contains a dot.

Offsets need no translation, because a shard's offsets start at zero and rise by one, which is Kafka's model already.
They are not all records, though.
As [Claiming a place in line](../part2/claiming-a-place-in-line.md#not-every-entry-holds-a-record) showed, some offsets hold no record a client receives: a new leader's blank entry, a membership change or a trim.
A Felix subscriber is told how many were skipped, while a Kafka consumer needs to be told nothing, since each record in a batch carries its own offset.
The case that needs care is a run of such offsets at the end of what was read, and [the code below](#a-page-of-the-log-as-a-record-batch) shows it.

If you write one stream from both kinds of client, you might expect a key to land in the same shard either way.
It may not.
A Kafka producer hashes a record's key itself and names the partition in the request, and the listener writes to the shard it was told without hashing the key again.
A Felix client hashes with the function from [Keys and shards](../part1/keys-and-shards.md), which is not the one a Kafka client uses.
Records with one key therefore stay in one shard for Kafka producers and in one shard for Felix publishers.
The two may not choose the same one, and per-key order holds only among the writers of one protocol.

### Finding the leader

A Kafka client connects to each partition's leader itself, so something has to tell it which broker that is.
Kafka's model of a cluster is already Felix's, with one leader to a partition and `Metadata` to name it.
So we put the listener inside every broker instead of building a gateway in front of them.

Each broker registers the address of its Kafka listener with the control plane, which lets any broker answer `Metadata` with the address of every partition's leader.
On a shard run by a Raft group, the leader it names is the one the group elected, which is not always the one placement prefers.
A partition's replicas are the shard's replica set.
Its in-sync replicas are listed as the leader alone, because Felix does not track a follower's catch-up in the sense Kafka means, and the listener does not claim what nothing checks.

Only the elected leader takes a partition's produces and fetches, and a Kafka request is never forwarded or served by a follower.
If a client asks any other broker, it gets `NOT_LEADER_OR_FOLLOWER` and asks for `Metadata` again.

```mermaid
sequenceDiagram
    participant C as Kafka consumer
    participant A as Broker A
    participant B as Broker B
    C->>A: Metadata for orders.created
    A-->>C: partition 1 is led by broker A
    C->>A: Fetch partition 1 from offset 42
    A-->>C: records 42 to 57
    Note over A,B: the group elects B
    C->>A: Fetch partition 1 from offset 58
    A-->>C: NOT_LEADER_OR_FOLLOWER
    C->>B: Metadata, then Fetch from offset 58
    B-->>C: records 58 onward
```

<p class="figure-caption">A leader change, as a Kafka consumer sees it. The offsets are the log's, and the new leader holds the same log, so nothing is skipped or repeated.</p>

### Produce

A produce can be refused for more than one reason, and is handled one partition at a time, in a fixed order.

1. The principal needs permission to write. That is checked before the stream is looked up, so a caller who may not write a stream cannot learn whether it exists.
2. The records have to decode. The listener reads Kafka's current batch format, uncompressed or compressed with gzip, snappy, lz4 or zstd. Decompression stops at 16 MiB a batch.
3. This broker has to lead the shard, in a term it has open, which is the same question a Felix publish is asked in [Terms, leases and fences](../part5/terms-leases-and-fences.md). Anything else is `NOT_LEADER_OR_FOLLOWER`.
4. The batch is published: it is proposed to the shard's Raft group and takes its place in the shard's order.

From step 4 on it is an ordinary Felix batch, whose offsets, durability, replication and delivery to Felix subscribers are the broker's own, not the listener's.

What you wait for depends on `acks`.
With `acks=0` the records are written and no answer is sent.
With `acks=1` or `acks=all`, the answer comes when the stream's own acknowledgement would, which is at the commit on a `Quorum` stream, and from the leader's log while its lease holds on a `Leader` stream.
[Making it durable](../part2/making-it-durable.md#when-the-publisher-is-answered) has the table.
So `acks=all` never claims more than the stream gives: it does not make a `Leader` stream wait for a majority.

A connection doesn't have to sit idle while a batch commits.
Its produces take their places in order as they are read, and wait for their commits while the broker reads the next request.
Up to 8 answers are waited on at once, and they go out in request order, because that is Kafka's rule.
Once a batch has taken its place, it runs to its commit whether or not its answer can be written.
A produce also counts against its tenant's publish quota, as a Felix publish does.

Not everything a Kafka producer sends is kept.
Its timestamp is always dropped, since a Felix record's time is the broker's append time.
A record's key and headers are dropped too, and counted, unless `FELIX_KAFKA_RECORD_HEADERS` is on, in which case they are stored as the record headers block of [Event and ack frames](../part4/event-and-ack-frames.md#the-extension-word) and a fetch returns them.
On a Raft shard that needs the fleet feature `raft_record_headers`.
Every 0.8 cluster finalizes it by itself.
Only where the control plane logged that it gave up is a produce that carries a key or headers refused with `INVALID_RECORD`, with nothing written, until an operator finalizes it ([Upgrades and fleet features](../part10/upgrades.md#what-a-new-cluster-finalizes-by-itself)).

### Idempotent producers

Kafka and Felix count an idempotent producer's writes differently.
Kafka numbers records, and a batch carries the sequence of its first one, whereas Felix numbers batches.
We don't teach the log a second rule.
Instead, the listener stores each record of an idempotent Kafka batch as a Felix batch of one record, which puts record `i` of a batch with base sequence `s` at sequence `s + i`.
Now the log's rule, "one more than the last", is exactly Kafka's.
The records of one request still go to the Raft group as one proposal, so a request costs one round through the group.

The producer gets its id by asking with `InitProducerId`, as any Kafka producer with idempotence on does.
What the listener hands back is a Felix producer id, as [Idempotent producers](../part4/idempotent-producers.md) described, and nothing on the broker remembers issuing it, because everything a leader needs is in the log.

Everything that chapter showed then applies unchanged.
A batch sent again after a leader change is answered by the new leader with its first offset, and nothing is written.
A batch cut short by a leader change is finished by its resend.
The refusals map onto Kafka's error codes: a gap is `OUT_OF_ORDER_SEQUENCE_NUMBER`, an unknown producer is `UNKNOWN_PRODUCER_ID`, and a resend older than the log remembers is `DUPLICATE_SEQUENCE_NUMBER`.

A Kafka producer also has more than an id to carry over.
It has an **epoch**, a small number a client raises when it starts its sequences again at zero, and the listener packs both into one Felix producer id.
To the log, a later epoch is then a producer it has not seen, and once it holds the later one, an earlier epoch's batch is refused.

What we pay for storing records this way is the producer mark on every record such a producer writes, where a Felix producer's batch pays for it once.

### Fetch

A record past the commit could still be cut by a later leader, so a fetch must never hand one out.
It names a partition and an offset, and the listener reads the shard's log from there, only as far as the high watermark.
On a Raft shard that is the read bound of [Reading safely](../part5/reading-safely.md).
You might expect an offset between the bound and the log's tail to be an error, but it isn't out of range, only not readable yet, so the fetch is answered empty.
Below the oldest kept offset, or past the tail, a fetch gets `OFFSET_OUT_OF_RANGE`, and the client applies its own reset policy.

A trim this leader has not heard of is a second hazard.
To keep from reading below one, a fetch that starts below the log's tail first waits for the leader's read index, as a Felix read does.

When there are fewer bytes than the client asked for, the fetch waits, up to the client's limit and never more than 30 seconds.
It is woken by the shard's commit instead of by a timer, so a waiting consumer gets a record as soon as it is committed.
Leadership can move during that wait, which is why each wake asks again whether this broker still leads the shard.
A fetch that outlived the broker's leadership is refused, with no record read after the lead was lost.

One large record must not stall a consumer, so at least one record is returned even when it is larger than the fetch's byte limit.

Translating also costs work on the way out, because the records are decoded and encoded again as one uncompressed Kafka batch for each consumer.
Felix subscribers, by contrast, all share a frame encoded once, as [Fanout](../part2/fanout.md) showed.

### What is refused

A Kafka client that goes looking for a group coordinator and gets no answer waits for ever.
So `FindCoordinator` is answered with `GROUP_AUTHORIZATION_FAILED` and a sentence that says to assign partitions instead, a code that makes the client print the message and stop.

We refuse because the two kinds of group are different models, and we chose not to put one on top of the other.
Kafka's groups assign whole partitions to consumers, through a coordinator and a rebalance protocol.
Felix's groups, in [Queues: claims and the cursor](queues.md), hand out single records to workers and need no coordinator.
If your consumer calls `assign` and keeps its own offsets, it works.
Anything built on `group.id` and `subscribe` does not, which rules out Kafka Connect, Kafka Streams and similar tools.

Transactions get the same treatment: a producer with a transactional id is refused, with its own code and sentence.

Some other things you might rely on in Kafka are missing too.
There is no log compaction, so a record with a null value is stored as an empty payload and deletes nothing.
Kafka's retention settings do nothing, and a stream's own retention applies.
Leader epochs are reported as unknown, and fetch sessions are not kept.

## The code

### A page of the log as a record batch

A page read from the log can contain offsets that have no record to give a consumer.
Handling them falls to `encode_page`, in `crates/server/felix-kafka/src/records.rs`, which a fetch hands the records it read, the offset it started at, and where it stopped:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn encode_page( -->
```rust
{{#include ../../../felix-src/crates/server/felix-kafka/src/records.rs:37:56}}
```

Listing: A page of a shard's log becomes one Kafka batch, and an empty batch over a trailing run of offsets that hold no record.

What to notice:

- `is_data` keeps only the records a client receives, so a blank entry or a membership change that is in the page is left out of the batch.
- A hole before or between records needs nothing, because each record carries its own offset and the next one moves the consumer's position past the hole.
- A hole at the end is the problem. With nothing after it, the consumer would fetch from the same offset again and get nothing, for as long as nobody publishes.
- The empty batch covers `run_start` to `end - 1`, and a consumer that reads it fetches next from `end`.

### Where a fetch stops

A fetch has to decide how far it may read, and what to say when you ask for more than that.
This is the middle of `read_partition`, in `crates/server/felix-kafka/src/api/fetch.rs`:

<!-- expect-end: } -->
<!-- expect: let high_watermark = match readable.high_watermark(tail, parked) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-kafka/src/api/fetch.rs:206:231}}
```

Listing: A fetch is bounded by the commit, and an offset past it is answered empty, not as an error.

What to notice:

- `high_watermark` asks the broker for the shard's read bound, and with `parked` it also asks whether this broker still leads. `NotServed` sends the client back to `Metadata`.
- `Settling` is a leader that has just won and has no commit point for its term yet, so it answers empty from the log's start and the consumer polls again.
- The last stable offset is the high watermark, since Felix has no transactions and nothing sits between them.
- Out of range is judged against the log's start and its tail, not the high watermark. For an offset the group has not committed yet, the consumer waits and sees no error.

### Two numbers in one producer id

Kafka identifies a producer by two numbers, where Felix has a single producer id.
Fitting them together is the job of `felix_producer`, in `crates/server/felix-kafka/src/api/producer_id.rs`:

<!-- expect-end: } -->
<!-- expect: pub(crate) fn felix_producer(id: i64, epoch: i16) -> u64 { -->
```rust
{{#include ../../../felix-src/crates/server/felix-kafka/src/api/producer_id.rs:70:73}}
```

Listing: A Kafka producer's id and epoch packed into one Felix producer id.

The top bit marks the id as packed from Kafka's, and also keeps it from being zero.
The Kafka id takes 47 bits and the epoch the low 16.
Putting the epoch inside the id means the log's producer state needs no notion of an epoch at all, because a new epoch is just a new producer, starting at sequence 0.

## What goes wrong if you get this wrong

**A second copy of the data.**
A gateway that kept Kafka's records in a store of its own would need that store's durability, replication and recovery, and it would have to keep two logs in step.
That is the dual write [What Felix is for](../part1/what-felix-is-for.md) set out to remove.
Writing through the broker's publish path means a Kafka producer's record is a Felix record from the moment it has an offset.

**A translation table for offsets.**
If Kafka offsets were numbered separately, the table from one to the other would be state that has to survive every failover, and after losing it a consumer's saved offset would mean nothing.
By using the log's own offsets we have nothing to lose.

**Serving past the commit.**
A fetch that read to the log's tail could return a record that a later leader then cuts.
The consumer would have processed a record that no longer exists, at an offset another record now holds.

**Leaving a consumer behind a hole.**
Without the empty batch, a consumer at a trailing blank entry never moves, and reports lag for ever on a partition that has nothing to give it.

## Proving it

The listener's tests run against one broker inside the test process, with no network:

```sh
cargo test -p felix-kafka --lib records::
cargo test -p felix-kafka --lib api::tests::fetch::
```

`a_page_leaves_out_membership_and_counter_records` encodes a page of five records, three of them not data, and checks that two come back at their own offsets.
`fetch_moves_a_consumer_past_a_trailing_generation_start` fetches a log that ends in a new leader's blank entry, and checks the consumer's next offset is the tail.
`a_fetch_reads_only_to_the_commit_point` and `a_parked_fetch_is_refused_once_this_broker_stops_leading` guard the two bounds on a fetch.

Felix also tests the listener from outside, with `kcat`, a command-line Kafka client, in `services/felix-broker-service/tests/kafka_kcat.rs`.
`kcat_produces_and_felix_and_kcat_read_the_same_records` is the chapter's claim as a test.
You need `kcat` installed to run those, and they are not part of the exercise below.

**Try breaking it.**
In `encode_page`, stop writing the empty batch:

```rust,broken
if false && end > run_start {
```

Before you run it, predict what a consumer sees when the last offsets of a page hold no record.

Run the first command again.
One test fails, `a_page_leaves_out_membership_and_counter_records`:

```text
  left: 1
 right: 2
```

The page now encodes as one batch where the test expects two.
Both data records are still there at the right offsets, so no consumer reads a wrong record, but the batch that moves the consumer past offset 4 is gone.
Revert the change when you are done.

**What an operator would see.** On an idle partition, a Kafka consumer would sit one or more offsets behind the high watermark, reporting lag that never clears.
It would start moving again only when the next record was published.

## Operating notes

### Storing keys and headers is a one-way step

<div class="in-production">

**In production:** turn `FELIX_KAFKA_RECORD_HEADERS` on only once the fleet has finalized `record_headers` and `raft_record_headers`, which every 0.8 cluster does by itself when its first broker registers; `felixctl features ls` shows them. See [Upgrades](https://docs.getfelix.dev/deployment/upgrades/#record_headers).

**Why:** The first stored key or header moves a log to a storage format that an older build refuses to open. Nearly every Kafka producer sends keys, so the setting is off by default, and enabling the listener never turns it on as a side effect.

</div>

## Further reading

- [Kafka wire compatibility](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/kafka-compatibility.md): every request and version, the error mapping, producer epochs, and why there is no coordinator. Parts of it are out of date at this release.
- [Kafka compatibility](https://docs.getfelix.dev/features/kafka/): a quick start, use cases, and troubleshooting.
- [Idempotent producers](../part4/idempotent-producers.md): what the log does with a producer's sequences.

## What comes next

Kafka's model of topics, partitions and offsets was close enough to map onto shards directly.
[MQTT over the same log](mqtt.md) covers a protocol that is further away: topics with wildcards, sessions, and delivery levels of its own.
