# Decision Distiller

> Turn the judgments your team makes every day — approve this expense? which GL account? hold this payment? — into an executable, auditable decision tree that knows when it is unsure and hands those cases to a human.

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-87%20passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Recurring business decisions are usually made by people following a policy that is half
written down and half folklore. The history of those decisions is the most accurate
description of the real policy — but it lives in a CSV export. Decision Distiller learns it
back out of that history and gives you something a controller can sign off and an agent can
execute:

- **Learner** — CART decision trees written from scratch: gini or entropy, numeric
  threshold splits, categorical *subset* splits (`category in {meals, travel}`), sample and
  class weights, missing-value routing, **cost-complexity pruning with cross-validated alpha**
  (1-SE rule) so the tree is as small as the evidence justifies.
- **Confidence, not just a label** — every leaf reports the **Wilson score lower bound** of
  its decision's share (a 3-for-3 leaf is not trusted like a 300-for-310 leaf) and
  Laplace-smoothed probabilities. Below the **confidence threshold** the answer is
  `ESCALATE_TO_HUMAN`. The threshold comes from a **coverage-vs-accuracy curve** on
  out-of-fold predictions: "automate 90% of cases at 92.5% accuracy".
- **Data handling** — CSV/JSONL, automatic type inference (numbers like `$1,200.50`, `12%`,
  `(500)`; booleans like yes/no; dates → day-of-week, month, month-end, quarter-end, days to
  month end), missing values, unseen categories.
- **Evaluation** — stratified k-fold CV, confusion matrix, per-class precision/recall/F1,
  impurity and permutation importance.
- **Exports** — a **standalone Python module** (pure if/else, stdlib only, verified to agree
  with the model on every row), JSON tree, a rule list
  (`IF amount > 2532 AND employee_level = staff THEN require_approval  [conf 0.76, n=66]`),
  a **mermaid flowchart** and a **Markdown policy document**.
- **Rationale mining** — weighted log-odds with an informative Dirichlet prior
  ("Fightin' Words") over free-text rationales finds the words characteristic of each
  decision, and flags those whose cases the tree keeps getting wrong: *"rationales mentioning
  'duplicate' are characteristic of reject but the tree gets 38 of 38 wrong — add a column"*.
- **Audits** — identical cases decided differently, explicit written policy vs. what history
  and the learned tree actually do, overlapping written rules that contradict each other.
- **Drift** — Population Stability Index per feature and for the predicted decision mix.
- **Four realistic synthetic datasets** (seeded) — expense approvals, vendor-invoice GL coding,
  credit-limit decisions, AP payment holds — each with hidden rules, label noise, a factor
  that is *not* a column, and rationales.

## Architecture

```mermaid
flowchart LR
    D[(CSV / JSONL<br/>history)] --> DATA[data.py + _runtime.py<br/>type inference · dates →<br/>dow / month-end · missing]
    DATA --> TREE[tree.py<br/>CART · gini/entropy ·<br/>numeric + subset splits ·<br/>cost-complexity pruning]
    TREE --> EVAL[evaluate.py<br/>stratified CV · alpha selection ·<br/>confusion · importances]
    TREE --> CONF[confidence.py<br/>Wilson LB · Laplace ·<br/>escalation · coverage curve]
    EVAL & CONF --> MODEL[model.py<br/>DecisionModel JSON<br/>predict · explain]
    MODEL --> EXP[export.py<br/>Python if/else · JSON · rules ·<br/>mermaid · policy.md]
    MODEL --> TRACE[irontrace.py<br/>decision events]
    D --> RAT[rationale.py<br/>log-odds + prior →<br/>missing-feature hints]
    MODEL --> DRIFT[drift.py · PSI]
    MODEL --> AUD[audit.py<br/>inconsistent history ·<br/>policy conflicts]
```

