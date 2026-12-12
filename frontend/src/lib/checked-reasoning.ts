import { SHA256, UUID } from "./operation-workbench.ts";

export const MAX_REASONING_PLAN = 32_768;
export const REASONING_ROLES = ["hypothesis_generator", "critic", "synthesizer"] as const;
export const REASONING_ROLE_LABELS = ["Generate hypotheses", "Critique hypotheses", "Synthesize answer"];

type Role = typeof REASONING_ROLES[number];
type State = "active" | "completed" | "blocked" | "interrupted";
const tokenLimitStates = ["retry_available", "retry_in_progress", "retry_exhausted"] as const;
type Receipt = { decision_id: string; output_sha256: string };
type PerformanceCounts = {
  attempts: number; tasks: number; adopted: number;
  fact_passes: number; fact_failures: number; completed_workflows: number;
  reviewed_acceptable: number; reviewed_regression: number; reviewed_inconclusive: number;
};
export type StepHistory = PerformanceCounts & {
  step: Role; model: string; alternatives: (PerformanceCounts & { policy_id: string })[];
  review_current: boolean; verification_focus: "counts" | "minimum_cost" | null;
};
const learningReasons = ["declared_order", "comparison_trial", "verified_alternative", "no_new_comparison", "repeated_input_trial", "lower_verified_cost", "lower_reported_tokens", "signed_protected_study"] as const;
export type StepLearning = {
  reason: typeof learningReasons[number];
  tasks: Record<string, { passed: number; failed: number }>;
  protected_study?: { study_sha256: string; audit_sha256: string } & (
    { role: "hypothesis_generator" | "critic"; step_scope_sha256: string } |
    { role?: never; step_scope_sha256?: never }
  );
  usage_comparison?: { metric: "provider_tokens" | "money_microunits"; matched_inputs: number; first_total: number; selected_total: number };
};
const contextProfiles = ["research_subjects_v1", "checked_step_feedback_v1", "checked_facts_only_v1", "checked_facts_prepared_v1", "evidence_first_branches_v1"] as const;
type ContextProfile = typeof contextProfiles[number];
type StatusSource = "backend" | "workbench";
export type StageModelChoice = {
  learning?: StepLearning;
  selected_policy_id: string; candidates: { model: string; policy_id: string; context_profile?: ContextProfile; status: "available" | "held" | "canary_only" }[];
};
type ModelChoices = Partial<Record<Role, StageModelChoice>>;
export type ReasoningStatus = {
  run_id: string;
  state: State;
  stage_index: number;
  phase: Role | null;
  decision_id: string | null;
  check_job_id: string | null;
  job_id: string | null;
  error_code: string | null;
  completed: Receipt[];
  token_limit?: typeof tokenLimitStates[number];
  operator_constraints?: string[];
  step_history?: StepHistory[];
  model_choices?: ModelChoices;
};
export type ReasoningResult = Receipt & {
  job_id: string;
  text: string;
  semantic_correctness: "not_evaluated" | "verified_against_frozen_records";
};

export const REASONING_HISTORY_LIMIT = 20;
export type ReasoningHistory = {
  workspace_id: string;
  principal_id: string;
  items: { run_id: string; created_at: string; state: State; stage_index: number }[];
  next_before: string | null;
};

export function reasoningHistory(value: unknown, workspace: string, principal: string,
    limit = REASONING_HISTORY_LIMIT, before: string | null = null): ReasoningHistory | null {
  const page = object(value);
  if (!page || page.workspace_id !== workspace || page.principal_id !== principal ||
      !Array.isArray(page.items) || page.items.length > limit) return null;
  const items: ReasoningHistory["items"] = [];
  const seen = new Set([before]);
  for (const item of page.items) {
    const row = object(item), state = row?.state, stage = row?.stage_index, created = row?.created_at;
    if (!row || !uuid(row.run_id) || seen.has(row.run_id) || typeof created !== "string" ||
        !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00$/.test(created) ||
        !Number.isFinite(Date.parse(created)) ||
        (state !== "active" && state !== "completed" && state !== "blocked" && state !== "interrupted") ||
        typeof stage !== "number" || !Number.isInteger(stage) || stage < 0 || stage > REASONING_ROLES.length ||
        (state === "completed") !== (stage === REASONING_ROLES.length)) return null;
    const previous = items.at(-1);
    if (previous && (created > previous.created_at ||
        created === previous.created_at && row.run_id >= previous.run_id)) return null;
    seen.add(row.run_id);
    items.push({ run_id: row.run_id, created_at: created, state, stage_index: stage });
  }
  if (page.next_before !== null && (!uuid(page.next_before) || items.length !== limit ||
      page.next_before !== items.at(-1)?.run_id)) return null;
  return { workspace_id: workspace, principal_id: principal, items, next_before: page.next_before };
}

