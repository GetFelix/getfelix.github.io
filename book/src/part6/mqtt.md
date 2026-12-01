# MQTT over the same log

> How do MQTT devices publish to and subscribe from Felix streams?

*Terms used here:* [durable stream](../appendices/glossary.md#durable-stream), [shard](../appendices/glossary.md#shard), [routing key](../appendices/glossary.md#routing-key), [record headers](../appendices/glossary.md#record-headers), [idempotent producer](../appendices/glossary.md#idempotent-producer), [unknown outcome](../appendices/glossary.md#unknown-outcome), [read bound](../appendices/glossary.md#read-bound), [offset](../appendices/glossary.md#offset).

## The short answer

A broker can open a second listener that speaks MQTT, the protocol most small devices use.
MQTT has topics, which devices make up as they publish, and Felix has streams, which are created on purpose.
A **mount** joins them: every topic that starts with a prefix belongs to one durable stream.

A device's `PUBLISH` becomes one record in that stream.
The topic is the record's key and its routing key, the payload is stored as it came, and the other MQTT fields travel as record headers.
The device's `PUBACK` is sent only when the record has the acknowledgement the stream promises.

A subscription reads the stream's shards by offset, up to the read bound, and matches each record's topic against the device's filters.
Nothing new is stored for MQTT.
At this release that also sets the limits: there are no retained messages, no persistent sessions and no QoS 2.

## How it works

[Kafka over the same log](kafka.md) showed one foreign protocol as another way in and out of a stream shard.
MQTT is the harder fit.
Kafka already thinks in logs, partitions and offsets.
MQTT thinks in topics with wildcards, sessions that remember a device, and three delivery levels, and none of those is a log.

### The listener

<div class="in-production">

**In production:** leave TLS on for the MQTT listener, and leave `FELIX_MQTT_ANONYMOUS_TENANT` unset. See [Certificates and TLS](https://docs.getfelix.dev/security/hardening/#certificates-and-tls) and [Tokens](https://docs.getfelix.dev/security/hardening/#tokens).

**Why:** A device sends its token as the MQTT password, so without TLS the token crosses the network in clear text. The anonymous switch gives a whole tenant to anyone who can reach the port.

</div>

The listener is off unless `FELIX_MQTT_LISTEN` names an address.
It speaks MQTT 3.1.1 and 5.0 over TCP, with TLS by default, using the same certificate as the broker's client listener.
`FELIX_MQTT_WS_LISTEN` adds a second socket that carries the same byte stream inside WebSocket messages, for browsers.
After the upgrade, a WebSocket connection is treated exactly as a TCP one.

A device authenticates in its `CONNECT` packet.
The username is the tenant id, and the password is a Felix token, the same one a Felix client would present.
The broker checks it as it checks any token, and keeps what it allows for the life of the connection.

A connection ends when its credential does.
When the token expires or is revoked, the broker closes the connection, and a 5.0 device is told why first.
The same holds for a client certificate: a connection never outlives the certificate's `notAfter`, even one admitted under the anonymous switch.

The listener runs on threads of its own, two by default.
A storm of devices reconnecting spends those threads, and not the ones that serve Felix clients.

### Mounts: from a topic to a stream

A mount is a field on a stream, set through the control plane.
Mounting the stream `telemetry` at `plant/` means the topic `plant/7/line/3/temp` belongs to `telemetry`.
Brokers learn mounts with the rest of the stream catalog, as [The control plane](../part5/the-control-plane.md) described.

The rules keep the question "which stream?" to one answer:

- **A mount is a plain prefix of bytes.** `plant/` does not catch `plant` or `plants/7`.
- **A tenant's mounts cannot overlap.** No mount may be, or begin with, another's, so a topic never has two streams to go to.
- **Only a durable stream can be mounted.** A device relies on its `PUBACK` meaning the message is stored.
- **A prefix cannot hold `+` or `#`, or start with `$`.** MQTT keeps those for filters and for the broker.

A topic under no mount has no stream, and a publish to it is refused.
Felix never creates a stream because a device named a topic.

```mermaid
flowchart LR
    T["PUBLISH<br/>plant/7/line/3/temp"] --> M{"a mount is a<br/>prefix of the topic?"}
    M -->|"no"| R["refused: unmounted"]
    M -->|"plant/ is mounted<br/>on telemetry"| H["hash the whole topic<br/>with the stream's mapping"]
    H --> S["shard 2 of telemetry"]
    S --> REC["record: key = topic,<br/>headers = MQTT fields,<br/>payload as sent"]
```

<p class="figure-caption">A topic finds its stream by prefix and its shard by hash. One topic always lands in one shard.</p>

The mount picks the stream, and the whole topic name picks the shard.
The topic is hashed as a routing key, with the mapping from [Keys and shards](../part1/keys-and-shards.md).
So every message on one topic goes to one shard, and a topic keeps its order.
Two topics under one mount may land in different shards, and have no order between them.

### A PUBLISH becomes a record

The record holds three things.
The payload is the device's bytes, untouched.
The key is the topic name.
Everything else MQTT sent travels in record headers, the block [Event and ack frames](../part4/event-and-ack-frames.md#the-extension-word) introduced:

| Header | What it holds |
| --- | --- |
| `felix.mqtt.qos` | `0` or `1`, the level the device published at |
| `felix.mqtt.content_type`, `.response_topic`, `.correlation_data`, `.payload_format` | The 5.0 properties of the same names, when sent |
| `felix.mqtt.expiry` | When the message expires, as a time. The broker adds the device's expiry interval to its own clock on arrival |
| Any other name | One per 5.0 user property, name for name |

Names that begin with `felix.` belong to the broker.
A device that sends a user property with such a name has that message refused, and nothing is written.

Every MQTT record therefore has headers.
A broker that does not accept record headers refuses every MQTT publish, and names the reason.

### QoS, and what a PUBACK means

MQTT has three **quality of service** levels, QoS for short.
At QoS 0 the device sends and forgets.
At QoS 1 it keeps the message until the broker answers with a `PUBACK`.
QoS 2 adds a second exchange so that a message is delivered exactly once.

Felix serves the first two.

| Level | What the broker does |
| --- | --- |
| QoS 0 | Writes the record, and sends nothing back |
| QoS 1 | Writes the record, waits for the stream's acknowledgement, then sends `PUBACK` |
| QoS 2 | Refused. A 5.0 device was told `Maximum QoS` 1 at connect, and a publish at QoS 2 ends the connection |

A `PUBACK` is the stream's own acknowledgement, carried in another protocol.
On a `Quorum` stream it means the record is committed.
[Making it durable](../part2/making-it-durable.md#when-the-publisher-is-answered) has the table for every combination.
`PUBACK`s leave in the order the publishes arrived, which MQTT requires.

A connection has one write at the broker at a time.
Publishes that arrive meanwhile wait in the connection, and when the write returns, the leading run of them for one shard goes out as the next write.
A device that sends a burst gets its burst written together, with no timer.

Each connection is an idempotent producer.
It takes a producer id when it connects, and numbers what it writes to each shard, as [Idempotent producers](../part4/idempotent-producers.md) described.
On a Raft shard every record takes a sequence of its own, so a change of leader never leaves part of a burst.

That makes one failure safe that would otherwise not be.
If the device reached a broker that does not lead the shard, the broker forwards the write to the leader, with the device's token for the leader to check again.
If the leader's answer is lost, the broker sends the same records under the same sequences, to whichever broker leads the shard by then.
A log that already holds them answers without writing them twice.

The device itself gets no such help.
MQTT marks a resent publish with a `DUP` flag, and the flag says only "I sent this before".
It carries nothing a log could recognise a duplicate by.
So when the broker cannot tell whether a write landed, it sends neither a `PUBACK` nor an error.
An error would say "not stored", which may be false.
It closes the connection, and the application decides whether to publish again and accept a possible duplicate.

### Subscribing: filters over shards

A device subscribes with a **topic filter**.
A filter is a topic name in which `+` stands for exactly one level and `#`, at the end, stands for every level from there on.
`plant/+/temp` matches `plant/7/temp`, and `plant/#` matches everything under `plant/`, and `plant` itself.

A filter is served from the mount its literal part falls under.
The part before the first wildcard has to be at least as long as a mount, so `#` and `+/temp` are refused: they would span streams.

```mermaid
flowchart LR
    F1["filter plant/7/temp"] --> ONE["one reader:<br/>the shard that topic hashes to"]
    F2["filter plant/+/temp"] --> ALL["a reader on every shard<br/>of the mounted stream"]
    ONE --> MT["match each record's key<br/>against the session's filters"]
    ALL --> MT
    MT -->|"matches"| Q["the session's queue,<br/>256 messages"]
    MT -->|"no match, or not<br/>an MQTT record"| D["skipped"]
    Q --> DEV["device"]
```

<p class="figure-caption">A filter with no wildcard reads one shard. A filter with a wildcard reads them all, and filtering happens after the read.</p>

A filter with no wildcard names one topic, and one topic lives in one shard.
A filter with a wildcard could match a topic in any shard, so the broker starts a **reader** on every shard of the stream.
Each reader reads its shard by offset and checks every record's key against the session's filters.
There is no index from topics to offsets.
On a stream with many shards and few matching topics, most of what is read is thrown away.

Three rules about what a reader may read come straight from earlier chapters:

- **It starts at the shard's committed tail** when the filter is accepted. A message published before the `SUBACK` is not delivered.
- **It never reads past the read bound.** A device is never sent a record that a later leader could cut, as [Reading safely](../part5/reading-safely.md) explained.
- **It reads only shards this broker serves.** A filter that covers a shard held elsewhere is refused whole, never served in part. If a shard moves away later, the connection is ended, and a 5.0 device is told to use another server.

A message is delivered at the lower of the level it was published at and the level the filter was granted.
When several of a session's filters match one record, it is delivered once.
A reader takes a record's topic from the key in its headers.
A record written to a mounted stream with no such key has no topic, and is not delivered to MQTT subscribers.
The reverse works: a Felix subscriber of the stream sees every device's payload, with the topic and the MQTT fields in the record's headers.

### A slow device

Each session has one bounded queue between its readers and its connection.
What happens when it is full depends on the level:

- A QoS 0 message is dropped, and the drop is counted.
- A QoS 1 message makes its reader wait. The backlog stays in the log, where it costs no memory.

The second rule is one Felix's own subscribers do not have.
[Fanout](../part2/fanout.md) pushes records into a subscriber's queue and drops when it is full.
An MQTT reader pulls from the log at the device's pace, so a slow device delays only itself.
[Slow consumers](../part7/slow-consumers.md) covers the pushed path.

### Sessions, and what is missing

In MQTT, a **session** is what the broker remembers about a device between connections: its subscriptions, and the QoS 1 messages it has not acknowledged.
A **clean** session is one the broker forgets when the connection ends.

At this release every session is clean, and it lives in the connection's memory.
The consequences are direct:

- A device that reconnects subscribes again, and each filter starts at the tail again. Messages published while it was away are not delivered to it.
- A QoS 1 message is sent to a device once. Nothing resends it after a reconnect, because nothing remembers it was owed.
- A broker restart, or a device moving to another broker, is the same as any other reconnect.

The records themselves are still in the stream.
An application that must not miss a message can read the stream with a Felix client from a saved offset.

The rest of what MQTT offers and Felix does not serve yet:

| MQTT feature | At this release |
| --- | --- |
| QoS 2 | Refused |
| Retained messages | Refused: a publish with the retain flag ends the connection |
| Will messages | A `CONNECT` that carries one is refused |
| Persistent sessions | Not kept. A 5.0 request for a session expiry is answered with 0 |
| Shared subscriptions, topic aliases | Refused |
| Reading a shard another broker serves | Refused at `SUBSCRIBE` |

Each of these is refused where the device can see it, and counted in `felix_mqtt_refused_total`.
None is accepted and then quietly not done.

## The code

### From a topic to a shard

This is `BrokerMounts::resolve`, in `services/felix-broker-service/src/serving/mqtt/mounts.rs`:

<!-- expect-end: } -->
<!-- expect: fn resolve(&self, tenant_id: &str, topic: &str) -> Option<MountedTopic> { -->
```rust
{{#include ../../../felix-src/services/felix-broker-service/src/serving/mqtt/mounts.rs:31:48}}
```

Listing: A topic resolved to its mounted stream, and hashed to a shard.

What to notice:

- `resolve_mount` finds the stream by prefix. `None` is an unmounted topic, and the caller refuses the publish.
- `shard_for_key` is the same routing every keyed publish goes through. The key is the whole topic, not the part after the mount.

### One write at a time, a run at a time

This is the start of `Publishing::start`, in `crates/server/felix-mqtt/src/service/publish.rs`.
It runs when no write is out and publishes are waiting:

<!-- expect-end: } -->
<!-- expect: let first = self.queue.front()?; -->
```rust
{{#include ../../../felix-src/crates/server/felix-mqtt/src/service/publish.rs:128:143}}
```

Listing: The leading run of queued publishes for one shard becomes the next write.

What to notice:

- The loop stops at the first publish for another shard. Taking a later one for the same shard would let it overtake the publish in between.
- `owed` holds, for each record, its place in the list of `PUBACK`s still owed, or `None` for QoS 0. That list is what keeps `PUBACK`s in arrival order.

### Drop at QoS 0, wait at QoS 1

This is inside `read_loop`, in `crates/server/felix-mqtt/src/service/subscribe.rs`, for a record that matched a filter:

<!-- expect-end: } -->
<!-- expect: let qos0 = outgoing.publish.qos == QoS::AtMostOnce; -->
```rust
{{#include ../../../felix-src/crates/server/felix-mqtt/src/service/subscribe.rs:486:500}}
```

Listing: A full session queue drops a QoS 0 message and makes a QoS 1 message wait.

`try_send` never waits, so a full queue costs a QoS 0 message and nothing else.
`send(...).await` holds the reader where it is, so the rest of the backlog stays in the log.

### Matching a topic

This is the body of `walk`, in `crates/server/felix-mqtt/src/filter.rs`.
A session's filters are kept as a tree with one node per level, and `walk` follows a topic's levels down it:

<!-- expect-end: } -->
<!-- expect: let wild_ok = !(at == 0 && dollar); -->
```rust
{{#include ../../../felix-src/crates/server/felix-mqtt/src/filter.rs:131:152}}
```

Listing: One topic matched against every filter of a session in one pass.

What to notice:

- At each level the walk tries three children: `#`, which ends there, `+`, which takes one level, and the level's own name.
- The first `if` is the end of the topic. It also takes a `#` child, because `a/#` matches `a` itself.
- `take` keeps the highest QoS among the filters that matched. That is what delivers a record once when two filters want it.

## What goes wrong if you get this wrong

**Hashing only part of the topic.**
If the shard came from the part of the topic after the mount, moving a mount would move every topic to another shard.
A topic's messages would then be split between two logs, with no order between them.

**Answering before the stream does.**
A `PUBACK` sent when the record was queued would tell a device its reading was stored when a crash could still lose it.
The device deletes its copy at the `PUBACK`, so nothing could send it again.

**Telling a device "failed" when the outcome is unknown.**
A 5.0 error on a `PUBACK` means the message was not accepted.
If the record did commit, the device's retry stores it twice and the device believes it stored it once.

**Serving a filter from the shards that happen to be here.**
A wildcard filter served from two of four shards would deliver half the topics with no error.
The device could not tell a quiet topic from one it was never going to hear.

## Proving it

The listener's own tests need no broker.
They are in `crates/server/felix-mqtt/src/`:

```sh
cargo test -p felix-mqtt --lib filter::
cargo test -p felix-mqtt --lib service::
```

`matches_agree_with_the_rules_over_every_small_filter_and_topic` builds every filter and topic of up to three levels from a small alphabet.
It checks the tree against the specification's rules written out the direct way.
`the_specifications_examples` checks the examples the MQTT specification itself gives.

The broker's side is in `services/felix-broker-service/src/serving/mqtt/`.
`a_batch_sent_twice_is_written_once` sends one batch twice under the same sequence and finds one copy in the log.
`a_raft_shard_withholds_a_record_until_it_is_committed` checks that a reader stops at the read bound.

**Try breaking it.**
In `walk`, delete the lines that let a trailing `#` match its parent, so that the first `if` reads:

```rust,broken
    if at == levels.len() {
        take(node);
        return;
    }
```

Before you run it, predict which topic a device subscribed to `plant/7/#` stops receiving.

Run the filter tests again.
Two fail.
`the_specifications_examples` stops at its first assertion:

```text
assertion failed: player.matches("sport/tennis/player1").is_some()
```

`matches_agree_with_the_rules_over_every_small_filter_and_topic` finds the smallest case:

```text
filter "a/#" topic "a"
```

A device subscribed to `plant/7/#` would still get `plant/7/temp`, and would silently miss anything published to `plant/7`.
Revert the change when you are done.

**What an operator would see.** Nothing. No error is raised and no drop is counted, because to the broker the record simply did not match.

## Operating notes

Felix's production advice on this chapter's topics, kept here so it does not interrupt the explanation.

### Bound what a fleet can hold

<div class="in-production">

**In production:** set the listener's connection limits from the size of your fleet: `FELIX_MQTT_MAX_CONNECTIONS`, `FELIX_MQTT_MAX_CONNECTIONS_PER_IP` and `FELIX_MQTT_CONNECT_RATE`. See [Protect the broker from the fleet](https://docs.getfelix.dev/features/mqtt/#protect-the-broker-from-the-fleet).

**Why:** Devices reconnect together after a network fault. Connections past the limits are closed on arrival, and new ones are paced, so a reconnect storm waits in the kernel's accept queue and not in the broker's memory. Many devices often share one address behind a NAT, which is why the per-address limit is its own setting.

</div>

## Further reading

- [MQTT](https://docs.getfelix.dev/features/mqtt/): turning the listener on, mounting a stream, and connecting a device.
- [MQTT compatibility](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/mqtt-compatibility.md): every packet, every answer and every limit, case by case.
- [MQTT design](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/mqtt-design.md): the plan for sessions, retained messages and the rest. It is a design record, and describes more than is built.

## What comes next

This is the end of Part 6, which showed each thing Felix reads from its logs: caches, counters, queues, commits, and two protocols that are not Felix's own.
Part 7, [Clients](../part7/index.md), turns to the application's side: how a client finds the right broker, keeps its place, and deals with an answer that never came.
