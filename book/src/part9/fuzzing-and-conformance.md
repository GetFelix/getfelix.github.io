# Fuzzing and conformance

> How is Felix tested against input nobody wrote on purpose, and against clients it did not write?

*Terms used here:* [frame](../appendices/glossary.md#frame), [flags](../appendices/glossary.md#flags), [peer](../appendices/glossary.md#peer), [segment](../appendices/glossary.md#segment), [torn tail](../appendices/glossary.md#torn-tail), [golden vector](../appendices/glossary.md#golden-vector), [conformance suite](../appendices/glossary.md#conformance-suite), [capability](../appendices/glossary.md#capability).

## The short answer

Every decoder that reads bytes from outside the process has a fuzz target.
A **fuzz target** is a function that takes arbitrary bytes, hands them to one decoder, and asserts properties of the result.
Meanwhile the fuzzer, libFuzzer, mutates inputs to reach new code and records any input that makes it panic.
Felix has seventeen targets, over the client frame codec, the broker-to-broker frames, the Raft messages, the segment files, and the Kafka and MQTT codecs.
Surviving isn't enough for us, so each target asserts more than "no panic".
What decodes must encode back to the same bytes, lengths must agree with the bytes present, and anything a decoder cannot interpret must be refused, not read as something else.
When the fuzzer finds a crash, it becomes an ordinary `cargo test` in the decoder's crate.

Conformance covers the other direction, other people's code talking to Felix.
Golden vectors pin the bytes of a frame, a runner drives a real broker over QUIC with frames built by hand, and a catalogue of scenarios pins what a client must do.
We also check Felix's MQTT codec against bytes written by an MQTT client Felix did not write.

## How it works

### Two kinds of untrusted bytes

Felix reads two kinds of bytes it did not just produce in memory, and each can go wrong in its own way.
A client frame, a Kafka request, an MQTT packet or a WebSocket upgrade is written by whoever connects, and it reaches a decoder before authentication.
There the worry is that something gets past the decoder that should not.
A segment file, its sparse index and the small state files beside each shard were written by Felix itself, earlier, and with those the worry is that recovery lies about them.

Between the two sit the bytes from a peer broker.
A peer has authenticated, but that is not the same as being trusted with a length field, because a broker running a different version, or a damaged one, can send anything.
The Raft target's comment says it plainly: an authenticated peer "is not a peer trusted with a count".

### What a target asserts

A decoder can pass "no panic" for ever and still accept bytes it did not account for, simply by ignoring trailing slack.
So we hold the targets to four shared properties, which `crates/protocol/felix-wire/tests/wire_fuzz.rs` lists at its top:

1. No panic, ever. A hostile frame must produce a typed error.
2. No unbounded allocation, because a count or length field is "a number from a stranger" until it has been checked against the bytes present.
3. No silent acceptance. An unknown flag bit or message kind is refused.
4. Round-trip fidelity, meaning that what decodes re-encodes to the bytes it came from.

The third property is [rule 1 of the design rules](../closing/design-rules.md#1-refuse-what-you-cannot-interpret), refuse what you cannot interpret, turned into an assertion.
Picture an extended frame whose extension word sets a bit no layout defines, followed by a body that is valid without it.
A developer would not think to write that input, but a fuzzer is good at finding it, and a decoder that skipped the unknown bit would read the body with confidence.
With the assertion in place you get a crash instead of a quiet misreading.

The fourth property catches a subtler version of the same mistake.
If two different byte strings decode to one message, something other than the length prefix is deciding where a message ends.
We ask the decoder's output to re-encode to its exact input, which turns ignored slack into a failure.

Some targets add properties of their own:

| Target | Crate | Property beyond the shared four |
| --- | --- | --- |
| `frame` | `felix-wire` | The lenient header decoder the QUIC reader uses agrees with the strict one on everything but flags. |
| `internal_message` | `felix-wire` | The envelope a peer reader uses to step over a frame agrees with the full header; each kind needs every capability listed as required for it and none outside its list. |
| `record_headers` | `felix-wire` | `validate` and `decode` accept exactly the same blocks. |
| `raft_request` | `felix-replication` | The deadline the listener reads cheaply matches the full decode, capped at 10 seconds. |
| `segment_recovery` | `felix-storage` | Whatever recovery keeps is a contiguous prefix, and the recovery plan predicts what startup does. |
| `kafka_records` | `felix-kafka` | No batch inflates past 16 MiB. |
| `mqtt_packet` | `felix-mqtt-wire` | Waiting for more input takes nothing from the buffer; the encoding is a fixed point. |

The `record_headers` property is there because the broker stores a block that passes `validate` without parsing it again.
If `validate` accepted a block that `decode` refused, a subscriber would later be handed bytes it could not read.

### Reaching a decoder the crate does not export

The Raft message layouts in `felix-replication` and the Kafka request parser in `felix-kafka` are not part of either crate's API, so a target outside the crate has no public way in to these private decoders.
Three crates, `felix-replication`, `felix-kafka` and `felix-storage`, have a `fuzzing` feature for this.
Behind it is a `fuzzing` module whose functions run the decoder and assert the properties, which leaves the Raft and Kafka targets at one line each.
Only the fuzz crates depend on the feature.

Each fuzz crate lives in a `fuzz/` directory beside the crate it tests: `felix-wire`, `felix-mqtt-wire`, `felix-mqtt`, `felix-kafka`, `felix-replication` and `felix-storage`.
`cargo-fuzz` needs a nightly compiler and links libFuzzer, so we keep all of them out of the workspace, and a plain `cargo build --workspace` stays on the pinned stable toolchain.

### Seeds, corpus and campaigns

A fuzzer that starts from empty input spends most of its time guessing magic numbers.
To spare it that, we commit a `seeds/` directory per target in `felix-wire`, `felix-mqtt-wire`, `felix-mqtt` and `felix-kafka`, with one well-formed input per layout.
The frame seeds, for example, include a plain frame, a publish batch, a publish ack and an event batch with offsets.
The `binary_payload` target goes further and loops over every flag combination a body decoder is reachable through, so the fuzzer does not have to find the two bytes that pick a layout.

The **corpus** is libFuzzer's working set, every input it has kept because it reached new code.
It lives in `corpus/<target>` and is git-ignored.
We give a run the corpus directory first and the seeds second, so that new inputs are written to the corpus and never into the committed seeds.

The targets run on two budgets.

On a pull request, CI's `fuzz` job runs `task fuzz` with `FUZZ_SECONDS=30`, so every target gets 30 seconds.
We treat this as a regression gate, there to catch a decoder change that breaks something the seeds or a short mutation reach.

Every night, `fuzz-nightly.yml` starts at 03:17 UTC with one job per target and a default budget of 1500 seconds each.
Each target's corpus is restored from the Actions cache, grown, and saved again, so every night builds on what earlier nights found.
On Sundays, `cargo fuzz cmin` drops inputs that add no coverage.

A run started by hand with `task fuzz` defaults to 60 seconds a target.
In the nightly run, an input that takes longer than 30 seconds counts as a crash, so a hang is reported instead of eating the job's time.

### From a crash to a test

A fuzz finding is only useful if it stays found, and left alone it may not.
The fuzz run is not a test anyone else runs, and the corpus that reached the bug may be gone in a week.
That is why our fuzzing guide asks for the crashing input to become a regression test in the decoder's own crate, on stable, under `cargo test`.

```mermaid
flowchart LR
    A[nightly run<br/>finds a crash] --> B[crash input uploaded<br/>as fuzz-crash-target]
    B --> C[reproduce locally<br/>cargo fuzz run target file]
    C --> D[shrink it<br/>cargo fuzz tmin]
    D --> E[fix the decoder]
    E --> F[commit the input as<br/>a test in the crate]
    F --> G[cargo test holds the fix<br/>on every pull request]
```

The Kafka listener shows the whole path.
Felix decodes Kafka requests and record batches with the `kafka-protocol` crate.
The `kafka_records` target found two faults in version 0.18 of it.
The crate reserved vector capacity from a client-supplied count before reading any element, so a tiny frame could ask for gigabytes.
And adding a record's offset delta to its batch's base offset could overflow `i64`, which panics in a debug build and wraps in a release build.
We now build a patched copy of `kafka-protocol` from `vendor/`, and `vendor/VENDORED.toml` records the upstream version and what the patch changes.
The inputs that found both faults are tests in `crates/server/felix-kafka/tests/decode_bounds.rs`.

A regression in the common cases shouldn't have to wait for a fuzz run to show up, so we also keep a cheaper layer under the fuzzer.
`wire_fuzz.rs` drives the same properties as the `felix-wire` targets, from a seeded xorshift generator, so the inputs are the same on every run.
`felix-mqtt-wire` has `tests/generated.rs`, which builds random packets, encodes them, then cuts, flips and pads the bytes.
We don't use a property-testing framework.
Each is a plain loop over seeds, which means a failure prints a seed that reproduces it.
They run under `cargo test`, so those regressions fail before any fuzz budget is spent.

### Conformance: the vectors, the runner and the catalogue

A decoder that survives bytes nobody meant has told you nothing about whether Felix and a client agree on bytes somebody did mean.
That second question belongs to conformance, which answers it in three layers, each pinning something different.

```mermaid
flowchart TB
    V["Golden vectors<br/>felix-wire/tests/vectors<br/>pin the bytes of a frame"]
    R["Conformance runner<br/>cargo run -p felix-conformance<br/>pins what a broker answers"]
    S["Scenario catalogue<br/>scenarios.toml + verify<br/>pins what a client does"]
    V --> R --> S
```

**Golden vectors** are the contract for byte formats, and they make a format change impossible to miss.
An encoder that moves one byte fails a test, and the author must decide whether every client in every language should move with it.
[Event and ack frames](../part4/event-and-ack-frames.md#proving-it) introduced the files in `crates/protocol/felix-wire/tests/vectors/`.
Each JSON file gives a message's fields and its exact bytes, and binary vectors carry the decoded values too, so you can test a client's decoder as well as its encoder.
The vector README calls them "the source of truth for cross-language encoding/decoding".
The segment format has its own vectors, which [Segments and the byte format](../part3/segments-and-the-byte-format.md#the-bytes-exactly) showed.

**The conformance runner** is `felix-conformance` run with no arguments.
It starts a broker in the same process, serves it over real QUIC, and checks it twice.
The first pass sends frames built by hand, "so they test the wire protocol rather than the reference client's use of it."
The second pass goes through `felix-client`.
The runner checks publish and subscribe order, a cache entry expiring, atomic commits, shard moves, deleted streams and acknowledgement offsets.
It also checks connection faults, through a UDP interposer that can drop, reset or stall a link.
Several checks are refusals, seen from outside the broker.
A client that does not offer the 0.8 baseline must get `below_baseline` ([Negotiation, not versions](../part4/negotiation-not-versions.md) shows that case).
A publish to shard 1 of a one-shard stream must be refused with `invalid_request`, and the runner then proves nothing was written.

**The scenario catalogue** and its verifier hold each client binding to the same list of behaviours.
[One implementation, several bindings](../part7/bindings.md#the-conformance-suite) covers them, and this chapter does not repeat that.
Seen from the broker's side, the catalogue only describes client behaviour; the bytes underneath it are pinned by the vectors and the broker's answers by the runner.

### Clients Felix did not write

The vectors and the catalogue check clients that read Felix's documents, and the Kafka and MQTT listeners face clients that never heard of Felix.
For MQTT, `crates/protocol/felix-mqtt-wire/tests/vectors/rumqttc.txt` holds 55 packets written by rumqttc 0.25.1, an MQTT client library for Rust.
A small generator in `tests/vectors/rumqttc-gen` produces them, and each must decode and encode back to the same bytes.
The exception is four MQTT 5 packets where rumqttc orders properties differently; properties are a set, so we compare those as decoded packets.
`tests/malformed.rs` holds the other side, packets the specification says to refuse, each citing the statement it comes from.

Some cluster tests go one step further and drive real brokers through a failover with rumqttc, and with Kafka frames built by the `kafka-protocol` crate.
[History checking and the cluster harness](history-checking.md) covers that harness.

## The code

### The frame target

This is the part of `fuzz_targets/frame.rs` that runs after a frame decodes:

<!-- expect-end: assert_eq!(frame.header.flags & !(KNOWN_FLAGS | FLAG_EXTENDED), 0); -->
<!-- expect: // Property 1: arbitrary bytes decode or error, never panic. -->
```rust
{{#include ../../../felix-src/crates/protocol/felix-wire/fuzz/fuzz_targets/frame.rs:30:54}}
```

Listing: The four properties the frame fuzz target asserts about any frame that decodes.

What to notice:

- An input that fails to decode returns early, because a refusal is a pass. Only a panic or a failed assertion is a finding.
- Property 2 protects the next frame. A reader finds the next frame by this length, so a decode that disagreed with it would desynchronise the whole stream.
- Property 4 is rule 1 of the design rules. We let `FLAG_EXTENDED` through because its extension word is checked by the body decoders, which [Frames and flags](../part4/frames-and-flags.md#the-rule-for-the-extension-bit) explains.

### The Raft message entry point

The Raft decoders are private to `felix-replication`, so the target calls this function behind the `fuzzing` feature:

<!-- expect-end: (before, after) => assert_eq!(before, after), -->
<!-- expect: pub fn raft_request(bytes: &[u8]) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-replication/src/raft/fuzzing.rs:18:47}}
```

Listing: The `raft_request` fuzzing entry point, which decodes a Raft message as a listener does and checks the cheap deadline, the round trip and the cut.

What to notice:

- `raft_deadline` reads the sender's deadline from bytes 2 to 6 without a full decode. The assertion holds it to the same answer as the full decode, capped at `RAFT_MAX_DEADLINE`.
- You might expect the round trip to be byte-identical to the input, but member sets are re-encoded in their own order. What the target checks instead is that encoding is stable: encode, decode, encode again, compare.
- `wire::fit` cuts an append's entries to a size budget, and the target checks that the cut keeps at least one entry and never adds any.

### A crash kept as a test

<!-- expect-end: assert!(kafka_protocol::records::RecordBatchDecoder::decode_all(&mut body).is_err()); -->
<!-- expect: fn a_record_delta_that_overflows_its_batch_base_is_refused() { -->
```rust
{{#include ../../../felix-src/crates/server/felix-kafka/tests/decode_bounds.rs:44:50}}
```

Listing: The regression test made from a `kafka_records` crash, kept as a fixture file in the crate.

What to notice:

- The input is a file in `tests/fixtures/`, not bytes rebuilt by a helper. Because it is the fuzzer's own input, it fails the way the fuzzer found.
- We ask for an error without naming which one. What we require is a refusal, and which check refuses is the decoder's business.

## What goes wrong if you get this wrong

A decoder that panics on a client frame lets a stranger crash the code serving that client.
In the Kafka or MQTT listener, that panic is reachable before authentication, by anyone who can open a socket.

A decoder that sizes a buffer from a count it has not checked is worse.
`a_length_larger_than_the_buffer_is_refused_rather_than_allocated` in `wire_fuzz.rs` sends a header claiming four gigabytes and carrying one byte.
One such frame per connection could push a broker out of memory.

The quietest failure is a decoder that skips what it does not know.
It reads a body with the wrong layout and hands the broker a message the client did not send, and because it never crashes, no fuzzer finds it by panic alone.
So we have the targets assert refusal and round trip as well as survival.

Without vectors, an encoder change that moved one field would pass every Rust test, because the Rust decoder would move with it.
The Python and TypeScript clients, built on the same core, would also agree.
A client written from the protocol document in another language would be the one to break, and nobody in Felix's CI would see it.

## Proving it

The seeded layers run with the ordinary tests:

```sh
cargo test -p felix-wire --test wire_fuzz
cargo test -p felix-wire --test vectors
cargo test -p felix-mqtt-wire --test golden --test malformed --test generated
cargo test -p felix-kafka --test decode_bounds
cargo test -p felix-kafka --lib api::tests::parse::
```

`a_frame_decodes_to_exactly_what_was_on_the_wire_or_not_at_all` runs 2,000 seeds of noise, real headers with random bodies, and the same frames with their length corrupted.
`an_unknown_flag_bit_is_refused_on_every_frame_that_carries_one` tries each header bit outside the known mask, alone and beside a known flag.
At this release all 16 header bits are defined or are `FLAG_EXTENDED`, so it finds none to try; new layouts take extension-word bits.
`rumqttc_vectors_round_trip` reads the rumqttc file.
`truncated_and_corrupted_seeds_never_panic` cuts and corrupts every committed Kafka seed.
`fuzz_seeds_decode_and_round_trip`, in `generated.rs`, checks that the MQTT seeds stay well-formed.

The conformance runner runs as a test of its binary:

```sh
cargo test -p felix-conformance --bin felix-conformance conformance_main_smoke
```

The fuzz targets themselves need nightly and `cargo-fuzz`:

```sh
cargo install cargo-fuzz
task fuzz
cd crates/protocol/felix-wire/fuzz
cargo +nightly fuzz run frame corpus/frame seeds/frame -- -max_total_time=300
```

**Try breaking it.**
In Felix's vendored copy of `kafka-protocol`, in `vendor/kafka-protocol/src/records.rs`, put back the unchecked addition that the `kafka_records` target found:

```rust,broken
let offset = batch_decode_info.min_offset + offset_delta as i64;
```

The fixture holds two batches, each with a valid checksum.
The second has a base offset of `i64::MIN` and a record whose offset delta is negative.
Before you run it, predict: does `a_record_delta_that_overflows_its_batch_base_is_refused` fail at its `assert!`, or somewhere else?

Run `cargo test -p felix-kafka --test decode_bounds`.
One test fails, `a_record_delta_that_overflows_its_batch_base_is_refused`.
It does not reach its assertion.
Tests build with overflow checks on, so the addition panics with `attempt to add with overflow`, which is what the fuzzer saw.
In a release build the same addition would wrap to a large positive offset, and decoding would go on.
For this fixture a later length check still refuses the record, but only by luck of the bytes that follow.
The other three tests in the file pass.
Revert the change when you are done.

**What an operator would see.** In a debug build, the task decoding a crafted produce would panic. In a release build, the decoder would compute a record offset the client never sent, and only the bytes after it would decide whether the batch was refused.

## Further reading

- [Fuzzing](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs-site/src/content/docs/development/fuzzing.md): every target, the per-PR and nightly runs, and how to reproduce a crash. Parts of this page are out of date at this release.
- [felix-wire fuzz README](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/protocol/felix-wire/fuzz/README.md): seeds against corpus, and why protocol fuzzing is separate from storage fuzzing.
- [Test vectors](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/protocol/felix-wire/tests/vectors/README.md): the vector files and how each kind is validated.
- [felix-conformance README](https://github.com/GetFelix/felix/blob/{{felix_ref}}/crates/testing/felix-conformance/README.md): the runner, the catalogue, fault steps and the fixture.
- [VENDORED.toml](https://github.com/GetFelix/felix/blob/{{felix_ref}}/vendor/VENDORED.toml): the patched `kafka-protocol` and what the patch changes.

## What comes next

Fuzzing and conformance ask whether Felix is right on inputs it did not choose, but they say nothing about how fast it is.
[Measuring performance honestly](measuring-performance.md) covers how we measure speed, and how we keep a benchmark from flattering the code it measures.
