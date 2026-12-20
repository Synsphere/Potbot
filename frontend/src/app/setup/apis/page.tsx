"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { configurationValues, fieldLabel, filterProviders, projectApiSetup, validProviderId } from "../../../lib/provider-setup";
import type { ApiSetup, ProviderSetup } from "../../../lib/provider-setup";
import styles from "./setup.module.css";

type Workspace = { id: string; name: string };
type Drafts = Record<string, Record<string, string>>;
function scopes(id: string): Record<string, string> { return { "X-Potbot-Workspace": id }; }
function label(value: string): string { return value.replaceAll("_", " ").replace(/^./, char => char.toUpperCase()); }
const DISPLAY: Record<string, string> = {
  configured: "Configured", missing: "Credential required", invalid_environment: "Invalid environment override",
  invalid_vault: "Invalid vault entry", vault_unavailable: "Vault unavailable", configuration_required: "Configuration required",
  invalid_configuration: "Public configuration needs repair",
  ready: "Ready to configure usage", external: "Open official service", unavailable: "Unavailable", retired: "Retired",
};

export default function RemoteApisSetup() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspace, setWorkspace] = useState("");
  const [catalog, setCatalog] = useState<ApiSetup | null>(null);
  const [drafts, setDrafts] = useState<Drafts>({});
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("Loading operator workspaces…");
  const [query, setQuery] = useState("");
  const [access, setAccess] = useState("");
  const [requestedProvider, setRequestedProvider] = useState("");
  const epoch = useRef(0);
  const loading = useRef<AbortController | null>(null);

  const load = useCallback(async (id: string, reset = true): Promise<boolean> => {
    loading.current?.abort();
    const controller = new AbortController();
    loading.current = controller;
    const ticket = ++epoch.current;
    if (reset) { setCatalog(null); setNotice("Loading provider routes and configuration…"); }
    try {
      const response = await fetch("/api/ui/setup/apis", {
        credentials: "same-origin", cache: "no-store", headers: scopes(id), signal: controller.signal,
      });
      if (ticket !== epoch.current) return false;
      if (response.status === 403) {
        setNotice("The backend did not authorize provider setup. Restart managed Potbot, or check the API origin and setup capability in a manual deployment.");
        return false;
      }
      if (!response.ok) throw new Error("Setup unavailable");
      const data = projectApiSetup(await response.json(), id);
      if (!data) throw new Error("Unexpected setup response");
      if (ticket !== epoch.current) return false;
      setCatalog(data);
      if (reset) setNotice("");
      return true;
    } catch {
      if (ticket === epoch.current && !controller.signal.aborted)
        setNotice("Cannot load provider configuration. Check operator login and backend setup access.");
      return false;
    }
  }, []);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const params = new URLSearchParams(window.location.search);
    const provider = params.get("provider");
    if (validProviderId(provider)) { setRequestedProvider(provider); setQuery(provider); }
    fetch("/api/ui/bootstrap", { credentials: "same-origin", cache: "no-store", signal: controller.signal })
      .then(async response => { if (!response.ok) throw new Error("login"); return response.json(); })
      .then(data => {
        if (!active || !Array.isArray(data.workspaces)) return;
        const items = (data.workspaces as Workspace[]).filter(w => typeof w.id === "string" && typeof w.name === "string");
        if (items.length) {
          const selected = items.find(item => item.id === params.get("workspace")) ?? items[0];
          setWorkspaces(items); setWorkspace(selected.id); void load(selected.id);
        } else setNotice("No operator-authorized workspace has been configured.");
      }).catch(() => { if (active) setNotice("Sign in to the operator workspace to manage provider configuration."); });
    return () => { active = false; controller.abort(); loading.current?.abort(); ++epoch.current; };
  }, [load]);

  function edit(provider: string, field: string, value: string) {
    setDrafts(previous => ({ ...previous, [provider]: { ...previous[provider], [field]: value } }));
  }

  async function act(provider: ProviderSetup, method: "PUT" | "DELETE" | "POST") {
    if (!workspace || busy) return;
    let values: Record<string, string> = {};
    if (method === "PUT") {
      try { values = configurationValues(provider, drafts[provider.id] ?? {}); }
      catch (error) { setNotice(error instanceof Error ? error.message : "Check the configuration fields."); return; }
    }
    if (method === "DELETE" && !window.confirm(`Remove the saved ${provider.label} credential from the native OS vault? Public configuration is retained.`)) return;
    if (method === "PUT" && !window.confirm(`Save configuration for ${provider.label}?${provider.modelDiscoverySupported ? " Then refresh the model roster with a read-only metadata request." : ""}`)) return;
    if (method === "POST" && !window.confirm(`Refresh ${provider.label} model metadata with a read-only request?`)) return;
    const selected = workspace;
    const endpoint = `/api/ui/setup/apis/${provider.id}`;
    const headers = { ...scopes(selected), "Content-Type": "application/json" };
    async function discover(prefix = "") {
      setNotice(`${prefix}Reading model metadata…`);
      try {
        const response = await fetch(`${endpoint}/test`, { method: "POST", credentials: "same-origin", cache: "no-store",
          headers, body: JSON.stringify({ confirm: true }) });
        if (!response.ok) throw new Error("Discovery failed");
        const outcome = await response.json() as { verified?: boolean; status?: string; modelCount?: number; catalogUpdated?: boolean };
        if (outcome.status === "unsupported") setNotice(`${prefix}${provider.label} does not provide a supported model discovery request.`);
        else if (!outcome.verified) setNotice(`${prefix}${provider.label}: model discovery failed (${label(outcome.status || "unavailable")}).`);
        else if (outcome.catalogUpdated) setNotice(`${prefix}${provider.label}: ${outcome.modelCount ?? 0} models reported; the workspace roster is updated.`);
        else setNotice(`${prefix}${provider.label}: ${outcome.modelCount ?? 0} models reported; the workspace roster was not updated.`);
      } catch { setNotice(`${prefix}${provider.label}: could not refresh model metadata. Refresh status before retrying.`); }
    }
    setBusy(provider.id); setNotice(method === "POST" ? "Reading model metadata…" : "Saving configuration change…");
    try {
      if (method === "POST") { await discover(); return; }
      const response = await fetch(endpoint, { method, credentials: "same-origin", cache: "no-store", headers,
        body: JSON.stringify(method === "PUT" ? { values, confirm: true,
          replace: provider.source === "native_vault" } : { confirm: true }),
      });
      if (!response.ok) throw new Error("Operation failed");
      setDrafts(previous => { const next = { ...previous }; delete next[provider.id]; return next; });
      const refreshed = await load(selected, false);
      if (!refreshed) return;
      if (method === "PUT" && provider.modelDiscoverySupported) await discover("Configuration saved. ");
      else setNotice(method === "PUT" ? `${provider.label} configuration saved. Usage follows the route's access plan and workspace policy.` : "Credential removed from the native vault. Public configuration was retained.");
    } catch { setNotice("Provider operation could not be confirmed. Refresh status before retrying."); }
    finally {
      // Secret entry survives neither a submission attempt nor a workspace change.
      setDrafts(previous => {
        const next = { ...previous[provider.id] };
        for (const field of provider.configurationSchema) if (field.secret) delete next[field.name];
        return { ...previous, [provider.id]: next };
      });
      for (const field of provider.configurationSchema) if (field.secret) delete values[field.name];
      setBusy("");
    }
  }

  const shown = filterProviders(catalog?.providers ?? [], query, access);
  const accessKinds = [...new Set((catalog?.providers ?? []).map(provider => provider.access))].sort();
  return <main className={styles.shell}>
    <header className={styles.header}>
      <a href="/" className={styles.back}>← Return to Potbot</a>
      <span className={styles.kicker}>OPERATOR SETUP / PROVIDER ROUTES</span>
      <h1>Providers and access routes</h1>
      <p>Find APIs, official MCP services, local runtimes, browser services and other supported access routes. Each route keeps its own credentials, configuration and access plan.</p>
    </header>
    <section className={styles.toolbar} aria-label="Credential profile and workspace">
      <label>Authorized workspace
        <select value={workspace} disabled={busy !== ""} onChange={event => {
          setWorkspace(event.target.value); setDrafts({}); void load(event.target.value);
        }}>{workspaces.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select>
      </label>
      <p>Credential profile: <strong>{catalog?.profile || "Unavailable"}</strong><small>Credentials are stored in the backend operator’s native OS vault and are shared across that operator’s workspaces. Saved secret values are never returned.</small></p>
    </section>
    <section className={`${styles.toolbar} ${styles.filters}`} aria-label="Filter providers">
      <label>Search providers and plans<input type="search" value={query} onChange={event => { setQuery(event.target.value); setRequestedProvider(""); }} placeholder="Provider, capability, or access plan" /></label>
      <label>Access route<select value={access} onChange={event => setAccess(event.target.value)}><option value="">All access routes</option>{accessKinds.map(kind => <option key={kind} value={kind}>{label(kind)}</option>)}</select></label>
      <button type="button" disabled={!workspace || busy !== ""} onClick={() => void load(workspace)}>Refresh status</button>
    </section>
    <p role="status" className={styles.status}>{notice || (catalog ? `${shown.length} of ${catalog.providers.length} provider profiles · ${catalog.providers.reduce((count, provider) => count + provider.routes.length, 0)} access offers` : "")}</p>
    <section className={styles.cards} aria-label="Provider routes">
      {shown.map(provider => <article className={`${styles.card} ${requestedProvider === provider.id ? styles.selected : ""}`} key={provider.id} id={`provider-${provider.id}`}>
        <div className={styles.cardHead}><div><span className={styles.kicker}>{label(provider.access)}</span>
          <h2>{provider.label}</h2></div><span className={styles.pill}>{DISPLAY[provider.status] || label(provider.status)}</span></div>
        <p className={styles.capabilities}>{provider.operations.map(label).join(" · ") || "Official service access"}</p>
        {provider.notes && <p className={styles.notes}>{provider.notes}</p>}
        <div className={styles.links}>
          {provider.docsUrl && <a href={provider.docsUrl} target="_blank" rel="noopener noreferrer">Official setup documentation ↗</a>}
          {provider.access === "mcp" && <a href={`/discover/mcp?workspace=${encodeURIComponent(workspace)}`}>MCP availability and admission</a>}
        </div>
        {provider.routes.length > 0 && <details className={styles.routes}><summary>Access plans and limitations ({provider.routes.length})</summary>
          {provider.routes.map(route => <div className={styles.route} key={route.id}><h3>{route.label}</h3>
            <p>{label(route.access)} · Entitlement: {label(route.entitlement || "Check provider account")}</p>
            <p>{route.constraints}</p><a href={route.link} target="_blank" rel="noopener noreferrer">View this access offer ↗</a></div>)}
        </details>}
        {provider.configurationSchema.length > 0 ? <>
          <p className={styles.subtle}>Credential source: {provider.source === "native_vault" ? "Native OS vault" : provider.source === "environment" ? `${provider.environmentVariable} environment override` : provider.authType === "optional" ? "Optional credential" : "None saved"}</p>
          {provider.authType === "access_token" && <p className={styles.help}>Use an access token obtained through the provider’s official authorization flow. Saving a token does not register an OAuth client or set up automatic token refresh.</p>}
          {provider.configurationSchema.map(field => {
            const id = `field-${provider.id}-${field.name}`;
            const value = drafts[provider.id]?.[field.name] ?? (field.secret ? "" : provider.configuration[field.name] ?? field.default ?? "");
            const disabled = busy !== "" || (field.secret ? !provider.credentialEditable : !provider.configurationEditable);
            return <div key={field.name} className={styles.field}>
              <label htmlFor={id}>{fieldLabel(provider, field)}{field.required ? "" : " (optional)"}</label>
              {field.kind === "choice" ? <select id={id} value={value} disabled={disabled} aria-describedby={`${id}-help`} onChange={event => edit(provider.id, field.name, event.target.value)}>
                {field.choices.map(option => <option value={option} key={option}>{option}</option>)}</select> :
                <input id={id} type={field.secret ? "password" : field.kind === "url" ? "url" : "text"} autoComplete="off" spellCheck={false} maxLength={4096}
                  value={value} disabled={disabled} aria-describedby={`${id}-help`} onChange={event => edit(provider.id, field.name, event.target.value)}
                  placeholder={field.secret ? provider.credentialConfigured ? "Leave blank to keep the saved credential" : `Enter ${provider.credentialLabel.toLowerCase()}` : field.description} />}
              <small id={`${id}-help`} className={styles.help}>{field.secret ? "Encrypted in the native credential vault. Enter only a new or replacement value." : field.description}</small>
            </div>;
          })}
          {!provider.configurationEditable && provider.configurationSchema.some(field => !field.secret) && <p className={styles.help}>Public endpoint settings are managed by the operator’s admitted provider policy.</p>}
          {provider.status === "invalid_configuration" && <p className={styles.help}>Repair public configuration before removing the credential.</p>}
          <div className={styles.actions}>
            <button type="button" disabled={!provider.editable || busy !== ""} onClick={() => void act(provider, "PUT")}>Save configuration</button>
            {provider.modelDiscoverySupported && <button type="button" disabled={!provider.configured || busy !== ""} onClick={() => void act(provider, "POST")}>Refresh models</button>}
            {provider.configurationSchema.some(field => field.secret) && <button type="button" className={styles.danger} disabled={provider.status === "invalid_configuration" || provider.source !== "native_vault" || !provider.credentialEditable || busy !== ""} onClick={() => void act(provider, "DELETE")}>Remove credential</button>}
          </div>
          <p className={styles.help}>{provider.reasoningSupported ? "Text reasoning availability follows model discovery, provider policy, role and budget rules." : "This route is available for its listed capabilities. It is not added to the text reasoning model selector."}</p>
        </> : <p className={styles.help}>{provider.status === "retired" || provider.status === "unavailable" ? "This route is retained for discovery and status information." : "Use the official service or client linked above. This route has no credential fields to configure in Potbot."}</p>}
      </article>)}
      {catalog && !shown.length && <div className={styles.empty}><h2>No matching routes</h2><p>Try a provider name, capability, or another access type.</p><button type="button" onClick={() => { setQuery(""); setAccess(""); setRequestedProvider(""); }}>Show all providers</button></div>}
    </section>
    <footer className={styles.footer}>
      <p>Consumer app allowances, developer API balances, official MCP plans and compute credits have separate eligibility. Check the selected access offer and the current provider account before use.</p>
      <p>Model refresh reads metadata. Provider configuration does not grant inference or tool execution permission. Environment credentials are managed on the operator host.</p>
    </footer>
  </main>;
}
