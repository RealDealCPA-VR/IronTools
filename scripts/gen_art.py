"""Generate the animated SVG artwork used by the IronTools README.

Usage: python scripts/gen_art.py
Writes assets/cards/*.svg, assets/loop.svg, assets/divider.svg and assets/terminal.svg.
Every image is pure SVG + CSS/SMIL animation, so it renders (and moves) on GitHub.
"""
from __future__ import annotations

import math
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

FONT = "'Segoe UI','Helvetica Neue',Arial,sans-serif"
MONO = "'Cascadia Code','SFMono-Regular',Consolas,monospace"

TIERS = {
    "Exceptional": ("#ff8c1a", "#ffd166", "#e63900"),
    "Very high": ("#4cc9f0", "#a5f3fc", "#4361ee"),
}

# (slug, name, tagline, tier, stage)
TOOLS = [
    ("skill-compiler", "Skill Compiler", "Successful runs → reusable, tested skills", "Exceptional", "Learn"),
    ("exception-engine", "Exception Engine", "Failures → regression tests, rules, runbooks", "Exceptional", "Learn"),
    ("workflow-distiller", "Workflow Distiller", "Swaps needless LLM calls for exact code", "Exceptional", "Learn"),
    ("state-inspector", "Universal State Inspector", "X-ray vision into processes, ports, deps", "Exceptional", "Observe"),
    ("knowledge-compiler", "Executable Knowledge Compiler", "Docs → callable, validated procedures", "Exceptional", "Prepare"),
    ("flight-recorder", "Agent Flight Recorder", "Black box for agents: record, replay, diff", "Very high", "Observe"),
    ("code-indexer", "Semantic Code Indexer", "AST-backed graph + semantic code search", "Very high", "Observe"),
    ("scenario-generator", "Synthetic Scenario Generator", "Edge cases that break things before prod", "Very high", "Test"),
    ("objective-verifier", "Objective Verifier", "Evidence, not claims: was it really done?", "Very high", "Test"),
    ("model-profiler", "Model Capability Profiler", "Which local model wins each task type", "Very high", "Test"),
    ("context-optimizer", "Context Optimizer", "The minimum context that still gets it right", "Very high", "Prepare"),
    ("environment-cloner", "Environment Cloner", "Disposable sandboxes for fearless agents", "Very high", "Prepare"),
    ("gui-mapper", "Universal GUI Mapper", "Desktop UIs → machine-readable interfaces", "Very high", "Observe"),
    ("experiment-engine", "Parallel Experiment Engine", "Competing builds, one objective winner", "Very high", "Test"),
    ("decision-distiller", "Decision Distiller", "Judgment calls → trees with confidence", "Very high", "Learn"),
]

STAGE_COLORS = {"Observe": "#4cc9f0", "Prepare": "#b388ff", "Test": "#06d6a0", "Learn": "#ff8c1a"}


# --------------------------------------------------------------------------- glyphs
# Each glyph is drawn in a 120x120 box at the origin; `c` is the tier accent color.

def g_skill(c: str) -> str:
    blocks = []
    for i, (x, y) in enumerate([(14, 74), (62, 74), (38, 40), (14, 6), (62, 6)]):
        blocks.append(
            f'<rect x="{x}" y="{y}" width="44" height="30" rx="5" fill="{c}" opacity="0">'
            f'<animate attributeName="opacity" values="0;1;1;0" keyTimes="0;.15;.85;1" dur="4s" begin="{i*0.35}s" repeatCount="indefinite"/>'
            f'<animateTransform attributeName="transform" type="translate" values="0 -30;0 0;0 0;0 0" keyTimes="0;.15;.85;1" dur="4s" begin="{i*0.35}s" repeatCount="indefinite"/></rect>'
        )
    return "".join(blocks) + f'<path d="M30 92h20M78 92h20M54 58h20" stroke="#0b0f17" stroke-width="3"/>'


def g_exception(c: str) -> str:
    return (
        f'<path d="M60 8 L104 26 V60 C104 88 84 106 60 114 C36 106 16 88 16 60 V26 Z" fill="none" stroke="{c}" stroke-width="5"/>'
        f'<path d="M66 24 L42 64 H60 L52 98 L80 52 H62 Z" fill="{c}"><animate attributeName="opacity" values="1;0;0;1" keyTimes="0;.45;.9;1" dur="3s" repeatCount="indefinite"/></path>'
        f'<path d="M38 60 L54 76 L84 44" fill="none" stroke="#06d6a0" stroke-width="8" stroke-linecap="round" stroke-dasharray="70" stroke-dashoffset="70">'
        f'<animate attributeName="stroke-dashoffset" values="70;70;0;0;70" keyTimes="0;.45;.6;.9;1" dur="3s" repeatCount="indefinite"/></path>'
    )


