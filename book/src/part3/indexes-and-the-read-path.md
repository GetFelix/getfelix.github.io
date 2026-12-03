# Indexes and the read path

> How does a read find a record, and why is it safe never to trust an index file?

*Terms used here:* [segment](../appendices/glossary.md#segment), [sealed segment](../appendices/glossary.md#sealed-segment), [segment index](../appendices/glossary.md#segment-index), [offset](../appendices/glossary.md#offset), [header checksum](../appendices/glossary.md#header-checksum).

## The short answer

A read picks the segment that holds its start, then binary-searches that segment's sparse index for the nearest entry at or below it.
It scans forward from there, checking every record it returns against both of its checksums.
The index only says where to start a scan, so a missing or damaged one costs a rebuild, not data.
A rebuilt index follows exactly the rule an appended one does, so the two are byte for byte the same.

*Following one record:* a subscriber resuming shard 2 at offset 31 makes a read from 31. The log finds the segment holding 31, seeks to the index entry at or below it, and decodes forward to offset 41 and beyond.

## How it works

### Finding a record

<div class="in-production">

**In production:** leave `FELIX_DURABLE_MAX_OPEN_SEALED_SEGMENTS` at its default of 1,024, and raise it when many catch-up readers walk different shards. Count it in the hard open-file limit. See [Open files](https://docs.getfelix.dev/deployment/production/#open-files).

**Why:** A read that misses the cache pays an open and an index load, and each slot costs one descriptor and up to about 1 MiB of index memory at the default segment size. The cache is shared by every log on the broker.

</div>

Without an index, a read would have to decode records from the first byte of a segment until it reached the start offset.
So a read names a start offset and a byte budget, and the index narrows the work to three steps.

```mermaid
flowchart LR
    R["read from offset 31"] --> S["pick the segment<br/>whose offsets cover 31"]
    S --> I["binary-search its index<br/>for the entry at or below 31"]
    I --> P["seek to that entry's<br/>byte position"]
    P --> D["decode forward,<br/>checking every record"]
    D --> O["records 31 onward,<br/>within the budget"]
```

<p class="figure-caption">A read. The index narrows the scan to one interval, and the scan over real records gives the answer.</p>

First the segment.
The log keeps a small descriptor for each segment, with its id, its base offset and its last offset, and a binary search over those descriptors skips every segment wholly below the start.
A read can then run on into the following segments, newest last.

Then the index.
[Segments and the byte format](segments-and-the-byte-format.md#the-index) showed that it holds an entry for the first record, then one every 4 KiB of segment data.
The search finds the greatest indexed offset at or below the start, and its byte position, at the cost of a binary search over the entries plus at most one index interval of reading.

Last comes the scan.
From that position the reader decodes record headers one by one.
Records below the start are skipped by arithmetic alone, since the header gives the length and the payload is never read.
From the start on, each record is decoded in full, and both its header and body checksums are checked before it is returned.

The budget is one allowance for the whole read, across every segment it touches.
A read always returns at least one record when the range has one, so a record bigger than the budget is still readable.

### The sealed-segment cache

A broker with years of retained data can't afford to hold a file and an index open for every segment.
An index is about 1/256 of its segment, so across years of segments the memory adds up.
The active segment is always open, but a sealed one is opened by the first read that reaches it, and its index is loaded then.
Both go into a cache that every log on the broker shares, and the least recently used are closed once it is full.
That way a broker's memory and descriptors follow what is being read, not what is kept.

### What an index is trusted for

An index entry pairs an offset with a byte position, and we trust the two halves differently.

The position is checked on every read.
The reader decodes the record header at that position and checks the header's checksum before using any field.
A position that lands inside a record decodes garbage, which fails the checksum, so the read fails loudly and never decodes a record from the wrong bytes.

The offset is checked when the index is loaded, and partly at startup.
On load, an index whose header names another base offset is thrown away and rebuilt.
Every entry must also rise in both offset and position, and one that does not is dropped.
At startup, the last entry of each sealed segment's index is checked against the record it names, as recovery scans the records after it, and an index that fails is rebuilt from its segment.

One case slips through.
An entry in the middle of an index can still rise in both halves and yet name a lower offset than the record at its position holds.
A read that seeks to that entry starts at a later record than it asked for, and skips the ones between.
Every record it returns is checked, but one it should have returned is missing, with no error.
<!-- Revisit when Felix checks an index entry's offset on read. -->
At the release this edition describes, only `FELIX_DURABLE_VERIFY_ALL_ON_OPEN` guards against it, by rebuilding every sealed index at startup.

### Rebuilding gives the same index

A rebuild is only worth having if it gives back the index the writer would have written, because inspection and the rebuild tests both compare the two.
So recovery's scan emits entries on exactly the rule the writer uses while appending, an entry for the first record, then one whenever 4 KiB of records have passed since the last.
A rebuilt index is then byte for byte the index the writer would have written.

`felixctl data inspect segments` compares each index file with one rebuilt from its segment, and reports `matches`, `behind`, `missing` or `stale`, or `unknown` when the segment cannot be read far enough to rebuild one.
That comparison only means something if a healthy index and a rebuilt one are identical, and the same holds for the tests that check a rebuild.

The `.gen` file beside a sealed version 9 segment works the same way.
It names where the segment's first and last known generations sit, so opening the segment does not need to read every record.
The open checks each against the record it names, and reads the whole segment and rewrites the file when either does not match.

## The code

### Seeking

This is `SparseIndex::seek_position`, in `crates/server/felix-storage/src/segment/index.rs`:

<!-- expect-end: Err(idx) => self.entries[idx - 1].position, -->
<!-- expect: pub fn seek_position(&self, offset: Offset) -> u64 { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/index.rs:140:147}}
```

Listing: The index's only job: a byte position to start scanning from.

An exact match returns its own position.
Otherwise `Err(idx)` is where the offset would be inserted, so the entry before it is the floor.
With no entry early enough, the scan starts at the first record, just after the segment header, which is why a missing index makes a read slower and never wrong.

### Skipping, then checking

This is the middle of `SegmentReader::read_from_position`, in `crates/server/felix-storage/src/segment/reader.rs`.
By this point the record's header has been decoded, and its header checksum checked:

<!-- expect-end: let (decoded, _) = decode_record_after(record_header, record_slice).map_err(|err| { -->
<!-- expect: if record_header.offset < start_offset { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/reader.rs:133:150}}
```

Listing: Records below the start are stepped over by length, and the rest are decoded and checked in full.

`position += total_len` is the whole cost of skipping a record, and the length can be trusted only because its header checksum held.
The budget check comes before the payload is read, so a read stops without decoding a record it will not return.
`decode_record_after` checks the body checksum, and a failure is a `Corruption` error naming the shard, the segment and the byte, never a skipped record.

### One rule, written twice

Recovery's scan emits index entries in `ScanState::observe`, in `crates/server/felix-storage/src/segment/scan.rs`:

<!-- expect-end: self.bytes_since_entry = self.bytes_since_entry.saturating_add(total_len); -->
<!-- expect: /// Emit an index entry on exactly the same rule `IndexWriter` uses, so a -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/scan.rs:176:187}}
```

Listing: The rebuild's rule for emitting an entry.

The writer emits them in `IndexWriter::observe_record`, in `crates/server/felix-storage/src/segment/index.rs`:

<!-- expect-end: self.bytes_since_entry = self.bytes_since_entry.saturating_add(record_len); -->
<!-- expect: pub fn observe_record(&mut self, offset: Offset, position: u64, record_len: u64) { -->
```rust
{{#include ../../../felix-src/crates/server/felix-storage/src/segment/index.rs:261:270}}
```

Listing: The append path's rule, which the rebuild must match.

Both emit an entry for the first record, and then once `bytes_since_entry` reaches the spacing, and both count a record's whole length after deciding.
The doc comment on `observe` states the promise, but nothing in the type system enforces it, so tests do.

## What goes wrong if you get this wrong

Trusting an index as the truth is the first way to get it wrong.
A reader that returned whatever record sat at an entry's position, without checking it, would serve corrupt bytes whenever the index rotted.
Felix's reader checks every record it returns, so a bad position fails loudly.
A bad offset in the middle of an index is the case it does not yet catch, as [What an index is trusted for](#what-an-index-is-trusted-for) shows.

A rebuild that differs from the original is the second.
If recovery emitted entries on a different rule, a healthy index and a rebuilt one would differ.
`felixctl data inspect` would call every healthy index stale.
And a test that compares the two could not tell a bug from a rebuild.

The third is holding every sealed segment open.
Without the cache's bound, a broker's descriptors and index memory would grow with retained data, not with reads.
A broker keeping a year of data would run out of open files long before it ran out of disk.

## Proving it

Recovery's tests for indexes are in `crates/server/felix-storage/src/disk_log/recovery/tests.rs`:

```sh
cargo test -p felix-storage --lib disk_log::recovery::
```

`a_sealed_index_pointing_at_the_wrong_place_is_rebuilt` writes an index whose last entry points one byte into a record, then one whose last entry names the wrong offset.
Each time it reopens the log and checks that the rebuilt index equals the original exactly.
`a_missing_index_is_rebuilt` deletes a sealed segment's index and checks that the open rebuilds it.

**Try breaking it.**
In `ScanState::observe`, make the rebuild emit an entry only every second interval:

```rust,broken
if self.index.is_empty() || self.bytes_since_entry >= self.spacing * 2 {
```

Before you run it, predict whether any read returns a wrong record.

Run the whole crate's tests:

```sh
cargo test -p felix-storage --lib
```

Three fail: `a_sealed_index_pointing_at_the_wrong_place_is_rebuilt`, `the_index_is_populated_and_reloadable`, and `a_clean_shard_reports_its_segments_and_starts_clean`.
The first shows the rebuilt index with one entry, where the original had two:

```text
  left: [IndexEntry { offset: 0, position: 32 }]
 right: [IndexEntry { offset: 0, position: 32 }, IndexEntry { offset: 1, position: 69 }]
```

No read returns a wrong record: a sparser index only makes reads scan further.
What breaks is the promise that a rebuild is identical, which is why the inspection test fails too.
Revert the change when you are done.

**What an operator would see.** `felixctl data inspect segments` would call every healthy index `stale`, because it compares each with a rebuild. No read would go wrong, so nothing else would show it.

## Further reading

- [Durable storage](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/durable-storage.md), "Reads": the read's bounds, trims, and which records each reader sees.
- [Felix durable segment format](https://github.com/GetFelix/felix/blob/{{felix_ref}}/docs/storage-format.md), "Index file" and "Known-generations file".
- [Open files](https://docs.getfelix.dev/deployment/production/#open-files): sizing the sealed-segment cache.

## What comes next

Reads have a floor, and records below it are gone.
[Retention and trimming](retention-and-trimming.md), the next chapter, shows how old records go away without breaking a reader in the middle of them.
