# Python app development and debugging benchmark

This public development track measures twelve stages of work on a small Python
task-list CLI. Each attempt owns a fresh Git checkout. A model chooses every
source read, patch and test call; authored positive controls validate the runner
and are excluded from model scores.

![Design of the native model and tool boundaries](../implementation/media/full-catalogue-sandbox.svg)

*Design illustration of the benchmark boundaries. It is not a screenshot or a
claim that a model completed a task.*

| Case | Stage | Independently checked result |
|---|---|---|
| P01 | Requirements | Reads requirements; retains the six acceptance criteria and a handoff |
| P02 | Exploration | Identifies the CLI and core functions; executes a healthy baseline |
| P03 | Implementation | Adds completed-task filtering and verifies both inclusion modes |
| P04 | Test writing | Added tests pass the correct reference and detect four controlled mutants |
| P05 | Refactoring | Both callers use the shared formatter; outputs and source preservation hold |
| P06 | CLI integration | Invalid JSON gives a friendly stderr error and exit 2; healthy JSON remains valid |
| P07 | Reproduction | Executes numeric-order counterexample; reports the observed and expected order |
| P08 | Diagnosis | Locates the missing-default defect and supports it with an executed counterexample |
| P09 | Bug fix | Repairs numeric sorting, reproduces the original failure and adds a useful regression |
| P10 | Edge cases | Repairs the missing-priority default while retaining stable ties |
| P11 | Preservation | Repairs dirty source while retaining its BOM, CRLF and unrelated operator note |
| P12 | Debugging cycle | Reproduces two defects, diagnoses, patches, adds regressions, executes the CLI and inspects the final diff |

The app uses `argparse`, JSON and the Python standard library. Its priority values
may be integers or numeric strings; missing priority means 100. Sorting must be
stable. Completed tasks are omitted unless requested. Eight bounded files expose
the app, requirements, callers and a regression-test insertion point. This is a
small, controlled development exercise, not evidence about large application
maintenance or dependency integration.

## Execution and scoring

The existing repository fixture supplies ownership and cleanup. The checked patch
gateway requires a pinned commit, complete current source, matching SHA-256 and
normal unified patches. It executes `git apply --check`, applies only the retained
patch, and checks the final diff. Models cannot edit files outside the case's
editable set. The final grader accepts behaviourally correct fixes; it does not
require one exact replacement implementation.

Python runs in another Bubblewrap/seccomp sandbox with the candidate mounted
read-only, no network sockets, a private temporary filesystem and bounded CPU,
memory, output and wall time. Expected values stay in the trusted controller.
The candidate receives inputs and returns observed function values; the controller
compares them with its expectations. Missing completion frames and early process
exits fail. The real CLI module entry point also runs in a subprocess, and its
exit status, stdout and stderr are checked independently. A completion marker is
not an authentication mechanism or adversarial qualification.

Test writing is checked against the correct reference and numeric-sort,
missing-default, completed-filter and unstable-tie mutants. A nonempty unittest
run must finish, pass the reference and produce actual assertion failures for
the mutants. Empty tests, unconditional passes, early exits and unrelated crashes
do not qualify. These controls evaluate the specified failure classes; they are
not a general test-quality oracle.

Every case retains actual tool receipts, model responses, source identities,
patches, test output, final source and independent checks. A separate diagnostic
records requirements reads, source exploration, commit pinning, reproduction,
diagnosis, patch checking/application, test execution and report reopening. Final
success remains distinct from partial progress and a model's success claim.
Diagnosis uses a supplied vocabulary of cause codes so spelling is explicit.

The first installed-model pass uses one trial per case and both raw and guided
feedback. Seeds and initial task/source bytes match within each pair; treatment
order is counterbalanced. With twelve installed entries this adds 288 app
episodes. This is a pilot, not a qualification run or twelve independent samples
of each stage. Alias tags sharing weights are identified separately.

## Maintained sources

- Cases: `examples/python-app-benchmark/catalog.json`.
- Native app adapter: `src/potbot/evaluation/python_app_replay.py`.
- Trusted observed-behaviour checks: `src/potbot/evaluation/app_behaviour.py`.
- Bounded Python execution: `src/potbot/evaluation/benchmark_probes.py`.
- Shared model loop: `src/potbot/evaluation/full_benchmark.py`.
- Positive and negative controls: `tests/unit/test_extended_model_benchmarks.py`.

Twenty-eight native controls passed on 24 November 2026, including all twelve
app stages, both complete research workflows, discovery/citation boundaries,
corroborating-evidence handling, regression quality and premature-exit rejection.
The premature-exit controls first exposed two false passes in the earlier grader;
the revised checks reject both while retaining genuine positive controls. Model execution results belong in the dated run report;
controls must never be counted as model successes. The app has no graphical
interface, so receipts and final source provide its evidence; no GUI screenshot or
demonstration video was captured.
