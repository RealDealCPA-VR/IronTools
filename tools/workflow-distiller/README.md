# Workflow Distiller

**Find the LLM calls in your agent that never needed an LLM, and replace them with verified Python.**

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-108%20passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

Agents send a surprising share of their LLM traffic to work a regex, a sum or a lookup table
could do: "extract the order ID", "what is 25% of 150.00", "convert this date to ISO",
"sort these tags", "which team owns product X". Every one of those calls costs tokens and
latency, and it can also go wrong at random.

Workflow Distiller reads [IronTrace](../../docs/IRONTRACE.md) runs and does the following:

1. Collects every `llm_call` and groups the calls by **call-site**.
2. Infers each site's **prompt template**: fixed instructions plus `{slots}` for the data.
3. Runs **nine synthesizers** that each propose deterministic replacements.
4. **Verifies** every proposal against *all* observed responses. It scores accuracy, confidence (including
   leave-one-out generalisation) and estimated token, latency and cost savings.
5. Replaces only what is exact (100% accuracy by default, configurable). Every other call-site stays an LLM call
   and the plan records the reason.
6. Emits three files:
   - a **self-contained Python module**: the distilled functions plus a router that falls back to the LLM
   - a **markdown report**
   - a **JSON plan**
7. Runs **verify** mode on held-out traces, so you see measured agreement before you ship.

```mermaid
flowchart LR
    T[(IronTrace runs)] --> C[collect llm_calls]
    C --> K[cluster call-sites<br/>induce templates + slots]
    K --> S{{9 synthesizers}}
    S --> E[verify on every example<br/>accuracy · LOO · confidence]
    E -->|100% & confident| R[replace]
    E -->|otherwise| L[keep LLM + reason]
    R --> G[distilled_workflow.py<br/>functions + route + DistilledLLM]
    R & L --> P[(plan.json)] --> M[report.md]
    G & P --> V[verify on held-out traces]
```

## Quickstart

From the repository root:

```bash
cd tools/workflow-distiller

# 1. What could be code?
python -m workflow_distiller analyze examples/traces/support/train --prices examples/prices.json

# 2. Write the module, the report and the plan
python -m workflow_distiller distill examples/traces/support/train -o out --prices examples/prices.json

# 3. Check the result on runs it has never seen (in-process, then the generated code in a subprocess)
python -m workflow_distiller verify examples/traces/support/holdout --plan out/plan.json
python -m workflow_distiller verify examples/traces/support/holdout --module out/distilled_workflow.py
```

`pip install -e tools/workflow-distiller` also installs an `irontools-workflow-distiller`
console script. The commands above need only `PYTHONPATH=src` or the editable install.

On the shipped support-desk example, `analyze` prints this (abridged):

```text
12 call-site(s), 108 LLM call(s); 10 replaceable, 2 kept
  cs1  extract_order_id_customer      9 calls  REPLACE  100.0%  extract: regex '([A-Z]+\\-\\d+)' on last line
  cs3  classify_priority_support_ticket 9 calls REPLACE 100.0%  classify: keyword rules ...: question->low; refund->medium; else high
  cs8  order_total_usd_refund         9 calls  REPLACE  100.0%  arithmetic: percent_of of numbers in all slots
  cs11 summarise_customer_s_issue     9 calls  keep         -   free-form generation: every response is unique prose ...
saved: 90/108 calls, 3,202 tokens, $0.0037 of $0.0474, 28.4 s LLM latency
```

`verify` on the three held-out runs: 36 calls. Distilled code answers 30 of them with 100% agreement. The other 6
(summaries and replies) go to the LLM.

Use the generated module in your agent with either a custom callable or the built-in
stdlib live HTTP fallback provider (`http_llm_provider`):

```python
from distilled_workflow import DistilledLLM, route
from workflow_distiller import http_llm_provider

# Built-in stdlib HTTP fallback (openai://, anthropic://, gemini://, ollama://)
llm = DistilledLLM(fallback=http_llm_provider("openai://gpt-4o-mini"))
# ...or pass any custom callable: DistilledLLM(call_my_llm) / DistilledLLM(fallback=call_my_llm)

answer = llm(prompt)                     # distilled when a verified function applies, else the LLM
route(prompt)                            # -> Routed(site=..., response=None means "ask the LLM")
llm.stats                                # {'distilled': 30, 'fallback': 6, 'by_site': {...}}
```

## Synthesizers

