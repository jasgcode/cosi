const groups = {
  "Start here": [
    ["Getting started", "index", "docs/index.md"],
    ["Compare two handoffs", "handoff", "docs/researcher.md"],
    ["Compare policies in Python", "python", "docs/python.md"],
    ["Agent CLI", "agent", "docs/agent.md"],
  ],
  "Robot packs": [
    ["Choose a pack", "packs", "docs/reference/pack-design.md"],
    ["UR7e observations", "ur7e", "packs/ur7e/README.md"],
    ["RealSense observations", "realsense", "packs/realsense/README.md"],
    ["MuJoCo and Isaac", "sim", "packs/sim/README.md"],
    ["Embodied First Exam", "efe", "packs/efe/README.md"],
    ["Inspect the cell in RViz", "rviz", "packs/rviz/README.md"],
  ],
  "System design": [
    ["How handoffs work", "concepts", "docs/concepts.md"],
    ["Architecture", "architecture", "docs/architecture.md"],
    ["Command lifecycle", "lifecycle", "docs/reference/command-lifecycle.md"],
    ["Streaming observations", "streaming", "docs/reference/observation-streaming.md"],
    ["Implementation decisions", "decisions", "docs/implementation-decision-tree.md"],
  ],
  "Engineering decisions": [
    ["One supervisor per cell", "decisions/supervisor", "docs/decisions/0001-modular-monolith.md"],
    ["Replayable decisions", "decisions/kernel", "docs/decisions/0002-pure-decision-kernel.md"],
    ["Realtime evaluation", "decisions/realtime", "docs/decisions/0003-realtime-first.md"],
    ["Typed action IR", "decisions/action-ir", "docs/decisions/0004-typed-action-ir.md"],
    ["Observable evidence", "decisions/evidence", "docs/decisions/0005-observable-evidence.md"],
  ],
  Development: [
    ["Contributing", "contributing", "CONTRIBUTING.md"],
    ["Commands and model checks", "verification", "docs/reference/verification.md"],
  ],
}

export const pages = new Map(
  Object.values(groups).flat().map(([, slug, file]) => [file, slug]),
)

export const sidebar = Object.entries(groups).map(([label, items]) => ({
  label,
  items: items.map(([label, slug]) => ({ label, slug })),
}))
