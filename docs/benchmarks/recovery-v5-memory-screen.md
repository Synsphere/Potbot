# Recovery v5 and memory relevance: independent evidence

The 23 MB MS MARCO MiniLM cross-encoder was evaluated CPU-only against the retained
24-case mixed-domain synthetic memory screen: 9/24 top-one, MRR 0.660. The
previous trained MiniLM head scored 12/24 and BGE prompted 14/24 on this cohort.
These are paired development comparisons; no selector is promoted.

The previously failed recovery cohorts were explicitly retired to training,
producing 357 unique current-event descriptions. Three independent small heads
were trained on the same retired corpus. On a new 60-distinct-family screen,
lexical TF-IDF logistic regression scored 59/60 (192,558-byte checkpoint),
semantic MiniLM embedding logistic regression scored 56/60 (15,135-byte
head plus pinned 23 MB model), and hybrid scored 57/60.

The best lexical checkpoint was frozen and independently reproduced all prior
screen predictions from saved weights and vocabulary. A new, unique-family,
65-case difficult current-event cohort included 12 screening and 53
qualification cases, with plausible competing clues. Screen 11/12 and
difficult 50/53 (Wilson lower 95% bound 84.63%) failed the 52/53 difficult
qualification gate. Observed misses distinguished response/output versus
invocation/input validation, absent backend versus insufficient resources,
and permission versus quota. No cause classifier may authorize or retry
a live operation. Broadening contrastive training uses retired evidence only,
with independently authored fresh qualification cases.

[Archived evidence](../../benchmarks/evidence/2026-12-25-recovery-v5-and-memory-screen/)
retains exact model identities, source and prediction hashes, synthetic
training and holdout manifests, numeric weights and results. No private
account evidence or external pretrained weights are redistributed.

## Qualified v6 difficult typed cause classification

Retiring the v5 holdout and adding contrasting examples produced 512 unique
training events. The new 267,248-byte lexical checkpoint passed 11/12 on its
fresh screen and **52/53 on the independent difficult holdout**, Wilson lower
95% bound 90.057% (target 90%). All 65 distinct new event descriptions were
disjoint from training; a separate saved-checkpoint/vocabulary regrade
reproduced every prediction. The single difficult miss was absent backend
misclassified as exhausted resources. The exact checkpoint, feature vocabulary
and configuration earn one bounded audit-only failure_recovery/complex cell.
This does not qualify unrestricted recovery, action authorization, or retries.
Expanded coverage is now 39/90 cells, 50 scoped configurations; the original
32/33 text roles remain unchanged.

## Qualified v7 medium typed cause classification

The frozen v6 medium cohort (106/110) was retired to training; explicit transport-stage and backend/authority contrasts produced 660 unique training descriptions. V7 was frozen before loading 122 separately authored, distinct synthetic event families, with no overlap with training or the retained v6 difficult holdout. Screen 12/12 and medium 109/110: Wilson lower bound 95.0294%, meeting the 95% gate. The 308,494-byte CPU numeric checkpoint and independent vocabulary replay reproduce all 122 outputs. One delegated read-versus-write authority description was misclassified as stale context. The result qualifies only medium typed current-event cause classification, not recovery execution or retries. V6 difficult qualification remains intact. The lighter Qwen3.5 4B matched invocation screen failed (7/12 raw and guarded); no holdout or promotion.

[Archived synthetic evidence](../../benchmarks/evidence/2026-12-25-recovery-v7/) preserves checkpoints, disjoint cohorts, scores, hashes, and the independent replay. The expanded catalogue now includes 52 configurations across 41/90 cells.
