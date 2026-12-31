# R0: retrieval alone (present-docs pd1.0, local, no model calls)

Embedder: nomic-embed-text (0a109f422b47, 768 dims). Top 6 after fusion, at most 3 a file; abstention floor 0.55 (not yet tuned).

The held-out set is 4 packages (dev 4); 95% intervals are a bootstrap over packages (10,000 resamples, seed 2026), wide at this size, and describe this generator, not real exports.

**G-R0** fused recall@6, held-out answerable questions: **98% [92%, 100%]**, bar >= 90%: **PASS**.

## dev (4 packages)

| Method | recall@6 [95% interval] | MRR |
|---|---|---|
| keyword | 70% [55%, 85%] | 0.56 |
| vector | 90% [90%, 90%] | 0.61 |
| fused | 90% [90%, 90%] | 0.60 |

| Kind | fused recall@6 [95% interval] | keyword | vector |
|---|---|---|---|
| table_figure | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| prose_figure | 100% [100%, 100%] | 75% [25%, 100%] | 100% [100%, 100%] |
| two_places | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| paraphrase | 100% [100%, 100%] | 25% [0%, 75%] | 100% [100%, 100%] |
| exact_code | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| why | 100% [100%, 100%] | 50% [0%, 100%] | 100% [100%, 100%] |
| caveat | 0% [0%, 0%] | 0% [0%, 0%] | 0% [0%, 0%] |
| definition | 100% [100%, 100%] | 50% [0%, 100%] | 100% [100%, 100%] |
| false_premise | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| conflict | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |

Abstention gate (code, before any model): fires on questions 9-10 12% [0%, 38%]; fires wrongly on the rest 0% [0%, 0%].

Best similarity (dev): answerable min 0.629, median 0.759; questions 9-10 max 0.761, median 0.723. The floor is tuned here and frozen before any measured run.

## heldout (4 packages)

| Method | recall@6 [95% interval] | MRR |
|---|---|---|
| keyword | 90% [82%, 98%] | 0.75 |
| vector | 92% [90%, 98%] | 0.64 |
| fused | 98% [92%, 100%] | 0.73 |

| Kind | fused recall@6 [95% interval] | keyword | vector |
|---|---|---|---|
| table_figure | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| prose_figure | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| two_places | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| paraphrase | 100% [100%, 100%] | 25% [0%, 75%] | 100% [100%, 100%] |
| exact_code | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| why | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| caveat | 75% [25%, 100%] | 100% [100%, 100%] | 25% [0%, 75%] |
| definition | 100% [100%, 100%] | 75% [25%, 100%] | 100% [100%, 100%] |
| false_premise | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |
| conflict | 100% [100%, 100%] | 100% [100%, 100%] | 100% [100%, 100%] |

Abstention gate (code, before any model): fires on questions 9-10 25% [0%, 50%]; fires wrongly on the rest 0% [0%, 0%].

