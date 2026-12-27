import {prepareNativeOwnerSignIn} from "../../../../../lib/server/native-owner-prepare.ts";
export const runtime="nodejs";
export const dynamic="force-dynamic";
export async function POST(request:Request){return prepareNativeOwnerSignIn(request);}
