"""Command-line entry point.

``record`` commands (Feature 1, the version record):

* ``record preview PATH...`` — show the record that *would* be made. Saves nothing.
  Use it on pull requests.
* ``record create PATH...`` — save a new version for each agent whose content changed.
  Use it after a merge to ``main``.
* ``record list AGENT`` / ``record show AGENT VERSION`` — read saved records.

"What changed" (Feature 2, ADR 0010):

* ``record diff AGENT [FROM [TO]]`` — compare two saved versions (default: the newest
  against the one before it).
* ``record diff --current PATH...`` — what *would* change: the folder as it is now
  against the newest saved version. Use it on pull requests.
* ``record changelog AGENT`` — the running record: what changed in every version.

All three take ``--format text|markdown|json``. ``record diff --exit-code`` exits 1 when
something changed, like ``git diff --exit-code``.

``audit`` commands (the audit log, ADR 0009):

* ``audit list`` — events, optionally for one agent or a date range.
* ``audit verify`` — check the hash chain, and that events and records match.
* ``audit export`` — events as CSV for a spreadsheet.

``record create`` logs one event per agent: created, unchanged or refused. It saves all
new records and events together, and exits 1 if any agent was refused.

``PATH`` is an agent folder (one with ``agent.toml``) or any folder above it; every
agent found below it is handled (several agents per repository are fine).

Exit codes: 0 = OK, 1 = a problem was found (invalid manifest, secret-looking value,
store error), 2 = the command was typed wrongly.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import ValidationError

from consolidated_agent_release_deployment import __version__
from consolidated_agent_release_deployment import changes_render as render
from consolidated_agent_release_deployment.audit import (
    AuditEvent,
    EventDraft,
    created_event,
    to_csv,
    to_markdown,
    verify,
)
from consolidated_agent_release_deployment.changes import (
    ChangeSummary,
    Reader,
    compare,
    folder_reader,
    git_reader,
    no_reader,
)
from consolidated_agent_release_deployment.gitutil import GitError, git, repo_root
from consolidated_agent_release_deployment.manifest import ManifestError
from consolidated_agent_release_deployment.secret_scan import Finding, scan_settings, scan_text
from consolidated_agent_release_deployment.source import detect_source, write_github_summary
from consolidated_agent_release_deployment.store import (
    DEFAULT_BRANCH,
    DirectoryStore,
    GitBranchStore,
    RecordStore,
    StoreError,
)
from consolidated_agent_release_deployment.version_record import (
    ContentError,
    VersionRecord,
    fingerprint,
    load_agent,
    new_record,
)

SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__"})


class CliError(Exception):
    """A problem to show the user as one clear message (exit code 1)."""


# ---------- finding agents ----------


def discover_agents(paths: Sequence[Path]) -> list[Path]:
    """Agent folders at or below each path, without duplicates, in a stable order."""
    found: set[Path] = set()
    for path in paths:
        if not path.is_dir():
            raise CliError(f"{path}: not a folder")
        if (path / "agent.toml").is_file():
            found.add(path.resolve())
            continue
        for manifest in path.rglob("agent.toml"):
            if not SKIP_DIRS & set(manifest.relative_to(path).parts):
                found.add(manifest.parent.resolve())
    if not found:
        raise CliError("no agent.toml found in: " + ", ".join(str(p) for p in paths))
    return sorted(found)


# ---------- building and checking ----------


def build_record(
    agent_dir: Path,
    store: RecordStore | None,
    env: Mapping[str, str],
    now: datetime | None = None,
) -> tuple[VersionRecord, VersionRecord | None]:
    """The record for this folder, and the latest saved one (None if there isn't one)."""
    manifest, content = load_agent(agent_dir)
    latest = store.latest(manifest.name) if store else None
    version = latest.version + 1 if latest else 1
    source, who = detect_source(agent_dir, env)
    record = new_record(
        manifest.name, content, version=version, created_by=who, source=source, now=now
    )
    findings = secret_findings(record)
    if findings:
        raise CliError(_blocked_message(agent_dir, findings))
    return record, latest


def secret_findings(record: VersionRecord) -> list[Finding]:
    findings = scan_text(record.to_json(), f"{record.agent} record")
    findings += scan_settings(record.content.config, "config")
    if record.content.model:
        findings += scan_settings(record.content.model.settings, "model.settings")
    return findings


def _blocked_message(agent_dir: Path, findings: Sequence[Finding]) -> str:
    lines = "\n".join(f"  - {f}" for f in findings)
    return f"{agent_dir}: blocked, the record would contain a secret:\n{lines}"


@dataclass(frozen=True)
class Outcome:
    """What ``create`` decided for one agent: the event, and a record if one is new."""

    draft: EventDraft
    record: VersionRecord | None
    message: str
    previous: VersionRecord | None = None
    agent_dir: Path | None = None


def evaluate(
    agent_dir: Path,
    store: RecordStore,
    env: Mapping[str, str],
    now: datetime,
    allow_uncommitted: bool,
) -> Outcome:
    """Decide created / unchanged / refused for one agent. Never raises for those cases."""
    source, who = detect_source(agent_dir, env)
    base = {"occurred_at": now, "actor": who, "via": source.platform, "source": source}

    try:
        manifest, content = load_agent(agent_dir)
    except ManifestError as exc:
        details = [str(i) for i in exc.issues]
        draft = EventDraft(type="version.refused", reason="invalid_agent", details=details, **base)
        return Outcome(draft, None, f"{agent_dir}: refused, invalid agent\n{exc}")
    except ContentError as exc:
        draft = EventDraft(
            type="version.refused", reason="invalid_agent", details=[str(exc)], **base
        )
        return Outcome(draft, None, f"{agent_dir}: refused, {exc}")

    latest = store.latest(manifest.name)
    version = latest.version + 1 if latest else 1
    record = new_record(
        manifest.name, content, version=version, created_by=who, source=source, now=now
    )
    agent = {"agent": record.agent, "fingerprint": record.fingerprint}
    short = record.fingerprint[7:19]

    findings = secret_findings(record)
    if findings:
        draft = EventDraft(
            type="version.refused",
            reason="possible_secret",
            details=[str(f) for f in findings],
            **agent,
            **base,
        )
        return Outcome(draft, None, _blocked_message(agent_dir, findings))

    if latest and latest.fingerprint == record.fingerprint:
        draft = EventDraft(type="version.unchanged", version=latest.version, **agent, **base)
        return Outcome(
            draft, None, f"{record.agent}: unchanged, still version {latest.version} ({short})"
        )

    if source.uncommitted_changes and not allow_uncommitted:
        draft = EventDraft(
            type="version.refused",
            reason="uncommitted_changes",
            details=[f"folder differs from commit {source.commit}"],
            **agent,
            **base,
        )
        return Outcome(
            draft,
            None,
            f"{agent_dir}: has uncommitted changes, so commit {source.commit} "
            "would not match the record. Commit first (or pass --allow-uncommitted).",
        )

    return Outcome(
        created_event(record),
        record,
        f"{record.agent}: created version {record.version} ({short})",
        previous=latest,
        agent_dir=agent_dir,
    )


# ---------- what changed ----------


def old_reader(previous: VersionRecord | None, fetch_missing: bool) -> Reader:
    """Files as they were in ``previous``, read from Git in the current repository."""
    if previous is None:
        return no_reader("no previous version")
    return git_reader(repo_root(Path.cwd()), previous, fetch_missing=fetch_missing)


def compare_records(
    old: VersionRecord | None, new: VersionRecord, fetch_missing: bool
) -> ChangeSummary:
    """Compare two saved versions (``old`` None = ``new`` is a first version)."""
    return compare(
        new.agent,
        old.content if old else None,
        new.content,
        old_files=old_reader(old, fetch_missing),
        new_files=git_reader(repo_root(Path.cwd()), new, fetch_missing=fetch_missing),
        from_version=old.version if old else None,
        to_version=new.version,
        from_fingerprint=old.fingerprint if old else None,
        to_fingerprint=new.fingerprint,
    )


def compare_folder(
    agent_dir: Path,
    previous: VersionRecord | None,
    fetch_missing: bool,
    record: VersionRecord | None = None,
) -> ChangeSummary:
    """Compare the folder as it is now with ``previous``. ``record``: the new version."""
    if record is None:
        manifest, content = load_agent(agent_dir)
        agent, print_ = manifest.name, fingerprint(manifest.name, content)
    else:
        agent, content, print_ = record.agent, record.content, record.fingerprint
    return compare(
        agent,
        previous.content if previous else None,
        content,
        old_files=old_reader(previous, fetch_missing),
        new_files=folder_reader(agent_dir),
        from_version=previous.version if previous else None,
        to_version=record.version if record else None,
        from_fingerprint=previous.fingerprint if previous else None,
        to_fingerprint=print_,
    )


# ---------- commands ----------


def cmd_preview(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    store = open_store_if_any(args)
    for agent_dir in discover_agents(args.paths):
        record, latest = build_record(agent_dir, store, env)
        if latest and latest.fingerprint == record.fingerprint:
            print(f"# {record.agent}: unchanged since version {latest.version}")
        print(record.to_json(), end="")
    return 0


def cmd_create(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    store = open_store(args)
    now = datetime.now(UTC).replace(microsecond=0)
    outcomes = [
        evaluate(agent_dir, store, env, now, args.allow_uncommitted)
        for agent_dir in discover_agents(args.paths)
    ]
    summaries: dict[str, ChangeSummary] = {}
    for o in outcomes:
        if o.record is not None and o.agent_dir is not None:
            summaries[o.record.agent] = compare_folder(
                o.agent_dir, o.previous, args.fetch_missing, record=o.record
            )
    # Everything is saved together; if this fails, nothing is saved (ADR 0009, 0010).
    events = store.save(
        [o.record for o in outcomes if o.record is not None],
        [o.draft for o in outcomes],
        list(summaries.values()),
    )
    refused = 0
    for outcome in outcomes:
        if outcome.draft.type == "version.refused":
            refused += 1
            print(f"error: {outcome.message}", file=sys.stderr)
        elif outcome.record is not None:
            print(f"{outcome.message}: {render.verdict(summaries[outcome.record.agent])}")
        else:
            print(outcome.message)
    print(f"audit: logged events {events[0].sequence}-{events[-1].sequence}")
    summary_page = to_markdown(events)
    if summaries:
        summary_page += "\n### What changed\n\n" + "\n".join(
            render.to_markdown(s) for s in summaries.values()
        )
    write_github_summary(env, summary_page)
    return 1 if refused else 0


def _print_summaries(summaries: Sequence[ChangeSummary], fmt: str) -> None:
    if fmt == "json":
        print("[" + ",".join(s.model_dump_json() for s in summaries) + "]")
    elif fmt == "markdown":
        print("\n".join(render.to_markdown(s) for s in summaries), end="")
    else:
        print("\n".join(render.to_text(s) for s in summaries), end="")


def cmd_diff(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    if args.current:
        if args.agent or args.versions:
            raise CliError("use either AGENT [FROM [TO]] or --current PATH, not both")
        store = open_store_if_any(args)
        summaries = [
            compare_folder(d, store.latest(_agent_name(d)) if store else None, args.fetch_missing)
            for d in discover_agents(args.current)
        ]
    else:
        if not args.agent:
            raise CliError("name an agent, or use --current PATH")
        if len(args.versions) > 2:
            raise CliError("give at most two versions: FROM and TO")
        summaries = [_saved_diff(open_store(args), args.agent, args.versions, args.fetch_missing)]
    _print_summaries(summaries, args.format)
    return 1 if args.exit_code and any(s.changed for s in summaries) else 0


def _agent_name(agent_dir: Path) -> str:
    manifest, _ = load_agent(agent_dir)
    return manifest.name


def _saved_diff(
    store: RecordStore, agent: str, versions: Sequence[int], fetch_missing: bool
) -> ChangeSummary:
    saved = store.versions(agent)
    if not saved:
        raise CliError(f"no versions recorded for {agent!r}")
    if not versions:
        to_v = saved[-1]
        from_v = saved[-2] if len(saved) > 1 else None
    else:
        from_v, to_v = versions[0], versions[1] if len(versions) == 2 else saved[-1]
    old = store.read(agent, from_v) if from_v is not None else None
    return compare_records(old, store.read(agent, to_v), fetch_missing)


def cmd_changelog(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    store = open_store(args)
    versions = store.versions(args.agent)
    if not versions:
        raise CliError(f"no versions recorded for {args.agent!r}")
    entries: list[tuple[VersionRecord, ChangeSummary, bool]] = []
    for version in reversed(versions):
        record = store.read(args.agent, version)
        saved = store.read_change(args.agent, version)
        if saved is None:
            previous = store.read(args.agent, version - 1) if version > 1 else None
            entries.append((record, compare_records(previous, record, args.fetch_missing), False))
        else:
            entries.append((record, saved, True))
    if args.format == "json":
        items = [
            f'{{"version":{r.version},"saved":{"true" if ok else "false"},'
            f'"summary":{s.model_dump_json()}}}'
            for r, s, ok in entries
        ]
        print("[" + ",".join(items) + "]")
        return 0
    for record, summary, was_saved in entries:
        when = f"{record.created_at:%Y-%m-%d %H:%M}Z by {record.created_by}"
        note = "" if was_saved else " (worked out now: saved before the running record began)"
        if args.format == "markdown":
            print(f"### Version {record.version}, {when}{note}\n")
            print(render.to_markdown(summary))
        else:
            print(f"== version {record.version}, {when}{note}")
            print(render.to_text(summary))
    return 0


def cmd_list(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    store = open_store(args)
    versions = store.versions(args.agent)
    if not versions:
        raise CliError(f"no versions recorded for {args.agent!r}")
    for version in versions:
        r = store.read(args.agent, version)
        print(
            f"{r.version:>4}  {r.created_at:%Y-%m-%d %H:%M}Z  {r.fingerprint[7:19]}  {r.created_by}"
        )
    return 0


def cmd_show(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    store = open_store(args)
    print(store.read(args.agent, args.version).to_json(), end="")
    return 0


def _filtered(args: argparse.Namespace, store: RecordStore) -> list[AuditEvent]:
    events = store.events()
    if args.agent:
        events = [e for e in events if e.agent == args.agent]
    if args.since:
        events = [e for e in events if e.occurred_at.date() >= args.since]
    if args.until:
        events = [e for e in events if e.occurred_at.date() <= args.until]
    return events


def cmd_audit_list(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    events = _filtered(args, open_store(args))
    if not events:
        raise CliError("no audit events match")
    for e in events:
        what = e.type.removeprefix("version.")
        if e.reason:
            what += f" ({e.reason})"
        agent = e.agent or e.source.agent_path
        version = f"v{e.version}" if e.version else "-"
        when = f"{e.occurred_at:%Y-%m-%d %H:%M}Z"
        print(f"{e.sequence:>5}  {when}  {agent}  {version}  {what}  {e.actor}")
    return 0


def cmd_audit_verify(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    events, records = open_store(args).load_all()
    result = verify(events, records)
    for note in result.notes:
        print(f"note: {note}")
    for problem in result.problems:
        print(f"problem: {problem}", file=sys.stderr)
    if not result.ok:
        print(f"audit log NOT intact: {len(result.problems)} problem(s)", file=sys.stderr)
        return 1
    print(f"audit log intact: {result.events} events, {len(records)} records checked")
    return 0


def cmd_audit_export(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    text = to_csv(_filtered(args, open_store(args)))
    if args.output is None:
        print(text, end="")
    else:
        args.output.write_text(text, encoding="utf-8", newline="")
        print(f"wrote {args.output}")
    return 0


def open_store(args: argparse.Namespace) -> RecordStore:
    store = open_store_if_any(args)
    if store is None:
        raise CliError("not inside a Git repository; use --store-dir FOLDER")
    return store


def open_store_if_any(args: argparse.Namespace) -> RecordStore | None:
    """The store chosen on the command line, or None outside Git (preview still works)."""
    if args.store_dir is not None:
        return DirectoryStore(args.store_dir)
    try:
        top = Path(git(["rev-parse", "--show-toplevel"], Path.cwd()))
    except GitError:
        return None
    return GitBranchStore(top, args.branch)


# ---------- argument parsing ----------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="consolidated-agent-release-deployment",
        description="Release management for AI agents.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command")

    record = commands.add_parser("record", help="version records (create, preview, read)")
    actions = record.add_subparsers(dest="action", required=True)

    where = argparse.ArgumentParser(add_help=False)
    where.add_argument(
        "--branch",
        default=DEFAULT_BRANCH,
        help=f"Git branch for records (default {DEFAULT_BRANCH})",
    )
    where.add_argument("--store-dir", type=Path, help="keep records in this folder instead of Git")

    for name, func, text in (
        ("preview", cmd_preview, "show the record that would be created; save nothing"),
        ("create", cmd_create, "save a new version for each changed agent"),
    ):
        sub = actions.add_parser(name, parents=[where], help=text)
        sub.add_argument("paths", nargs="+", type=Path, help="agent folder(s) or a folder above")
        sub.set_defaults(func=func)
        if name == "create":
            sub.add_argument(
                "--allow-uncommitted",
                action="store_true",
                help="save even if the agent folder has uncommitted changes",
            )
            sub.add_argument(
                "--fetch-missing",
                action="store_true",
                help="download old commits needed to compare files (for CI copies)",
            )

    output = argparse.ArgumentParser(add_help=False)
    output.add_argument(
        "--format", choices=["text", "markdown", "json"], default="text", help="output format"
    )
    output.add_argument(
        "--fetch-missing",
        action="store_true",
        help="download old commits needed to compare files (for CI copies)",
    )

    sub = actions.add_parser(
        "diff", parents=[where, output], help="what changed between versions, or would change"
    )
    sub.add_argument("agent", nargs="?", help="agent name (compare saved versions)")
    sub.add_argument(
        "versions", nargs="*", type=int, metavar="VERSION", help="FROM, then optionally TO"
    )
    sub.add_argument(
        "--current",
        nargs="+",
        type=Path,
        metavar="PATH",
        help="compare these agent folders as they are now with their newest saved version",
    )
    sub.add_argument(
        "--exit-code", action="store_true", help="exit 1 if anything changed (for scripts)"
    )
    sub.set_defaults(func=cmd_diff)

    sub = actions.add_parser(
        "changelog", parents=[where, output], help="what changed in every version of an agent"
    )
    sub.add_argument("agent")
    sub.set_defaults(func=cmd_changelog)

    sub = actions.add_parser("list", parents=[where], help="list saved versions of an agent")
    sub.add_argument("agent")
    sub.set_defaults(func=cmd_list)

    sub = actions.add_parser("show", parents=[where], help="print one saved record")
    sub.add_argument("agent")
    sub.add_argument("version", type=int)
    sub.set_defaults(func=cmd_show)

    audit = commands.add_parser("audit", help="the audit log (list, verify, export)")
    audit_actions = audit.add_subparsers(dest="action", required=True)
    filters = argparse.ArgumentParser(add_help=False)
    filters.add_argument("--agent", help="only events for this agent")
    filters.add_argument("--since", type=date.fromisoformat, help="from this day, YYYY-MM-DD")
    filters.add_argument("--until", type=date.fromisoformat, help="up to this day, YYYY-MM-DD")

    sub = audit_actions.add_parser("list", parents=[where, filters], help="show events")
    sub.set_defaults(func=cmd_audit_list)
    sub = audit_actions.add_parser(
        "verify", parents=[where], help="check the chain and that events match records"
    )
    sub.set_defaults(func=cmd_audit_verify)
    sub = audit_actions.add_parser("export", parents=[where, filters], help="events as CSV")
    sub.add_argument("--format", choices=["csv"], default="csv", help="file format (csv)")
    sub.add_argument("--output", "-o", type=Path, help="write to this file instead of the screen")
    sub.set_defaults(func=cmd_audit_export)
    return parser


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        result: int = args.func(args, os.environ if env is None else env)
    except (CliError, ManifestError, ContentError, StoreError, GitError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return result


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
