import { decideBrowserApproval } from "../../../../../lib/server/approvals.ts";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function POST(request: Request, context: {params: Promise<{id:string}>}) { return decideBrowserApproval(request,(await context.params).id); }
