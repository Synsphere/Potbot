# Native cache resource diagnosis (negative/diagnostic evidence)

The exact b12977 native Qwen9B complex-recognition formal trial stopped with
28 valid matched cases, one uncertain terminal and 24 never dispatched. Both
independent reviewers graded 26/28 correct; the two material quantity mistakes
already independently prevented a formal pass. No replay or positive grant.
Despite every request specifying `cache_prompt: false`, the native log showed
an enabled 8192 MiB global cache, 26 stored prompts occupying 4149.938 MiB and
60 context checkpoint creations. The resident RAM guard correctly stopped the
trial, and the owner unloaded.

Two distinct Gemma E4B development profiles then explicitly disabled all
three server cache controls. Both native startup logs positively reported
cache and checkpoints disabled; no cache/checkpoint creations were observed,
and available RAM remained stable across 12 and 24 responses. These are not
controlled paired comparisons with the Qwen run. The 12-case diagnostic had
literal prompt-string inequality solely from an observed native BOS prefix;
the fresh 24-case profile explicitly verified the correct BOS token vector.
Independent semantic reviewers disagreed, and neither development gate passes.
No qualification, model promotion or guard relaxation follows.

[index.json](index.json) preserves aggregate scores, reviewer disagreements,
and commitments to the privately retained immutable native archives. It does
not contain model responses, reference labels, private paths, or signer keys.