| Module | Responsibility |
|---|---|
| `data.py` | read/write CSV, JSONL, JSON; infer column kinds; `Schema` that encodes raw records identically at train and predict time |
| `_runtime.py` | dependency-free value parsing, embedded verbatim into exported Python so it behaves exactly like the model |
| `tree.py` | `CART`, `Node`, split search, missing routing, weakest-link pruning path, `prune(alpha)`, impurity importance |
| `confidence.py` | Wilson interval, Laplace smoothing, escalation, coverage curve, recommended threshold |
| `evaluate.py` | stratified k-fold, `select_alpha`, `cross_validate`, confusion matrix, per-class report, permutation importance |
| `model.py` | `DecisionModel.train / predict / explain / save / load` |
| `export.py` | `to_python`, `to_json`, `to_rules_text`, `to_mermaid`, `to_policy_markdown`, `extract_rules` |
| `rationale.py` | tokeniser, `log_odds`, `mine` (suggested missing features) |
| `audit.py` | `find_inconsistencies`, explicit policy parser, `check_policy` |
| `drift.py` | PSI profiles and reports |
| `datasets.py` | the four synthetic business datasets |
| `irontrace.py` | predictions as an IronTrace run |
| `cli.py` | the command line |

## Quickstart

No installation needed (stdlib only). From the repository root:

```bash
cd tools/decision-distiller/src

# 1. Learn the expense policy from 1,200 past decisions; pick the threshold for 92.5% automated accuracy
python -m decision_distiller train ../examples/expense_history.csv --label decision \
    --rationale rationale --id report_id --target-accuracy 0.925 --out ../runs/expense.json

# 2. Read it as rules, and decide/explain a new claim
python -m decision_distiller rules ../runs/expense.json
python -m decision_distiller explain ../runs/expense.json --record \
    '{"employee_level": "staff", "category": "travel", "amount": "$3,100", "has_receipt": "yes", "days_since_trip": 4, "vendor_status": "approved", "submitted": "2026-03-30"}'

# 3. Decide next month's claims (CSV out + an IronTrace run for the Flight Recorder)
python -m decision_distiller predict ../runs/expense.json ../examples/expense_new.csv \
    --out ../runs/decided.csv --trace ../runs/decided.irontrace.jsonl

# 4. Ship it: standalone Python, policy document, flowchart
python -m decision_distiller export ../runs/expense.json --format python --out ../runs/expense_policy.py
python -m decision_distiller export ../runs/expense.json --format policy --out ../runs/expense_policy.md
python -m decision_distiller export ../runs/expense.json --format mermaid --out ../runs/expense.mmd
echo '{"employee_level": "vp", "category": "meals", "amount": 80, "has_receipt": "yes", "days_since_trip": 2}' \
    | python -I ../runs/expense_policy.py

# 5. Audit history and the written policy; check drift; mine rationales
python -m decision_distiller audit ../examples/expense_history.csv --label decision --rationale rationale \
    --id report_id --policy ../examples/expense_policy.txt --model ../runs/expense.json --top 3
python -m decision_distiller drift ../runs/expense.json ../examples/expense_new.csv
python -m decision_distiller mine ../examples/expense_history.csv --label decision --rationale rationale \
    --id report_id --model ../runs/expense.json
python -m decision_distiller threshold ../runs/expense.json --target-accuracy 0.925

# Other datasets
python -m decision_distiller train ../examples/payment_holds.jsonl --label decision --rationale rationale \
    --id invoice_id --class-weight balanced --out ../runs/holds.json
python -m decision_distiller evaluate ../examples/gl_coding.csv --label gl_account --id invoice_id
python -m decision_distiller generate credit_limit --rows 2000 --seed 7 --out ../runs/credit.csv
```

Output of step 1 and 2 (abridged):

