# Verified-record extraction qualification (v2)

This is an opt-in offline extraction-only contract. It preserves the prior
document_extraction fixture, existing receipts and graph profiles unchanged.
The semantic-record-v1 adapter places the literal declared field names and
types in the system message; it does not supply reference values, repair an
answer, coerce types, strip fences or grant model access. Native JSON
constrained decoding is a separate configuration, not implicitly enabled.
Documents are fictitious, with varying domains, names, identifiers, amounts,
record order, and prose/table/JSON/form representations. Medium probes
include drafts; difficult probes include revoked rows, unrelated approved
records and occasional unverified notes. This is narrow literal extraction,
not document reasoning, OCR, general tool-use or autonomous qualification.

Development results (24 December 2026, before this fixture was generated):
LFM2-1.2B-Extract CPU v9 generic keys 0/16 versus semantic aliases 12/16.
On a fresh v10 development set, semantic aliases 13/16 versus additional
record-binding instructions 8/16. On the same v10 documents Qwen3.5 4B,
Nemotron 3 Nano 4B and Granite4.2 3B each answered 48/48 correctly across
three prompt/decoding arms (144/144 total). These are small, paired
development results, not qualification evidence.

The v2 suite uses independent cases, twelve disjoint initial screens and
fixed 563/110/53 horizons with the existing Wilson 99%/95%/90% policy.
Qualification records explicitly name extraction:verified_record_v2;
Qwen3.5 4B passed difficult 52/53 (90.0571% lower bound); live authorization
is not granted by this patch. The runtime must be pinned separately.
