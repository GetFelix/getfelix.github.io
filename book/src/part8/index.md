# Part 8: Security

A cluster is shared: by tenants who must not see each other's data, and by brokers that must not be impersonated.
This part covers who may do what, and how each party proves who it is.
It starts with the token a client presents and the check a broker makes on every request.
It then covers what keeps tenants apart, how brokers and control-plane members trust each other, and what is encrypted with which keys.
It ends with the question underneath all of it: how you know the binary you run was built from the source you read.

Read chapter 8.1 first, because the others build on its tokens and permissions; the rest can be read in any order.
A reader who will neither run a shared cluster nor change Felix's security code can skip this part.

[Staying authenticated](../part7/staying-authenticated.md), in Part 7, covers the client's side of tokens.

| Chapter | The question it answers |
| --- | --- |
| [8.1 Tokens and RBAC](tokens-and-rbac.md) | How does a broker decide what a client may do? |
| [8.2 Tenant isolation](tenant-isolation.md) | What keeps one tenant from reading, writing or slowing down another? |
| [8.3 Trust inside the cluster](trust-inside-the-cluster.md) | How do brokers and control-plane members know who they are talking to, and what can a compromised one do? |
| [8.4 Encryption and keys](encryption-and-keys.md) | What is encrypted, with which keys, and who holds them? |
| [8.5 Trusting a release](trusting-a-release.md) | How do you know the binary you run was built from the source you read? |
