import { approvalInbox } from "../../../../lib/server/approvals.ts";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function GET(request: Request) { return approvalInbox(request,true); }
