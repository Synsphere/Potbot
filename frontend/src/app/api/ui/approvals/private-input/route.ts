import { privateSignInInput } from "../../../../../lib/server/private-signin-input.ts";
export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export async function POST(request: Request) { return privateSignInInput(request); }
