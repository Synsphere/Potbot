import assert from "node:assert/strict";
import test from "node:test";
import { reasoningStatus } from "../src/lib/checked-reasoning.ts";
import { checkedReasoningRoute } from "../src/lib/server/checked-reasoning.ts";

const run = "123e4567-e89b-12d3-a456-426614174001";
const workspace = "123e4567-e89b-12d3-a456-426614174002";
const principal = "123e4567-e89b-12d3-a456-426614174003";
const digest = "a".repeat(64);
const origin = "http://127.0.0.1:3100";
const status = { run_id: run, state: "active", stage_index: 0, phase: "hypothesis_generator",
  decision_id: null, check_job_id: null, job_id: null, error_code: null, completed: [] };
const plan = { task: "Compare two options", constraints: [], evidence: [],
  stages: ["hypothesis_generator", "critic", "synthesizer"].map(role => ({ role, policy_id: principal, request: {} })) };
const headers = { Origin: origin, "X-Potbot-Expected-Principal": principal,
  "X-Potbot-Workspace": workspace, "Content-Type": "application/json" };

const select = {
  POTBOT_UI_PUBLIC_ORIGIN: origin, POTBOT_UI_COOKIE_SECRET: "s".repeat(64),
  POTBOT_UI_WORKSPACE_ID: workspace, POTBOT_UI_BACKEND_URL: "http://127.0.0.1:8100",
  POTBOT_UI_BACKEND_TOKEN: "fixture-backend", POTBOT_UI_SETUP_TOKEN: "t".repeat(64),
};
const upstream = [];
let fixture;
function request(path, body, override = {}, query = "") {
  return checkedReasoningRoute(new Request(origin + "/api/ui/checked-reasoning/" + path.join("/") + query, {
    method: body === undefined ? "GET" : "POST", headers: { ...headers, ...override },
    ...(body === undefined ? {} : { body: typeof body === "string" ? body : JSON.stringify(body) }),
  }), path);
}

