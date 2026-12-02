//! Subscribe three times to shard 0 of one stream: two readers that keep up
//! and one whose broker-side queue holds a single batch and which does not
//! read. Publish a burst, and say what each subscriber got.
//!
//! Usage: one-publish-many-subscribers TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER COUNT
//!
//! The slow subscriber waits until the burst is published, so its queue and
//! the connection behind it fill. It then reads until the broker ends its
//! subscription, and prints the offset it is told to resume from.

use std::net::SocketAddr;
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail};
use felix_client::{
    AckMode, ClientConfig, ClientSubQueuePolicy, Connection, SubscriptionLagged, Subscription,
    quic_client_config, root_store_from_pem_file,
};
use tokio::task::JoinHandle;

const PAYLOAD_BYTES: usize = 16 * 1024;

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [tenant, namespace, stream, token_file, ca_file, broker, count] = args.as_slice() else {
        bail!("usage: TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER COUNT");
    };
    let count: usize = count.parse().context("COUNT")?;
    let token = std::fs::read_to_string(token_file)?.trim().to_string();
    let roots = root_store_from_pem_file(ca_file)?;
    let addr: SocketAddr = broker.parse().context("broker address")?;

    let connect = |slow: bool| {
        let (tenant, token, roots) = (tenant.clone(), token.clone(), roots.clone());
        async move {
            let mut config =
                ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
            config.auth_tenant_id = Some(tenant);
            config.auth_token = Some(token);
            if slow {
                // A queue of one batch at the broker, and a client that stops
                // reading the connection when its own queue of one is full.
                config.broker_sub_queue_capacity = Some(1);
                config.client_sub_queue_capacity = 1;
                config.client_sub_queue_policy = ClientSubQueuePolicy::Block;
                // A small receive window, so the connection pushes back
                // on the broker after a few batches, not after 16 MiB.
                config.event_stream_recv_window = 64 * 1024;
                config.event_conn_recv_window = 64 * 1024;
            }
            Connection::connect(addr, "localhost", config).await
        }
    };

    let mut fast: Vec<JoinHandle<Result<usize>>> = Vec::new();
    for _ in 0..2 {
        let connection = connect(false).await?;
        let mut sub = connection.subscribe(tenant, namespace, stream).await?;
        fast.push(tokio::spawn(async move {
            let _keep = connection;
            let mut seen = 0;
            while seen < count {
                let event = tokio::time::timeout(Duration::from_secs(20), sub.next_event())
                    .await
                    .context("a fast subscriber waited 20 s for a record")??;
                if event.context("the subscription ended")?.payload.len() == PAYLOAD_BYTES {
                    seen += 1;
                }
            }
            Ok(seen)
        }));
    }

    let slow_connection = connect(true).await?;
    let mut slow = slow_connection.subscribe(tenant, namespace, stream).await?;
    println!("slow subscriber: broker queue of {} batch", slow.queue_capacity().unwrap_or(0));

    let publisher = connect(false).await?.publisher().await?;
    let mut slowest = Duration::ZERO;
    for _ in 0..count {
        let started = Instant::now();
        publisher
            .publish(tenant, namespace, stream, vec![b'x'; PAYLOAD_BYTES], AckMode::PerMessage)
            .await?;
        slowest = slowest.max(started.elapsed());
    }
    println!("publisher: {count} acknowledged, slowest under 1 s: {}", slowest < Duration::from_secs(1));

    for (i, reader) in fast.into_iter().enumerate() {
        let seen = reader.await??;
        println!("fast subscriber {}: received {seen} of {count}", i + 1);
    }

    println!("slow subscriber: {}", drain(&mut slow, count).await);
    Ok(())
}

/// Read what the slow subscriber still has, until the broker ends it.
async fn drain(sub: &mut Subscription, count: usize) -> String {
    let mut seen = 0;
    loop {
        match tokio::time::timeout(Duration::from_secs(10), sub.next_event()).await {
            Err(_) => return format!("received {seen} of {count}, then nothing for 10 s"),
            Ok(Ok(Some(_))) => seen += 1,
            Ok(Ok(None)) => return format!("received {seen} of {count}, then the stream closed"),
            Ok(Err(err)) => {
                return match err.downcast_ref::<SubscriptionLagged>() {
                    Some(lag) => format!(
                        "received {seen} of {count}, then ended: records from offset {} were dropped",
                        lag.resume_from
                    ),
                    None => format!("received {seen} of {count}, then failed: {err}"),
                };
            }
        }
    }
}
