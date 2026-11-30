import type { StageModelChoice, StepHistory } from "../../lib/checked-reasoning.ts";

export function ModelHistory({ history, choice }: { history: StepHistory; choice?: StageModelChoice }) {
  const reviews = history.reviewed_acceptable + history.reviewed_regression + history.reviewed_inconclusive;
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
    {choice && <ul aria-label="Model choices at plan start">{choice.candidates.map(option => {
      const other = history.alternatives.find(row => row.policy_id === option.policy_id);
      return <li key={option.policy_id}>{option.model} · {option.policy_id === choice.selected_policy_id
        ? "selected" : option.status.replaceAll("_", " ")}
        {other && (other.attempts ? <span> · Stage contract passed on {other.adopted} of {other.attempts} attempts.
          {" "}Workflows completed on {other.completed_workflows} of {other.attempts} attempts.</span>
          : <span> · No comparable earlier attempts.</span>)}</li>;
    })}</ul>}
  </details>;
}