test("checked reasoning forwards exactly the admitted action and leaves retries explicit", async t => {
  for (const [key, value] of Object.entries(select)) {
    const before = process.env[key];
    process.env[key] = value;
    t.after(() => { if (before === undefined) delete process.env[key]; else process.env[key] = before; });
  }
  const connections = process.env.POTBOT_UI_WORKSPACES_JSON;
  delete process.env.POTBOT_UI_WORKSPACES_JSON;
  t.after(() => { if (connections !== undefined) process.env.POTBOT_UI_WORKSPACES_JSON = connections; });
  t.mock.method(globalThis, "fetch", async (url, init) => {
    upstream.push({ url, init });
    if (fixture instanceof Error) throw fixture;
    return Response.json(fixture);
  });

  fixture = { ...status, private_prompt: "never project" };
  assert.equal((await request([run, "start"], { confirm: true, plan }, { Origin: "https://other.invalid" })).status, 403);
  assert.equal((await request([run, "advance"], { confirm: true, expected_stage: 3 })).status, 400);
  assert.equal((await request([run, "advance"], { confirm: true, expected_stage: 0 },
    { "X-Potbot-Expected-Principal": "" })).status, 400);
  assert.equal((await request([run, "advance"], '{"confirm":true,"confirm":true,"expected_stage":0}')).status, 400);
  assert.equal((await request([run, "arbitrary"], { confirm: true })).status, 400);
  assert.equal(upstream.length, 0);

  const started = await request([run, "start"], { confirm: true, plan }, { "X-Potbot-Setup-Token": "caller-token" });
  assert.equal(started.status, 200);
  assert.deepEqual(await started.json(), status);
  assert.equal(started.headers.get("cache-control"), "private, no-store");
  assert.equal(upstream[0].url, "http://127.0.0.1:8100/v1/ui/checked-reasoning/" + run + "/start");
  assert.equal(upstream[0].init.headers["X-Potbot-Setup-Token"], undefined);
  assert.deepEqual(JSON.parse(upstream[0].init.body), { confirm: true, plan });

  fixture = new Error("reply lost");
  const failed = await request([run, "advance"], { confirm: true, expected_stage: 0 });
  assert.equal(failed.status, 503);
  assert.equal(upstream.length, 2);
  assert.equal(upstream[1].init.headers["X-Potbot-Setup-Token"], select.POTBOT_UI_SETUP_TOKEN);
  assert.equal(upstream[1].init.headers["X-Potbot-Expected-Principal"], principal);
  assert.equal(upstream[1].init.headers.Origin, origin);

  fixture = { ...status, run_id: principal };
  assert.equal((await request([run])).status, 502);
  fixture = {
    schema: "potbot.checked-reasoning-result/1", role: "synthesizer", decision_id: principal,
    job_id: principal, output_sha256: digest, text: "Compared both options.",
    semantic_correctness: "not_evaluated", parsed: { private: "discarded" },
  };
  const result = await request([run, "result"]);
  assert.equal(result.status, 200);
  assert.deepEqual(await result.json(), {
    decision_id: principal, job_id: principal, output_sha256: digest,
    text: "Compared both options.", semantic_correctness: "not_evaluated",
  });

  await t.test("the workbench preserves the token-limit recovery state", async () => {
    for (const token_limit of ["retry_available", "retry_in_progress", "retry_exhausted"]) {
      const observed = { ...status, decision_id: principal,
        job_id: token_limit === "retry_in_progress" ? null : workspace, token_limit };
      fixture = { ...observed, private_prompt: "discarded" };
      const response = await request([run]);
      assert.equal(response.status, 200);
      assert.deepEqual(await response.json(), observed);
    }
    fixture = { ...status, decision_id: principal, job_id: workspace,
      state: "interrupted", token_limit: "retry_available" };
    assert.equal((await request([run])).status, 502);
  });

  await t.test("a completed facts-only choice survives the Home workbench projection", async () => {
    const baseline = { model: "first", policy_id: workspace, status: "available" };
    const compact = { model: "compact", policy_id: principal, status: "available", context_profile: "checked_facts_only_v1" };
    const tasks = { [workspace]: { passed: 2, failed: 0 }, [principal]: { passed: 2, failed: 0 } };
    const usage = { metric: "provider_tokens", matched_inputs: 2, first_total: 1200, selected_total: 800 };
    const learned = { reason: "lower_reported_tokens", tasks, usage_comparison: usage };
    const trial = { reason: "repeated_input_trial", tasks };
    for (const [safe, proof] of [[learned, {}], [trial, { trial_key: digest, trial_scope: digest }]]) {
      fixture = { ...status, state: "completed", stage_index: 3, phase: null,
        completed: [run, workspace, principal].map(id => ({ decision_id: id, output_sha256: digest })),
        model_choices: { synthesizer: { selected_policy_id: principal, candidates: [baseline, compact],
          learning: { ...safe, ...proof, sample_window: 32, scope: { raw_context: "private" } } } },
      };
      const response = await request([run]);
      assert.equal(response.status, 200);
      const projected = await response.json();
      const visible = reasoningStatus(projected, run, "workbench");
      assert.equal(visible.state, "completed");
      assert.deepEqual(visible.model_choices.synthesizer, { selected_policy_id: principal, candidates: [baseline, compact], learning: safe });
      assert.equal(reasoningStatus(projected, run), null);
      assert.equal(reasoningStatus(fixture, run, "workbench"), null);
    }
    fixture.model_choices.synthesizer.candidates[1] = { ...compact, context_profile: "unrecognized" };
    assert.equal((await request([run])).status, 502);
  });

  await t.test("guide admits one bounded successor-stage command without setup capability", async () => {
    upstream.length = 0;
    const constraints = ["Check capacity before cost.", "é".repeat(128)];
    const guide = { confirm: true, expected_stage: 1, constraints };
    assert.equal((await request([run, "guide"], guide, { Origin: "https://other.invalid" })).status, 403);
    assert.equal((await request([run, "guide"], guide, { "X-Potbot-Expected-Principal": "" })).status, 400);
    for (const invalid of [[], ["same", "same"], [" a"], ["a "], ["a\u2028b"], ["a\u0007b"], ["🚀".repeat(65)]]) {
      assert.equal((await request([run, "guide"], { ...guide, constraints: invalid })).status, 400);
    }
    assert.equal((await request([run, "guide"], { ...guide, expected_stage: 0 })).status, 400);
    assert.equal((await request([run, "guide"], { ...guide, provider: "unapproved" })).status, 400);
    assert.equal(upstream.length, 0);

    const saved = { ...status, stage_index: 1, phase: "critic", operator_constraints: constraints,
      completed: [{ decision_id: principal, output_sha256: digest }] };
    fixture = { ...saved, private_prompt: "do not expose" };
    const confirmed = await request([run, "guide"], guide, { "X-Potbot-Setup-Token": "caller-token" });
    assert.equal(confirmed.status, 200);
    assert.deepEqual(await confirmed.json(), saved);
    assert.equal(upstream.length, 1);
    assert.equal(upstream[0].url, "http://127.0.0.1:8100/v1/ui/checked-reasoning/" + run + "/guide");
    assert.deepEqual(JSON.parse(upstream[0].init.body), guide);
    assert.equal(upstream[0].init.headers["X-Potbot-Setup-Token"], undefined);
    assert.equal(upstream[0].init.headers["X-Potbot-Expected-Principal"], principal);

    fixture = { ...status, operator_constraints: constraints };
    assert.equal((await request([run])).status, 502);
    fixture = { ...saved, operator_constraints: [" x"] };
    assert.equal((await request([run])).status, 502);
  });

  await t.test("history forwards only bounded reads and removes private fields", async () => {
    upstream.length = 0;
    const summary = { run_id: run, state: "active", stage_index: 0,
      created_at: "2026-12-12T03:00:00.000000+00:00" };
    for (const query of ["?limit=999", "?limit=1&limit=2", "?before=invalid", "?state=active"])
      assert.equal((await request(["history"], undefined, {}, query)).status, 400);
    assert.equal((await request(["history"], { confirm: true })).status, 400);
    assert.equal((await request(["history"], undefined, { "X-Potbot-Expected-Principal": "" })).status, 400);
    assert.equal(upstream.length, 0);
    fixture = { workspace_id: workspace, principal_id: principal,
      items: [{ ...summary, private_plan: "do not expose" }], next_before: run };
    const reply = await request(["history"], undefined, {}, "?limit=1&before=" + workspace);
    assert.equal(reply.status, 200);
    assert.deepEqual(await reply.json(), { workspace_id: workspace, principal_id: principal,
      items: [summary], next_before: run });
    assert.equal(upstream[0].url, "http://127.0.0.1:8100/v1/ui/checked-reasoning/history?limit=1&before=" + workspace);
    assert.equal(upstream[0].init.headers["X-Potbot-Setup-Token"], undefined);
    fixture = { ...fixture, principal_id: workspace };
    assert.equal((await request(["history"], undefined, {}, "?limit=1")).status, 502);
    fixture = { ...fixture, principal_id: principal, next_before: workspace };
    assert.equal((await request(["history"], undefined, {}, "?limit=1")).status, 502);
  });
});
