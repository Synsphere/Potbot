import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { GET, POST } from "../src/app/api/ui/coding/route.ts";

const workspace = "34619da7-1f12-46e9-baea-2e53ed36d73e";
const principal = "c28b9468-0d0c-4280-9b5b-28d2fe70cc77";
const origin = "http://127.0.0.1:3100";
const endpoint = origin + "/api/ui/coding";

test("coding proxy binds the workspace and owner before forwarding a command", async t => {
  const original = { ...process.env };
  t.after(() => { process.env = original; });
  Object.assign(process.env, { POTBOT_UI_WORKSPACE_ID:workspace, POTBOT_UI_BACKEND_TOKEN:"test-token",
    POTBOT_UI_BACKEND_URL:"http://127.0.0.1:8010", POTBOT_UI_COOKIE_SECRET:"a".repeat(40),
    POTBOT_UI_PUBLIC_ORIGIN:origin, POTBOT_UI_WORKSPACES_JSON:"" });
  let calls = 0;
  t.mock.method(globalThis, "fetch", async (url,init) => {
    calls++;
    assert.equal(url,"http://127.0.0.1:8010/v1/ui/coding/start");
    assert.equal(init.headers["X-Potbot-Workspace"],workspace);
    assert.equal(init.headers["X-Potbot-Expected-Principal"],principal);
    assert.equal(init.headers.Authorization,"Bearer test-token");
    assert.deepEqual(JSON.parse(init.body),{confirm:true});
    return Response.json({schema:"potbot-coding/v1", workspace, principal});
  });
  const headers = { "content-type":"application/json",origin,"x-potbot-workspace":workspace,"x-potbot-expected-principal":principal };
  const send = (change={},action="start") => POST(new Request(endpoint,{method:"POST",headers:{...headers,...change},body:JSON.stringify({action,confirm:true})}));
  assert.equal((await GET(new Request(endpoint))).status,403);
  assert.equal((await send({origin:"http://other.example"})).status,403);
  assert.equal((await send({"x-potbot-workspace":principal})).status,403);
  assert.equal((await send({},"../shell")).status,400);
  assert.equal(calls,0);
  assert.equal((await send()).status,200);
  assert.equal(calls,1);
});

test("coding review renders both check results, escapes the diff and distinguishes an unverified patch", () => {
  const require = createRequire(import.meta.url);
  const src = readFileSync(new URL("../src/components/CodingPanel.tsx",import.meta.url),"utf8");
  const js = ts.transpileModule(src,{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2022}}).outputText;
  const exports = {};
  new Function("exports","require",js)(exports, name => name.endsWith(".css") ? {} : require(name));
  const report = {check:"unittest",exit:1,output:"two tests",passed:false};
  const run = process.env.POTBOT_CODING_EVIDENCE ? JSON.parse(readFileSync(process.env.POTBOT_CODING_EVIDENCE,"utf8")) :
    {stage:"review",jobState:"succeeded",result:{diff:"+    return a + b",baseline:[report],reports:[{...report,passed:true,exit:0}]}};
  const render = () => renderToStaticMarkup(createElement(exports.CodingEvidence,{run,save() {}}));
  const html = render();
  for (const label of ["Baseline","Candidate","Passed","Failed","return a + b","ready for review","Export patch"]) assert.ok(html.includes(label),label);
  run.jobState="cancelled"; run.result.diff="<script>alert(1)</script>";
  assert.match(render(), /Unverified candidate/);
  assert.doesNotMatch(render(), /<script>|ready for review/);
});