def g_distiller(c: str) -> str:
    drops = "".join(
        f'<circle cx="60" cy="70" r="4" fill="{c}"><animate attributeName="cy" values="66;112" dur="1.4s" begin="{d}s" repeatCount="indefinite"/>'
        f'<animate attributeName="opacity" values="1;0" dur="1.4s" begin="{d}s" repeatCount="indefinite"/></circle>'
        for d in (0, 0.47, 0.94)
    )
    noise = "".join(
        f'<circle cx="{x}" cy="18" r="3" fill="#8a95a8"><animate attributeName="cy" values="10;44" dur="1.8s" begin="{b}s" repeatCount="indefinite"/>'
        f'<animate attributeName="cx" values="{x};60" dur="1.8s" begin="{b}s" repeatCount="indefinite"/></circle>'
        for x, b in ((24, 0), (44, .3), (76, .6), (96, .9), (34, 1.2), (86, 1.5))
    )
    return noise + f'<path d="M10 14 H110 L70 54 V66 H50 V54 Z" fill="none" stroke="{c}" stroke-width="5" stroke-linejoin="round"/>' + drops


def g_inspector(c: str) -> str:
    return (
        f'<circle cx="60" cy="60" r="52" fill="none" stroke="{c}" stroke-opacity=".35" stroke-width="2"/>'
        f'<circle cx="60" cy="60" r="34" fill="none" stroke="{c}" stroke-opacity=".35" stroke-width="2"/>'
        f'<circle cx="60" cy="60" r="16" fill="none" stroke="{c}" stroke-opacity=".35" stroke-width="2"/>'
        f'<g><path d="M60 60 L60 8 A52 52 0 0 1 105 34 Z" fill="{c}" opacity=".45"/>'
        f'<animateTransform attributeName="transform" type="rotate" from="0 60 60" to="360 60 60" dur="3s" repeatCount="indefinite"/></g>'
        + "".join(
            f'<circle cx="{x}" cy="{y}" r="4.5" fill="#fff"><animate attributeName="opacity" values="0;1;0" dur="3s" begin="{b}s" repeatCount="indefinite"/></circle>'
            for x, y, b in ((86, 30, .25), (30, 44, 2.2), (78, 92, 1.1), (44, 84, 1.6))
        )
    )


def g_knowledge(c: str) -> str:
    return (
        f'<path d="M8 22 Q34 12 58 24 V104 Q34 92 8 102 Z" fill="none" stroke="#c9d4e3" stroke-width="4"/>'
        f'<path d="M112 22 Q86 12 62 24 V104 Q86 92 112 102 Z" fill="none" stroke="#c9d4e3" stroke-width="4"/>'
        + "".join(f'<path d="M18 {y} H48" stroke="#8a95a8" stroke-width="3"/>' for y in (40, 52, 64, 76))
        + f'<g fill="none" stroke="{c}" stroke-width="6" stroke-linecap="round"><path d="M80 44 L70 60 L80 76"/><path d="M100 44 L110 60 L100 76"/>'
        f'<animate attributeName="opacity" values=".2;1;.2" dur="2s" repeatCount="indefinite"/></g>'
    )


def g_recorder(c: str) -> str:
    return (
        f'<rect x="8" y="22" width="104" height="76" rx="10" fill="#0b0f17" stroke="{c}" stroke-width="4"/>'
        f'<path d="M14 60 H34 L42 40 L52 82 L62 30 L72 74 L80 60 H106" fill="none" stroke="{c}" stroke-width="4" stroke-linejoin="round" stroke-dasharray="190" stroke-dashoffset="190">'
        f'<animate attributeName="stroke-dashoffset" values="190;0;0;-190" keyTimes="0;.5;.6;1" dur="2.6s" repeatCount="indefinite"/></path>'
        f'<circle cx="100" cy="32" r="5" fill="#ff3b3b"><animate attributeName="opacity" values="1;.1;1" dur="1s" repeatCount="indefinite"/></circle>'
    )


