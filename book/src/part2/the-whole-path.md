# The whole path

> What rules keep a record in order, from the publisher's socket to a subscriber's?

*Terms used here:* [lane](../appendices/glossary.md#lane), [turn](../appendices/glossary.md#turn), [group commit](../appendices/glossary.md#group-commit), [commit hold](../appendices/glossary.md#commit-hold), [replay ring](../appendices/glossary.md#replay-ring).

## The short answer

Break any one of the rules on this page and some subscriber sees records missing, repeated or out of order.
Part 2 followed one record through a broker, a stage per chapter, and here we put the stages back together in one picture.
Below it are the rules that keep every subscriber's order the log's order, each with the chapter that explains it and the test that guards it.

*Following one record:* the `device-42` record went from a client to shard 2's leader, and took offset 41 in term 7.
Two of three copies committed it, and it reached every subscriber of shard 2 in offset order.

## The path

```mermaid
flowchart TD
    C["publisher"] --> F["frame decoded,<br/>flags checked"]
    F --> A["authorized"]
    A --> K["routing key picks the shard"]
    K --> W{"this broker<br/>leads the shard?"}
    W -->|"no"| FW["forwarded to the leader"] --> L
    W -->|"yes"| L["queued on the shard's lane"]
    L --> P["proposed to the shard's Raft group,<br/>taking its place in line"]
    P --> R["committed by a majority,<br/>one flush serving many appends"]
    R --> H["released from the commit hold,<br/>in offset order"]
    H --> RING["replay ring"]
    H --> E["one envelope,<br/>into every subscriber's queue"]
    E --> S["subscriber"]
    RING -.->|"backlog"| S
    LOG["log on disk"] -.->|"history"| S
```

<p class="figure-caption">One record's life inside a broker. The dotted arrows are how a subscriber that starts in the past catches up.</p>

| Stage | Chapter |
| --- | --- |
| The frame, decoding, authorization, routing and the lane | [A publish arrives](a-publish-arrives.md) |
| The place in line, and a publisher that gives up | [Claiming a place in line](claiming-a-place-in-line.md) |
| The commit, the fsync, and group commit | [Making it durable](making-it-durable.md) |
| The hold, the envelope and the queues | [Fanout](fanout.md) |
| History, backlog and live delivery | [Subscribing](subscribing.md) |

## The rules

Every rule is one way the path keeps order, and each has a test or an exercise that fails if you break it.
The chapter that explains a rule states it in full.

| Rule | Where it is explained | The test that guards it |
| --- | --- | --- |
| Records with one key go to one shard, on every broker and client | [Keys and shards](../part1/keys-and-shards.md) | `the_same_key_always_lands_on_the_same_shard` |
| A frame that uses a layout its connection did not agree is refused, not guessed at | [Frames and flags](../part4/frames-and-flags.md#why-an-unknown-flag-is-refused) | `the_extended_flag_is_refused_until_an_extension_is_negotiated` |
| A flooding tenant cannot shut a quiet one out of the queue | [A publish arrives](a-publish-arrives.md) | `a_flooding_tenant_does_not_starve_a_quiet_one` |
| Batches go out in the order they took their places, whoever hears first | [Claiming a place in line](claiming-a-place-in-line.md) | `batches_go_out_in_hand_over_order_whoever_hears_first` |
| A publisher that gives up still releases its place, so the stream moves on | [Claiming a place in line](claiming-a-place-in-line.md) | `a_dropped_turn_never_strands_the_stream` |
| Nothing is delivered before it is committed | [Making it durable](making-it-durable.md#when-the-publisher-is-answered) | `a_batch_answered_where_it_was_written_is_delivered_only_at_its_commit` |
| One flush covers every append written before it | [Making it durable](making-it-durable.md) | `concurrent_appends_share_one_flush` |
| One release task per stream delivers batches in offset order | [Fanout](fanout.md) | `a_quorum_batch_waits_for_the_mark_and_is_released_in_order` |
| A slow subscriber costs only itself | [Fanout](fanout.md) | `slow_subscriber_drops_messages_without_blocking_publish` |
| A new subscriber misses nothing between history and live delivery | [Subscribing](subscribing.md) | `the_backlog_to_live_handoff_loses_nothing_under_concurrent_publishes` |
| A dropped record on a durable stream is never silent | [Subscribing](subscribing.md) | `a_subscription_ends_at_its_first_drop_and_says_where_to_resume` |

Three of these rules share one shape: a decision and a hand-over made in one step, under one lock or one turn.
A place in line is taken and handed over together, which is behind both rules about a place in line.
A subscriber copies the backlog and registers together, which is behind the rule about history and live delivery.
Each rule closes a race that Felix once had.
[The design rules](../closing/design-rules.md) names the shape, along with the other rules this book keeps meeting.

## What comes next

Part 2 left every record on disk, in segments.
Part 3, [The storage engine](../part3/index.md), shows what those bytes are, and how a broker trusts them after a crash.
