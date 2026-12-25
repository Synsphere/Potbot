"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import styles from "./CodingPanel.module.css";

type Catalog = { runner?: { state: string; blocked: boolean; preflight_required: boolean }; principal: string; repositories: { id: string; name: string }[]; models: string[]; checks: string[]; history: { id: string; goal: string }[] };
type Preview = { repository: string; revision: string; digest: string; tracked: boolean; dirty: string[]; editable: string[] };
type Evidence = { check: string; passed: boolean; output: string; exit: number; truncated: boolean };
type Run = { id: string; job: string; jobState: string; recoverable?: boolean; stage: string; error?: string; pauseRequested: boolean;
  binding: Preview & { goal: string; acceptance: string; model: string; routing: string; checks: string[] };
  events: { sequence: number; stage: string; tool?: string; turn: number }[];
  result: { question?: string; diff?: string; baseline?: Evidence[]; reports?: Evidence[]; elapsed_ms?: number;
    usage?: { input_tokens: number; output_tokens: number }[] } };
const endpoint = "/api/ui/coding";

function Checks({ title, reports }: { title: string; reports?: Evidence[] }) {
  return reports?.length ? <section><h4>{title}</h4>{reports.map(r =>
    <details key={r.check}><summary>{r.check} · {r.passed ? "Passed" : "Failed"} · exit {r.exit}</summary>
      <pre>{r.truncated && "Last part of output\n"}{r.output}</pre></details>)}</section> : null;
}

export function CodingEvidence({ run, save }: { run: Run; save: () => void }) {
  return <>
        <Checks title="Baseline" reports={run.result.baseline}/>
        {run.result.diff && <><Checks title="Candidate" reports={run.result.reports}/>
          <h4>{run.stage==="review" && run.jobState==="succeeded" ? "Checks passed · ready for review" : "Unverified candidate"}</h4>
          <pre>{run.result.diff}</pre><button onClick={save}>Export patch</button></>}
  </>;
}