def g_indexer(c: str) -> str:
    nodes = [(60, 14), (24, 50), (96, 50), (12, 100), (46, 100), (80, 100), (108, 100)]
    edges = [(0, 1), (0, 2), (1, 3), (1, 4), (2, 5), (2, 6), (4, 5)]
    out = []
    for i, (a, b) in enumerate(edges):
        (x1, y1), (x2, y2) = nodes[a], nodes[b]
        out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#8a95a8" stroke-width="2.5"/>')
        out.append(
            f'<circle r="4" fill="{c}"><animate attributeName="cx" values="{x1};{x2}" dur="1.6s" begin="{i*0.23}s" repeatCount="indefinite"/>'
            f'<animate attributeName="cy" values="{y1};{y2}" dur="1.6s" begin="{i*0.23}s" repeatCount="indefinite"/></circle>'
        )
    for x, y in nodes:
        out.append(f'<circle cx="{x}" cy="{y}" r="8" fill="#0b0f17" stroke="{c}" stroke-width="3"/>')
    return "".join(out)


def g_scenario(c: str) -> str:
    out = [f'<circle cx="16" cy="60" r="9" fill="{c}"/>']
    for i, ang in enumerate(range(-60, 61, 20)):
        r = math.radians(ang)
        x2, y2 = 16 + 96 * math.cos(r), 60 + 96 * math.sin(r) * 0.6
        out.append(
            f'<path d="M16 60 Q{(16+x2)/2:.1f} {60 + (y2-60)*0.2:.1f} {x2:.1f} {y2:.1f}" fill="none" stroke="{c}" stroke-width="2.5" stroke-dasharray="120" stroke-dashoffset="120" opacity=".85">'
            f'<animate attributeName="stroke-dashoffset" values="120;0;0" keyTimes="0;.5;1" dur="2.8s" begin="{i*0.12}s" repeatCount="indefinite"/></path>'
        )
        color = "#ff3b3b" if i in (1, 5) else "#06d6a0"
        out.append(
            f'<circle cx="{x2:.1f}" cy="{y2:.1f}" r="5" fill="{color}" opacity="0"><animate attributeName="opacity" values="0;0;1;0" keyTimes="0;.45;.6;1" dur="2.8s" begin="{i*0.12}s" repeatCount="indefinite"/></circle>'
        )
    return "".join(out)


def g_verifier(c: str) -> str:
    return (
        f'<circle cx="60" cy="60" r="50" fill="none" stroke="{c}" stroke-width="4"/>'
        f'<circle cx="60" cy="60" r="32" fill="none" stroke="{c}" stroke-width="4" opacity=".6"/>'
        f'<circle cx="60" cy="60" r="14" fill="{c}"><animate attributeName="r" values="10;16;10" dur="1.6s" repeatCount="indefinite"/></circle>'
        f'<path d="M30 62 L52 84 L96 34" fill="none" stroke="#06d6a0" stroke-width="9" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="110" stroke-dashoffset="110">'
        f'<animate attributeName="stroke-dashoffset" values="110;110;0;0" keyTimes="0;.4;.6;1" dur="3s" repeatCount="indefinite"/></path>'
    )


def g_profiler(c: str) -> str:
    out = ['<path d="M6 112 H114" stroke="#8a95a8" stroke-width="3"/>']
    for i, (h, col) in enumerate([(50, "#8a95a8"), (92, c), (66, "#8a95a8"), (36, "#8a95a8")]):
        x = 12 + i * 26
        out.append(
            f'<rect x="{x}" y="{112-h}" width="18" height="{h}" rx="3" fill="{col}">'
            f'<animate attributeName="height" values="0;{h};{h}" keyTimes="0;.4;1" dur="3s" repeatCount="indefinite"/>'
            f'<animate attributeName="y" values="112;{112-h};{112-h}" keyTimes="0;.4;1" dur="3s" repeatCount="indefinite"/></rect>'
        )
    out.append(f'<text x="47" y="12" font-family="{FONT}" font-size="16" fill="{c}">★<animate attributeName="opacity" values="0;0;1" keyTimes="0;.45;1" dur="3s" repeatCount="indefinite"/></text>')
    return "".join(out)


