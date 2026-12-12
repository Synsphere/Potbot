import { UUID } from "../../../../lib/operation-workbench.ts";
import { potbotConfigForRequest, upstream } from "../../../../lib/server/potbot.ts";
import { requireOperator, safeError, validOrigin } from "../../../../lib/server/security.ts";
import { taskDiscoveryJSON } from "../../../../lib/server/task-discovery.ts";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

async function coding(request: Request) {
  const operator = requireOperator(request);
  if (operator instanceof Response) return operator;
  const post = request.method === "POST";
  if ((post || request.headers.has("origin")) && !validOrigin(request, operator))
    return safeError("Unapproved coding origin.", 403);
  const config = potbotConfigForRequest(request);
  if (!config || request.headers.get("x-potbot-workspace") !== config.workspaceId)
    return safeError("Select the active workspace.", 403);
  const principal = request.headers.get("x-potbot-expected-principal");
  const query = new URL(request.url).searchParams, run = query.get("run");
  if (query.size !== (run === null ? 0 : 1) || (run !== null && (post || !UUID.test(run))))
    return safeError("Invalid coding request.", 400);
  if ((post || run !== null) && !UUID.test(principal ?? ""))
    return safeError("Reopen Coding in this workspace.", 403);
  const headers: Record<string, string> = { "X-Potbot-Workspace": config.workspaceId };
  if (principal) headers["X-Potbot-Expected-Principal"] = principal;
  let path = "/v1/ui/coding" + (run ? "/runs/" + run : "");
  let body: string | undefined;
  if (post) {
    try {
      if (request.headers.get("content-type")?.split(";")[0] !== "application/json") throw Error();
      const value = await taskDiscoveryJSON(request, 8192);
      if (!value || typeof value !== "object" || !("action" in value)) throw Error();
      const { action, ...payload } = value;
      if (typeof action !== "string" || !["preflight", "start", "pause", "cancel", "resume", "answer"].includes(action))
        throw Error();
      path += "/" + action;
      headers.Origin = operator.publicOrigin;
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(payload);
    } catch { return safeError("Invalid coding action.", 400); }
  }
  try {
    const result = await upstream(config, path, { method: request.method, headers, body }, 75000);
    if (!result.ok) return safeError(result.status === 409 ? "State changed. Reload before continuing." :
      "Home declined the request. Check the workspace, local model role and Linux runner.", result.status);
    const data = await result.json();
    if (data.schema !== "potbot-coding/v1" || data.workspace !== config.workspaceId ||
        !UUID.test(data.principal) || (principal && principal !== data.principal) || (run && data.id !== run))
      return safeError("The workspace binding changed.", 409);
    return Response.json(data, { headers: { "Cache-Control": "private, no-store" } });
  } catch { return safeError("No confirmed reply. Reload saved runs before trying again.", 503); }
}

export const GET = coding;
export const POST = coding;
