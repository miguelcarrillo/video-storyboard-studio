"""CLI for M4 context/memory/skills/bridges: ``python -m pipeline context``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pipeline import bridges as bridge_core
from pipeline import context as context_core
from pipeline import inbox as inbox_core
from pipeline import skills as skills_core


def _resolve(root: Path, value: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else Path(root) / path


def _add_hub_args(parser: argparse.ArgumentParser, *, include_inbox: bool = False) -> None:
    parser.add_argument("--root", type=Path, default=Path("."), help="Knowledge hub root directory.")
    if include_inbox:
        parser.add_argument("--inbox-dir", type=Path, default=Path("inbox"))
        parser.add_argument("--processed-dir", type=Path, default=Path("processed"))
    parser.add_argument("--domains-dir", type=Path, default=Path("domains"))
    parser.add_argument("--shared-dir", type=Path, default=Path("shared"))
    parser.add_argument("--work-dir", type=Path, default=Path("work"))
    parser.add_argument("--state-file", type=Path, default=Path("state.json"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pipeline context",
        description=(
            "M4 domain context & memory tiers, staged/active skills, and cross-tool AI context bridges."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Scaffold hub layout, adapter templates and starter context for domains.")
    _add_hub_args(init_p, include_inbox=True)
    init_p.add_argument("--domain", action="append", default=[], help="Domain to seed/refresh (repeatable).")
    init_p.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)

    sync_p = sub.add_parser("sync", help="Refresh memory, staged skills, MEMORY.md and CONTEXT.md.")
    _add_hub_args(sync_p)
    sync_p.add_argument("--domain", action="append", default=[], help="Domain to sync (repeatable; default: all domains).")
    sync_p.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)
    sync_p.add_argument("--bridges", action="store_true", help="Also refresh shared/adapters bridge templates.")
    sync_p.add_argument("--json", action="store_true", help="Print the summary as JSON.")

    memory_p = sub.add_parser("memory", help="Manage structured domain memory entries.")
    memory_sub = memory_p.add_subparsers(dest="memory_command", required=True)
    mem_add = memory_sub.add_parser("add", help="Add or update a memory entry and refresh context files.")
    _add_hub_args(mem_add)
    mem_add.add_argument("--domain", required=True)
    mem_add.add_argument("--section", required=True, help="baseline | experiments | ruled-out (aliases accepted).")
    mem_add.add_argument("--title", required=True)
    mem_add.add_argument("--details", default="")
    mem_add.add_argument("--source", action="append", default=[])
    mem_add.add_argument("--tag", action="append", default=[])
    mem_add.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)

    mem_list = memory_sub.add_parser("list", help="List memory entries for a domain.")
    _add_hub_args(mem_list)
    mem_list.add_argument("--domain", required=True)
    mem_list.add_argument("--json", action="store_true")

    mem_remove = memory_sub.add_parser("remove", help="Remove a memory entry and refresh context files.")
    _add_hub_args(mem_remove)
    mem_remove.add_argument("--domain", required=True)
    mem_remove.add_argument("--section", required=True)
    mem_remove.add_argument("--entry", required=True, help="Entry id or title.")
    mem_remove.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)

    skills_p = sub.add_parser("skills", help="Review, sync, approve or reject staged skills.")
    skills_sub = skills_p.add_subparsers(dest="skills_command", required=True)
    sk_list = skills_sub.add_parser("list", help="List active/staged/rejected skills.")
    _add_hub_args(sk_list)
    sk_list.add_argument("--domain", default=None)
    sk_list.add_argument("--json", action="store_true")

    sk_sync = skills_sub.add_parser("sync", help="Detect recurring patterns and stage candidates.")
    _add_hub_args(sk_sync)
    sk_sync.add_argument("--domain", action="append", default=[])
    sk_sync.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)
    sk_sync.add_argument("--json", action="store_true")

    sk_approve = skills_sub.add_parser("approve", help="Promote a staged skill to active (human approval).")
    _add_hub_args(sk_approve)
    sk_approve.add_argument("--domain", required=True)
    sk_approve.add_argument("--slug", required=True)
    sk_approve.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)

    sk_reject = skills_sub.add_parser("reject", help="Reject a staged skill (kept for audit, never re-staged).")
    _add_hub_args(sk_reject)
    sk_reject.add_argument("--domain", required=True)
    sk_reject.add_argument("--slug", required=True)
    sk_reject.add_argument("--reason", default="")
    sk_reject.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)

    bridge_p = sub.add_parser("bridge", help="Render/write a concrete bridge file for a domain and tool.")
    bridge_p.add_argument("--target", default="opencode", help="opencode | claude | gemini | generic")
    bridge_p.add_argument("--domain", required=True)
    bridge_p.add_argument("--root", type=Path, default=Path("."), help="Hub root used in path references.")
    bridge_p.add_argument("--hub-root", default=None, help="Override hub root string written into the bridge (default: --root).")
    bridge_p.add_argument("--output", type=Path, default=None, help="Output file (prints to stdout when omitted).")
    bridge_p.add_argument("--max-context-lines", type=int, default=context_core.DEFAULT_MAX_CONTEXT_LINES)

    bridges_p = sub.add_parser("bridges", help="Write thin adapter templates under shared/adapters/.")
    _add_hub_args(bridges_p)
    bridges_p.add_argument("--json", action="store_true")

    return parser


def _domains_dir(args: argparse.Namespace) -> Path:
    return _resolve(args.root, args.domains_dir)


def _shared_dir(args: argparse.Namespace) -> Path:
    return _resolve(args.root, args.shared_dir)


def _print_sync_summaries(summaries: list[dict[str, Any]], as_json: bool) -> None:
    if as_json:
        print(json.dumps(summaries, ensure_ascii=False, indent=2))
        return
    if not summaries:
        print("No domains to sync.")
        return
    for summary in summaries:
        print(
            f"[{summary['domain']}] context {summary['context_action']} ({summary['context_lines']} lines) · "
            f"memory {summary['memory_action']} (baseline={summary['memory']['baseline']}, "
            f"experiments={summary['memory']['experiments']}, ruled_out={summary['memory']['ruled_out']}) · "
            f"skills active={summary['active_skills']} staged={summary['staged_skills']} · "
            f"wiki={summary['wiki_notes']} storyboards={summary['storyboards']}"
        )


def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        request = inbox_core.InboxRequest(
            root=args.root,
            inbox_dir=args.inbox_dir,
            processed_dir=args.processed_dir,
            domains_dir=args.domains_dir,
            shared_dir=args.shared_dir,
            work_dir=args.work_dir,
            state_file=args.state_file,
        )
        layout = inbox_core.init_hub(request, domains=args.domain or None)
        written = bridge_core.write_bridge_templates(request.shared_path)
        summaries = context_core.sync_domains(
            request.domains_path,
            domains=args.domain or None,
            max_context_lines=args.max_context_lines,
        )
        print(f"Knowledge hub context ready at {layout['root']}")
        for key in ("context_index", "state_file"):
            print(f"  {key}: {layout['paths'][key]}")
        for target, path in written.items():
            print(f"  adapter[{target}]: {path}")
        _print_sync_summaries(summaries, as_json=False)
        return 0

    if args.command == "sync":
        summaries = context_core.sync_domains(
            _domains_dir(args),
            domains=args.domain or None,
            max_context_lines=args.max_context_lines,
        )
        if args.bridges:
            bridge_core.write_bridge_templates(_shared_dir(args))
        _print_sync_summaries(summaries, as_json=args.json)
        return 0

    if args.command == "memory":
        domains_dir = _domains_dir(args)
        if args.memory_command == "add":
            result = context_core.add_memory_entry(
                domains_dir,
                args.domain,
                args.section,
                args.title,
                details=args.details,
                sources=args.source,
                tags=args.tag,
            )
            summary = context_core.sync_domain_context(
                domains_dir,
                args.domain,
                max_context_lines=args.max_context_lines,
            )
            print(
                f"{result['action']} memory [{result['section']}] {result['entry']['id']}: "
                f"{result['entry']['title']} (context {summary['context_action']}, {summary['context_lines']} lines)"
            )
            return 0
        if args.memory_command == "list":
            memory = context_core.load_memory(domains_dir, args.domain)
            if args.json:
                print(json.dumps(memory, ensure_ascii=False, indent=2))
                return 0
            print(f"Memory — {memory['domain']} (updated {memory.get('updated_at') or 'never'})")
            for section in context_core.MEMORY_SECTIONS:
                entries = memory.get(section) or []
                print(f"\n## {context_core.MEMORY_SECTION_TITLES[section]} ({len(entries)})")
                if not entries:
                    print("  (none)")
                for entry in entries:
                    print(f"  - [{entry['id']}] **{entry['title']}**" + (f" — {entry['details']}" if entry.get("details") else ""))
                    if entry.get("sources"):
                        print(f"      sources: {', '.join(entry['sources'])}")
            return 0
        if args.memory_command == "remove":
            removed = context_core.remove_memory_entry(domains_dir, args.domain, args.section, args.entry)
            if not removed:
                print(f"Memory entry not found: {args.entry}", file=sys.stderr)
                return 1
            summary = context_core.sync_domain_context(
                domains_dir,
                args.domain,
                max_context_lines=args.max_context_lines,
            )
            print(f"Removed memory entry {args.entry} (context {summary['context_action']})")
            return 0

    if args.command == "skills":
        domains_dir = _domains_dir(args)
        if args.skills_command == "list":
            records = skills_core.list_skills(domains_dir, args.domain)
            if args.json:
                payload = [{k: v for k, v in record.items() if k not in ("text", "body", "path")} | {"path": str(record["path"])} for record in records]
                print(json.dumps(payload, ensure_ascii=False, indent=2))
                return 0
            if not records:
                print("No skills found.")
                return 0
            for record in records:
                print(
                    f"[{record['status']}] {record['domain']}/{record['slug']} — {record['title']} "
                    f"({record['path']})"
                )
            return 0
        if args.skills_command == "sync":
            summaries = context_core.sync_domains(
                domains_dir,
                domains=args.domain or None,
                max_context_lines=args.max_context_lines,
            )
            if args.json:
                print(json.dumps(summaries, ensure_ascii=False, indent=2))
                return 0
            for summary in summaries:
                skill_summary = summary["skills"]
                print(
                    f"[{summary['domain']}] candidates={skill_summary['candidates']} "
                    f"created={skill_summary['created']} updated={skill_summary['updated']} "
                    f"unchanged={skill_summary['unchanged']} skipped={skill_summary['skipped']}"
                )
            return 0
        if args.skills_command == "approve":
            record = skills_core.promote_skill(domains_dir, args.domain, args.slug)
            summary = context_core.sync_domain_context(
                domains_dir,
                args.domain,
                max_context_lines=args.max_context_lines,
            )
            print(
                f"Approved skill {record['domain']}/{record['slug']} -> {record['path']} "
                f"(context {summary['context_action']})"
            )
            return 0
        if args.skills_command == "reject":
            record = skills_core.reject_skill(domains_dir, args.domain, args.slug, reason=args.reason)
            summary = context_core.sync_domain_context(
                domains_dir,
                args.domain,
                max_context_lines=args.max_context_lines,
            )
            print(
                f"Rejected skill {record['domain']}/{record['slug']} -> {record['path']} "
                f"(context {summary['context_action']})"
            )
            return 0

    if args.command == "bridge":
        hub_root = args.hub_root if args.hub_root is not None else str(args.root)
        if args.output is None:
            print(
                bridge_core.render_bridge(
                    args.target,
                    domain=args.domain,
                    hub_root=hub_root,
                    max_context_lines=args.max_context_lines,
                )
            )
            return 0
        path = bridge_core.write_bridge(
            args.target,
            args.output,
            domain=args.domain,
            hub_root=hub_root,
            max_context_lines=args.max_context_lines,
        )
        print(f"Wrote bridge -> {path}")
        return 0

    if args.command == "bridges":
        written = bridge_core.write_bridge_templates(_shared_dir(args))
        if args.json:
            print(json.dumps({key: str(value) for key, value in written.items()}, ensure_ascii=False, indent=2))
        else:
            for target, path in written.items():
                print(f"Wrote {target} bridge template -> {path}")
        return 0

    parser.print_help()
    return 2


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    except SystemExit:
        raise
    except Exception as exc:
        print(f"Context command failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
