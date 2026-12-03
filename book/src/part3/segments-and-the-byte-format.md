# Segments and the byte format

<!-- Revisit before v0.8.0. felix #3359 (a Raft entry becomes a record batch; a record's offset is no longer the entry's index; entries that hold no record stop using up offsets; a batch commits or is cut whole): about 3 lines here rest on the mechanism it replaces. Also felix #3387 (storage reads only the version 9 formats; a segment of versions 2 to 8 is refused at open): about 9 lines here rest on older versions being read. All are decided for 0.8 and were not built at v0.8.0-preview.2. -->

> What exactly is on disk, byte by byte?

*Terms used here:* [Raft](../appendices/glossary.md#raft), [offset](../appendices/glossary.md#offset), [term](../appendices/glossary.md#term), [generation](../appendices/glossary.md#generation), [shard](../appendices/glossary.md#shard).

<div class="coming-change">

**Changing before 0.8.0:** this chapter describes Felix at {{felix_ref}}. Felix 0.8.0 will make a Raft entry a batch of records. A record's offset will then no longer be its entry's index, entries that hold no record will stop using up offsets, and a batch will commit or be cut as a whole ([#3359](https://github.com/GetFelix/felix/issues/3359)). Felix 0.8.0 will read only version 9 segments, and will refuse an older one when it opens it ([#3387](https://github.com/GetFelix/felix/issues/3387)). The passages here that rest on today's behaviour will be rewritten when that lands.

</div>

## The short answer

Each shard's log is a directory of **segment** files, each with a small **index** file beside it.
A segment is a 32-byte header, then records back to back.
Every record starts with a fixed header that carries two checksums: one over the header alone, and one over the whole record.
The header's checksum is checked before any of its fields is used, so a damaged length is never mistaken for an unfinished write.
Every integer is big-endian, and the layout is versioned, so a reader that does not know a version refuses it instead of guessing.

*Following one record:* on each of shard 2's brokers, offset 41 is one record in the shard's active segment. Its header carries offset 41 and generation 8, which is term 7 plus one.

## How it works

### A shard is a directory

Part 2 left each record in its shard's log, on every broker that holds a copy of the shard.
This chapter opens that log.

Every shard copy on a broker has a directory of its own, under the broker's storage root.
Inside it, the log's records are split across numbered segments:

```text
acme_default_orders_0-0d3aed4b998d2798/
  00000000000000000000.log      segment data
  00000000000000000000.index    its sparse index
  00000000000000000000.gen      a sealed segment's known generations
  00000000000000000001.log
  00000000000000000001.index
  ...                           and small state files: the vote, the commit, marks
```

The directory's name is a readable form of the tenant, namespace, stream and shard, plus a hash of the exact names.
The readable part is lossy, so the hash is what makes each name unique.

A file's number is a **segment id**, zero-padded to 20 digits so that sorting by name sorts by number.
It is not an offset.
A segment's first offset is read from its own header, which is what lets a copy's log begin at any offset.

```mermaid
flowchart LR
    S0["segment 0<br/>offsets 0 to 999<br/>sealed"] --> S1["segment 1<br/>offsets 1000 to 1999<br/>sealed"] --> S2["segment 2<br/>offsets 2000 onward<br/>active"]
```

<p class="figure-caption">One shard's log. Records are appended only to the active segment, and when it reaches the segment size it is sealed and the next one starts.</p>

Felix writes only the newest segment, the **active** one.
When the next append would take it past the segment size, the segment is **sealed**: its data and index are synced, and any space reserved ahead of the writes is given back.
A batch is never split across two segments, and a record bigger than the segment size gets a segment to itself.
Offsets run on without a gap from one segment to the next, with one exception that the next segment's header marks, described below.

### The segment header

```mermaid
packet-beta
0-31: "magic: FLSG"
32-47: "version"
48-63: "flags"
64-127: "base_offset"
128-191: "created_at_micros"
192-223: "header_crc"
224-255: "gap_from"
```

<p class="figure-caption">The 32-byte segment header. Each row is 32 bits.</p>

The magic is `FLSG`, Felix Segment, and an index file starts with `FLSI` instead.
Both differ from the wire's `FLX1`, so a segment that turned up on a socket, or a frame in a file, fails on its first four bytes.
The version says which record layout follows.
A Raft log writes version 9.
The flags field has one known bit, `FOLLOWS_GAP`, and is otherwise zero.
Felix refuses any other bit, because an unknown bit could change the layout behind it.
The `base_offset` is the offset of the segment's first record, and `header_crc` is a CRC-32 over the 24 bytes before it.
The last field, `gap_from`, is zero unless `FOLLOWS_GAP` is set.

`FOLLOWS_GAP` marks the one place where offsets may jump between segments.
A Raft group that lost its majority, or is being restored from a backup, is **re-formed**: started again from one surviving copy.
To make sure no offset is given out twice, the re-formed group starts at an offset above its old records, and no record fills the offsets between.
The first segment written after the jump sets the flag, and `gap_from` holds the low 32 bits of the offset where the segment before it ended.
Recovery accepts a jump between two segments only when the flag is set and `gap_from` matches.

The header is written and synced before any record claims to be in the segment, so damage to it is never a torn write.
It is always an error.

### The record

This is a version 9 record, the layout every Raft log writes:

```mermaid
packet-beta
0-31: "payload_len, with kind and flag bits"
32-95: "offset"
96-159: "timestamp_micros"
160-223: "generation"
224-255: "header_crc"
256-287: "checksum"
288-319: "tag, key and headers, payload, publisher"
```

<p class="figure-caption">A version 9 record: a 36-byte header, then the body. Each row is 32 bits. The body's parts are optional, apart from the payload.</p>

| Field | What it holds |
| --- | --- |
| `payload_len` | The body's length in the low bits, and the record's kind in the top four. Bit 27 says a publisher follows the payload, and bit 26 says a key and headers come first. |
| `offset` | The record's offset. Within a segment, each record's is one more than the last. |
| `timestamp_micros` | When it was appended. |
| `generation` | The Raft term of the leader that wrote it, plus one. Zero means the writer is unknown. |
| `header_crc` | A CRC-32 over the 28 bytes before it. |
| `checksum` | A CRC-32 over the 32 bytes before it, then the tag and the whole body. |

The term is stored plus one because openraft's first term is 0, and 0 in this field already means "writer unknown".
Felix compresses nothing.
A payload is stored as the client sent it, and a Kafka producer's compressed batch is decompressed by the Kafka listener before its records are written ([Kafka over the same log](../part6/kafka.md#produce)).

A record's **kind** says what it is.
Most records are data: a plain record, a record of an idempotent producer's batch or of a conditional batch, or an atomic commit's event.
Others are written for Felix itself: the blank entry a new Raft leader writes, a trim, a membership change, or a consumer group's write.
Every kind takes an offset, and only data kinds reach a client, which is where the `skipped_before` counts in [Subscribing](../part2/subscribing.md) come from.

The record is also a Raft log entry, with nothing added: the offset is the entry's index, the generation gives its term, and a blank entry is a generation-start record.
The vote is kept in a separate small file in the same directory.

### Why two checksums

Recovery's hardest question is what a record that runs past the end of the file means.
If the length field is intact, the broker died mid-write, and since nothing can have acknowledged a record that was never finished, cutting it off is safe.

A flipped bit in the length field looks the same: a record claiming more bytes than the file holds.
Cutting there could remove a record that was fsynced and acknowledged.
Before Felix's segment version 2 added the header checksum, recovery had to guess between these.

The header checksum ends the guessing, and that is what makes recovery decidable.
The length is never used until the header is known to be intact, and a damaged length fails the header checksum.
A record that runs past the file with a good header is a torn write, and only that.
[Recovery](recovery.md), the next chapter, is built on this difference.

The checksummed header has a second use.
Because `payload_len` is in it, a reader can step to the next record without reading the payload.
So rebuilding an index or scanning a segment at startup costs in proportion to the number of records, not the number of bytes.

### The index

Each segment's index is a 24-byte header, then 16-byte entries of an offset and a byte position in the segment.
There is an entry for the first record, then one every 4 KiB of segment data by default.
A read finds the nearest entry at or below its offset by binary search, then scans forward from there.

We don't checksum the index, because nothing trusts it.
An entry is only a place to start a scan, and the scan checks every record it passes. A missing, short or damaged index is simply rebuilt from its segment.

A sealed version 9 segment also has a `.gen` file, which says where the segment's first and last known generations sit, so opening the segment does not need to read every record to find them.
Like the index, it is never trusted.
[Indexes and the read path](indexes-and-the-read-path.md), later in this part, shows how both files are checked, and why that is safe.

### Versions

The format has one version number, and segment versions 2 to 9 are all still read.
Each version added one thing, such as producer markers, publishers, trim records, keys and headers, or generations.
A segment is written at the newest version its records need, and an older segment is never rewritten.

Our versioning rule is strict: even an addition that older readers could skip needs a new version, because readers refuse unknown flags rather than skip them.
A build that reads only up to version 8 refuses a version 9 segment, so a broker cannot be rolled back past the release that wrote one.

## The code

### Writing a record

This is the start of `encode_record_at`, in `crates/server/felix-storage/src/segment/format.rs`, after the kind and flag bits are chosen:

<!-- expect-end: out.extend_from_slice(&header_crc.to_be_bytes()); -->
<!-- expect: out.extend_from_slice(&(body_len as u32 | flags).to_be_bytes()); -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/format.rs:675:685}}
```

Listing: The header's fields, then the checksum over them.

What to notice:

- The kind and flag bits share the length's word, so the whole header stays fixed-size.
- `generation` is written only when there is one, which is how one function writes both the version 8 and version 9 layouts.
- `crc_at` is where the header checksum goes, and it covers everything before it. In version 9 that is 28 bytes, and in version 8 it is 20.

A few lines further down, the second checksum is computed over the header, including its own checksum, then the tag and the body.

### Reading a record header

This is the first half of `RecordHeader::decode_in`, in the same file:

<!-- expect-end: found, -->
<!-- expect: let header_len = record_header_len(version); -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/format.rs:491:507}}
```

Listing: The header checksum is checked before any field is read.

What to notice:

- A buffer shorter than a header is `Truncated`. That is the one kind of failure recovery is allowed to repair.
- The checksum is read and checked before `payload_len`, the offset or anything else. Only after this does the code read the length.
- The version decides where the checksum sits, so a version 8 record and a version 9 record can never be read as each other.

### The bytes, exactly

The format's golden vectors pin exact bytes.
This test, in `crates/server/felix-storage/src/segment/format/tests.rs`, writes the record "hi" at offset 7, time 9, by the leader of generation 5:

<!-- expect-end: assert_eq!(decoded.payload, Bytes::from_static(b"hi")); -->
<!-- expect: fn a_v9_record_is_a_stable_golden_vector() { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/format/tests.rs:629:653}}
```

Listing: A version 9 record, pinned byte for byte.

Laid out by field, the 38 bytes read:

```text
00 00 00 02                  payload_len: 2, kind plain, no flags
00 00 00 00 00 00 00 07      offset: 7
00 00 00 00 00 00 00 09      timestamp_micros: 9
00 00 00 00 00 00 00 05      generation: 5
EC 4D 6F 2B                  header_crc
01 BF 2C E8                  checksum
68 69                        payload: "hi"
```

Changing any of these bytes for the same record is a format change, and that needs a new version, an update to the format document, and a migration path.

## What goes wrong if you get this wrong

Trust the length before the header is checked, and recovery would cut the log at a record whose length had rotted.
That would remove it and every record after it in the segment, though they may have been acknowledged.
That was the format's first, unreleased version, and it is the reason version 2 exists.

Mask unknown bits instead of refusing them, and a reader that ignored a flag bit it did not know would read the bytes behind it at the wrong positions.
It would decode nonsense without any error.
That is why unknown segment flag bits, unknown versions and impossible kind bits are all refused, the same rule as the wire's flags in [A publish arrives](../part2/a-publish-arrives.md).

Allocate from a length read off disk, and a damaged length could ask for gigabytes.
So a record's length is checked against the 64 MiB limit before anything is allocated for it.

## Proving it

`crates/server/felix-storage/src/segment/format/tests.rs` holds the format's tests and its golden vectors:

```sh
cargo test -p felix-storage --lib segment::
```

`a_corrupt_length_is_caught_by_the_header_checksum` damages only the length field of a record, and checks that decoding reports a header checksum failure.

**Try breaking it.**
In `RecordHeader::decode_in`, replace the `if header_crc != found { ... }` block with a line that ignores the result:

```rust,broken
let _ = found;
```

Before you run it, predict what a damaged length will now be reported as.
Run the tests again.
Nine fail, in the format tests and in the startup scan's tests.
`a_corrupt_length_is_caught_by_the_header_checksum` fails with:

```text
expected a header checksum failure, got truncated: needed 10027 bytes, 35 available
```

That is the misreading this chapter is about.
A damaged length now looks like a record the broker did not finish writing, which is the one shape recovery is allowed to cut off.
Revert the change when you are done.

An operator would see a broker that starts cleanly, with a `repaired a torn tail in the active segment` warning in its log.
`felix_storage_recovery_truncated_bytes` would rise, and records that were acknowledged would be gone.

## Operating notes

### Disk and open files

<div class="in-production">

**In production:** size each shard's disk as its retention bound plus one segment, `FELIX_DURABLE_SEGMENT_BYTES`, 256 MiB by default. Set the hard open-file limit for up to six files per shard a broker holds. Add about 1,024 for sealed segments and 1,000 for sockets. See [Disk](https://docs.getfelix.dev/deployment/production/#disk) and [Open files](https://docs.getfelix.dev/deployment/production/#open-files).

**Why:** Retention deletes whole sealed segments and never the active one, so a log never shrinks below one segment. That adds up across many small shards. Each shard keeps its active segment open three times, plus its index, its durable mark and its directory, which the log locks against a second open.

</div>

## Further reading

- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md): every field, every record kind, the state files in a shard's directory, and the version history.
- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Segments and rollover" and "Reads".
- [Sizing a broker](https://docs.getfelix.dev/deployment/production/#sizing-a-broker): disk and open files.

## What comes next

A broker that crashes leaves its active segment as it was at that moment.
[Recovery](recovery.md), the next chapter, shows how a broker decides what to keep when it opens that segment again.
