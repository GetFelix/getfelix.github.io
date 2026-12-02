# Part 4: The wire

Clients and brokers talk in frames over QUIC. This part covers the frame and its flags, and the frames a broker sends back.
It then covers how a client and a broker agree on what they may send, and how brokers talk to each other.
It ends with idempotent producers, which let a client resend a write safely.

Read chapter 4.1 first, because the others build on its frame and flags; the rest can be read in any order.
A reader who will not write a client or read bytes off the wire can skip this part, apart from 4.5, which Parts 6 and 7 rely on.

| Chapter | The question it answers |
| --- | --- |
| [4.1 Frames and flags](frames-and-flags.md) | How is a frame laid out, and why does a broker refuse a layout bit it has not agreed to, instead of ignoring it? |
| [4.2 Event and ack frames](event-and-ack-frames.md) | What does each kind of frame carry, and where does a client's error come from? |
| [4.3 Negotiation, not versions](negotiation-not-versions.md) | How do a client and a broker agree on what they may send each other, without a version number? |
| [4.4 Brokers talking to brokers](brokers-talking-to-brokers.md) | What travels between brokers, and how does a forwarded publish keep its guarantees? |
| [4.5 Idempotent producers](idempotent-producers.md) | How does a resent batch land exactly once, across a leader change? |