| Kind | Learns | Example |
|---|---|---|
| `constant` | one fixed answer | "Select the reply language ... ISO code" → `en` |
| `lookup` | slot → response table; abstains on unseen keys | product line → owning team |
| `arithmetic` | sum, diff, product, ratio, percent-of, share, % change, mean, min, max, count, value (on all numbers or chosen operand positions) **plus the output format** (decimals, grouping, prefix/suffix) | `150.00` & `25%` → `37.50`; amounts → `EUR 1,234.56` |
| `extract` | a regex with learned context anchors and value shape (`[A-Z]+\-\d+`) | message → `ORD-48213` |
| `json` | field get, projection/renaming, pluck from list, re-serialisation (indent, separators, key order) | record → `{"order":…,"customer":…}` |
| `classify` | keyword decision list on the slot text | ticket → `low/medium/high` |
| `fill` | response template over slot values with case variants | `Re: [T-{ticket}] Support request from {slot2}` |
| `transform` / `date` | upper/lower/title/snake/kebab/camel/pascal/strip; 13 input × 22 output date formats | `rt-200-blk` → `RT-200-BLK`; `March 5, 2026` → `2026-03-05` |
| `sort` | dedupe (exact or case-insensitive), sort asc/desc/reverse by text, casefold or number; comma, newline or JSON lists | tags → `billing, refund, router` |

All synthesizers read text through the same **selectors**: a template slot, all slots, the text after
the last `:`, a quoted string, the last line, or the whole prompt.

## How decisions are made

- **Accuracy** is the share of observed examples a candidate reproduces exactly. Comparison uses `--normalize`:
  - `strip` (the default) ignores outer whitespace
  - `loose` also ignores case, repeated whitespace and a final period
  - `exact` compares byte for byte
- **Confidence** is `accuracy × prior × n/(n+1) × generalisation`:
  - `prior` is the kind's reliability
  - `n/(n+1)` rewards more examples
  - generalisation is leave-one-out accuracy, used for learned tables:
    - lookups score the share of keys seen more than once
    - classifiers score kappa-style improvement over always answering the majority label
- A call-site is **replaced** only if accuracy ≥ `--threshold` (1.0), confidence ≥ `--min-confidence` (0.5),
  examples ≥ `--min-examples` (2), and the template has enough fixed text to recognise the site safely.
- **Every kept site records why**, for example:
  - "free-form generation: every response is unique prose …"
  - "best candidate (…) matches 3/4 (75%) < threshold 100%"
  - "classify rule is exact on the examples but confidence 0.33 < 0.50; leave-one-out accuracy 40% suggests it would not generalise"
- **Savings** use a price table in USD per 1M tokens. The built-in table has only a `default` row
  (`--prices prices.json` overrides it; see `examples/prices.json`). Distilled calls are costed at zero tokens and
  ~0.05 ms. The report shows before, after and saved totals for calls, tokens, cost and latency, plus a projection
  per 1,000 calls.

## CLI reference

| Command | Purpose |
|---|---|
| `analyze TRACES... [--json]` | call-sites, templates, best candidate and decision; `--json` prints the full plan |
| `distill TRACES... -o DIR [--module-name N] [--dry-run]` | writes `DIR/distilled_workflow.py`, `DIR/report.md`, `DIR/plan.json` |
| `report PLAN [--format markdown\|text] [-o FILE] [--module FILE] [--json]` | re-render a plan; optionally regenerate the module |
| `verify TRACES... (--plan P \| --module M) [--threshold T] [--timeout S] [--dry-run] [--json]` | agreement on held-out traces; exits 1 below threshold |

`analyze` and `distill` take these tuning options:

- `--threshold`
- `--min-confidence`
- `--min-examples`
- `--normalize {exact,strip,loose}`
- `--prices FILE`
- `--only constant,lookup,...` (restricts which synthesizers run)

`TRACES` can be files or directories. Directories are searched recursively for `*.jsonl`.

Exit codes:

- `0`: ok
- `1`: verify agreement is below the threshold
- `2`: bad input, or the module failed

`verify --plan` evaluates specs in-process and never executes code. `verify --module` runs the generated file in a
**subprocess** with these protections:

- an isolated interpreter (`-I`)
- a temporary working directory
- a timeout
- no shell

Prompts go in as JSON on stdin. `--dry-run` shows the command without running it.

## Python API

```python
from workflow_distiller import Settings, analyze, distill, render_markdown, render_module, verify, Plan

plan = analyze(["traces/"], Settings(threshold=1.0, min_confidence=0.5), prices_path="prices.json")
for site in plan.sites:
    print(site.name, site.decision, site.reason, site.savings.saved.cost_usd)

plan.route("Convert the date May 1, 2027 to ISO format (YYYY-MM-DD). Reply with the date only.")
# -> (SitePlan(convert_date_iso_format), '2027-05-01')

source = render_module(plan)          # the generated module as a string
markdown = render_markdown(plan)
plan, files = distill(["traces/"], "out/")
report = verify(["holdout/"], plan=Plan.load("out/plan.json"))
print(report.agreement, report.coverage, report.ok)
```

