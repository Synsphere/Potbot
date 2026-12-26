import test from "node:test";
import assert from "node:assert/strict";
import {privateSignInApproval,browserApproval} from "../src/lib/browser-approvals.ts";

test("private sign-in approval cannot be treated as remembered public host",()=>{
  const row={kind:"browser.private_signin",id:"a".repeat(32),agentId:"00000000-0000-4000-8000-000000000001",
    sessionId:"b".repeat(32),origin:"https://fixture.example",accountId:"00000000-0000-4000-8000-000000000002",
    taskSha256:"c".repeat(64),postPaths:["/login"],maxPosts:1,readAfterSignIn:true,expiresAt:1000,state:"pending",revision:0};
  assert.deepEqual(privateSignInApproval(row),row);
  assert.equal(browserApproval(row),null);
  assert.equal(privateSignInApproval({...row,origin:"http://fixture.example"}),null);
  assert.equal(privateSignInApproval({...row,postPaths:["//other.example"]}),null);
  assert.equal(privateSignInApproval({...row,token:"leak"}),null);
  const scoped={...row, origin:"https://distrokid.com", identityProvider:"distrokid-google-v1"};
  assert.deepEqual(privateSignInApproval(scoped),scoped);
  assert.equal(privateSignInApproval({...scoped,origin:"https://other.example"}),null);
  assert.equal(privateSignInApproval({...scoped,identityProvider:"arbitrary"}),null);
});