export function CodingPanel({ workspace }: { workspace: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [opened, setOpened] = useState(false);
  const [catalog, setCatalog] = useState<Catalog>();
  const [repo, setRepo] = useState(""), [tracked, setTracked] = useState(false);
  const [goal, setGoal] = useState(""), [acceptance, setAcceptance] = useState("");
  const [checks, setChecks] = useState(["unittest"]), [model, setModel] = useState("auto");
  const [preview, setPreview] = useState<Preview>(), [run, setRun] = useState<Run>();
  const [answer, setAnswer] = useState(""), [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const starting = useRef("");
  const sequence = useRef(0);
  const active = run && ["queued", "running", "cancelling"].includes(run.jobState);
  const waiting = run?.jobState === "succeeded" && ["paused","question"].includes(run.stage);
  const request = useCallback(async (operation: string, data: Record<string, unknown> = {}) => {
    const id = ++sequence.current;
    const post = !["catalog","inspect"].includes(operation);
    setBusy(true);
    setError("");
    const headers: Record<string, string> = { "X-Potbot-Workspace": workspace };
    if (operation !== "catalog" && catalog) headers["X-Potbot-Expected-Principal"] = catalog.principal;
    if (post) headers["Content-Type"] = "application/json";
    try {
      const response = await fetch(endpoint + (operation === "inspect" ? "?run=" + data.run : ""), {
        method: post ? "POST" : "GET", headers, cache: "no-store",
        body: post ? JSON.stringify({ action: operation, confirm: true, ...data }) : undefined });
      const value = await response.json();
      if (id !== sequence.current) return;
      if (!response.ok || value.workspace !== workspace) throw Error(value.error || "Workspace unavailable.");
      if (operation === "catalog") {
        setCatalog(value);
        setRepo(current => value.repositories.some((r: {id: string}) => r.id === current) ? current : value.repositories[0]?.id || "");
      } else if (operation === "preflight") setPreview(value);
      else {
        setRun(value);
        if (operation === "start") {
          starting.current = "";
          setCatalog(old => old && ({ ...old, history: [{id: value.id, goal: value.binding.goal}, ...old.history.filter(x => x.id !== value.id)] }));
        }
        if (operation === "answer") setAnswer("");
      }
    } catch (e) { if (id === sequence.current) setError(e instanceof Error ? e.message : "Reload saved runs."); }
    finally { if (id === sequence.current) setBusy(false); }
  }, [workspace, catalog]);
  useEffect(() => {
    if (!opened || !active || busy || error) return;
    const timer = setTimeout(() => void request("inspect", { run: run.id }), 2500);
    return () => clearTimeout(timer);
  }, [opened, active, busy, error, run, request]);
  const reset = () => { setPreview(undefined); starting.current = ""; setRun(undefined); setError(""); };
  const start = () => {
    if (!preview) return;
    starting.current ||= crypto.randomUUID();
    const { repository, revision, digest, tracked } = preview;
    void request("start", { repository, revision, digest, tracked, goal, acceptance, checks, model, run: starting.current });
  };
  const control = (action: string) => run && void request(action, { run: run.id, job: run.job, ...(action === "answer" ? {answer} : {}) });
  const save = () => {
    if (!run?.result.diff) return;
    const url = URL.createObjectURL(new Blob([run.result.diff], {type: "text/x-diff"}));
    const a = document.createElement("a"); a.download = run.id + ".patch"; a.href = url; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return <>
    <button className="utility-small" style={{width:"auto", padding:"0 12px", borderRadius:17, fontSize:14}} aria-label="Coding" title="Coding" onClick={() => {
      dialog.current?.showModal(); setOpened(true); void request("catalog");
    }}>Coding</button>
    <dialog ref={dialog} className={styles.panel} onClose={() => setOpened(false)} aria-label="Coding">
      <header><h2>Coding</h2><button onClick={() => dialog.current?.close()}>Close</button></header>
      <p>Work stays in an isolated candidate in this workspace. Your checkout is unchanged.</p>
      <div className={styles.row}>
        <select aria-label="Saved runs" disabled={busy} value={run?.id ?? ""} onChange={e => {
          reset(); if (e.target.value) void request("inspect", {run:e.target.value});
        }}><option value="">New task</option>{catalog?.history.map(x => <option key={x.id} value={x.id}>{x.goal}</option>)}</select>
        <button disabled={busy} onClick={() => void request(run ? "inspect" : "catalog", {run:run?.id})}>Refresh</button>
      </div>
      {error && <p role="alert">{error}</p>}
      {busy && <small role="status">Checking Home…</small>}
      {!run && catalog && <fieldset disabled={busy}>
        {!catalog.repositories.length && <p>Register a Git project under the active workspace’s repository folder.</p>}
        {!catalog.models.length && <p>No local model has the coding role in this workspace.</p>}
        {catalog.runner?.blocked && <p role="alert">Coding runner unavailable: assign a verified Linux runner in the service and run preflight before coding.</p>}
        <label>Repository<select value={repo} onChange={e => {reset();setRepo(e.target.value);}}>
          {catalog.repositories.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</select></label>
        <label><input type="checkbox" checked={tracked} onChange={e => {reset(); setTracked(e.target.checked);}}/> Include tracked edits instead of using the last commit</label>
        <button disabled={!repo || catalog.runner?.blocked === true} onClick={() => {reset(); void request("preflight", {repository:repo,tracked});}}>Inspect revision</button>
        {preview && <pre>{preview.revision} · {preview.tracked ? "Tracked edits" : "Last commit"}{"\n"}{preview.dirty.join("\n") || "Clean working tree"}{"\n"}Editable files · {preview.editable.join(", ")}</pre>}
        <label>Task<textarea value={goal} maxLength={600} onChange={e => setGoal(e.target.value)} /></label>
        <label>Acceptance criteria<textarea value={acceptance} maxLength={400} onChange={e => setAcceptance(e.target.value)} /></label>
        <label>Local model<select value={model} onChange={e => setModel(e.target.value)}><option value="auto">Automatic</option>
          {catalog.models.map(x => <option key={x}>{x}</option>)}</select></label>
        <div className={styles.row}>{catalog.checks.map(x => <label key={x}><input type="checkbox" checked={checks.includes(x)}
          onChange={e => setChecks(e.target.checked ? [...checks,x] : checks.filter(a => a!==x))}/>{x}</label>)}</div>
        <button className={styles.primary} disabled={!preview || !catalog.models.length || !goal.trim() || !acceptance.trim() || !checks.length} onClick={start}>Apply and check in candidate</button>
      </fieldset>}
      {run && <section>
        <h3>{run.binding.goal}</h3><p>{run.binding.acceptance}</p>
        <p>{run.binding.model} · {run.binding.routing} · {run.binding.revision.slice(0,12)} · {run.binding.tracked ? "Tracked edits" : "Last commit"}</p>
        <strong role="status">{run.jobState} · {run.stage}{run.error && " · " + run.error}</strong>
        <p>{run.events.filter(e => e.stage !== "settled").slice(-8).map(e => e.tool || e.stage).join(" → ")}</p>
        <p>{((run.result.elapsed_ms ?? 0)/1000).toFixed(1)} s · {run.result.usage?.reduce((n,u) => n + u.input_tokens + u.output_tokens,0) ?? 0} tokens · local CPU</p>
        {waiting && run.stage === "question" && <label>{run.result.question}<textarea maxLength={400} value={answer} onChange={e => setAnswer(e.target.value)} /></label>}
        <div className={styles.row}>
          {active && <button disabled={busy || run.pauseRequested} onClick={() => control("pause")}>{run.pauseRequested ? "Pause requested" : "Pause"}</button>}
          {run.recoverable && <button disabled={busy} onClick={() => control("resume")}>Reconcile edit</button>}
          {waiting && <button disabled={busy || (run.stage==="question" && !answer.trim())} onClick={() => control(run.stage==="question" ? "answer" : "resume")}>Resume</button>}
          {(active || waiting) && <button disabled={busy} onClick={() => control("cancel")}>Cancel</button>}
        </div>
        <CodingEvidence run={run} save={save} />
      </section>}
    </dialog>
  </>;
}
