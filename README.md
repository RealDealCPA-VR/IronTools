<p align="center">
  <img src="assets/hero.svg" alt="IronTools — forged instruments for autonomous agents" width="100%"/>
</p>

<p align="center">
  <a href="#-the-arsenal"><img src="https://img.shields.io/badge/tools-15-ff8c1a?style=for-the-badge&labelColor=0b0f17" alt="15 tools"/></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-4cc9f0?style=for-the-badge&logo=python&logoColor=white&labelColor=0b0f17" alt="Python 3.10+"/>
  <img src="https://img.shields.io/badge/runtime%20deps-zero-06d6a0?style=for-the-badge&labelColor=0b0f17" alt="zero runtime dependencies"/>
  <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/RealDealCPA-VR/IronTools/ci.yml?branch=main&style=for-the-badge&label=CI&labelColor=0b0f17" alt="CI status"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-b388ff?style=for-the-badge&labelColor=0b0f17" alt="MIT license"/></a>
</p>

<h3 align="center">Agents are brilliant improvisers and terrible bookkeepers.<br/>IronTools gives them memory, eyes, a test bench and a conscience.</h3>

<p align="center">
  <a href="#-the-loop">The Loop</a> ·
  <a href="#-the-arsenal">The Arsenal</a> ·
  <a href="#-how-it-fits-together">Architecture</a> ·
  <a href="#-quickstart">Quickstart</a> ·
  <a href="#-design-principles">Principles</a> ·
  <a href="docs/IRONTRACE.md">IronTrace spec</a>
</p>

<img src="assets/divider.svg" width="100%" alt=""/>

## ⚒️ Why IronTools?

Every team running AI agents hits the same wall. The agent did something great on Tuesday and
nobody can make it do it again. It failed on Wednesday and nobody can say why. It *says* it
finished on Thursday, and it didn't. Every run burns tokens on work a ten-line function could do.

IronTools is fifteen sharp, single-purpose instruments that fix that wall, piece by piece:

<table>
<tr>
<td width="33%" valign="top">

### 🔥 Turn luck into assets
A good run becomes a **tested skill**. A failure becomes a **regression test and a runbook**.
A recurring judgment call becomes a **decision tree with confidence thresholds**.

</td>
<td width="33%" valign="top">

### 👁️ See everything
Record every decision and tool call like a **flight recorder**. Inspect processes, ports,
services and dependencies. Map desktop UIs and whole codebases into structures agents can reason over.

</td>
<td width="33%" valign="top">

### ⚖️ Trust, but verify
Verify outcomes against **evidence, not claims**. Stress-test with synthetic edge cases.
Race competing implementations and models, and let statistics pick the winner.

</td>
</tr>
</table>

<img src="assets/divider.svg" width="100%" alt=""/>

## 🌀 The Loop

<p align="center">
  <img src="assets/loop.svg" alt="The IronTools loop: Observe, Prepare, Test, Learn around your agent" width="88%"/>
</p>

The tools orbit your agent in four stages. Each stage feeds the next, and every lap leaves the
agent cheaper, safer and more capable than the last.

| Stage | Question it answers | Tools |
|---|---|---|
| 🔵 **Observe** | *What is actually happening?* | Agent Flight Recorder · Universal State Inspector · Semantic Code Indexer · Universal GUI Mapper |
| 🟣 **Prepare** | *What does the agent need, and where can it safely act?* | Context Optimizer · Executable Knowledge Compiler · Environment Cloner |
| 🟢 **Test** | *Did it work, and what is the best way to do it?* | Objective Verifier · Synthetic Scenario Generator · Parallel Experiment Engine · Model Capability Profiler |
| 🟠 **Learn** | *How do we keep what worked and kill what didn't?* | Skill Compiler · Workflow Distiller · Exception Engine · Decision Distiller |

<img src="assets/divider.svg" width="100%" alt=""/>

## 🗡️ The Arsenal

<table>
<tr>
<td><a href="tools/skill-compiler"><img src="assets/cards/skill-compiler.svg" alt="Skill Compiler" width="100%"/></a></td>
<td><a href="tools/exception-engine"><img src="assets/cards/exception-engine.svg" alt="Exception Engine" width="100%"/></a></td>
<td><a href="tools/workflow-distiller"><img src="assets/cards/workflow-distiller.svg" alt="Workflow Distiller" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/state-inspector"><img src="assets/cards/state-inspector.svg" alt="Universal State Inspector" width="100%"/></a></td>
<td><a href="tools/knowledge-compiler"><img src="assets/cards/knowledge-compiler.svg" alt="Executable Knowledge Compiler" width="100%"/></a></td>
<td><a href="tools/flight-recorder"><img src="assets/cards/flight-recorder.svg" alt="Agent Flight Recorder" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/code-indexer"><img src="assets/cards/code-indexer.svg" alt="Semantic Code Indexer" width="100%"/></a></td>
<td><a href="tools/scenario-generator"><img src="assets/cards/scenario-generator.svg" alt="Synthetic Scenario Generator" width="100%"/></a></td>
<td><a href="tools/objective-verifier"><img src="assets/cards/objective-verifier.svg" alt="Objective Verifier" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/model-profiler"><img src="assets/cards/model-profiler.svg" alt="Model Capability Profiler" width="100%"/></a></td>
<td><a href="tools/context-optimizer"><img src="assets/cards/context-optimizer.svg" alt="Context Optimizer" width="100%"/></a></td>
<td><a href="tools/environment-cloner"><img src="assets/cards/environment-cloner.svg" alt="Environment Cloner" width="100%"/></a></td>
</tr>
<tr>
<td><a href="tools/gui-mapper"><img src="assets/cards/gui-mapper.svg" alt="Universal GUI Mapper" width="100%"/></a></td>
<td><a href="tools/experiment-engine"><img src="assets/cards/experiment-engine.svg" alt="Parallel Experiment Engine" width="100%"/></a></td>
<td><a href="tools/decision-distiller"><img src="assets/cards/decision-distiller.svg" alt="Decision Distiller" width="100%"/></a></td>
</tr>
</table>

