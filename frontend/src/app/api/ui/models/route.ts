import { projectModels } from "../../../../lib/activity.ts";
import { potbotConfigForRequest, upstream, upstreamFailure } from "../../../../lib/server/potbot.ts";
import { requireOperator, safeError } from "../../../../lib/server/security.ts";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** Advisory catalogue, NOT an installed-model or download API. */
export async function GET(request: Request): Promise<Response> {
  const operator = requireOperator(request);
  if (operator instanceof Response) return operator;
  if (new URL(request.url).search) return safeError("Unexpected model query.", 400);
  const config = potbotConfigForRequest(request);
  if (!config) return safeError("Potbot backend not configured.", 503);
  try {
    // Internal Potbot model catalogue, not the OpenAI-compatible /v1/models.
    const upstreamResponse = await upstream(config, "/v1/potbot/models");
    if (!upstreamResponse.ok) return upstreamFailure(upstreamResponse);
    const reader = upstreamResponse.body?.getReader();
    if (!reader) return safeError("Invalid model catalogue.", 502);
    const decoder = new TextDecoder("utf-8", { fatal: true });
    const chunks: string[] = [];
    let total = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        total += value.byteLength;
        if (total > 12 * 1024 * 1024) {
          await reader.cancel();
          return safeError("Model catalogue too large.", 502);
        }
        chunks.push(decoder.decode(value, { stream: true }));
      }
      chunks.push(decoder.decode());
    } finally { reader.releaseLock(); }
    const catalog = projectModels(JSON.parse(chunks.join("")));
    if (!catalog) return safeError("Invalid model catalogue.", 502);
    return Response.json({ workspaceId: config.workspaceId, advisory: true,
      installTelemetry: false, models: catalog },
    { headers: { "Cache-Control": "private, no-store" } });
  } catch { return safeError("Model catalogue unavailable.", 503); }
}
