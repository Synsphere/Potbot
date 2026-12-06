import type { StageModelChoice, StepHistory } from "../../lib/checked-reasoning.ts";

const contextLabels = {
  research_subjects_v1: "Subject-linked research context",
  checked_step_feedback_v1: "Checked-step feedback",
  checked_facts_only_v1: "Checked facts only",
  checked_facts_prepared_v1: "Prepared facts",
  evidence_first_branches_v1: "Evidence-first research",
};

export function ModelHistory({ history, choice }: { history: StepHistory; choice?: StageModelChoice }) {
  const reviews = history.reviewed_acceptable + history.reviewed_regression + history.reviewed_inconclusive;
  const explanations = {
    declared_order: "Using the workflow’s first available configuration.",
    comparison_trial: "Trying an approved alternative on this task after two verified failures.",
    verified_alternative: "The alternative passed its two latest graded tasks after the first choice failed twice.",
    repeated_input_trial: "Trying a reviewed alternative on a repeated input with a measured first choice.",
    lower_reported_tokens: "Both choices passed on the same inputs. The selected configuration used fewer reported tokens on each.",
    lower_verified_cost: "Both choices passed on the same inputs. The selected configuration cost less on each.",
    no_new_comparison: "The existing evidence supplies no fresh comparison for this task.",
    signed_protected_study: history.step === "synthesizer"
      ? "An independently reviewed signed study supports this prepared-facts configuration."
      : "An independently reviewed signed study supports this workflow step’s configuration.",
  };
  const usage = choice?.learning?.usage_comparison;
  return <details>
    <summary>Model history · {history.model}</summary>
    {history.attempts === 0 ? <p>No comparable earlier stage attempts.</p> : <>
      <p>Earlier attempts · {history.attempts} across {history.tasks} {history.tasks === 1 ? "task" : "tasks"}</p>
      <p>Stage contract passed · {history.adopted} of {history.attempts}<br />
        Workflow completed · {history.completed_workflows} of {history.attempts}</p>
      {history.step === "synthesizer" && <p>Independent fact checks · {history.fact_passes} passed,
        {" "}{history.fact_failures} failed</p>}
      {reviews > 0 && <p>Independent outcome reviews · {history.reviewed_acceptable} acceptable,
        {" "}{history.reviewed_regression} regression, {history.reviewed_inconclusive} inconclusive</p>}
    </>}
    {history.verification_focus && <p>Prompt guidance · {
      history.verification_focus === "counts" ? "Recount each label" : "Filter by capacity before comparing costs"
    }</p>}
    {choice?.learning && <p>{explanations[choice.learning.reason]}</p>}
    {choice?.learning?.protected_study && <p>Study <code>{choice.learning.protected_study.study_sha256.slice(0, 12)}</code></p>}
    {usage && <p>{usage.matched_inputs} matched inputs · {usage.first_total} {usage.metric === "provider_tokens"
      ? "provider-reported tokens" : "money microunits"} for the first choice, {usage.selected_total} for the selected choice.</p>}
    {choice && <ul aria-label="Model choices at plan start">{choice.candidates.map(option => {
      const other = history.alternatives.find(row => row.policy_id === option.policy_id);
      const grades = choice.learning?.tasks[option.policy_id];
      return <li key={option.policy_id}>{option.model} · {option.policy_id === choice.selected_policy_id
        ? "selected" : option.status.replaceAll("_", " ")}
        {option.context_profile && <span> · {contextLabels[option.context_profile]}</span>}
        {grades && <span> · Comparable tasks · {grades.passed} passed, {grades.failed} failed.</span>}
        {other && (other.attempts ? <span> · Stage contract passed on {other.adopted} of {other.attempts} attempts.
          {" "}Workflows completed on {other.completed_workflows} of {other.attempts} attempts.</span>
          : <span> · No comparable earlier attempts.</span>)}</li>;
    })}</ul>}
  </details>;
}
