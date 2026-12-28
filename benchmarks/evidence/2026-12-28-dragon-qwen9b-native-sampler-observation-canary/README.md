# Native sampler observation canary, no formal equivalence

Actual native verbose terminal observation and complete effective chain captured, but parser format differed (deepseek vs expected none), so stopped before explicit B canary. Four numeric comparison differences are only JSON integer-vs-float representation with identical binary32 values; no correction or reissue. One matched response and seven undispatched, no ambiguous request, no qualification or production authority.

{
  "matched": 1,
  "unmatched": 0,
  "untouched": [
    {
      "case_id": "96fc39efd70eebfabbc45df4bfc37e9ee9201957e73028ffd34b39ecf9e963d3",
      "arm": "B",
      "request_sha256": "0e7d5c6327a6b452110f59ba30f30dbff6477b62171fde86c22b77dc760712ae"
    },
    {
      "case_id": "077cc360cdb01f45f12979c549f32c6e2ab17954201c06e777d3b95ea95e4bb4",
      "arm": "B",
      "request_sha256": "a3aab7f8d906d04cbbd9eda818a04a8290c7cc1bd7e049df137dd4c00eee6c8e"
    },
    {
      "case_id": "077cc360cdb01f45f12979c549f32c6e2ab17954201c06e777d3b95ea95e4bb4",
      "arm": "A",
      "request_sha256": "570cc038292d5038a5197b6f76b5d18c2c54ea4c26daf1cdc91e5109968d949a"
    },
    {
      "case_id": "9c5a51b0e08ea4e1ba864f201088c0ff15d51086829809a3c9126fd9a2b1c302",
      "arm": "A",
      "request_sha256": "ebcec2c8f466d896c575a234dd63b45c92f5d5244da0b1e09ebcf8cd74d71987"
    },
    {
      "case_id": "9c5a51b0e08ea4e1ba864f201088c0ff15d51086829809a3c9126fd9a2b1c302",
      "arm": "B",
      "request_sha256": "40e8c0e27e58788d3f2b865aa6fac5512cf83612e2a2e3a86682ac9bd33db26d"
    },
    {
      "case_id": "26b95bc629b2f18c5eee5bf1baeaf8bfd637d6d06ea3689bb4f60532659ab343",
      "arm": "B",
      "request_sha256": "5a1f27e184c56c751c55f773b3f674f64c2a0a6fc7959dbd809f359cbee61504"
    },
    {
      "case_id": "26b95bc629b2f18c5eee5bf1baeaf8bfd637d6d06ea3689bb4f60532659ab343",
      "arm": "A",
      "request_sha256": "86e074ebcdd15c2f2b3aee08a6ef06faee2958ee6faf2a9b6d033386b2cb7879"
    }
  ],
  "actual_settings_complete": true,
  "native_chain_exact": true,
  "actual_chain": "logits -> ?penalties -> ?dry -> ?top-n-sigma -> top-k -> ?typical -> top-p -> min-p -> ?xtc -> temp-ext -> greedy",
  "numeric_type_only_differences": {
    "frequency_penalty": {
      "actual": 0.0,
      "expected": 0
    },
    "presence_penalty": {
      "actual": 0.0,
      "expected": 0
    },
    "repeat_penalty": {
      "actual": 1.0,
      "expected": 1
    },
    "temperature": {
      "actual": 0.0,
      "expected": 0
    }
  },
  "actual_nonmatching_settings": {
    "reasoning_format": {
      "actual": "deepseek",
      "expected": "none"
    }
  },
  "terminal_finish": "stop",
  "port11457_not_connected": true,
  "advisory_only": true,
  "qualified": false,
  "actual_B_dispatch": 0,
  "formal_holdout_dispatch": 0,
  "source_observation": "native verbose=true both arms prospective, A only actual request; no authority or independent owner signing"
}

Archive SHA256 5ce07b4ec603f8f7bff4c8c9d4a074210be6f10f7c5d8675451244c9bef29008
