"use client";

import { useEffect, useState } from "react";
import { projectAvailableMcpProviders, type AvailableMcpProviders as ProviderCatalogue } from "../../../lib/mcp-discovery.ts";
import { MCP_DISCOVERY_ENDPOINT } from "../../../lib/mcp-discovery-client.ts";
import styles from "../../skills/skills.module.css";

export default function AvailableMcpProviders({ workspaceId }: { workspaceId: string }) {
  const [catalogue, setCatalogue] = useState<ProviderCatalogue | null>(null);
  const [notice, setNotice] = useState("Reading available MCP providers…"), [reload, setReload] = useState(0), [busy, setBusy] = useState(true);
  useEffect(() => {
    const request = new AbortController(); setCatalogue(null); setBusy(true); setNotice("Reading available MCP providers…");
    void fetch(MCP_DISCOVERY_ENDPOINT + "/available", { credentials: "same-origin", cache: "no-store", headers: { "X-Potbot-Workspace": workspaceId }, signal: request.signal })
      .then(async response => {
        if (!response.ok) throw new Error("unavailable");
        const result = projectAvailableMcpProviders(await response.json(), workspaceId);
        if (request.signal.aborted) return;
        if (!result) throw new Error("invalid");
        setCatalogue(result); setNotice(result.providers.length ? "" : "No MCP connection profiles are present in the installed FlowProviders catalogue.");
      })
      .catch(() => { if (!request.signal.aborted) setNotice("Available MCP providers could not be read. Refresh this catalogue to try again."); })
      .finally(() => { if (!request.signal.aborted) setBusy(false); });
    return () => request.abort();
  }, [workspaceId, reload]);

  return <section className={styles.panel} aria-label="Available MCP providers">
    <header className={styles.panelHeading}><div className={styles.row}><h2>Available MCP providers</h2><button disabled={busy} onClick={() => setReload(value => value + 1)}>Refresh providers</button></div>
      <p>Connection profiles detected from FlowProviders. Choose a provider to configure its credentials. Server connection and tool discovery use the existing installation and admission workflow.</p></header>
    {notice && <div className={styles.body}><p className={styles.status} role="status">{notice}</p></div>}
    {catalogue && <ul className={styles.cards}>{catalogue.providers.map(provider => <li key={provider.id}><article className={styles.body}>
      <div className={styles.row}><h3>{provider.name}</h3><span className={styles.badge}>Streamable HTTP</span></div>
      <p className={styles.help}>{provider.notes}</p><dl className={styles.facts}><dt>Server endpoint</dt><dd><code>{provider.endpoint}</code></dd></dl>
      <div className={styles.links}><a href={`/setup/apis?${new URLSearchParams({ workspace: workspaceId, provider: provider.id })}`}>Configure credentials ↗</a>
        {provider.docsUrl && <a href={provider.docsUrl} target="_blank" rel="noopener noreferrer">Provider documentation ↗</a>}</div>
    </article></li>)}</ul>}
  </section>;
}
