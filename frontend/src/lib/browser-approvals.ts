/** Public browser approval metadata; no bearer, cookie, URL path or raw request. */
export type BrowserApproval = { id: string; kind: "browser.readonly_https"; host: string; sessionId: string;
  expiresAt: number; revision: number; state: string; approvedSessionId: string | null; browserTtlSeconds: number };
const ID = /^[a-f0-9]{32}$/;
const HOST = /^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])$/;
const states = new Set(["pending", "launching", "declined", "approved", "expired", "indeterminate"]);
export function browserApproval(value: unknown): BrowserApproval | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const x = value as Record<string, unknown>;
  if (Object.keys(x).sort().join(",") !== "approvedSessionId,browserTtlSeconds,expiresAt,host,id,kind,revision,sessionId,state" ||
      typeof x.id !== "string" || !ID.test(x.id) || typeof x.sessionId !== "string" || !ID.test(x.sessionId) ||
      x.kind !== "browser.readonly_https" || typeof x.host !== "string" || !HOST.test(x.host) || !x.host.includes(".") ||
      !Number.isSafeInteger(x.expiresAt) || Number(x.expiresAt) < 0 || !Number.isSafeInteger(x.revision) || Number(x.revision) < 0 ||
      typeof x.state !== "string" || !states.has(x.state) || x.browserTtlSeconds !== 600 ||
      !(x.approvedSessionId === null || typeof x.approvedSessionId === "string" && ID.test(x.approvedSessionId))) return null;
  return x as BrowserApproval;
}

export type StandingBrowserApproval = { id: string; host: string; revision: number };
export function standingBrowserApproval(value: unknown): StandingBrowserApproval | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const x = value as Record<string, unknown>;
  if (Object.keys(x).sort().join(",") !== "host,id,revision" ||
      typeof x.id !== "string" || !ID.test(x.id) || typeof x.host !== "string" ||
      !HOST.test(x.host) || !x.host.includes(".") || x.revision !== 0) return null;
  return x as StandingBrowserApproval;
}
export function revokedBrowserApproval(value: unknown, id: string, revision: number): boolean {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const x = value as Record<string, unknown>;
  return Object.keys(x).sort().join(",") === "host,id,revision,state" &&
      x.id === id && x.state === "revoked" && x.revision === revision + 1 &&
      typeof x.host === "string" && HOST.test(x.host) && x.host.includes(".");
}