```
trained on 1200 rows, 3 decisions: approve (826), reject (192), require_approval (182)
tree: 8 rules, depth 4 (pruned from 43 leaves, alpha=0.006031)
cross-validated accuracy: 0.920 (5 folds)
threshold 0.774: automates 90.2% of cases at 92.5% accuracy; the rest -> ESCALATE_TO_HUMAN
top features: has_receipt 31%, employee_level 31%, amount 17%, category 13%, days_since_trip 8%
rationales point at factors the features do not capture:
  - 'duplicate' -> reject (38 cases, 100% mispredicted)

IF has_receipt = false AND amount > 72.69 THEN reject  [conf 0.90, n=115]
IF has_receipt = true AND category = entertainment AND employee_level = staff THEN require_approval  [conf 0.87, n=106]
IF has_receipt = true AND category in {equipment, meals, software, training, travel} AND amount > 2532 AND employee_level = staff THEN require_approval  [conf 0.76, n=66]
...

Decision: ESCALATE_TO_HUMAN
  (tree suggests require_approval, but confidence 0.761 < threshold 0.774)
Confidence: 0.761 (Wilson 95% lower bound; leaf saw reject=9, require_approval=57, n=66)
Because:
  - has_receipt = true
  - category in {equipment, meals, software, training, travel}
  - amount > 2532
  - employee_level = staff
```

The audit catches the deliberately wrong line in `expense_policy.txt`:

```
findings:
  [error] manager-entertainment: history agrees in only 5% of 43 matching cases; most often decided 'approve' instead
```

…and the 35 pairs of *identical* claims that were decided differently turn out to be the
duplicate submissions the rationale miner points at — a reason the columns cannot see.

The `examples/` folder holds the data (`make_examples.py` regenerates it), the written policy
`expense_policy.txt`, and `walkthrough.py`, which runs the whole flow through the Python API.

## CLI reference

All commands: `python -m decision_distiller <command>` or `irontools-decision-distiller <command>`
(after `pip install -e tools/decision-distiller`). Data commands accept `--json`.

| Command | What it does | Key options |
|---|---|---|
| `generate DATASET --out FILE` | write a synthetic dataset (`expense`, `gl_coding`, `credit_limit`, `payment_hold`) | `--rows`, `--seed`, `--noise` |
| `train DATA --label COL` | learn, prune, cross-validate, pick the threshold, save model JSON | `--rationale`, `--weight`, `--id`, `--ignore`, `--criterion gini\|entropy`, `--max-depth 8`, `--min-split 10`, `--min-leaf 5`, `--class-weight balanced\|JSON`, `--prune cv\|none\|ALPHA`, `--folds 5`, `--target-accuracy 0.95`, `--threshold`, `--confidence-level 0.95`, `--out` |
| `predict MODEL DATA` | decide every record; prints a summary (and accuracy if the label column is present) | `--threshold`, `--out FILE`, `--trace FILE` (IronTrace) |
| `explain MODEL` | decision, confidence, path, notes for missing/unseen values | `--record JSON` or `--data FILE [--row N] [--limit N]`, `--threshold` |
| `evaluate DATA --label COL` | stratified CV report without saving a model | same tree options as `train` |
| `export MODEL --format F` | `python`, `json`, `rules`, `mermaid`, `policy` | `--out` |
| `rules MODEL` | IF/THEN rules with confidence and support | `--decision` |
| `drift MODEL DATA` | PSI per feature and for the predicted decision mix | `--fail-on-drift` (exit 2) |
| `audit DATA --label COL` | identical cases decided differently; explicit policy vs history/model | `--policy FILE`, `--model MODEL`, `--features ...`, `--bin-numeric N`, `--top` |
| `threshold MODEL [DATA]` | coverage-vs-accuracy curve (stored CV curve or labelled data) and recommendation | `--target-accuracy`, `--apply` (exit 1 if unreachable) |
| `mine DATA --label COL --rationale COL` | characteristic terms per decision and missing-feature suggestions | `--model`, `--no-tree`, `--top`, `--min-count` |

**Explicit policy files** (for `audit --policy`) are lines like
`name: IF amount > 5000 AND vendor_status = new THEN require_approval` with operators
`= != > >= < <= in not_in` (`category in {meals, travel}`), or JSON
`[{"if": {"amount": {">": 5000}, "vendor_status": "new"}, "then": "require_approval"}]`.
Conditions refer to features, including derived date features such as `submitted.month_end`.