export function object(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

function uuid(value: unknown): value is string {
  return typeof value === "string" && UUID.test(value);
}
function hash(value: unknown): value is string {
  return typeof value === "string" && SHA256.test(value);
}

export function guidanceConstraints(value: unknown): string[] | null {
  if (!Array.isArray(value) || value.length < 1 || value.length > 4 ||
      !value.every((item): item is string => typeof item === "string" &&
        item.length > 0 && item === item.trim() &&
        !/[\p{C}\p{Z}]/u.test(item.replaceAll(" ", "")) &&
        new TextEncoder().encode(item).length <= 256) ||
      new Set(value).size !== value.length) return null;
  return value;
}

export function reasoningPlan(value: unknown): Record<string, unknown> | null {
  const row = object(value);
  const required = ["task", "constraints", "evidence", "stages"];
  const permitted = [...required, "answer_check", "evidence_citations", "workflow_step"];
  if (!row || !required.every(key => Object.hasOwn(row, key)) ||
      Object.keys(row).some(key => !permitted.includes(key)) ||
      !Array.isArray(row.stages) || row.stages.length !== REASONING_ROLES.length) return null;
  if (Object.hasOwn(row, "workflow_step")) {
    const step = object(row.workflow_step);
    if (!step || Object.keys(step).sort().join(",") !== "schema,skill_revision,step_id,workflow_revision" ||
        step.schema !== "potbot-workflow-step/v1" || typeof step.step_id !== "string" ||
        !/^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}$/.test(step.step_id) ||
        !hash(step.workflow_revision) || (step.skill_revision !== null && !hash(step.skill_revision))) return null;
  }
  for (const [index, value] of row.stages.entries()) {
    const stage = object(value);
    if (!stage || Object.keys(stage).some(key => !["role", "request", "policy_id", "fallbacks"].includes(key)) ||
        stage.role !== REASONING_ROLES[index] || !uuid(stage.policy_id) || !object(stage.request)) return null;
    if (Object.hasOwn(stage, "fallbacks") && (!Array.isArray(stage.fallbacks) ||
        stage.fallbacks.length < 1 || stage.fallbacks.length > 2 || !stage.fallbacks.every(value => {
          const option = object(value);
          return option && Object.keys(option).sort().join(",") === "policy_id,request" &&
            uuid(option.policy_id) && object(option.request);
        }))) return null;
  }
  return new TextEncoder().encode(JSON.stringify(row)).length <= MAX_REASONING_PLAN ? row : null;
}

function receipt(value: unknown): Receipt | null {
  const row = object(value);
  return row && uuid(row.decision_id) && hash(row.output_sha256)
    ? { decision_id: row.decision_id, output_sha256: row.output_sha256 } : null;
}

function count(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= 32;
}
function performanceCounts(row: Record<string, unknown>): PerformanceCounts | null {
  if (!count(row.attempts) || !count(row.tasks) || !count(row.adopted) || !count(row.completed_workflows) ||
      !count(row.fact_passes) || !count(row.fact_failures) || !count(row.reviewed_acceptable) ||
      !count(row.reviewed_regression) || !count(row.reviewed_inconclusive) || row.tasks > row.attempts ||
      row.adopted > row.attempts || row.completed_workflows > row.adopted ||
      row.fact_passes + row.fact_failures > row.attempts ||
      row.reviewed_acceptable + row.reviewed_regression + row.reviewed_inconclusive > row.attempts) return null;
  return { attempts: row.attempts, tasks: row.tasks, adopted: row.adopted, completed_workflows: row.completed_workflows,
    fact_passes: row.fact_passes, fact_failures: row.fact_failures, reviewed_acceptable: row.reviewed_acceptable,
    reviewed_regression: row.reviewed_regression, reviewed_inconclusive: row.reviewed_inconclusive };
}

