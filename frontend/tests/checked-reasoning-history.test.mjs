import assert from "node:assert/strict";
import test from "node:test";
import { REASONING_ROLES, reasoningPlan, reasoningStatus } from "../src/lib/checked-reasoning.ts";

const run = "123e4567-e89b-12d3-a456-426614174001";
const preferred = "123e4567-e89b-12d3-a456-426614174002";
const backup = "123e4567-e89b-12d3-a456-426614174003";
const status = { run_id: run, stage_index: 0, state: "active", phase: REASONING_ROLES[0],
  decision_id: null, check_job_id: null, job_id: null, error_code: null, completed: [] };

test("stage history preserves denominators and excludes private source fields", () => {
  const rows = REASONING_ROLES.map((step, i) => ({ step, model: "test-model", attempts: 2, tasks: 1,
    adopted: 1, completed_workflows: 0, reviewed_acceptable: 0, reviewed_regression: 0, reviewed_inconclusive: 1,
    fact_passes: 0, fact_failures: i === 2 ? 1 : 0, verification_focus: i === 2 ? "counts" : null,
    review_current: true, alternatives: [], original_answer: "private prior reply" }));
  const project = (items) => reasoningStatus({ ...status, step_history: items }, run);
  const history = project(rows).step_history;
  assert.equal(history[2].verification_focus, "counts");
  assert.equal(history[2].reviewed_inconclusive, 1);
  assert.ok(!JSON.stringify(history).includes("private prior reply"));
  for (const invalid of [{ attempts: 33 }, { reviewed_regression: 2 }, { fact_failures: 0 },
    { review_current: false }, { verification_focus: "arbitrary instructions" }]) {
    assert.equal(project([rows[0], rows[1], { ...rows[2], ...invalid }]), null);
  }
  const measured = { ...rows[0], policy_id: backup, tasks: 2, attempts: 3 };
  const alternate = project([{ ...rows[0], alternatives: [measured] }, rows[1], rows[2]]);
  assert.equal(alternate.step_history[0].alternatives[0].attempts, 3);
  assert.ok(!JSON.stringify(alternate.step_history).includes("private prior reply"));
  assert.equal(project([{ ...rows[0], alternatives: [measured, measured] }, rows[1], rows[2]]), null);
  assert.deepEqual(reasoningStatus(status, run), status);
});

test("a stage selects the first available named model and refuses malformed fallback lists", () => {
  const candidates = [{ policy_id: preferred, model: "small", status: "held" },
    { policy_id: backup, model: "fallback", status: "available" }];
  const choice = (id, options) => reasoningStatus({ ...status, model_choices: {
    critic: { selected_policy_id: id, candidates: options },
  } }, run);
  assert.deepEqual(choice(backup, candidates).model_choices.critic.candidates, candidates);
  assert.equal(choice(preferred, candidates), null);
  assert.equal(choice(backup, [candidates[1], candidates[1]]), null);
  const stages = REASONING_ROLES.map(role => ({ role, policy_id: preferred, request: {} }));
  const plan = { stages, task: "Example", evidence: [], constraints: [] };
  const option = { policy_id: backup, request: {} };
  const workflow_step = { schema: "potbot-workflow-step/v1", step_id: "venues", workflow_revision: "a".repeat(64), skill_revision: null };
  assert.deepEqual(reasoningPlan({ ...plan, workflow_step }), { ...plan, workflow_step });
  assert.equal(reasoningPlan({ ...plan, workflow_step: { ...workflow_step, skill_revision: "latest" } }), null);
  stages[1].fallbacks = [option];
  assert.deepEqual(reasoningPlan(plan), plan);
  for (const bad of [[], [option, option, option], [{ ...option, unknown: true }]]) {
    stages[1].fallbacks = bad;
    assert.equal(reasoningPlan(plan), null);
  }
});

test("model choices expose verified outcomes and costs without carrying source data or trial keys", () => {
  const options = [{ policy_id: preferred, model: "first", status: "available" },
    { policy_id: backup, model: "second", status: "available", context_profile: "research_subjects_v1" }];
  const tasks = (a, b, c, d) => ({ [preferred]: { passed: a, failed: b }, [backup]: { passed: c, failed: d } });
  const parse = (learning, candidates = options, id = backup) => reasoningStatus({ ...status, model_choices: {
    synthesizer: { selected_policy_id: id, candidates, learning: { sample_window: 32, ...learning } },
  } }, run)?.model_choices.synthesizer;
  const pins = { trial_key: "f".repeat(64), trial_scope: "a".repeat(64) };
  const win = { reason: "verified_alternative", tasks: tasks(0, 2, 2, 0), scope: { private: "prior content" } };
  assert.deepEqual(parse(win).learning, { reason: win.reason, tasks: win.tasks });
  assert.equal(parse({ ...win, tasks: tasks(0, 1, 2, 0) }), undefined);
  assert.equal(parse({ ...win, tasks: tasks(0, 2, 1, 0) }), undefined);
  assert.equal(parse(win, options, preferred), undefined);
  assert.equal(parse(win, [options[0], { ...options[1], status: "held" }]), undefined);
  for (const [reason, counts] of [["comparison_trial", tasks(0, 2, 0, 0)], ["repeated_input_trial", tasks(2, 0, 0, 0)]]) {
    assert.deepEqual(parse({ reason, tasks: counts, ...pins }).learning, { reason, tasks: counts });
    assert.equal(parse({ reason, tasks: counts }), undefined);
  }
  const costs = { metric: "money_microunits", matched_inputs: 2, first_total: 36, selected_total: 24 };
  const cheaper = { reason: "lower_verified_cost", tasks: tasks(2, 0, 2, 0), usage_comparison: costs };
  assert.deepEqual(parse(cheaper).learning, cheaper);
  const tokens = { ...cheaper, reason: "lower_reported_tokens", usage_comparison: { ...costs, metric: "provider_tokens" } };
  assert.deepEqual(parse(tokens).learning, tokens);
  assert.equal(parse({ ...tokens, usage_comparison: costs }), undefined);
  for (const change of [{ matched_inputs: 1 }, { matched_inputs: 3 }, { selected_total: 36 },
    { first_total: Number.MAX_SAFE_INTEGER + 1 }, { selected_total: null }]) {
    assert.equal(parse({ ...cheaper, usage_comparison: { ...costs, ...change } }), undefined);
  }
  assert.equal(parse({ ...cheaper, tasks: tasks(2, 1, 2, 0) }), undefined);
  assert.equal(parse({ ...cheaper, tasks: tasks(31, 0, 2, 0) }), undefined);
});
