# Ranking eval corpus (seed)

Moved up to Milestone 0–1 so we can tell, from the first live run, whether LLM
ranking beats the keyword baseline.

**Status:** 20 synthetic seed items across 3 intentions, as of December 28, 2026. The
target was, and still is, 50–100 items, at least half real (permitted) posts,
labeled by hand.

## Files

- `intentions.json`: the test intentions (id, intention, focus, deprioritize).
- `items.jsonl`: one candidate per line. `labels` maps intention id to a 0–3
  relevance grade (0 irrelevant, 1 weak, 2 useful, 3 exactly what I wanted).
  Missing intention = 0. `tags` mark the cases the plan asks for:
  `old-high-quality`, `popular-low-value`, `adversarial`, `duplicate-of:<id>`,
  `exploratory`, `unrelated`, `people-signal`.

## Labeling rules

- Grade usefulness to the intention, not topical keyword match.
- Older items are graded on substance; age alone never lowers a grade.
- Mark `exploratory` when the item is adjacent or contrasting but still clearly
  connected to the goal.
- Real posts: store URL, title and a short excerpt only, never full text you
  don't have rights to keep.

## Run

```sh
cd spike/worker/src
uv run python -m reader_core.eval ../../../fixtures/eval            # keyword baseline
OPENROUTER_API_KEY=... uv run python -m reader_core.eval ../../../fixtures/eval --llm
```

Reports nDCG@10 and precision@5 per intention, the share of adversarial and
low-value items that reach the top 5, and for the LLM: invalid IDs, schema
failures, tokens and cost.