`analyze_examples(list[LLMExample])` skips trace files entirely. `templates.induce(prompts)` and
`templates.cluster(examples)` are also usable on their own.

### Live HTTP LLM fallback (`http_llm_provider`)

`from workflow_distiller import http_llm_provider, HttpLLMProvider, ProviderError` provides an
optional stdlib-only (`urllib.request`) callable that plugs directly into
`DistilledLLM(fallback=...)`:

| Spec | Default endpoint | Environment variables |
|---|---|---|
| `openai://<model>` | `https://api.openai.com/v1` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| `anthropic://<model>` | `https://api.anthropic.com` | `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` |
| `gemini://<model>` | `https://generativelanguage.googleapis.com` | `GEMINI_API_KEY`, `GEMINI_BASE_URL` |
| `ollama://<model>` | `http://localhost:11434` | `OLLAMA_HOST` |

```python
from distilled_workflow import DistilledLLM
from workflow_distiller import http_llm_provider

provider = http_llm_provider(
    "anthropic://claude-3-5-sonnet-20241022",
    timeout=60.0,
    temperature=0.0,
    max_tokens=1024,
)
llm = DistilledLLM(fallback=provider)
reply = llm("Summarise the customer's issue in one sentence.")
print(provider.last_latency_ms, provider.last_usage)
```

You can override the endpoint via `base_url=...` or `@<url>` in the spec (e.g.
`ollama://llama3.1:8b@http://localhost:11434`). Calls block HTTP 3xx redirects, send Gemini
keys via the `x-goog-api-key` header (never query strings), scrub credentials from errors,
and raise `ProviderError` cleanly on missing keys or HTTP failures. The generated
`distilled_workflow.py` module itself stays standalone and never imports `workflow_distiller`.

## Examples

`examples/make_traces.py` regenerates every trace deterministically. A test checks that the shipped files match its
output byte for byte. The example traces are:

| Path | Workflow | Content |
|---|---|---|
| `traces/support/train/` | support desk | 9 runs × 12 LLM calls: 10 deterministic sites (one per synthesizer kind) and 2 prose sites (summary, empathetic reply) |
| `traces/support/holdout/` | support desk | 3 unseen runs for `verify` |
| `traces/expenses/` | expense reports | 4 runs: sum with `EUR 1,234.56` formatting, JSON pluck, and a free-form justification |

`examples/distilled/{support,expenses}/` holds the committed output of `distill` (module, report and plan). A test
keeps it in sync with the code. `examples/prices.json` holds illustrative prices for the two example models.

## Interop

- **Input**: IronTrace v1 `llm_call` events.
  - `prompt` may be a string or a chat message list.
  - Non-string responses are JSON-encoded.
  - If a producer records `data.call_site`, that name is used and similarity clustering is skipped.
  - Unknown event types are ignored, and a crash-truncated last line is tolerated.
- **Flight Recorder** traces work as-is. Record a few dozen runs of your agent, then distill them.
- **Skill Compiler** turns `llm` steps into skill parameters. Route them through `DistilledLLM` to remove those calls
  as well.
- The generated module is plain stdlib Python with no import of this package, so you can vendor it anywhere.

## Design notes

- **Template induction** aligns the token sequences of all prompts at a site with `difflib`. Varying tokens become
  slots, named after the nearest preceding instruction word. Two refinements apply:
  - A number next to a slot counts as data, so a repeated year joins the date slot.
  - A JSON document that varies anywhere becomes a single slot.
- **Call-site clustering** uses cross-run shingles. Instructions repeat across runs; data (a customer message quoted
  by four different prompts in the same run) does not. Prompts are compared on run-weighted 3-token shingles, so two
  sites that quote the same message stay apart. A single run falls back to plain similarity.
- **Same code in analysis and production.** `runtime.py` is embedded verbatim in every generated module. The functions
  that passed verification are, byte for byte, the ones that run.
- **Abstain, don't guess.** Every distilled function returns `None` on anything unexpected: no template match, an
  unseen lookup key, unparsable numbers or an exception. The router then calls the LLM, so a distilled workflow
  degrades to the original one and never to wrong answers it was not verified on.
- **Ranking**: accuracy, then confidence, then simplicity. A constant beats a regex that happens to produce the same
  string.

## Limitations

- Each candidate is a single rule. Compositions such as "extract, then multiply" are not searched (see `PLAN.md`
  future work).
- Classification uses keywords. Labels that depend on meaning rather than vocabulary stay with the LLM, as they should.
- Confidence for small samples is heuristic. Always run `verify` on held-out traces before routing production
  traffic.
