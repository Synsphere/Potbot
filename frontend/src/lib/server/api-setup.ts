/** Server-only API setup bridge; never send the setup capability to a browser. */
import { potbotConfigForRequest, upstream } from "./potbot.ts";
import { boundedJSON, requireOperator, safeError, validOrigin } from "./security.ts";
import { projectApiSetup, projectSetupProvider, validProviderId } from "../provider-setup.ts";
export { projectApiSetup, projectSetupProvider } from "../provider-setup.ts";
export type { ApiSetup, ProviderSetup } from "../provider-setup.ts";

const RESULTS = new Set(["reachable", "not_configured", "authentication_rejected", "rate_limited", "provider_unavailable", "unsupported"]);

function object(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

export function setupCapability(env: NodeJS.ProcessEnv = process.env): string | null {
  const key = env.POTBOT_UI_SETUP_TOKEN;
  return typeof key === "string" && key.length >= 32 && key.length <= 4096 &&
      /^[!-~]+$/.test(key) ? key : null;
}

async function boundedResponse(upstreamResponse: Response): Promise<unknown> {
  const reader = upstreamResponse.body?.getReader();
  if (!reader) throw new Error("Missing API setup response");
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > 1048576) { await reader.cancel(); throw new Error("API setup status exceeded limit"); }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
}

/** A single trusted entry for GET/PUT/DELETE/POST, no reflected upstream body. */
export async function apiSetupRequest(
  request: Request, method: "GET" | "PUT" | "DELETE" | "POST",
  provider?: string,
): Promise<Response> {
  const operator = requireOperator(request);
  if (operator instanceof Response) return operator;
  if (method !== "GET" && !validOrigin(request, operator))
    return safeError("Untrusted request origin.", 403);
  if (new URL(request.url).search)
    return safeError("Unexpected API setup query.", 400);
  const config = potbotConfigForRequest(request);
  if (!config) return safeError("Workspace backend not configured.", 503);
  const setup = setupCapability();
  if (!setup) return safeError("Operator API setup has not been provisioned.", 503);
  if (provider !== undefined && !validProviderId(provider))
    return safeError("Unknown API provider.", 400);
  const path = "/v1/ui/setup/apis" + (provider ? `/${provider}` : "") + (method === "POST" ? "/test" : "");
  let body: string | undefined;
  if (method !== "GET") {
    let raw: unknown;
    try { raw = await boundedJSON(request, 65536); }
    catch { return safeError("Invalid credential setup request.", 400); }
    const item = object(raw);
    if (!item) return safeError("Invalid API setup request.", 400);
    if (method === "PUT") {
      const shape = Object.keys(item).sort().join(",");
      if (item.confirm !== true || typeof item.replace !== "boolean")
        return safeError("Explicit provider configuration confirmation required.", 400);
      if (shape === "confirm,key,replace") {
        if (typeof item.key !== "string" || !/^[!-~]{1,4096}$/.test(item.key))
          return safeError("A valid provider credential is required.", 400);
        body = JSON.stringify({ key: item.key, confirm: true, replace: item.replace });
      } else if (shape === "confirm,replace,values") {
        const values = object(item.values);
        if (!values || Object.keys(values).length > 32 || Object.entries(values).some(([name, value]) =>
          !/^[a-z][a-z0-9_]{0,79}$/.test(name) || typeof value !== "string" || value.length > 4096 || /[\x00-\x1f\x7f]/.test(value)))
          return safeError("Invalid provider configuration fields.", 400);
        body = JSON.stringify({ values, confirm: true, replace: item.replace });
      } else return safeError("Invalid provider configuration request.", 400);
    } else if (Object.keys(item).join(",") !== "confirm" || item.confirm !== true) {
      return safeError("Explicit provider operation confirmation required.", 400);
    } else body = '{"confirm":true}';
  }
  try {
    const result = await upstream(config, path, {
      method, headers: { "Origin": operator.publicOrigin,
        "X-Potbot-Setup-Token": setup,
        ...(body ? { "Content-Type": "application/json" } : {}) },
      ...(body ? { body } : {}),
    }, method === "POST" ? 65000 : 12000);
    // Never forward an upstream error body: vault and provider libraries may
    // unexpectedly include secret-bearing transport diagnostics.
    if (!result.ok) {
      if ([401, 403, 404].includes(result.status))
        return safeError("The backend did not authorize API credential setup. Restart managed Potbot, or check the API origin and setup capability in a manual deployment.", 403);
      const status = result.status === 409 ? 409 : result.status === 503 ? 503 : 502;
      return safeError(status === 409 ? "API credential changed; reload status." :
        "Operator API setup request failed.", status);
    }
    const document = await boundedResponse(result);
    if (method === "GET") {
      const projected = projectApiSetup(document, config.workspaceId);
      return projected ? Response.json(projected, { headers: { "Cache-Control": "private, no-store" } }) :
        safeError("Invalid credential inventory.", 502);
    }
    if (method === "POST") {
      const record = object(document);
      if (!record || record.id !== provider || typeof record.verified !== "boolean" ||
          typeof record.status !== "string" || !RESULTS.has(record.status) ||
          (record.catalogUpdated !== undefined && typeof record.catalogUpdated !== "boolean") ||
          !(record.modelCount === undefined ||
            (typeof record.modelCount === "number" && Number.isSafeInteger(record.modelCount) &&
            record.modelCount >= 0 && record.modelCount <= 10000)))
        return safeError("Invalid provider test result.", 502);
      return Response.json({ id: provider, verified: record.verified, status: record.status,
        ...(record.modelCount !== undefined ? { modelCount: record.modelCount } : {}),
        ...(record.catalogUpdated !== undefined ? { catalogUpdated: record.catalogUpdated } : {}) },
      { headers: { "Cache-Control": "private, no-store" } });
    }
    const item = projectSetupProvider(document);
    if (!item || item.id !== provider) return safeError("Invalid credential operation response.", 502);
    return Response.json(item, { headers: { "Cache-Control": "private, no-store" } });
  } catch {
    return safeError("API credential service unavailable.", 503);
  }
}