function stageHistory(value: unknown): StepHistory[] | null {
  if (!Array.isArray(value) || value.length !== REASONING_ROLES.length) return null;
  const result: StepHistory[] = [];
  for (const [index, item] of value.entries()) {
    const row = object(item);
    if (!row || row.step !== REASONING_ROLES[index] || typeof row.model !== "string" ||
        !row.model || row.model.length > 512 || typeof row.review_current !== "boolean") return null;
    const counts = performanceCounts(row);
    if (!counts || (row.verification_focus !== null && (index !== 2 || !row.review_current || !counts.fact_failures ||
        (row.verification_focus !== "counts" && row.verification_focus !== "minimum_cost")))) return null;
    if (!Array.isArray(row.alternatives) || row.alternatives.length > 2) return null;
    const alternatives: StepHistory["alternatives"] = [];
    for (const value of row.alternatives) {
      const option = object(value);
      if (!option || !uuid(option.policy_id) || alternatives.some(a => a.policy_id === option.policy_id)) return null;
      const measured = performanceCounts(option);
      if (!measured) return null;
      alternatives.push({ policy_id: option.policy_id, ...measured });
    }
    result.push({ step: REASONING_ROLES[index], model: row.model, ...counts, review_current: row.review_current,
      verification_focus: row.verification_focus, alternatives });
  }
  return result;
}

function stepLearning(value: unknown, ids: string[], source: StatusSource): StepLearning | null {
  const row = object(value), tasks = object(row?.tasks);
  const reason = learningReasons.find(item => item === row?.reason);
  if (!row || !reason || !tasks || Object.keys(tasks).length !== ids.length) return null;
  if (source === "backend") {
    if (row.sample_window !== 32 || ((reason === "comparison_trial" || reason === "repeated_input_trial") &&
        (!hash(row.trial_key) || !hash(row.trial_scope)))) return null;
  } else if (Object.keys(row).some(key => !["reason", "tasks", "usage_comparison", "protected_study"].includes(key))) {
    return null;
  }
  const result: StepLearning = { reason, tasks: {} };
  let total = 0;
  for (const id of ids) {
    const counts = object(tasks[id]), passed = counts?.passed, failed = counts?.failed;
    if (typeof passed !== "number" || !Number.isInteger(passed) || passed < 0 ||
        typeof failed !== "number" || !Number.isInteger(failed) || failed < 0) return null;
    total += passed + failed;
    result.tasks[id] = { passed, failed };
  }
  if (reason === "signed_protected_study") {
    const proof = object(row.protected_study);
    if (!proof || !hash(proof.study_sha256) || !hash(proof.audit_sha256)) return null;
    const study = { study_sha256: proof.study_sha256, audit_sha256: proof.audit_sha256 };
    const keys = Object.keys(proof).sort().join(",");
    if (keys === "audit_sha256,study_sha256") {
      result.protected_study = study;
    } else if (keys === "audit_sha256,role,step_scope_sha256,study_sha256" &&
        (proof.role === "hypothesis_generator" || proof.role === "critic") &&
        hash(proof.step_scope_sha256)) {
      result.protected_study = { ...study, role: proof.role, step_scope_sha256: proof.step_scope_sha256 };
    } else return null;
  } else if (Object.hasOwn(row, "protected_study")) return null;
  if (reason === "lower_verified_cost" || reason === "lower_reported_tokens") {
    const costs = object(row.usage_comparison);
    const metric = reason === "lower_verified_cost" ? "money_microunits" : "provider_tokens";
    if (costs?.metric !== metric) return null;
    const matched = costs.matched_inputs, first = costs?.first_total, selected = costs?.selected_total;
    if (typeof matched !== "number" || !Number.isInteger(matched) || matched < 2 ||
        typeof first !== "number" || !Number.isSafeInteger(first) ||
        typeof selected !== "number" || !Number.isSafeInteger(selected) || selected < 0 || first <= selected) return null;
    result.usage_comparison = { metric, matched_inputs: matched, first_total: first, selected_total: selected };
  }
  return total <= 32 ? result : null;
}

