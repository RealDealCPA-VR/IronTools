# Decision Distiller — Build-out Plan

## Goal

Turn the recurring judgments a business already makes (approve this expense? which GL
account? hold this payment?) into **executable, auditable decision trees** with explicit
**confidence thresholds**: confident cases are decided automatically, uncertain ones are
routed to a human (`ESCALATE_TO_HUMAN`). The output is not a black box but if/else code,
plain-English rules, a flowchart and a policy document that a controller can sign off.

## Users

- Finance / operations teams automating approvals, coding and holds (AP, expenses, credit).
- Agent builders who need a deterministic, explainable policy instead of an LLM call for
  routine decisions, with a principled escalation path.
- Auditors who need to see *why* a decision was made and whether history was consistent.

## Scope

In scope: CSV/JSONL ingestion with type inference and date-derived features; CART from
scratch (gini/entropy, numeric thresholds, categorical subsets, class and sample weights,
missing values, cost-complexity pruning with CV); per-leaf confidence (Wilson lower bound,
Laplace smoothing) and escalation thresholds; evaluation (stratified k-fold, confusion
matrix, per-class P/R/F1, impurity and permutation importance); exports (standalone Python,
JSON, rules, mermaid, Markdown policy); rationale mining (log-odds with informative prior);
drift (PSI), inconsistency audit and policy-conflict detection; four synthetic business
datasets; CLI.

Out of scope: ensembles (random forests/boosting would destroy explainability), regression
targets, online learning.

## Architecture

```mermaid
flowchart LR
    D[(CSV / JSONL<br/>history)] --> DATA[data.py<br/>type inference · dates →<br/>dow / month-end · missing]
    DATA --> TREE[tree.py<br/>CART · gini/entropy ·<br/>numeric + subset splits ·<br/>cost-complexity pruning]
    TREE --> CONF[confidence.py<br/>Wilson LB · Laplace ·<br/>escalation · coverage curve]
    TREE --> EVAL[evaluate.py<br/>stratified CV · confusion ·<br/>P/R/F1 · importances]
    CONF --> MODEL[model.py<br/>DecisionModel JSON]
    MODEL --> EXP[export.py<br/>Python if/else · JSON · rules ·<br/>mermaid · policy.md]
    D --> RAT[rationale.py<br/>log-odds + prior → terms,<br/>missing-feature hints]
    MODEL --> DRIFT[drift.py · PSI]
    MODEL --> AUD[audit.py<br/>inconsistent history ·<br/>policy conflicts]
    CLI[cli.py] --> DATA & MODEL & EXP & RAT & DRIFT & AUD
```

### Modules

| Module | Responsibility |
|---|---|
| `data.py` | read CSV/JSONL, infer column types (numeric incl. currency/percent, boolean, date, categorical), derive date features, `Schema` that encodes raw records identically at train and predict time |
| `tree.py` | `Node`, `CART` learner, split search, missing-value routing, pruning sequence (weakest link), `prune(alpha)` |
| `confidence.py` | Wilson score interval, Laplace-smoothed probabilities, escalation policy, coverage-vs-accuracy curve, recommended threshold |
| `evaluate.py` | stratified k-fold, out-of-fold predictions, confusion matrix, per-class metrics, impurity and permutation importance, CV alpha selection |
| `model.py` | `DecisionModel` (schema + tree + threshold + metadata): train, predict, explain, save/load JSON |
| `export.py` | standalone Python module, JSON tree, rules, mermaid flowchart, Markdown policy document |
| `rationale.py` | tokenisation, weighted log-odds with informative Dirichlet prior, term suggestions |
| `drift.py` | PSI per feature (quantile bins for numerics, categories for categoricals) |
| `audit.py` | inconsistent identical cases, explicit-policy parsing, policy violations in history and rule conflicts in the tree |
| `datasets.py` | seeded synthetic business datasets with hidden policies, noise and rationales |
| `irontrace.py` | predictions as an IronTrace run (`decision` events) — added during build |
| `cli.py` | `train`, `predict`, `explain`, `evaluate`, `export`, `rules`, `drift`, `audit`, `threshold`, `mine`, `generate` |

## Data formats

- **Input**: CSV with header or JSONL; one row per historical decision. `--label` names the
  decision column; optional `--rationale`, `--weight`, `--id` columns; `--ignore` drops columns.
- **Model JSON**: `{"version", "label", "classes", "schema": [...], "tree": {...},
  "threshold", "params", "metrics", "trained_at"}`.
