# Part 6: Projections

Part 1 claimed that a cache, a queue and a counter are each a way of reading a log.
A broker has to make that claim good, even after a restart or a change of leader.
So this part takes the broker's side.
It shows you, for each of them, what is written to the log, what is kept beside it, what is rebuilt after either event, and which guarantees come from the log for free.

Chapters 6.1 to 6.3 stay with the cache shard's log and take up values, watches and counters.
Consumer groups follow in chapters 6.4 and 6.5.
They keep their state in a stream shard's own log.
However, we have decided that in 0.8.0 the shard's leader will hold a group's claims instead of writing them to that log ([#3360](https://github.com/GetFelix/felix/issues/3360)).
Both chapters say what that changes.
Chapter 6.6 is about the atomic commit, which writes an event and the state it changes as one record.
Kafka and MQTT get the last two chapters.
Neither protocol is Felix's own, but both read and write the same streams.

You can read most of these chapters on their own; the exceptions are 6.2 and 6.3, which build on 6.1, and 6.5, which builds on 6.4.
Part 7 covers the same features from the client's side.

| Chapter | The question it answers |
| --- | --- |
| [6.1 Caches](caches.md) | How does a key-value cache live entirely in a log? |
| [6.2 Cache watches](cache-watches.md) | How does a broker deliver every change to a key, in order, to a watcher that may reconnect anywhere? |
| [6.3 Counters](counters.md) | How is a counter kept consistent across failover, and when can it count twice? |
| [6.4 Queues: claims and the cursor](queues.md) | How does a consumer group hand out work from a stream's log without copying it? |
| [6.5 Dead letters and redrive](dead-letters.md) | What happens to a record that keeps failing, and how does an operator get it back? |
| [6.6 Atomic commits and keyed state](atomic-commits-and-keyed-state.md) | How do an event and the state it changes land together or not at all? |
| [6.7 Kafka over the same log](kafka.md) | How does a Kafka client produce to and fetch from a Felix stream? |
| [6.8 MQTT over the same log](mqtt.md) | How do MQTT devices publish to and subscribe from Felix streams? |