function modelChoices(value: unknown, source: StatusSource): ModelChoices | null {
  const rows = object(value);
  if (!rows || Object.keys(rows).some(k => !REASONING_ROLES.some(role => role === k))) return null;
  const result: ModelChoices = {};
  for (const role of REASONING_ROLES) {
    if (!Object.hasOwn(rows, role)) continue;
    const row = object(rows[role]);
    if (!row || !uuid(row.selected_policy_id) || !Array.isArray(row.candidates) ||
        row.candidates.length < 2 || row.candidates.length > 3) return null;
    const candidates: StageModelChoice["candidates"] = [];
    for (const value of row.candidates) {
      const option = object(value);
      if (!option || !uuid(option.policy_id) || typeof option.model !== "string" ||
          !option.model || option.model.length > 512 || (option.status !== "available" &&
          option.status !== "held" && option.status !== "canary_only")) return null;
      const profile = contextProfiles.find(value => value === option.context_profile);
      if (option.context_profile !== undefined && !profile) return null;
      candidates.push({ model: option.model, policy_id: option.policy_id, status: option.status,
        ...(profile ? { context_profile: profile } : {}) });
    }
    const available = candidates.filter(c => c.status === "available").map(c => c.policy_id);
    if (new Set(candidates.map(c => c.policy_id)).size !== candidates.length || !available.includes(row.selected_policy_id)) return null;
    const learned = Object.hasOwn(row, "learning") ? stepLearning(row.learning, available, source) : null;
    if (Object.hasOwn(row, "learning") && !learned) return null;
    const failureChoice = learned?.reason === "verified_alternative" || learned?.reason === "comparison_trial";
    const resourceChoice = learned?.reason === "repeated_input_trial" || learned?.reason === "lower_verified_cost" ||
      learned?.reason === "lower_reported_tokens";
    const studyChoice = learned?.reason === "signed_protected_study";
    if ((failureChoice || resourceChoice || studyChoice) !== (row.selected_policy_id !== available[0])) return null;
    if (studyChoice) {
      const proof = learned?.protected_study;
      if (role === "synthesizer") {
        if (proof?.role || ![available[0], row.selected_policy_id].every(id =>
          candidates.find(option => option.policy_id === id)?.context_profile === "checked_facts_prepared_v1"
        )) return null;
      } else if (proof?.role !== role) return null;
    }
    if (learned) {
      const first = learned.tasks[available[0]], selected = learned.tasks[row.selected_policy_id];
      if ((failureChoice && first.failed < 2) ||
          (learned.reason === "verified_alternative" && selected.passed < 2) ||
          (resourceChoice && (first.passed < 2 || first.failed > 0 || selected.failed > 0)) ||
          (studyChoice && selected.failed > 0) ||
          (learned.usage_comparison && learned.usage_comparison.matched_inputs > Math.min(first.passed, selected.passed))) return null;
    }
    result[role] = { selected_policy_id: row.selected_policy_id, candidates, ...(learned ? { learning: learned } : {}) };
  }
  return result;
}

export function reasoningStatus(value: unknown, runId: string, source: StatusSource = "backend"): ReasoningStatus | null {
  const row = object(value), index = row?.stage_index, state = row?.state;
  if (!row || !uuid(row.run_id) || row.run_id !== runId ||
      (state !== "active" && state !== "completed" && state !== "blocked" && state !== "interrupted") ||
      typeof index !== "number" || !Number.isInteger(index) || index < 0 || index > 3 ||
      (state === "completed") !== (index === 3) || row.phase !== (REASONING_ROLES[index] ?? null) ||
      !Array.isArray(row.completed) || row.completed.length !== index ||
      (row.decision_id !== null && !uuid(row.decision_id)) ||
      (row.check_job_id !== null && !uuid(row.check_job_id)) ||
      (row.job_id !== null && !uuid(row.job_id)) ||
      (row.error_code !== null && (typeof row.error_code !== "string" || !/^[a-z][a-z0-9_]{0,79}$/.test(row.error_code)))) return null;
  const completed: Receipt[] = [];
  for (const item of row.completed) {
    const record = receipt(item);
    if (!record) return null;
    completed.push(record);
  }
  const history = stageHistory(row.step_history), choices = modelChoices(row.model_choices, source);
  if ((Object.hasOwn(row, "step_history") && !history) || (Object.hasOwn(row, "model_choices") && !choices)) return null;
  const tokenLimit = tokenLimitStates.find(option => option === row.token_limit);
  if (Object.hasOwn(row, "token_limit") &&
      (!tokenLimit || state !== "active" || row.decision_id === null ||
       (tokenLimit !== "retry_in_progress" && row.job_id === null))) return null;
  const constraints = guidanceConstraints(row.operator_constraints);
  if (Object.hasOwn(row, "operator_constraints") && (!constraints || (index !== 1 && index !== 2))) return null;
  return {
    run_id: row.run_id, state, stage_index: index, phase: REASONING_ROLES[index] ?? null,
    decision_id: row.decision_id, check_job_id: row.check_job_id, job_id: row.job_id,
    error_code: row.error_code, completed,
    ...(tokenLimit ? { token_limit: tokenLimit } : {}),
    ...(history ? { step_history: history } : {}), ...(choices ? { model_choices: choices } : {}),
    ...(constraints ? { operator_constraints: constraints } : {}),
  };
}

export function reasoningResult(value: unknown): ReasoningResult | null {
  const row = object(value), final = receipt(value);
  if (!row || !final || !uuid(row.job_id) || typeof row.text !== "string" || !row.text ||
      new TextEncoder().encode(row.text).length > 65_536 ||
      (row.semantic_correctness !== "verified_against_frozen_records" && row.semantic_correctness !== "not_evaluated")) return null;
  return { ...final, job_id: row.job_id, text: row.text, semantic_correctness: row.semantic_correctness };
}
