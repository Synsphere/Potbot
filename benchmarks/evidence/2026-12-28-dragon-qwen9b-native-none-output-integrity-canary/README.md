# Distinct explicit-native reasoning-format none canary

One fresh authored B-only request, exact native per-request settings and sampler chain match, including explicit parser none. Strict raw/chat equality fails: chat message carries empty thought markers, actual verbose native content omits them. No nonempty hidden deliberation observed. No stripping or correction, no equivalence or authority claim. Original run596 remains unchanged.

{
  "matched": 1,
  "unmatched": 0,
  "untouched": 0,
  "actual_settings_complete": true,
  "all_exact_settings_match": true,
  "exact_fields_count": 42,
  "reasoning_format_actual": "none",
  "native_chain_exact": true,
  "actual_chain": "logits -> ?penalties -> ?dry -> ?top-n-sigma -> top-k -> ?typical -> top-p -> min-p -> ?xtc -> temp-ext -> greedy",
  "raw_native_content_equality": false,
  "explicit_empty_thought_marker_prefix": true,
  "nonempty_thought_text_observed": false,
  "raw_native_content_sha256": "7f4e8b9c8dca4fa7cb5b49e4081ae3647a6b1c0629919d94711bee8733b52a16",
  "chat_message_content_sha256": "61e25b776e74b6df93c84d05a69f2f0c6186af525dc2a9d91229c97441b86132",
  "terminal_finish": "stop",
  "port11457_not_connected": true,
  "advisory_only": true,
  "qualified": false,
  "formal_holdout_dispatch": 0,
  "source_observation": "new distinct B-only profile, no prior A/B replay, diagnostic only"
}

Archive SHA256 21dac3af09bf9cb1d41264f3f5096e8d8b63776ce5cfbb56dff69dac51b4eb35