## Python API

```python
from pathlib import Path
from decision_distiller import DecisionModel, TreeParams, load_dataset, to_python, to_rules_text

ds = load_dataset("examples/expense_history.csv", "decision", rationale="rationale", id_col="report_id")
model = DecisionModel.train(ds, TreeParams(max_depth=8, min_samples_leaf=5), target_accuracy=0.925)
print(model.metrics["cv"]["accuracy"], model.threshold)
print(to_rules_text(model))

p = model.predict({"employee_level": "staff", "category": "meals", "amount": "$42", "has_receipt": "yes"})
print(p.decision, p.confidence, p.path)       # 'approve' 0.90 ['has_receipt = true', ...]
model.save("expense.model.json")
Path("expense_policy.py").write_text(to_python(model), encoding="utf-8")   # decide(record) -> dict, no dependencies
```

Lower-level pieces are importable too: `CART`, `prune`, `pruning_path`, `cross_validate`,
`select_alpha`, `wilson_lower`, `coverage_curve`, `recommend_threshold`, `mine`, `log_odds`,
`find_inconsistencies`, `check_policy`, `drift_report`, `irontrace_events`. See
`examples/walkthrough.py`.

## Interop with other IronTools

- **Agent Flight Recorder / IronTrace** — `predict --trace` writes an IronTrace run: one
  `decision` event per record with `thought` (the rule path, confidence and threshold),
  `options` (all decisions plus `ESCALATE_TO_HUMAN`) and `chosen`. Recorder, Objective
  Verifier and Exception Engine can inspect automated decisions like any other agent step.
- **Exception Engine** — escalated cases and audit findings are natural inputs for
  remediation workflows; `rules --json` / `audit --json` give machine-readable rules.
- **Workflow Distiller / Skill Compiler** — the exported Python module is a deterministic,
  dependency-free tool an agent can call instead of an LLM for routine decisions, with a
  principled escalation path.
- **Experiment Engine** — exported policies are plain functions, so competing policies
  (different depths, thresholds, criteria) can be benchmarked as candidates.

## Design notes

- **Why a single tree?** Ensembles would be more accurate on some data, but the point is a
  policy people can read, sign off and audit. The tree is pruned by cross-validation (1-SE
  rule) so it is as small as the evidence justifies; 8 readable rules beat 43 overfitted ones.
- **Why the Wilson lower bound?** Leaf purity alone overrates tiny leaves. The lower bound of
  the 95% interval shrinks towards 0 for small n, so thin evidence is escalated automatically.
  Class probabilities shown to users are Laplace-smoothed.
- **Threshold choice** uses *out-of-fold* predictions, not training fit. If the target
  accuracy is unreachable the model automates the most accurate slice that still covers
  ≥ 10% of cases and says so.
- **Missing values** are excluded from split search and then sent to whichever child makes
  the split purer (ties: the heavier child); unseen categories at prediction time follow the
  same branch, and the explanation says so.
- **Categorical subsets**: optimal ordering trick for two classes (Breiman), exhaustive search
  up to 12 categories for more classes, ordered greedy scan beyond.
- **Exported code cannot drift**: the standalone module embeds the same value-parsing code
  (`_runtime.py`) and is generated from the same tree; tests execute it and compare it with
  the model on every row, including malformed records.
- **Rationale mining** scores terms with the log-odds ratio and an informative Dirichlet prior
  (Monroe, Colaresi & Quinn 2008), then keeps the terms whose cases the tree mostly gets
  wrong — those name reasons the columns cannot see (in the example: duplicates).
- **PSI** uses training-data deciles for numerics and categories (plus a missing bin) for
  categoricals; < 0.10 stable, 0.10–0.25 moderate, > 0.25 significant.
- Everything is deterministic for a given `--seed`; the runtime is standard library only.

## Limitations

Classification only (no regression targets); no surrogate splits, cost matrices or monotonic
constraints yet (see `PLAN.md` → Future work).

## License

MIT
