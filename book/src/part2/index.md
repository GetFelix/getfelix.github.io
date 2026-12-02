# Part 2: The life of a record

This part follows one record through a broker, from the frame that carries it to the subscribers that receive it.
Each chapter takes one stage of the journey, in the order the record meets it.
The record is on a durable stream, kept by a Raft group, because that is the path with the most to get right.
An in-memory stream skips the log and the commit, and the chapters say where.

Most of Felix's ordering rules live on this path.
The order matters: several past bugs came from doing the steps in what looked like the natural order.
Read the chapters in sequence, because each one starts where the previous one stopped.

Each chapter follows the same record: one with the routing key `device-42`, published to the stream `acme/default/orders`.
It lands on shard 2, which broker C leads, and takes offset 41 in term 7.
The numbers are made up, but the path is the real one.

| Chapter | The question it answers |
| --- | --- |
| [2.1 A publish arrives](a-publish-arrives.md) | What happens between a QUIC frame landing and the broker accepting the write? |
| [2.2 Claiming a place in line](claiming-a-place-in-line.md) | How does a publish get its offsets, and what happens to one whose publisher gives up? |
| [2.3 Making it durable](making-it-durable.md) | When is a record safe, and how does one fsync serve many publishers? |
| [2.4 Fanout](fanout.md) | How is one publish delivered to many subscribers, but encoded once? |
| [2.5 Subscribing](subscribing.md) | Why register before reading history, and how does a subscriber know it missed something? |
| [2.6 Tasks, threads and blocking](tasks-threads-and-blocking.md) | What runs each stage of a record's path, and where may each one wait? |
| [2.7 The whole path](the-whole-path.md) | What rules keep a record in order, from the publisher's socket to a subscriber's? |
