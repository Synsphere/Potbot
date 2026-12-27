# Qwen3.5 9B CPU debugging infrastructure timeout, run 492

Matched original twelve development cases; explicit CPU-only secondary port 11457. First request exceeded 180-second client read deadline. The worker exited; all three model endpoints were idle when checked later. There is one verified dispatch, zero terminal model results, and eleven never dispatched cases. This is infrastructure uncertainty, not an accuracy failure; no result fabricated, no replay or retry authorized, no qualification. The 110 original holdout cases were not dispatched in this run.
