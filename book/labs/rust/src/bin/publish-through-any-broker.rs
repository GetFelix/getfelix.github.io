//! Publish one record with the routing key device-42 through each broker you
//! name, one connection per broker, and say whether the broker forwarded it.
//!
//! Usage: publish-through-any-broker TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER...

use std::net::SocketAddr;

use anyhow::{Context, Result};
use felix_client::{
    AckMode, ClientConfig, Connection, publishes_forwarded, quic_client_config,
    root_store_from_pem_file,
};

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [tenant, namespace, stream, token_file, ca_file, brokers @ ..] = args.as_slice() else {
        anyhow::bail!("usage: TENANT NAMESPACE STREAM TOKEN_FILE CA_FILE BROKER...");
    };
    let token = std::fs::read_to_string(token_file)?.trim().to_string();
    let roots = root_store_from_pem_file(ca_file)?;

    for broker in brokers {
        let addr: SocketAddr = broker.parse().context("broker address")?;
        let mut config = ClientConfig::from_env_or_yaml(
            quic_client_config(Some(roots.clone().into()), false)?,
            None,
        )?;
        config.auth_tenant_id = Some(tenant.clone());
        config.auth_token = Some(token.clone());

        // One connection, to this broker only: no routing to the owner.
        let connection = Connection::connect(addr, "localhost", config).await?;
        let publisher = connection.publisher().await?;

        let before = publishes_forwarded();
        let payload = format!("via {broker}").into_bytes();
        let offset = publisher
            .publish_keyed(
                tenant,
                namespace,
                stream,
                "device-42".into(),
                payload,
                AckMode::PerMessage,
            )
            .await?;
        let forwarded = publishes_forwarded() > before;
        let offset = offset.map_or("none".to_string(), |o| o.to_string());
        println!("{broker}: acknowledged at offset {offset}, forwarded: {forwarded}");
    }
    Ok(())
}
