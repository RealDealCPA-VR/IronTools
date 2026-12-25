# Semantic Code Indexer — Build-out Plan

## Goal

Give agents and engineers a precise, queryable map of one or more repositories: every module,
class, function and method with signatures and docs; every import, call and reference resolved to
its definition when possible; a ranked semantic search over identifiers and documentation; and
graph queries (callers, dependencies, impact, cycles, dead code) — all from a single SQLite file
built with the Python standard library.

## Users

- **Coding agents** that need "where is X defined / who calls it / what breaks if I change it"
  without grepping and reading whole files.
- **Engineers** doing refactors, dependency audits and dead-code cleanup across several repos.
- **Other IronTools** (Context Optimizer, Knowledge Compiler) that want symbol-level context.

## Scope

In scope: Python (full `ast`), JavaScript/TypeScript (careful tokenizer-based parser), multi-repo
SQLite index with incremental re-indexing, BM25 + hashed-embedding hybrid search with synonyms,
graph queries and DOT/mermaid/JSON exports. Out of scope: real type inference (only best-effort local
types from annotations and constructor assignments are used), full TS grammar,
language servers, other languages (future work).

## Architecture

```mermaid
flowchart LR
  R[repo roots] --> W[walker + sha256<br/>incremental diff]
  W --> PY[pyparse<br/>ast visitor]
  W --> JS[jsparse<br/>tokenizer + parser]
  PY --> FX[FileIndex<br/>symbols, imports, refs, calls]
  JS --> FX
  FX --> DB[(SQLite<br/>repo, file, symbol, ref,<br/>import_edge, call_edge, fts5, embedding)]
  DB --> RES[resolver<br/>imports → files, names → symbols]
  RES --> DB
  DB --> S[search<br/>BM25F + synonyms + vectors]
  DB --> G[graph<br/>callers, deps, path, impact,<br/>Tarjan cycles, dead code]
  G --> X[export DOT / mermaid / JSON]
```

### Modules (`src/code_indexer/`)

| Module | Responsibility |
|---|---|
| `model.py` | `Symbol`, `Ref`, `ImportRec`, `FileIndex` dataclasses |
| `textutil.py` | identifier splitting, stemming, stopwords, abbreviations, synonym table |
| `pyparse.py` | Python extraction: modules, classes, functions/methods (signatures, decorators, docstrings, spans), imports with relative resolution, calls, attribute refs, inheritance, comments |
| `jsparse.py` | JS/TS tokenizer (comments, strings, template literals with nested `${}`, regex vs division) and declaration/import/export/require/call parser |
| `store.py` | SQLite schema, FTS5 detection + fallback, CRUD |
| `indexer.py` | repo walking, hashing, incremental re-index, module naming, resolution pass |
| `embeddings.py` | `EmbeddingProvider` protocol, deterministic `HashedEmbedding` |
| `search.py` | BM25F over fields with boosts, synonym/abbreviation expansion, vector blending, snippets |
| `graph.py` | definition/refs/callers/callees/deps/path/impact/cycles/dead/cross-repo/stats + exporters |
| `cli.py` | argparse CLI |

## Data formats

SQLite tables: `meta`, `repo`, `file` (sha256 for incremental indexing), `symbol`, `ref`,
`import_edge`, `call_edge`, `embedding`, optional `symbol_fts` (FTS5). Graph exports: DOT,
mermaid, and JSON `{"nodes": [...], "edges": [...]}`. All CLI commands support `--json`.

## CLI surface

`irontools-code-indexer` / `python -m code_indexer`:
`index`, `search`, `def`, `refs`, `callers`, `callees`, `deps`, `path`, `impact`, `cycles`,
`dead`, `stats`, `export`.

## Phases

### Phase 1 — core model
- [x] Data model dataclasses and identifier/text utilities (camelCase/snake/digit splitting, stemming, synonyms, abbreviations)
- [x] SQLite schema with repo/file/symbol/ref/import/call/embedding tables and indexes
- [x] FTS5 detection with transparent fallback

### Phase 2 — engines
- [x] Python extractor: modules, classes, functions, methods, signatures, decorators, docstrings, line spans, module variables
- [x] Python imports with absolute and relative resolution, aliasing, `__init__` packages, `src/` layouts
- [x] Python call sites, attribute references, inheritance, scope-aware local-name filtering, comments
- [x] JS/TS tokenizer: line/block comments, JSDoc, strings, template literals with nested expressions, regex literals
- [x] JS/TS parser: ESM imports/exports/re-exports, `require`, `module.exports`, functions, classes, methods, arrow functions assigned to consts, TS interfaces/types/enums, call sites
- [x] Multi-repo indexer with sha256-based incremental re-index (changed re-parsed, deleted removed)
- [x] Resolver: imports → files (Python modules, JS relative paths with extension/index probing, package names across repos), names → symbols through imports/scope/`self`/`this`/base classes
- [x] BM25F search over name/qualname/signature/doc/comment fields with boosts, synonyms, abbreviation expansion
- [x] Embedding provider protocol + deterministic hashed embeddings; lexical/vector blending
- [x] Graph queries: def, refs, callers/callees (transitive with depth), deps, shortest path, impact, Tarjan SCC cycles, dead code, cross-repo edges, stats

### Phase 3 — CLI and outputs
- [x] CLI subcommands with `--json`
- [x] DOT, mermaid and JSON graph export with focus/depth/repo filters
- [x] Search result snippets with line numbers

### Phase 4 — tests, examples, docs
- [x] `examples/inventory_py` (Python) and `examples/storefront_ts` (JS/TS) sample repos with a planted import cycle and dead code each, conceptually mirroring each other
- [x] Unit tests: text utils, Python extractor, JS tokenizer/parser, store, incremental indexing, resolution, search, graph queries, exports
- [x] End-to-end CLI tests via `python -m code_indexer`
- [x] README with quickstart, CLI reference, Python API, architecture, interop

## Test strategy

- Inline source snippets for parser edge cases (nested templates, regex vs division, decorators,
  relative imports, async, TS generics/types).
- Index the example repos into a temp DB; assert symbols, resolved edges, cycle detection,
  dead-code candidates, cross-language search hits.
- Incremental indexing: modify/delete/add files in a temp copy and assert counts.
- Cross-repo: two temp Python repos where one imports the other.
- Both FTS5 and fallback search paths.
- CLI tests via subprocess with `sys.executable -m code_indexer`.

## Risks

- **Name resolution is best-effort** without type inference → resolved edges carry a confidence
  and unresolved calls are kept by name so nothing is silently dropped.
- **JS/TS grammar breadth** → the tokenizer is exact for lexical structure; the parser recognises
  common declaration forms and degrades gracefully on unknown syntax.
- **FTS5 availability** varies between SQLite builds → the ranking is computed in Python; FTS5 is
  only a candidate prefilter.

## Future work

- More languages (Go, Rust, Java) via the same `FileIndex` contract.
- Optional tree-sitter backend (lazy import) for exact JS/TS parsing.
- Real embedding providers (sentence-transformers / API) through the provider protocol.
- Watch mode for continuous incremental indexing.
- Flow-sensitive type inference for receivers (return-type propagation, `this.x = new Y()` fields).
- Distinguishing type-only imports (`import type`, `if TYPE_CHECKING:`) in the dependency graph.
