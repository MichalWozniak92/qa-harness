"""qa.py commands for project knowledge (0.5.7): the application code the roles read and the app knowledge registry."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import run_folder
from scripts.common import ROOT, HarnessError, read_json


def _run(ref: str | None) -> Path | None:
    return run_folder.resolve_run(ROOT, ref) if ref else None


def cmd_app_repo(args) -> int:
    from scripts import app_repo
    if args.op == "sync":
        record = app_repo.sync(_run(args.run), ROOT, pull=not args.no_pull)
        print(app_repo.summary(record))
        return 3 if record["status"] in {"blocked", "behind"} else 0
    if args.op == "changed":
        names = app_repo.changed_files(_run(args.run), args.area, ROOT)
        print("\n".join(names) if names else "No file of these areas changed since the code map's commit.")
        return 0
    state = app_repo.status(ROOT)
    print(json.dumps(state, ensure_ascii=False, indent=2))
    return 0


def cmd_knowledge(args) -> int:
    from scripts import app_knowledge as knowledge
    run_dir = _run(getattr(args, "run", None))
    if args.op == "list":
        entries = knowledge.entries_for(ROOT, args.area or None, args.platform)
        print(json.dumps(entries, ensure_ascii=False, indent=2) if args.json else knowledge.render_list(entries))
    elif args.op == "propose":
        added = knowledge.propose(ROOT, run_dir, [{"area": args.area, "kind": args.kind, "platform": args.platform,
                                                   "text": args.text}], args.source)
        print(knowledge.render_pending(added) if added else "Already known or already proposed: nothing added.")
    elif args.op == "propose-file":
        items = read_json(Path(args.file))
        items = items.get("proposals", items) if isinstance(items, dict) else items
        if not isinstance(items, list):
            raise HarnessError("The file holds a list of {area, kind, platform, text} items")
        added = knowledge.propose(ROOT, run_dir, items, args.source)
        print(f"{len(added)} proposals added ({knowledge.proposals_path(ROOT, run_dir)}).")
    elif args.op == "pending":
        print(knowledge.render_pending(knowledge.pending(ROOT, run_dir)))
    elif args.op == "accept":
        if not args.all and not args.id and not args.reject and not args.edit:
            raise HarnessError("Name the proposals: --all, --id P-<n> (repeat), --reject P-<n>, --edit P-<n>=<text>")
        edits = dict(item.split("=", 1) for item in args.edit or [])
        report = knowledge.accept(ROOT, run_dir, args.by, None if args.all else list(args.id or []), args.reject, edits)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.op == "retire":
        entry = knowledge.retire(ROOT, args.entry, args.reason, args.by)
        print(f"{entry['id']} retired: {entry['retired']}")
    return 0


def register(sub) -> None:
    s = sub.add_parser("app-repo", help="The application code the roles read: sync (fetch, fast-forward pull, record), "
                                        "changed files per area, code map state")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("sync"); o.add_argument("run"); o.add_argument("--no-pull", action="store_true")
    o = ops.add_parser("changed"); o.add_argument("run"); o.add_argument("--area", action="append", required=True)
    ops.add_parser("status")
    s.set_defaults(handler=cmd_app_repo)

    from scripts.app_knowledge import KINDS
    s = sub.add_parser("knowledge", help="App knowledge registry (docs/app-knowledge.json): list, propose, accept, retire")
    ops = s.add_subparsers(dest="op", required=True)
    o = ops.add_parser("list"); o.add_argument("--area", action="append"); o.add_argument("--platform", choices=["ios", "android", "web"])
    o.add_argument("--json", action="store_true")
    o = ops.add_parser("propose"); o.add_argument("--run"); o.add_argument("--area", default="general")
    o.add_argument("--kind", choices=KINDS, required=True); o.add_argument("--platform", choices=["all", "ios", "android", "web"], default="all")
    o.add_argument("--text", required=True); o.add_argument("--source", required=True, help="tester, or where the fact comes from")
    o = ops.add_parser("propose-file"); o.add_argument("file"); o.add_argument("--run")
    o.add_argument("--source", required=True)
    o = ops.add_parser("pending"); o.add_argument("--run")
    o = ops.add_parser("accept"); o.add_argument("--run"); o.add_argument("--by", required=True)
    o.add_argument("--all", action="store_true"); o.add_argument("--id", action="append")
    o.add_argument("--reject", action="append"); o.add_argument("--edit", action="append", metavar="P-<n>=<text>")
    o = ops.add_parser("retire"); o.add_argument("entry"); o.add_argument("--reason", required=True); o.add_argument("--by", required=True)
    s.set_defaults(handler=cmd_knowledge)
