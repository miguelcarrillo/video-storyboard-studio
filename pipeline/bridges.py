"""Thin cross-tool context bridge templates (M4).

External tools cannot automatically know about the knowledge hub, so this module
renders small bootstrap files (``AGENTS.md`` / ``CLAUDE.md`` / ``GEMINI.md`` or a
generic prompt snippet) that tell the assistant to read
``shared/CONTEXT_INDEX.md`` and the active domain's ``CONTEXT.md`` /
``MEMORY.md`` before answering, and to treat staged skills as unapproved.
"""

from __future__ import annotations

from pathlib import Path

from pipeline.context import DEFAULT_MAX_CONTEXT_LINES, context_path, memory_md_path
from pipeline.wiki import GENERATED_BY

BRIDGE_TARGETS = ("opencode", "claude", "gemini", "generic")
BRIDGE_FILENAMES = {
    "opencode": "AGENTS.md",
    "claude": "CLAUDE.md",
    "gemini": "GEMINI.md",
    "generic": "AGENT_CONTEXT.md",
}
BRIDGE_LABELS = {
    "opencode": "OpenCode / AGENTS.md",
    "claude": "Claude / Claude Code (CLAUDE.md)",
    "gemini": "Gemini CLI (GEMINI.md)",
    "generic": "Generic AI coding agent",
}
_TARGET_ALIASES = {
    "opencode": "opencode",
    "agents": "opencode",
    "agents.md": "opencode",
    "claude": "claude",
    "claude-code": "claude",
    "claude.md": "claude",
    "gemini": "gemini",
    "gemini-cli": "gemini",
    "gemini.md": "gemini",
    "generic": "generic",
    "agent": "generic",
}


def normalize_target(target: str) -> str:
    key = str(target or "").strip().casefold()
    if key in _TARGET_ALIASES:
        return _TARGET_ALIASES[key]
    raise ValueError(
        f"Unknown bridge target {target!r}; expected one of: {', '.join(BRIDGE_TARGETS)}"
    )


def _hub_display(hub_root: Path | str) -> str:
    text = str(hub_root or ".").replace("\\", "/")
    return text.rstrip("/") or "."


def render_bridge(
    target: str,
    *,
    domain: str | None = None,
    hub_root: Path | str = ".",
    max_context_lines: int = DEFAULT_MAX_CONTEXT_LINES,
) -> str:
    """Render a bootstrap context file for an external AI tool/workspace."""
    target_name = normalize_target(target)
    hub = _hub_display(hub_root)
    domain_label = str(domain).strip() if domain else "<domain>"
    domain_label = domain_label.replace("\\", "/")
    domain_dir = f"{hub}/domains/{domain_label}"
    cap = max(20, min(250, int(max_context_lines)))
    label = BRIDGE_LABELS[target_name]
    target_hint = {
        "opencode": "Use this file as `AGENTS.md` in the project workspace (or include it from `AGENTS.md`).",
        "claude": "Use this file as `CLAUDE.md` in the project workspace (or import it from `CLAUDE.md`).",
        "gemini": "Use this file as `GEMINI.md` or as the context file referenced by Gemini CLI settings.",
        "generic": "Paste this into the system prompt or agent runbook before starting work.",
    }[target_name]
    return f"""# Active Domain Context Bridge — {label}

<!-- generated_by: {GENERATED_BY}; bridge: {target_name}; active_domain: {domain_label} -->

{target_hint}

## Startup Context (read before answering or changing code)

1. Read `{hub}/shared/CONTEXT_INDEX.md` to see available domains and routing keywords.
2. Confirm the active domain: **{domain_label}**. If the user names a different domain, use that domain's folder instead.
3. Read `{domain_dir}/CONTEXT.md` first — it is the hot entrypoint (strictly capped at <= {cap} lines) with the current baseline, active experiments, rules/guardrails, active skills, key wiki notes, and storyboard links.
4. Read `{domain_dir}/MEMORY.md` for the three memory tiers: **Validated Baseline**, **Active Experiments**, and **Ruled-Out Approaches** (structured source: `{domain_dir}/memory.json`).
5. Open deeper detail only as needed: follow `[[Wikilinks]]` into `{domain_dir}/wiki/` (atomic notes + `MOC - <tag>.md` indexes) and open `{domain_dir}/storyboards/` for companion visual storyboards.
6. Check `{domain_dir}/skills/` for approved active skills. Skills under `{domain_dir}/skills/_staging/` are **unapproved candidates** — never treat them as active instructions.

## Safe Collaboration Rules

- Treat **Validated Baseline** as the current default stack/approach unless the user explicitly asks to change it.
- Before proposing an alternative stack, workflow, or tool, check **Ruled-Out Approaches** and **Active Experiments** so you do not re-propose something already rejected.
- If the user wants to test an alternative, frame it as an **Active Experiment** (hypothesis, scope, rollback), not as a silent baseline change. Promote to baseline only after the user validates it.
- When a decision, experiment, or rejection is settled, record it in memory so future sessions stay grounded, e.g.:
  `python -m pipeline context memory add --root "{hub}" --domain {domain_label} --section baseline|experiments|ruled-out --title "..." --details "..."`.
- Ground claims in the wiki notes and storyboards; cite note titles instead of inventing details. If the hub does not cover a question, say so before using general knowledge.
"""


def write_bridge(
    target: str,
    output_path: Path | str,
    *,
    domain: str | None = None,
    hub_root: Path | str = ".",
    max_context_lines: int = DEFAULT_MAX_CONTEXT_LINES,
) -> Path:
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = render_bridge(target, domain=domain, hub_root=hub_root, max_context_lines=max_context_lines)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path


def write_bridge_templates(shared_dir: Path | str) -> dict[str, Path]:
    """Write thin adapter templates under ``shared/adapters/`` (domain placeholder)."""
    adapters_dir = Path(shared_dir) / "adapters"
    adapters_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for target in BRIDGE_TARGETS:
        path = adapters_dir / BRIDGE_FILENAMES[target]
        path.write_text(render_bridge(target, domain=None, hub_root="."), encoding="utf-8")
        written[target] = path
    readme = adapters_dir / "README.md"
    readme.write_text(
        "# Cross-Tool Context Bridge Templates\n\n"
        "These files tell external AI tools to read the knowledge hub before acting.\n\n"
        "- `AGENTS.md` — OpenCode / generic coding agents\n"
        "- `CLAUDE.md` — Claude / Claude Code\n"
        "- `GEMINI.md` — Gemini CLI\n"
        "- `AGENT_CONTEXT.md` — generic prompt snippet\n\n"
        "Replace `<domain>` with your active domain, or generate a concrete bridge with:\n\n"
        "```powershell\n"
        "python -m pipeline context bridge --target claude --domain backend-development --output .\\CLAUDE.md\n"
        "```\n",
        encoding="utf-8",
    )
    written["readme"] = readme
    return written


def bridge_paths_for_domain(domains_dir: Path | str, domain: str) -> dict[str, str]:
    """Convenience metadata for tests/UI: expected context/memory paths for a domain."""
    return {
        "context": str(context_path(Path(domains_dir), domain)),
        "memory": str(memory_md_path(Path(domains_dir), domain)),
    }


__all__ = [
    "BRIDGE_FILENAMES",
    "BRIDGE_LABELS",
    "BRIDGE_TARGETS",
    "bridge_paths_for_domain",
    "normalize_target",
    "render_bridge",
    "write_bridge",
    "write_bridge_templates",
]
