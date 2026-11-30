import { SHA256, UUID } from "./operation-workbench.ts";

export const MAX_REASONING_PLAN = 32_768;
export const REASONING_ROLES = ["hypothesis_generator", "critic", "synthesizer"] as const;
export const REASONING_ROLE_LABELS = ["Generate hypotheses", "Critique hypotheses", "Synthesize answer"];

type Role = typeof REASONING_ROLES[number];
type State = "active" | "completed" | "blocked" | "interrupted";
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
export type StageModelChoice = {
  selected_policy_id: string; candidates: { model: string; policy_id: string; status: "available" | "held" | "canary_only" }[];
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
  operator_constraints?: string[];
  step_history?: StepHistory[];
  model_choices?: ModelChoices;
};
export type ReasoningResult = Receipt & {
  job_id: string;
  text: string;
  semantic_correctness: "not_evaluated" | "verified_against_frozen_records";
};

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
  const permitted = [...required, "answer_check", "evidence_citations"];
  if (!row || !required.every(key => Object.hasOwn(row, key)) ||
      Object.keys(row).some(key => !permitted.includes(key)) ||
      !Array.isArray(row.stages) || row.stages.length !== REASONING_ROLES.length) return null;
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

function modelChoices(value: unknown): ModelChoices | null {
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
      candidates.push({ model: option.model, policy_id: option.policy_id, status: option.status });
    }
    if (new Set(candidates.map(candidate => candidate.policy_id)).size !== candidates.length ||
        candidates.find(c => c.status === "available")?.policy_id !== row.selected_policy_id) return null;
    result[role] = { selected_policy_id: row.selected_policy_id, candidates };
  }
  return result;
}

export function reasoningStatus(value: unknown, runId: string): ReasoningStatus | null {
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
  const history = stageHistory(row.step_history), choices = modelChoices(row.model_choices);
  if ((Object.hasOwn(row, "step_history") && !history) || (Object.hasOwn(row, "model_choices") && !choices)) return null;
  const constraints = guidanceConstraints(row.operator_constraints);
  if (Object.hasOwn(row, "operator_constraints") && (!constraints || (index !== 1 && index !== 2))) return null;
  return {
    run_id: row.run_id, state, stage_index: index, phase: REASONING_ROLES[index] ?? null,
    decision_id: row.decision_id, check_job_id: row.check_job_id, job_id: row.job_id,
    error_code: row.error_code, completed,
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