<!-- ARSENAL-DETAILS:START -->
<!-- ARSENAL-DETAILS:END -->

<img src="assets/divider.svg" width="100%" alt=""/>

## 🧬 How it fits together

The tools share one lingua franca: **[IronTrace](docs/IRONTRACE.md)**, a tiny JSONL format for
agent runs. The Flight Recorder writes it; the learning and testing tools read it. Everything else
speaks plain JSON, so you can wire any tool into any agent framework in an afternoon.

```mermaid
flowchart LR
    A([🤖 Your agent]) -->|records| FR[Agent Flight Recorder]
    FR -->|IronTrace JSONL| SC[Skill Compiler]
    FR -->|IronTrace JSONL| WD[Workflow Distiller]
    FR -->|IronTrace JSONL| EE[Exception Engine]
    FR -->|IronTrace JSONL| OV[Objective Verifier]
    FR -->|IronTrace JSONL| CO[Context Optimizer]

    SI[Universal State Inspector] -->|JSON-RPC tools| A
    GM[Universal GUI Mapper] -->|action schemas| A
    CI[Semantic Code Indexer] -->|symbol graph| CO
    KC[Executable Knowledge Compiler] -->|callable procedures| A
    CO -->|minimal context| A

    SG[Synthetic Scenario Generator] -->|edge cases| EX[Parallel Experiment Engine]
    MP[Model Capability Profiler] -->|routing table| A
    EC[Environment Cloner] -->|disposable sandboxes| EX
    EX -->|winner| A

    SC -->|tested skills| A
    WD -->|deterministic code| A
    EE -->|regression tests + runbooks| A
    DD[Decision Distiller] -->|decision trees| A
    OV -->|verdict + evidence| A

    classDef learn fill:#2a1606,stroke:#ff8c1a,color:#ffd8b0;
    classDef observe fill:#071f2b,stroke:#4cc9f0,color:#c8f1ff;
    classDef prepare fill:#1c1233,stroke:#b388ff,color:#e6d9ff;
    classDef test fill:#06241c,stroke:#06d6a0,color:#c6fff0;
    class SC,WD,EE,DD learn;
    class FR,SI,CI,GM observe;
    class KC,CO,EC prepare;
    class OV,SG,EX,MP test;
```

<img src="assets/divider.svg" width="100%" alt=""/>

## 🚀 Quickstart

```bash
git clone https://github.com/RealDealCPA-VR/IronTools.git
cd IronTools
python -m pip install pytest            # the only thing you need for the test suites
python scripts/test_all.py              # run all fifteen suites with a scoreboard
```

Every tool runs straight from the repo, with no install step:

```bash
cd tools/flight-recorder
PYTHONPATH=src python -m flight_recorder --help
```

or install one as a package with its own console script:

```bash
python -m pip install -e tools/objective-verifier
irontools-objective-verifier --help
```

<!-- QUICKSTART-DETAILS:START -->
<!-- QUICKSTART-DETAILS:END -->

<img src="assets/divider.svg" width="100%" alt=""/>

## 🧭 Design principles

| | Principle | What it means in practice |
|---|---|---|
| 🪶 | **Zero runtime dependencies** | Every tool runs on the Python standard library alone. Optional extras (psutil, tree-sitter, tiktoken) are detected and used when present, never required. |
| 🎯 | **Deterministic by default** | Anything random takes a seed. Anything that would call an LLM goes through a pluggable provider with an offline deterministic stand-in, so tests never touch the network. |
| 🔌 | **CLI + API + JSON** | Each tool is a library, a `python -m` CLI and an `irontools-*` console script. Data-producing commands speak `--json`. |
| 🧪 | **Tested like it matters** | Every tool ships unit tests and end-to-end CLI tests, run by CI on Linux, macOS and Windows. |
| 🛡️ | **Safe to hand to an agent** | Tools that execute anything use argv lists, timeouts, sandboxes, dry-run defaults and risk gates. |
| 🧩 | **Small, sharp, composable** | One tool, one job. IronTrace and plain JSON are the glue. |

## 🗂️ Repository layout

```
IronTools/
├── tools/                 # fifteen independent packages, one per tool
│   └── <tool>/
│       ├── PLAN.md        # the build-out plan (every box ticked)
│       ├── README.md      # deep-dive docs for the tool
│       ├── src/<pkg>/     # the implementation
│       ├── tests/         # pytest suite
│       └── examples/      # runnable sample inputs
├── docs/IRONTRACE.md      # the shared agent-run format
├── assets/                # animated SVG artwork (generated by scripts/gen_art.py)
├── scripts/               # test_all.py, gen_art.py, checkpoint.sh
└── CONVENTIONS.md         # engineering rules every tool follows
```

## 🤝 Contributing

1. Read [CONVENTIONS.md](CONVENTIONS.md).
2. Pick a tool, read its `PLAN.md`, and look at the **Future work** section for open ideas.
3. Keep it stdlib-only, keep it deterministic, keep the suite green: `python scripts/test_all.py -k <tool>`.

## 📜 License

[MIT](LICENSE). Forge freely.

<p align="center">
  <img src="assets/divider.svg" width="60%" alt=""/>
  <br/>
  <sub>Built in the forge, one hammer strike at a time. ⚒️</sub>
</p>