def g_context(c: str) -> str:
    out = []
    rnd = random.Random(7)
    for i in range(14):
        x, y = rnd.randint(8, 112), rnd.randint(8, 112)
        keep = i % 4 == 0
        fill = c if keep else "#5b6678"
        end = "60 60" if keep else f"{x} {y}"
        out.append(
            f'<rect x="-5" y="-4" width="10" height="8" rx="2" fill="{fill}">'
            f'<animateTransform attributeName="transform" type="translate" values="{x} {y};{end};{x} {y}" dur="3.2s" begin="{i*0.05:.2f}s" repeatCount="indefinite"/>'
            + ("" if keep else '<animate attributeName="opacity" values="1;.15;1" dur="3.2s" repeatCount="indefinite"/>')
            + "</rect>"
        )
    out.append(f'<circle cx="60" cy="60" r="22" fill="none" stroke="{c}" stroke-width="3" stroke-dasharray="6 5">'
               '<animateTransform attributeName="transform" type="rotate" from="0 60 60" to="360 60 60" dur="6s" repeatCount="indefinite"/></circle>')
    return "".join(out)


def g_cloner(c: str) -> str:
    return (
        f'<rect x="10" y="20" width="62" height="62" rx="8" fill="none" stroke="#c9d4e3" stroke-width="4"/>'
        f'<g><rect x="10" y="20" width="62" height="62" rx="8" fill="{c}" fill-opacity=".18" stroke="{c}" stroke-width="4" stroke-dasharray="8 5"/>'
        f'<animateTransform attributeName="transform" type="translate" values="0 0;38 28;38 28;0 0" keyTimes="0;.4;.8;1" dur="3.2s" repeatCount="indefinite"/></g>'
        f'<path d="M26 40 h30 M26 52 h22 M26 64 h26" stroke="#c9d4e3" stroke-width="3"/>'
    )


def g_gui(c: str) -> str:
    return (
        f'<rect x="6" y="12" width="108" height="92" rx="8" fill="none" stroke="#c9d4e3" stroke-width="4"/>'
        f'<path d="M6 30 H114" stroke="#c9d4e3" stroke-width="3"/>'
        f'<circle cx="18" cy="21" r="3" fill="#ff5f57"/><circle cx="28" cy="21" r="3" fill="#febc2e"/><circle cx="38" cy="21" r="3" fill="#28c840"/>'
        f'<rect x="18" y="42" width="60" height="12" rx="3" fill="none" stroke="{c}" stroke-width="2.5"/>'
        f'<rect x="18" y="62" width="60" height="12" rx="3" fill="none" stroke="{c}" stroke-width="2.5"/>'
        f'<rect x="18" y="82" width="34" height="14" rx="4" fill="{c}"/>'
        f'<rect x="6" y="36" width="108" height="3" fill="{c}" opacity=".7"><animate attributeName="y" values="34;100;34" dur="3s" repeatCount="indefinite"/></rect>'
        f'<path d="M0 0 L0 18 L5 13 L9 22 L12 21 L8 12 L15 12 Z" fill="#fff" stroke="#0b0f17" stroke-width="1">'
        f'<animateTransform attributeName="transform" type="translate" values="96 46;40 88;40 88;96 46" keyTimes="0;.4;.7;1" dur="3s" repeatCount="indefinite"/></path>'
    )


def g_experiment(c: str) -> str:
    out = []
    for i, (dur, col) in enumerate([(2.1, "#8a95a8"), (1.5, c), (2.6, "#8a95a8")]):
        y = 22 + i * 32
        out.append(f'<rect x="8" y="{y}" width="104" height="16" rx="8" fill="#1a2230"/>')
        out.append(
            f'<rect x="8" y="{y}" width="0" height="16" rx="8" fill="{col}"><animate attributeName="width" values="0;104;104" keyTimes="0;{dur/3:.2f};1" dur="3s" repeatCount="indefinite"/></rect>'
        )
    out.append(f'<text x="104" y="68" font-size="22" text-anchor="middle" font-family="{FONT}">🏆<animate attributeName="opacity" values="0;0;1;1" keyTimes="0;.5;.55;1" dur="3s" repeatCount="indefinite"/></text>')
    return "".join(out)


