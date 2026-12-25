# Semantic Code Indexer

**One SQLite file that knows every symbol, import, call and reference in your Python, JS/TS, Go, Rust, Java, and C# repos — with semantic search, graph queries, and CI-native reports on top.**

![python](https://img.shields.io/badge/python-3.10%2B-blue)
![deps](https://img.shields.io/badge/dependencies-stdlib--only-brightgreen)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)
![license](https://img.shields.io/badge/license-MIT-lightgrey)

## What and why

Coding agents (and people doing refactors) keep asking the same questions: *where is this
defined, who calls it, what breaks if I change it, is this still used, why does importing X pull
in Y?* Grepping answers them badly and reading whole files is expensive. The code indexer builds a
precise, queryable map instead:

- **Extraction.** Python through the full `ast` (modules, classes, functions and methods with
  signatures, decorators, docstrings, line spans, module/class variables, comments, imports with
  relative-import resolution, call sites, attribute references, inheritance). JavaScript and
  TypeScript through a careful tokenizer (comments, JSDoc, strings, template literals with nested
  `${}`, regex-vs-division) and a declaration parser (ESM imports/exports/re-exports, `require`,
  `module.exports`, functions, classes, methods, getters, class-field arrows, arrow functions
  assigned to consts, TS interfaces/types/enums, call sites). **Go (`.go`), Rust (`.rs`),
  Java (`.java`), and C# (`.cs`)** through zero-dependency comment- and string-aware structural
  parsers (`polyparse.py`, with an optional lazy `tree-sitter` hook) extracting packages/namespaces,
  imports/uses, classes/structs/interfaces/traits/enums, functions/methods, and call edges.
- **`.gitignore` awareness & WAL scale.** Root and nested `.gitignore` files (globs, directory
  rules, `#` comments, `!` negation, `.git/info/exclude`) are respected by default during indexing
  (`--no-gitignore` to disable). File-backed SQLite databases run in WAL mode
  (`PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL`) with clean checkpointing on close.
- **Resolution.** Imports are resolved to files (Python module names including `src/` layouts and
  packages; JS relative paths with extension and `index` probing; bare package names to other
  indexed repos via `package.json`), and names to symbols through imports, aliases, enclosing
  scopes, `self`/`this`/`super`, base classes and best-effort local types (`x: Cart`,
  `store = InventoryStore()`, `const c = new Cart()`). Unresolved calls are kept by name.
- **Multi-repo, incremental.** Files are hashed (sha256); re-indexing only re-parses changed
  files, drops deleted ones and re-runs resolution. Several repositories share one database, so
  cross-repo imports and calls are first-class edges.
- **Semantic search.** BM25F over identifier sub-tokens (`calculateCartTotal` →
  `calculate cart total`), qualified names, signatures, docstrings and comments, with field boosts,
  stemming, abbreviation expansion (`cfg` → `config`) and a synonym table (`basket` ↔ `cart`,
  `remove` ↔ `delete`), blended with deterministic hashed embeddings (or any embedding provider you
  plug in). FTS5 is used as a candidate prefilter when SQLite has it; otherwise everything still
  works.
- **Graph queries.** Definitions, references, transitive callers/callees, module dependencies
  (forward and reverse), shortest import path between modules, impact analysis, import cycles
  (Tarjan SCC), dead-code candidates, cross-repo edges, statistics, and DOT / mermaid / JSON
  exports focused on any symbol or module.

```mermaid
flowchart LR
  R[repo roots] --> W[walker + sha256<br/>incremental diff]
  W --> PY[pyparse<br/>ast visitor]
  W --> JS[jsparse<br/>tokenizer + parser]
  PY --> FX[FileIndex<br/>symbols, imports, refs]
  JS --> FX
  FX --> DB[(SQLite<br/>repo, file, symbol, ref,<br/>import_edge, call_edge,<br/>inherit_edge, fts5, embedding)]
  DB --> RES[resolver<br/>imports → files<br/>names → symbols]
  RES --> DB
  DB --> S[search<br/>BM25F + synonyms<br/>+ vectors]
  DB --> G[graph<br/>callers, deps, path, impact,<br/>Tarjan cycles, dead code]
  G --> X[DOT / mermaid / JSON]
```

## Quickstart

No dependencies beyond Python 3.10+. From `tools/code-indexer/`:

```bash
pip install -e .                      # optional: installs the irontools-code-indexer command
export PYTHONPATH=src                 # or use the installed command instead of python -m

# index the two example repos (a Python inventory service and a TS storefront)
python -m code_indexer index examples/inventory_py examples/storefront_ts

# semantic search: synonyms, identifier splitting and stemming
python -m code_indexer search "remove product from basket" -n 3

# where is it, who uses it, who calls it (transitively)
python -m code_indexer def InventoryStore
python -m code_indexer refs round_cents
python -m code_indexer callers round_cents --depth 3
python -m code_indexer callees Cart.total --depth 2

# module dependencies, shortest import path, change impact
python -m code_indexer deps scripts.report --depth 2 --external
python -m code_indexer path src/api src/pricing
python -m code_indexer impact calculateCartTotal

# hygiene: the examples contain one planted cycle and dead code per repo
python -m code_indexer cycles
python -m code_indexer dead
python -m code_indexer stats

# graphs
python -m code_indexer export --kind modules --format mermaid
python -m code_indexer export --kind calls --format dot --focus Cart.total --depth 1 -o calls.dot
```

The index lives in `.code-index.db` in the current directory (override with `--db` or
`CODE_INDEXER_DB`). Run `index` again after edits; only changed files are re-parsed.

Sample output:

```text
$ python -m code_indexer cycles
cycle 1 (inventory_py, 2 modules): inventory.models -> inventory.pricing -> inventory.models
cycle 2 (storefront_ts, 2 modules): src/cart -> src/discounts -> src/cart

$ python -m code_indexer dead
inventory_py:inventory/pricing.py:29  _legacy_price  [function]
inventory_py:inventory/util.py:9  _unused_helper  [function]
storefront_ts:src/pricing.ts:15  unusedHelper  [function]

$ python -m code_indexer callers round_cents --depth 3
callers of round_cents (depth 3): 4
  Item.price_with_tax  [method]  inventory_py:inventory/models.py:18
  apply_discount  [function]  inventory_py:inventory/pricing.py:14
  compute_order_total  [function]  inventory_py:inventory/pricing.py:21
    checkout  [function]  inventory_py:inventory/service.py:15
```

## CLI reference

Every command accepts `--db PATH` and `--json` (machine-readable output).

| Command | Purpose | Key options |
|---|---|---|
| `index PATH... [NAME=PATH]` | index or incrementally re-index repositories | `--exclude GLOB`, `--no-gitignore`, `--full`, `--remove NAME` |
| `search QUERY...` | ranked semantic symbol search with snippets | `-n`, `--kind`, `--repo`, `--lang` (`python\|javascript\|typescript\|go\|rust\|java\|csharp`), `--alpha` (vector weight), `--no-synonyms`, `--no-fts`, `--snippet N` |
| `def SYMBOL` | definition, signature, docstring, bases/subclasses, members | `--repo` |
| `refs SYMBOL` | every resolved reference and import of a symbol | `--repo` |
| `callers SYMBOL` | transitive callers | `--depth`, `--repo` |
| `callees SYMBOL` | transitive callees | `--depth`, `--unresolved` |
| `deps MODULE` | import dependencies (or dependents) | `--depth`, `--reverse`, `--external` |
| `path SRC DST` | shortest import path between two modules | |
| `impact TARGET` | symbols, modules and tests affected by changing a symbol or module | `--module`, `--depth` |
| `cycles` | import cycles (strongly connected components) | `--repo`, `--format text\|json\|md\|sarif\|junit\|github-summary`, `--fail` (exit 1 if any) |
| `dead` | dead-code candidates | `--include-public`, `--include-tests`, `--format text\|json\|md\|sarif\|junit\|github-summary`, `--fail` |
| `stats` | counts, resolution rates, cross-repo edges, parse errors | |
| `export` | graph export | `--kind modules\|calls\|classes`, `--format dot\|mermaid\|json`, `--focus`, `--depth`, `--repo`, `-o` |

**Symbol specs** accept a qualified name (`Cart.total`), a bare name (`round_cents`), a dotted
Python path (`inventory.pricing.round_cents`), `module:qualname` / `path:qualname`
(`src/cart:Cart`) or `repo:module:qualname`. **Module specs** accept a Python module
(`inventory.pricing`), a JS module path (`src/pricing`), a file path, or a unique suffix.

Exit codes: `0` success, `1` no result (`search`, `path`) or findings with `--fail`, `2` usage
errors (missing index, unknown symbol, bad path).

## Python API

```python
from code_indexer import CodeIndex, Graph, Searcher

with CodeIndex("index.db") as idx:
    stats = idx.index(["examples/inventory_py", ("examples/storefront_ts", "shop")])
    print(stats.added, stats.symbols)

    for hit in Searcher(idx).search("apply a coupon discount", limit=3):
        print(hit.qualname, hit.location, round(hit.score, 3))

    g = Graph(idx)
    total = g.find("Cart.total")[0]
    print([c["display"] for c in g.callees([total.id], depth=2)])
    print([[m.module for m in comp] for comp in g.cycles()])
    print(g.impact([s.id for s in g.find("calculateCartTotal")])["modules"])
    print(g.export("modules", "mermaid", repo="shop"))
```

Plug in a real embedding model by passing any object with `name`, `dim` and
`embed(texts) -> list[list[float]]` (see `EmbeddingProvider`); vectors are recomputed when the
provider name changes:

```python
class MyEmbedder:
    name, dim = "my-model-384", 384
    def embed(self, texts):
        return my_model.encode(texts).tolist()

CodeIndex("index.db", embedder=MyEmbedder())
```

Parsers are usable on their own: `parse_python(source, path)` and `parse_js(source, path)`
return a `FileIndex` with `symbols`, `imports`, `refs` and `exports`.

## Interoperability with other IronTools

- **Context Optimizer**: `search --json`, `callees --json` and `deps --json` give the symbol
  locations and dependency closure the optimizer uses to pick and pack the smallest sufficient
  context for a task.
- **Knowledge Compiler**: index the Python modules it generates (`export --format python`) to
  search and cross-reference compiled tools alongside the code they wrap.
- **CI / agents**: `cycles --fail` and `dead --fail` turn the index into a hygiene gate; every
  command's `--json` output is stable and deterministic for agent consumption.

## Design notes

- **Best-effort resolution, honestly reported.** There is no type checker; references carry a
  confidence (1.0 import/scope resolution, 0.9 `self`/`super`, 0.4–0.5 for the unique-method-name
  heuristic on unknown receivers). Unresolved calls stay in `call_edge` with their source text, and
  `stats` shows resolution rates. Very common container/promise method names (`get`, `push`,
  `then`, …) are never guessed.
- **Dead code is conservative.** Only *private* symbols are reported by default (Python `_name`
  that is not a dunder or listed in `__all__`; JS/TS top-level declarations that are not exported);
  decorated functions, entry points (`main`, …) and test files are skipped. `--include-public`
  widens it.
- **Search ranking** is computed in Python (BM25F with field-specific length normalisation,
  boosts name 3.0 / signature 1.5 / qualname+path 1.0 / doc 1.0 / comments 0.6, synonyms at half
  weight), then blended `(1-α)·lexical + α·cosine` with α = 0.3, a small kind prior and an exact
  name bonus. FTS5, when compiled into SQLite, only narrows the candidate set, so results are
  identical with or without it.
- **Deterministic.** Hashed embeddings use BLAKE2b feature hashing (terms, bigrams, character
  trigrams), traversals iterate in sorted order, and Tarjan's algorithm is iterative (no
  recursion limit on deep graphs).
- **Incremental by construction.** Per-file rows cascade on delete; resolution is a global pass
  over the database, so edits in one repo update edges from every other repo.
- Skipped while walking: `.git`, `node_modules`, virtualenvs, caches, `dist`/`build`, hidden
  directories, minified bundles and files over 2 MB.
