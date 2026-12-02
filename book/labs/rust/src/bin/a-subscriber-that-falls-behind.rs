//! Subscribe with a client queue of four, publish faster than the program
//! reads, and watch the client end the subscription with SubscriptionLagged.
//! Then resume from the offset it names and check that nothing was lost.
//!
//! Usage: a-subscriber-that-falls-behind TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER COUNT

use std::{net::SocketAddr, time::Duration};

use anyhow::{Context, Result};
use felix_client::{
    AckMode, ClientConfig, Connection, StartPosition, SubscriptionLagged, quic_client_config,
    root_store_from_pem_file,
};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [tenant, ns, stream, token_file, ca_file, broker, count] = args.as_slice() else {
        anyhow::bail!("usage: TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER COUNT");
    };
    let count: usize = count.parse().context("COUNT")?;
    let roots = root_store_from_pem_file(ca_file)?;
    let mut config =
        ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
    config.auth_tenant_id = Some(tenant.clone());
    config.auth_token = Some(std::fs::read_to_string(token_file)?.trim().to_string());
    config.client_sub_queue_capacity = 4; // the default is 256
    let conn = Connection::connect(broker.parse::<SocketAddr>()?, "localhost", config).await?;

    let mut sub = conn.subscribe(tenant, ns, stream).await?;
    let publisher = conn.publisher().await?;
    for n in 1..=count {
        let payload = format!("record-{n}").into_bytes();
        publisher.publish(tenant, ns, stream, payload, AckMode::PerMessage).await?;
    }
    println!("published {count} records while reading none");
    tokio::time::sleep(Duration::from_secs(1)).await;

    let mut got: Vec<String> = Vec::new();
    let resume_from = loop {
        match sub.next_event().await {
            Ok(Some(event)) => got.push(String::from_utf8_lossy(&event.payload).into_owned()),
            Ok(None) => anyhow::bail!("the subscription closed without a lag report"),
            Err(err) => break err.downcast_ref::<SubscriptionLagged>().context("not a lag")?.resume_from,
        }
    };
    println!("read {} records, then SubscriptionLagged: resume from offset {resume_from}", got.len());

    let mut sub = conn.subscribe_from(tenant, ns, stream, Some(StartPosition::Offset(resume_from))).await?;
    while got.len() < count {
        let event = tokio::time::timeout(Duration::from_secs(5), sub.next_event()).await??;
        got.push(String::from_utf8_lossy(&event.context("closed")?.payload).into_owned());
    }
    let expected: Vec<String> = (1..=count).map(|n| format!("record-{n}")).collect();
    println!("resumed and read {} records in all, in order, none missing: {}", got.len(), got == expected);
    Ok(())
}