def g_decision(c: str) -> str:
    pts = {"r": (60, 12), "a": (28, 52), "b": (92, 52), "c": (12, 100), "d": (44, 100), "e": (76, 100), "f": (108, 100)}
    edges = [("r", "a"), ("r", "b"), ("a", "c"), ("a", "d"), ("b", "e"), ("b", "f")]
    hot = {("r", "b"), ("b", "e")}
    out = []
    for a, b in edges:
        (x1, y1), (x2, y2) = pts[a], pts[b]
        if (a, b) in hot:
            out.append(
                f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{c}" stroke-width="5" stroke-dasharray="60" stroke-dashoffset="60">'
                f'<animate attributeName="stroke-dashoffset" values="60;0;0" keyTimes="0;.5;1" dur="2.4s" begin="{0 if a == "r" else 0.6}s" repeatCount="indefinite"/></line>'
            )
        out.insert(0, f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#5b6678" stroke-width="3"/>')
    for k, (x, y) in pts.items():
        shape = (f'<rect x="{x-9}" y="{y-9}" width="18" height="18" rx="3" transform="rotate(45 {x} {y})"' if k in "rab"
                 else f'<circle cx="{x}" cy="{y}" r="8"')
        fill = c if k == "e" else "#0b0f17"
        out.append(f'{shape} fill="{fill}" stroke="{c}" stroke-width="3"/>')
    out.append(f'<text x="76" y="122" font-size="11" text-anchor="middle" fill="{c}" font-family="{MONO}">p=0.94</text>')
    return "".join(out)


GLYPHS = {
    "skill-compiler": g_skill, "exception-engine": g_exception, "workflow-distiller": g_distiller,
    "state-inspector": g_inspector, "knowledge-compiler": g_knowledge, "flight-recorder": g_recorder,
    "code-indexer": g_indexer, "scenario-generator": g_scenario, "objective-verifier": g_verifier,
    "model-profiler": g_profiler, "context-optimizer": g_context, "environment-cloner": g_cloner,
    "gui-mapper": g_gui, "experiment-engine": g_experiment, "decision-distiller": g_decision,
}


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def card(idx: int, slug: str, name: str, tagline: str, tier: str, stage: str) -> str:
    accent, light, deep = TIERS[tier]
    stage_c = STAGE_COLORS[stage]
    words = name.split()
    # wrap long names onto two lines
    if len(name) > 22:
        mid = len(words) // 2 if len(words) > 2 else 1
        line1, line2 = " ".join(words[:mid]), " ".join(words[mid:])
    else:
        line1, line2 = name, ""
    title = (
        f'<text x="168" y="{80 if line2 else 92}" class="t">{esc(line1)}</text>'
        + (f'<text x="168" y="108" class="t">{esc(line2)}</text>' if line2 else "")
    )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 440 220" width="440" height="220" role="img" aria-label="{esc(name)}: {esc(tagline)}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#0d1320"/><stop offset="1" stop-color="#151b28"/></linearGradient>
    <linearGradient id="edge" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="{deep}"/><stop offset=".5" stop-color="{light}"/><stop offset="1" stop-color="{deep}"/>
      <animateTransform attributeName="gradientTransform" type="translate" values="-1 0;1 0" dur="3.5s" repeatCount="indefinite"/>
    </linearGradient>
    <radialGradient id="halo" cx=".2" cy=".45" r=".5"><stop offset="0" stop-color="{accent}" stop-opacity=".22"/><stop offset="1" stop-color="{accent}" stop-opacity="0"/></radialGradient>
    <style>
      .t {{ font: 700 21px {FONT}; fill: #eef3fb; }}
      .d {{ font: 400 13.5px {FONT}; fill: #9fb3c8; }}
      .n {{ font: 700 12px {MONO}; fill: {accent}; letter-spacing: 2px; }}
      .chip {{ font: 700 10px {FONT}; letter-spacing: 1.5px; }}
    </style>
  </defs>
  <rect x="2" y="2" width="436" height="216" rx="18" fill="url(#bg)"/>
  <rect x="2" y="2" width="436" height="216" rx="18" fill="url(#halo)"/>
  <rect x="2" y="2" width="436" height="216" rx="18" fill="none" stroke="url(#edge)" stroke-width="2.5"/>
  <g transform="translate(26 50)">{GLYPHS[slug](accent)}</g>
  <text x="168" y="44" class="n">IRON·{idx:02d}</text>
  {title}
  <text x="168" y="{140 if line2 else 124}" class="d">{esc(tagline)}</text>
  <g transform="translate(168 {160 if line2 else 146})">
    <rect width="{len(tier)*8+22}" height="22" rx="11" fill="{accent}" fill-opacity=".14" stroke="{accent}" stroke-opacity=".6"/>
    <text x="11" y="15" class="chip" fill="{accent}">{tier.upper()}</text>
    <rect x="{len(tier)*8+30}" width="{len(stage)*8+22}" height="22" rx="11" fill="{stage_c}" fill-opacity=".12" stroke="{stage_c}" stroke-opacity=".6"/>
    <text x="{len(tier)*8+41}" y="15" class="chip" fill="{stage_c}">{stage.upper()}</text>
  </g>
</svg>
'''


def loop_svg() -> str:
    """Orbit diagram: the four lifecycle stages around an agent core."""
    W, H, cx, cy, R = 1000, 640, 500, 320, 228
    order = ["Observe", "Prepare", "Test", "Learn"]
    by_stage = {s: [t for t in TOOLS if t[4] == s] for s in order}
    parts = []
    # stage arcs
    for i, stage in enumerate(order):
        a0, a1 = math.radians(-90 + i * 90 + 4), math.radians(-90 + (i + 1) * 90 - 4)
        x0, y0 = cx + (R + 46) * math.cos(a0), cy + (R + 46) * math.sin(a0)
        x1, y1 = cx + (R + 46) * math.cos(a1), cy + (R + 46) * math.sin(a1)
        col = STAGE_COLORS[stage]
        parts.append(
            f'<path d="M{x0:.1f} {y0:.1f} A{R+46} {R+46} 0 0 1 {x1:.1f} {y1:.1f}" fill="none" stroke="{col}" stroke-width="6" stroke-linecap="round" opacity=".85"/>'
        )
        lx, ly, anchor = {"Observe": (950, 64, "end"), "Prepare": (950, 600, "end"),
                          "Test": (50, 600, "start"), "Learn": (50, 64, "start")}[stage]
        n = len(by_stage[stage])
        parts.append(f'<text x="{lx}" y="{ly}" text-anchor="{anchor}" class="stage" fill="{col}">{stage.upper()}</text>'
                     f'<text x="{lx}" y="{ly+20}" text-anchor="{anchor}" class="cnt">{n} tools</text>')
    # nodes
    k = 0
    for i, stage in enumerate(order):
        tools = by_stage[stage]
        for j, t in enumerate(tools):
            ang = math.radians(-90 + i * 90 + (j + 1) * 90 / (len(tools) + 1))
            x, y = cx + R * math.cos(ang), cy + R * math.sin(ang)
            col = STAGE_COLORS[stage]
            parts.append(
                f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="{col}" stroke-opacity=".18" stroke-width="1.5"/>'
                f'<circle r="3" fill="{col}"><animate attributeName="cx" values="{cx};{x:.1f}" dur="2.4s" begin="{k*0.16:.2f}s" repeatCount="indefinite"/>'
                f'<animate attributeName="cy" values="{cy};{y:.1f}" dur="2.4s" begin="{k*0.16:.2f}s" repeatCount="indefinite"/>'
                f'<animate attributeName="opacity" values="0;1;0" dur="2.4s" begin="{k*0.16:.2f}s" repeatCount="indefinite"/></circle>'
            )
            short = t[1].replace("Universal ", "").replace("Executable ", "").replace("Synthetic ", "").replace("Agent ", "")
            short = short.replace("Semantic ", "").replace("Model ", "").replace("Parallel ", "")
            anchor = "start" if x > cx + 5 else ("end" if x < cx - 5 else "middle")
            dx = 20 if anchor == "start" else (-20 if anchor == "end" else 0)
            dy = 5 if anchor != "middle" else (-20 if y < cy else 30)
            parts.append(
                f'<g class="node" style="animation-delay:{k*0.2:.1f}s"><circle cx="{x:.1f}" cy="{y:.1f}" r="13" fill="#0b0f17" stroke="{col}" stroke-width="3"/>'
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{col}"/></g>'
                f'<text x="{x+dx:.1f}" y="{y+dy:.1f}" text-anchor="{anchor}" class="lbl">{esc(short)}</text>'
            )
            k += 1
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="The IronTools loop: Observe, Prepare, Test, Learn">
  <defs>
    <radialGradient id="bg" cx=".5" cy=".5" r=".7"><stop offset="0" stop-color="#162033"/><stop offset="1" stop-color="#07090f"/></radialGradient>
    <radialGradient id="core" cx=".5" cy=".5" r=".5"><stop offset="0" stop-color="#ffd166"/><stop offset=".55" stop-color="#ff8c1a"/><stop offset="1" stop-color="#e63900" stop-opacity="0"/></radialGradient>
    <style>
      .lbl {{ font: 600 15px {FONT}; fill: #dce6f2; }}
      .stage {{ font: 800 18px {FONT}; letter-spacing: 5px; }}
      .cnt {{ font: 400 13px {MONO}; fill: #6b7f96; }}
      .core {{ font: 900 20px {FONT}; fill: #0b0f17; letter-spacing: 2px; }}
      .node {{ animation: pop 3s ease-in-out infinite; transform-box: fill-box; transform-origin: center; }}
      @keyframes pop {{ 0%,100% {{ transform: scale(1); }} 50% {{ transform: scale(1.18); }} }}
    </style>
  </defs>
  <rect width="{W}" height="{H}" rx="24" fill="url(#bg)"/>
  <circle cx="{cx}" cy="{cy}" r="{R}" fill="none" stroke="#c9d4e3" stroke-opacity=".18" stroke-width="2" stroke-dasharray="4 10">
    <animateTransform attributeName="transform" type="rotate" from="0 {cx} {cy}" to="360 {cx} {cy}" dur="60s" repeatCount="indefinite"/>
  </circle>
  <circle r="7" fill="#ffd166"><animateMotion dur="9s" repeatCount="indefinite" path="M{cx} {cy-R} A{R} {R} 0 1 1 {cx-0.01} {cy-R}"/></circle>
  {"".join(parts)}
  <circle cx="{cx}" cy="{cy}" r="78" fill="url(#core)"><animate attributeName="r" values="70;84;70" dur="3s" repeatCount="indefinite"/></circle>
  <circle cx="{cx}" cy="{cy}" r="48" fill="#ffb347"/>
  <text x="{cx}" y="{cy-2}" text-anchor="middle" class="core">YOUR</text>
  <text x="{cx}" y="{cy+20}" text-anchor="middle" class="core">AGENT</text>
</svg>
'''


def divider_svg() -> str:
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 24" width="1200" height="24" role="presentation">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0" stop-color="#ff8c1a" stop-opacity="0"/>
      <stop offset=".3" stop-color="#ff8c1a"/>
      <stop offset=".5" stop-color="#ffd166"/>
      <stop offset=".7" stop-color="#4cc9f0"/>
      <stop offset="1" stop-color="#4cc9f0" stop-opacity="0"/>
    </linearGradient>
  </defs>
  <rect x="0" y="11" width="1200" height="2" fill="url(#g)" opacity=".55"/>
  <circle cy="12" r="4" fill="#ffd166">
    <animate attributeName="cx" values="60;1140;60" dur="7s" repeatCount="indefinite"/>
    <animate attributeName="r" values="3;5;3" dur="1.2s" repeatCount="indefinite"/>
  </circle>
</svg>
'''


# (kind, text): kind is "cmd" (typed), "out" (plain), "ok", "warn", "bad", "dim", "gap"
TERMINAL_SCRIPT = [
    ("cmd", "irontools-flight-recorder stats runs/*.jsonl"),
    ("out", "3 runs  statuses={'failure': 1, 'success': 2}  success rate 66.7%"),
    ("out", "tokens:   in 239  out 8  total 247"),
    ("warn", "tools:    12 calls, 1 errors (8.3%)"),
    ("gap", ""),
    ("cmd", "irontools-skill-compiler compile runs/ -o skills"),
    ("ok", "accepted  demo-invoice-success"),
    ("ok", "accepted  demo-invoice-variant"),
    ("bad", "rejected  demo-invoice-failure: run status is 'failure'"),
    ("out", "skill total-invoices-directory-write-report: 1 parameter(s) [dir]"),
    ("dim", "  1. s1 = list_files(path=params.dir)"),
    ("dim", "  2. for item in s1:  s2 = read_file(...); s3 = llm(...)"),
    ("gap", ""),
    ("cmd", "irontools-workflow-distiller analyze runs/support"),
    ("ok", "  cs1  extract_order_id   9 calls  REPLACE 100.0%  regex"),
    ("ok", "  cs8  order_total_usd    9 calls  REPLACE 100.0%  arithmetic"),
    ("dim", "  cs11 summarise_issue    9 calls  keep     free-form prose"),
    ("ok", "saved: 90/108 calls, 3,202 tokens, 28.4 s LLM latency"),
    ("gap", ""),
    ("cmd", "irontools-objective-verifier check-trace agent_run.jsonl"),
    ("bad", "# Claim cross-check: CLAIMED SUCCESS BUT FAILED"),
    ("warn", "- false claim: out/report.pdf was created (missing)"),
    ("warn", "- false claim: out/report.csv has 50 rows (12 data rows)"),
]


def terminal_svg() -> str:
    lh, top, left = 21, 66, 26
    W = 960
    H = top + lh * len(TERMINAL_SCRIPT) + 30
    colors = {"out": "#c9d4e3", "ok": "#06d6a0", "warn": "#ffd166", "bad": "#ff6b6b", "dim": "#7f8ea3", "cmd": "#eef3fb"}
    # timeline
    t, events = 0.6, []
    for kind, text in TERMINAL_SCRIPT:
        if kind == "cmd":
            t += 0.5
            dur = max(0.6, len(text) * 0.035)
            events.append((t, dur))
            t += dur + 0.25
        elif kind == "gap":
            events.append((t, 0))
            t += 0.2
        else:
            events.append((t, 0))
            t += 0.16
    total = t + 4.0
    lines = []
    for i, ((kind, text), (start, dur)) in enumerate(zip(TERMINAL_SCRIPT, events)):
        if kind == "gap":
            continue
        y = top + i * lh
        a = start / total
        hold = (total - 0.6) / total
        if kind == "cmd":
            w = len(text) * 9.0 + 30
            b = (start + dur) / total
            cid = f"c{i}"
            lines.append(
                f'<clipPath id="{cid}"><rect x="{left}" y="{y-16}" height="{lh}" width="0">'
                f'<animate attributeName="width" values="0;0;{w:.0f};{w:.0f};0" keyTimes="0;{a:.4f};{b:.4f};{hold:.4f};1" dur="{total:.1f}s" repeatCount="indefinite"/></rect></clipPath>'
                f'<g clip-path="url(#{cid})"><text x="{left}" y="{y}" class="ln"><tspan fill="#ff8c1a">❯</tspan> <tspan fill="{colors[kind]}">{esc(text)}</tspan></text></g>'
            )
        else:
            a2 = min(a + 0.004, hold)
            lines.append(
                f'<text x="{left}" y="{y}" class="ln" fill="{colors[kind]}" opacity="0">{esc(text)}'
                f'<animate attributeName="opacity" values="0;0;1;1;0" keyTimes="0;{a:.4f};{a2:.4f};{hold:.4f};1" dur="{total:.1f}s" repeatCount="indefinite"/></text>'
            )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="Terminal session: record, compile a skill, distill LLM calls, verify claims">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#0d1320"/><stop offset="1" stop-color="#090c14"/></linearGradient>
    <style>.ln {{ font: 14.5px {MONO}; white-space: pre; }} .ttl {{ font: 600 13px {FONT}; fill: #7f8ea3; }}</style>
  </defs>
  <rect x="1" y="1" width="{W-2}" height="{H-2}" rx="14" fill="url(#bg)" stroke="#263247" stroke-width="2"/>
  <rect x="1" y="1" width="{W-2}" height="36" rx="14" fill="#141b29"/>
  <rect x="1" y="24" width="{W-2}" height="13" fill="#141b29"/>
  <circle cx="24" cy="19" r="6" fill="#ff5f57"/><circle cx="44" cy="19" r="6" fill="#febc2e"/><circle cx="64" cy="19" r="6" fill="#28c840"/>
  <text x="{W/2}" y="24" text-anchor="middle" class="ttl">irontools — the loop, live</text>
  {''.join(lines)}
</svg>
"""


def main() -> None:
    cards = ASSETS / "cards"
    cards.mkdir(parents=True, exist_ok=True)
    for i, t in enumerate(TOOLS, 1):
        (cards / f"{t[0]}.svg").write_text(card(i, *t), encoding="utf-8", newline="\n")
    (ASSETS / "loop.svg").write_text(loop_svg(), encoding="utf-8", newline="\n")
    (ASSETS / "divider.svg").write_text(divider_svg(), encoding="utf-8", newline="\n")
    (ASSETS / "terminal.svg").write_text(terminal_svg(), encoding="utf-8", newline="\n")
    print(f"wrote {len(TOOLS)} cards, loop.svg, divider.svg, terminal.svg")


if __name__ == "__main__":
    main()
