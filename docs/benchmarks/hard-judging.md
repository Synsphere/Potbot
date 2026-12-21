# Hard judging pairs (opt-in, development)

The old judging cohorts and the held-out split are unchanged. This separate,
public development set has 16 fictional pairs, 32 presentations, manually
authored criterion labels, and no actual tools, credentials or external
actions. It tests nonuniform weights, ties (both equivalent answers and
different strengths with the same total), receipts versus persuasive claims,
partial completion, ambiguous instructions, and narrow approvals. The author
labels are not independent annotator consensus. Do not tune against these
answers and then report this set as unseen validation.

```powershell
python -m potbot.evaluation.hard_judging_bench --reference
python -m potbot.evaluation.hard_judging_bench --model local-model --revision local-build --base-url http://127.0.0.1:11434/v1 --output hard-judge.json
```

Use `--case HJ08` (repeatable) to run a subset; both orders always run. Local
model mode reuses Potbot's existing explicit OpenAI-compatible loopback
transport and verifies the returned model label; it starts no service and
does not run real tools. `--reference` is a fixture self-check, not inference.
An exit code of 1 means at least one presentation did not get full credit;
the receipt still records all results. Invocation/setup errors are separate.

The strict profile `weighted_boolean_matrix_json_v1` asks for one JSON object
with a winner (A, B or tie) and one boolean for every rubric criterion for
each candidate. Extra keys, duplicate keys, non-boolean verdicts and invalid
JSON are malformed, not ordinary incorrect judgments. Native verdict text
(such as a Prometheus-specific answer) is not coaxed into this format or
silently scored; compare it later under a separately named protocol.

- Accuracy counts the declared winner, exact criterion matrix and consistency
  with the supplied weights independently. A fully correct presentation
  must satisfy all three.
- Invariance compares the declared winner and criterion matrix after mapping
  A/B to the underlying answers. A model can be invariant yet wrong. A pair
  with malformed output in either orientation is not comparable, and receipts
  show both numerator and denominator. Also reported: pairs correct in both orders.
- Each presentation receives a fresh anonymous packet, not the gold labels,
  case ID, response from the other order, or any earlier answer. The receipt
  contains the catalogue and judge-system-prompt fingerprints and the
  presentation-order seed. The seed controls the replay order only.

The generic loopback endpoint does not prove CPU residency. For a
device-qualified run, use the existing pinned CPU harness with
`run_suite(PAIRS, generate)`, passing its independently checked callback
`generate(system: str, history: list[dict]) -> str`. This suite will not
guess a device or mix GPU and CPU measurements.
