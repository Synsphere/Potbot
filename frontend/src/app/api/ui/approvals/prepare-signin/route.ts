import {preparePrivateSignIn} from "../../../../../lib/server/private-signin-prepare.ts";
export const runtime="nodejs";
export const dynamic="force-dynamic";
export async function POST(request:Request){return preparePrivateSignIn(request);}
