# The design rules

> Which few rules does Felix's design keep coming back to?

*Terms used here:* [frame](../appendices/glossary.md#frame), [segment](../appendices/glossary.md#segment), [torn tail](../appendices/glossary.md#torn-tail), [header checksum](../appendices/glossary.md#header-checksum), [segment index](../appendices/glossary.md#segment-index), [group commit](../appendices/glossary.md#group-commit), [frame shape](../appendices/glossary.md#frame-shape).

## The short answer

Felix's code makes the same few choices again and again, in very different places.
Each choice trades a little speed or convenience for a guarantee that is easy to state and test.
This chapter names seven of them.
Each later chapter is, in part, one of these rules applied to one problem.

## The rules

This chapter is a map, not a mechanism.
Each rule links to the chapters where you meet it in the code.
Read it now for the shape, and come back to it after Part 2, when the examples are familiar.

### 1. Refuse what you cannot interpret

A reader that meets something it does not understand stops, and says so.
It never skips the part it does not know and carries on.

- A frame with an unknown flag bit is refused, because the flag may move the fields behind it. See [Frames and flags](../part4/frames-and-flags.md#why-an-unknown-flag-is-refused).
- A segment with an unknown version, or a segment flag the reader does not know, is refused for the same reason. See [Segments and the byte format](../part3/segments-and-the-byte-format.md#versions).

Skipping looks harmless, and it is how a reader decodes nonsense with confidence.

### 2. Never guess about acknowledged data

When the bytes cannot say whether a record was acknowledged, Felix assumes it was.
It would rather stop than drop a record a client was told is stored.

- Recovery cuts only a torn tail, one it can prove was never finished, and refuses everything else. See [Recovery](../part3/recovery.md).
- The header checksum exists so that recovery never has to guess what a length means. See [Segments and the byte format](../part3/segments-and-the-byte-format.md#why-two-checksums).
- A copy that may have lost counted entries comes back under a new identity, and never votes with them. See [Making it durable](../part2/making-it-durable.md#what-raft-counts).

### 3. Decide and hand over in one step

Most ordering bugs live in a gap between two steps that look like one.
Felix closes the gap by doing both under one lock, or in one turn.

- A publish takes its place in line and hands it over together, so no later publish can overtake it. See [Claiming a place in line](../part2/claiming-a-place-in-line.md).
- A new subscriber copies the backlog and registers under the same lock that every publish takes. See [Subscribing](../part2/subscribing.md#register-first-then-read).

The natural order of these steps is often the wrong one.
Subscribing shows a past defect that came from exactly that.

### 4. Derived state is never trusted

Anything that can be rebuilt from the log is treated as a hint.
It is checked before it is used, and rebuilt when it does not match.

- An index entry is only a place to start a scan, and the scan checks every record. See [Segments and the byte format](../part3/segments-and-the-byte-format.md#the-index).
- A cache's table, a queue's cursor and a counter are all rebuilt from their logs. See [One kind of log, many semantics](one-log.md).

Only the log is the truth, so only the log needs a durability and recovery path.

### 5. A slow party pays for itself

When one client or tenant cannot keep up, the cost lands on it, not on everyone else.

- A full subscriber queue drops records for that subscriber alone, by default. See [Fanout](../part2/fanout.md).
- The publish queue keeps room for every tenant's share, so a flood cannot shut a quiet tenant out. See [A publish arrives](../part2/a-publish-arrives.md).

The cost is made visible, not hidden: a drop is counted, and on a durable stream the subscriber is told.

### 6. Share the expensive step

When many callers need the same costly thing, one of them does it for all.

- One fsync covers every append written before it. See [Making it durable](../part2/making-it-durable.md#group-commit).
- One batch is encoded once per frame shape, however many subscribers get it. See [Fanout](../part2/fanout.md).

This is what makes the safe settings affordable.
Without group commit, fsync on every commit would cost too much to recommend.

### 7. Test the rule, not only the outcome

Some broken rules still give correct answers, just slowly or wastefully.
A test that checks only the answer cannot see them.
Felix's tests count what the rule promises: flushes issued, frames encoded, waiters woken.

- Removing group commit's wake-up passes every correctness test, and fails one that checks who took the lock. See [Making it durable](../part2/making-it-durable.md#proving-it).
- Encoding a frame per subscriber delivers every record correctly, and fails the tests that compare bytes by identity. See [Fanout](../part2/fanout.md#proving-it).

## Proving it

Every rule above has a test that fails when it breaks, in the chapter it links to.
Most of those chapters end with an exercise that breaks the rule on purpose.
[The whole path](../part2/the-whole-path.md) lists the tests for the publish path in one table.

## What comes next

The rules are abstract until you see them in code.
Part 2, [The life of a record](../part2/index.md), follows one record through a broker, and meets most of them on the way.