- **Policy file** (for `audit --policy`): one rule per line,
  `IF amount > 10000 AND vendor_status = new THEN require_approval`, or JSON
  `[{"if": {"amount": {">": 10000}}, "then": "require_approval"}]`.

## CLI surface

```
irontools-decision-distiller generate expense|gl_coding|credit_limit|payment_hold --rows N --out FILE
irontools-decision-distiller train DATA --label COL [--rationale COL] [--weight COL] [--criterion gini|entropy]
                                   [--max-depth N] [--min-leaf N] [--class-weight balanced] [--prune cv|none|ALPHA]
                                   [--target-accuracy 0.95] --out model.json
irontools-decision-distiller predict MODEL DATA [--threshold T] [--out FILE] [--trace RUN.jsonl] [--json]
irontools-decision-distiller explain MODEL --record '{"amount": 7200, ...}'
irontools-decision-distiller evaluate DATA --label COL [--folds K] [--json]
irontools-decision-distiller export MODEL --format python|json|rules|mermaid|policy [--out FILE]
irontools-decision-distiller rules MODEL
irontools-decision-distiller drift MODEL NEW_DATA [--json]
irontools-decision-distiller audit DATA --label COL [--policy FILE] [--model MODEL] [--json]
irontools-decision-distiller threshold MODEL [DATA] [--target-accuracy 0.95] [--apply] [--json]
irontools-decision-distiller mine DATA --label COL --rationale COL [--model MODEL] [--json]
```

## Phases

### Phase 1 — core model
- [x] CSV/JSONL loading, type inference (numeric incl. `$1,200`/`12%`, boolean, date, categorical), missing values
- [x] date-derived features (day of week, month, day, month-end, quarter-end, days to month end)
- [x] `Schema` encode/decode, serialisable

### Phase 2 — engines
- [x] CART: gini/entropy, numeric thresholds, categorical subset splits (optimal ordering for binary, exhaustive/greedy for multiclass), min samples split/leaf, max depth, class weights, sample weights, missing routing
- [x] cost-complexity pruning sequence and CV alpha selection (stratified k-fold)
- [x] confidence: Wilson lower bound, Laplace smoothing, ESCALATE_TO_HUMAN policy, coverage-accuracy curve, recommended threshold
- [x] evaluation: stratified CV, confusion matrix, per-class P/R/F1, impurity + permutation importance
- [x] exports: standalone Python (pure if/else incl. raw-value parsing), JSON, rules list, mermaid, Markdown policy
- [x] rationale mining (log-odds with informative prior) and missing-feature suggestions
- [x] drift (PSI per feature), inconsistency audit, policy parsing + violations + tree rule conflicts
- [x] four synthetic business datasets (expense approval, GL coding, credit limit, AP payment hold)

### Phase 3 — CLI and outputs
- [x] all CLI commands with `--json` where useful (plus `mine` and `predict --trace` IronTrace output)
- [x] model JSON save/load round trip

### Phase 4 — tests, examples, docs
- [x] unit tests for every module (incl. hand-computed gini/Wilson/PSI/log-odds values)
- [x] exported Python module is executed in tests and must agree with the model on every row
- [x] end-to-end CLI tests via `python -m decision_distiller`
- [x] examples: generated datasets, explicit policy file, walkthrough script
- [x] README

## Test strategy

- Learner recovers known hidden rules from synthetic data (e.g. `amount > 5000 AND
  vendor_status = new → require_approval`) with high accuracy.
- Math checked against hand-computed values: gini/entropy, Wilson bounds, PSI, log-odds.
- Pruning: the alpha sequence is increasing; alpha = 0 keeps the full tree; huge alpha
  leaves the root; CV picks a smaller tree on noisy data.
- Exported Python is imported in a subprocess-free way (`importlib`) and compared with
  `model.predict` on all rows, including missing values and unseen categories.

## Risks

| Risk | Mitigation |
|---|---|
| Overfitting tiny histories | min-leaf defaults, CV-pruned alpha, Wilson lower bound punishes small leaves |
| Unseen categories at prediction time | routed like missing values (to the child chosen for missing values during training: the purer side, ties to the heavier) and flagged in the explanation |
| Date formats vary | ISO dates/datetimes plus `MM/DD/YYYY` and `DD.MM.YYYY`; otherwise the column stays categorical |
| Exported code drifting from the model | the export is generated from the same tree and verified row-by-row in tests |

## Future work

- Surrogate splits for missing values (currently: missing rows go to the purer child).
- Cost-sensitive learning from an explicit misclassification cost matrix.
- Monotonic constraints (e.g. approval probability must not increase with amount).
