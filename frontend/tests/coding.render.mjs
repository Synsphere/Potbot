import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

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
