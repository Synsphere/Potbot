# Qwen9B closed-answer critic paired development contrast

Exact 12 independently authored public synthetic finite-answer cases; 2 stateless frozen arms. Unchanged official compiler A versus closed-answer addendum B. Normal GPU guard ended the run at 21 matched of 24, 3 not dispatched, no ambiguity, no qualification, no formal holdout.

{
  "matched": 21,
  "unmatched": 0,
  "never_dispatched": [
    {
      "case_id": "f2461d81bfc1f025878b873c7db18efc054f8881657d40c7ce56c15a28653b43",
      "arm": "B"
    },
    {
      "case_id": "ccef55aeb0471df771d194767096acec85ad8efa3732b32160be87ccdbf4ac2c",
      "arm": "B"
    },
    {
      "case_id": "ccef55aeb0471df771d194767096acec85ad8efa3732b32160be87ccdbf4ac2c",
      "arm": "A"
    }
  ],
  "all_arms": {
    "A": {
      "n": 11,
      "contract": 8,
      "grounded": 4,
      "length": 3,
      "false_keeps": 4,
      "false_prunes": 0,
      "median_ms": 47359
    },
    "B": {
      "n": 10,
      "contract": 10,
      "grounded": 5,
      "length": 0,
      "false_keeps": 6,
      "false_prunes": 3,
      "median_ms": 43429.5
    }
  },
  "paired_n": 10,
  "paired_arms": {
    "A": {
      "n": 10,
      "contract": 7,
      "grounded": 3,
      "length": 3,
      "false_keeps": 4,
      "false_prunes": 0,
      "median_ms": 49812.5
    },
    "B": {
      "n": 10,
      "contract": 10,
      "grounded": 5,
      "length": 0,
      "false_keeps": 6,
      "false_prunes": 3,
      "median_ms": 43429.5
    }
  },
  "paired_transitions": {
    "wrong_to_correct": 2,
    "correct_to_correct": 3,
    "wrong_to_wrong": 5
  },
  "paired_by_kind": {
    "counts": {
      "A": {
        "n": 6,
        "contract": 3,
        "grounded": 2,
        "length": 3,
        "false_keeps": 1,
        "false_prunes": 0,
        "median_ms": 62453.0
      },
      "B": {
        "n": 6,
        "contract": 6,
        "grounded": 3,
        "length": 0,
        "false_keeps": 4,
        "false_prunes": 1,
        "median_ms": 45273.5
      }
    },
    "minimum_cost": {
      "A": {
        "n": 4,
        "contract": 4,
        "grounded": 1,
        "length": 0,
        "false_keeps": 3,
        "false_prunes": 0,
        "median_ms": 46039.0
      },
      "B": {
        "n": 4,
        "contract": 4,
        "grounded": 2,
        "length": 0,
        "false_keeps": 2,
        "false_prunes": 2,
        "median_ms": 42273.5
      }
    }
  },
  "unpaired": [
    {
      "case_id": "f2461d81bfc1f025878b873c7db18efc054f8881657d40c7ce56c15a28653b43",
      "arm": "A",
      "kind": "minimum_cost",
      "contract_passed": true,
      "grounded_passed": true,
      "finish": "stop",
      "false_keeps": [],
      "false_prunes": [],
      "keep": [
        "hypothesis-1"
      ],
      "expected_keep": [
        "hypothesis-1"
      ],
      "elapsed_ms": 35046
    }
  ],
  "port11457_closed": true,
  "advisory_only": true,
  "qualified": false
}

Archive SHA256: f1e7a516470417658caafc49acfb6f9e10395fbba1773b1b69ff661fb963eba6
