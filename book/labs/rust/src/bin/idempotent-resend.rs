//! Send one batch twice under the same producer id and sequence, as a resend
//! after a lost answer would, then send another batch under that sequence.
//!
//! Usage: idempotent-resend TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER

use std::net::SocketAddr;

use anyhow::{Context, Result};
use felix_client::{
    ClientConfig, Connection, PublishRefused, outcome_unknown, quic_client_config,
    root_store_from_pem_file,
};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [tenant, namespace, stream, token_file, ca_file, broker] = args.as_slice() else {
        anyhow::bail!("usage: TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER");
    };
    let token = std::fs::read_to_string(token_file)?.trim().to_string();
    let roots = root_store_from_pem_file(ca_file)?;
    let addr: SocketAddr = broker.parse().context("broker address")?;
    let mut config =
        ClientConfig::from_env_or_yaml(quic_client_config(Some(roots.into()), false)?, None)?;
    config.auth_tenant_id = Some(tenant.clone());
    config.auth_token = Some(token);

    let connection = Connection::connect(addr, "localhost", config).await?;
    let publisher = connection.publisher().await?;
    let producer_id = connection.producer_init().await?;
    println!("producer id {producer_id}");

    // The low-level send: this program keeps the sequence itself, so it can
    // send one twice. IdempotentProducer keeps it for you.
    let send = async |sequence: u64, records: [&str; 2]| {
        let payloads = records.map(|r| r.as_bytes().to_vec()).to_vec();
        let sent = publisher
            .publish_idempotent_batch(tenant, namespace, stream, payloads, producer_id, sequence)
            .await;
        let what = format!("sequence {sequence}, {}", records.join(" + "));
        match sent {
            Ok(Some(offset)) => println!("{what}: acknowledged, first offset {offset}"),
            Ok(None) => println!("{what}: acknowledged, no offset"),
            Err(err) => {
                let Some(refused) = err.downcast_ref::<PublishRefused>() else {
                    return Err(err);
                };
                println!("{what}: refused, {:?}", refused.reason);
                println!("  outcome unknown: {}", outcome_unknown(&err));
            }
        }
        Ok(())
    };

    send(0, ["order-1", "order-2"]).await?;
    // The same batch again, as if the first answer had never arrived.
    send(0, ["order-1", "order-2"]).await?;
    // Another batch under a sequence that is already taken.
    send(0, ["order-8", "order-9"]).await?;
    // The next sequence.
    send(1, ["order-3", "order-4"]).await?;
    Ok(())
}
