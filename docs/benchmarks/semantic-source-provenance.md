# Public semantic datasets: provenance and calibration planning

Research audit, 2026-12-28. These are candidate sources, not imported
holdouts or model results. No dataset was downloaded in this audit.
No public source below has been shown to satisfy all of our formal gate's
licence, five-way gold, independent-family, difficulty, and blind-review
requirements. Treat public examples as calibration/development unless
separately approved and rigorously revalidated.

## Bidirectional entailment

| Source and immutable reference | Human annotation and valid mapping | Restrictions and limitations |
| --- | --- | --- |
| SICK, Marelli et al., SemEval 2014, [paper](https://aclanthology.org/S14-2001/), [dataset deposit](https://doi.org/10.5281/zenodo.2787612), [pinned author-linked dataset card](https://huggingface.co/datasets/RobZamp/sick/blame/a6a9964aa2ab6dd42dee28439dee053dcb80e769/README.md) | Approximately 10,000 sentence pairs derived from 1,500 original caption pairs. Five human annotations per ordered direction. Where the independent AB/BA records are both available, E/E = equivalent; E/N = forward-only; N/E = reverse-only; C/C = contradiction; N/N = neither. E = entailment, N = neutral, C = contradiction. Exclude inconsistent/missing direction combinations from candidate gold, not from already frozen run denominators. | Card identifies CC BY-NC-SA 3.0. Research/calibration only where the noncommercial terms apply; seek permission before commercial use. Group by connected original captions/media and derived variants, not row ID or random split. Independent source-family count, difficulty and class balance are not established. |
| GLUE [official diagnostic collection](https://gluebenchmark.com/diagnostics/) | Expert-specified diagnostic, both directions annotated independently. 1,104 ordered rows = 552 unordered pairs before source-family grouping. Where the paired gold is available, the same conservative two-direction mapping applies. | Below the easy 563-family horizon even assuming each pair were independent; designed as a diagnostic rather than general production benchmark. Original diagnostic data licence was not established in this audit: do not import or redistribute until clarified. |
| Gold, Kovatchev and Zesch, 2019, [paper](https://aclanthology.org/W19-4004/), [authors' repository, pinned revision](https://github.com/MeDarina/meaning_relations_interaction/tree/6668175551e01633a27c8b6602b8df6a821e894f) | Human directional entailment and contradiction ratings, independently collected, 10 annotators per relation. Useful for testing distinctions between loose paraphrase and logical equivalence. Reconcile independently labelled forward/back/contradiction; unresolved disagreement is not gold. | 520 pairs derive from only 13 seed statements, so at most 13 independent seed families. Repository expressly permits free academic/industrial use with citation; retain attribution and check exact downloaded file terms. Calibration only, not 520 independent examples. |

One-way neutral does not distinguish reverse entailment from neither.
A loose human paraphrase label is not necessarily bidirectional entailment.
No mapping can fill a missing independent direction by prediction, synthetic
reverse labels or a candidate model's own judgement.

## Lexical relation and paraphrase

| Source and immutable reference | What is genuinely supported | Rights / exclusions |
| --- | --- | --- |
| SWORDS v1.1, Lee et al., 2021 [paper](https://aclanthology.org/2021.naacl-main.345/), [pinned official repository](https://github.com/p-lambda/swords/tree/04ca75370d0ce098a7f4db68240fc8e79a4f7b3b) | Human acceptability annotations of lexical substitutes in context; context, target and substitute have stable SHA-1 IDs. Excellent contextual substitute-ranking/calibration candidate. | CC BY 3.0 US. Acceptability is not five-way sentence relation; rejected substitute is not necessarily contradiction. Group by source context/document and overlapping lemma/sense; inflect replacements and independently review full sentence directions for any proposed closed gold. |
| Glockner, Shwartz and Goldberg, Breaking NLI, [pinned authors' repository](https://github.com/BIU-NLP/Breaking_NLI/tree/8a7658c1ce6b732f4e8af3b06560f1a13b8b18b0) | 8,193 human-annotated, lexical-replacement ordered pairs derived from SNLI, three annotators. Useful lexical stress cases. E=982, N=47, C=7,164. | CC BY-SA 4.0. One-way three-class gold, no independent reverse direction, extremely imbalanced. Shared source/template and lexical relation families must be grouped; inherited SNLI exposure and licence obligations apply. |
| SNLI v1.0, [official dataset](https://nlp.stanford.edu/projects/snli/) | Around 570,000 human-written ordered NLI pairs; useful three-class directional controls. | CC BY-SA 4.0. Not five-way, no independent reverse gold, multiple hypotheses per caption. Group original caption/image, account for overlap with derivative datasets and model training exposure. |
| Webis-CPC-11, Burrows et al., [paper](https://downloads.webis.de/publications/papers/burrows_2013b.pdf), [versioned data deposit](https://doi.org/10.5281/zenodo.3251771), deposited archive MD5 c772ea22769389d78aebe525b85c2359 | 4,067 accepted and 3,792 rejected human rewrites of Gutenberg excerpts. Natural human-written passages are useful for reviewer calibration and reference variety. | CC BY 4.0. Rejections include copies, length, spam and other quality defects, not just semantic change; some partial manual review. Separate formal equivalence/fluency labels not established, nor three distinct approved rewrites/source. Group by book/passage; original-output human review still required. Recompute SHA-256 on any authorised future exact import. |
| PAWS-Wiki, Zhang et al., [pinned official repository](https://github.com/google-research-datasets/paws/tree/02b29f3af1143620d1b7f352247e65c0bdd2ec18) | Human-annotated binary paraphrase judgements on generated word swaps/backtranslations; useful adversarial calibration for high lexical overlap and argument-order changes. | PAWS-Wiki licence says freely usable for any purpose; keep dataset attribution and terms. PAWS-QQP is separately redistribution-restricted: do not conflate. Binary non-paraphrase does not distinguish directional entailment, contradiction and neither; generated variants are dependent and cannot be natural independent gold. |

## Import planning checklist (operator-reviewed)

1. Select only the source/task relation with documented valid rights, exact
   licensed file, authorship, version, stable link and attribution; approve
   intended research or commercial use. Capture immutable revision, archive
   and member SHA-256, file-specific licence and original source IDs. Do not
   substitute GitHub main or an evolving Dataset Hub alias.
2. Make a provenance ledger of source captions/media, passages, seeds,
   normalized text and connected families across *all* train, development,
   calibration, inspected holdout and derived material. Join groups across
   sources sharing originals (e.g. SNLI and Breaking NLI). Count independent
   groups, not directional rows, variants or repeated attempts. Document
   known and unknown model pretraining/fine-tuning exposure: public test
   splits are not proof of unseen data. For unknown exposure use diagnostics
   or a fresh independently human-authored and validated unseen holdout.
3. Map labels only where both directions and their agreement support exact
   relation gold. Have distinct human author/gold reviewer independently
   verify naturalness, direction, class, ambiguity, difficulty, sources and
   licence; reserve an explicit unresolved category before freeze. For
   generation controls validate equivalence *and* fluency independently;
   preserve meaningful counterexamples. Freeze and attest the exclusion
   ledger; do not recycle pilot material or calibration into qualification.
4. Follow [formal-semantic-qualification.md](formal-semantic-qualification.md)
   and its operator criteria template: pre-freeze the exact workload/tier/
   unit and model configuration, 563/110/53 natural independent groups for
   easy/medium/difficult, 99%/95%/90% Wilson lower bounds, closed-class
   minimum balance and per-class gates. Neither a public benchmark score nor
   a human corpus licence alone can produce a formal quality receipt.
5. Review actual generated model responses with two independently calibrated,
   blinded humans. Reference matches and edit distance do not establish
   meaning, fluency or diversity. For diversity/repeated generation, use
   exactly three attempts per independent source, at least two distinct
   accepted non-copy rewrites and mean normalized token edit distance at
   least 0.20, alongside the independent semantic gate. Public human
   rewrites can reduce calibration burden, not substitute for ratings of
   actual candidate outputs.
6. Keep any eventual import and adjudication evidence separate from advisory
   benchmarks, preserve rejections and report unresolved exposure, family
   count and licence limitations. An independently verified formal receipt
   still does not grant model deployment, routing or tool permissions.

Practical priority: SWORDS/Breaking NLI for lexical calibration, Gold/paired
SICK for directional terminology (subject to rights), Webis-CPC-11/PAWS-Wiki
for paraphrase reviewer calibration. For production holdouts choose fresh
independent validated material; reuse public human labels only where the
formal meaning, source independence, applicability and provenance are
actually supported. No automatic importer or qualification is enabled.
