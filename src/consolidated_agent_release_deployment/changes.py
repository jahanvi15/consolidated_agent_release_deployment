"""Feature 2: what changed between two versions of an agent (ADR 0010).

``compare`` takes the content of two version records (or a record and the agent folder
as it is now) and returns a ``ChangeSummary``: a list of ``Change`` items, each with a
category, an impact level and, for prompt files, the changed lines.

How things are compared:

* **Fields** (model, settings, tools, config, env, dependencies...) come straight from
  the records. Lists are compared as sets: order doesn't matter, only added or removed.
* **Dependencies** are matched by package name, so a new version rule shows as
  "changed" instead of "removed + added".
* **Files** are compared by fingerprint. A file that moved with the same content is
  "renamed". To count or show changed *lines*, the old file is read back from Git at the
  commit its record names, and checked against the record's fingerprint first.
* **Line contents** are shown only for prompt files; code and other files show counts.
  Lines that look like a secret are hidden, and at most ``MAX_LINES`` are shown per file.

Impact levels (fixed defaults for now; Feature 3 may make them editable):

* Code and prompt changes are rated by **scope**: the total number of changed lines in
  that category. Up to 10 lines = low, up to 50 = medium, more = high. Prompts are never
  lower than medium, because a one-line prompt change can change behaviour completely.
  If the size can't be worked out, the change counts as medium.
* Everything else has a fixed level, listed in ``_FIELD_RULES`` below.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field

from consolidated_agent_release_deployment.gitutil import git_bytes, try_git
from consolidated_agent_release_deployment.secret_scan import SECRET_NAME, scan_text
from consolidated_agent_release_deployment.version_record import (
    FINGERPRINT_PATTERN,
    RecordContent,
    StrictModel,
    VersionRecord,
    sha256_text,
)

CHANGES_SCHEMA_VERSION: Literal[1] = 1
MAX_LINES = 200  # lines of a prompt diff shown per file (12B)
SMALL, MEDIUM = 10, 50  # scope thresholds, in changed lines
HIDDEN = "[hidden: possible secret]"
CODE_SUFFIXES = frozenset(
    {".py", ".js", ".mjs", ".cjs", ".ts", ".sh", ".ps1", ".rb", ".go", ".java", ".rs"}
)

Impact = Literal["low", "medium", "high"]
Category = Literal[
    "agent", "model", "tools", "prompts", "code", "config", "env", "dependencies", "files"
]
Kind = Literal["added", "removed", "changed", "renamed"]

_RANK: dict[Impact, int] = {"low": 0, "medium": 1, "high": 2}
_CATEGORY_ORDER: tuple[Category, ...] = (
    "model",
    "tools",
    "prompts",
    "code",
    "agent",
    "env",
    "dependencies",
    "config",
    "files",
)


# ---------- the result ----------


class LineCounts(StrictModel):
    """How many lines changed in one file, and (prompts only) which ones."""

    added: int = Field(ge=0)
    removed: int = Field(ge=0)
    lines: list[str] = Field(default_factory=list, description="Unified diff, prompts only")
    not_shown: int = Field(default=0, ge=0, description="Lines left out by the size cap")

    @property
    def total(self) -> int:
        return self.added + self.removed


class Change(StrictModel):
    category: Category
    kind: Kind
    item: str
    before: str | None = None
    after: str | None = None
    impact: Impact
    lines: LineCounts | None = None
    note: str = ""


class ChangeSummary(StrictModel):
    """Everything that changed from one version to the next. Saved as the running record."""

    schema_version: Literal[1] = CHANGES_SCHEMA_VERSION
    agent: str
    from_version: int | None = Field(default=None, ge=1)
    to_version: int | None = Field(default=None, ge=1, description="None = current folder")
    from_fingerprint: str | None = Field(default=None, pattern=FINGERPRINT_PATTERN)
    to_fingerprint: str = Field(pattern=FINGERPRINT_PATTERN)
    first_version: bool = False
    overview: str = Field(default="", description="Short description of a first version")
    impact: Impact | None = Field(default=None, description="Highest impact; None = no changes")
    changes: list[Change] = Field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.first_version or bool(self.changes)

    def to_json(self) -> str:
        return self.model_dump_json(indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str) -> ChangeSummary:
        return cls.model_validate_json(text)


# ---------- reading file contents ----------


class Unavailable(Exception):
    """A file's text can't be read; the message says why. Field changes still work."""


Reader = Callable[[str], str]


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise Unavailable("binary file") from None


def folder_reader(agent_dir: Path) -> Reader:
    """Read files from the agent folder as it is now."""

    def read(path: str) -> str:
        try:
            return _decode((agent_dir / path).read_bytes())
        except OSError:
            raise Unavailable("file not found") from None

    return read


def git_reader(repo: Path | None, record: VersionRecord, *, fetch_missing: bool) -> Reader:
    """Read files as they were when ``record`` was made: from Git, at the recorded commit.

    Each file is checked against the record's fingerprint, so a file that doesn't match
    (e.g. the record was made with ``--allow-uncommitted``) is never shown as if it did.
    With ``fetch_missing``, a commit that isn't in this copy of the repository is
    downloaded first (CI copies usually hold only the newest commit).
    """
    commit = record.source.commit
    agent_path = record.source.agent_path
    problem = None
    if repo is None:
        problem = "not inside a Git repository"
    elif commit is None:
        problem = f"no commit was recorded for version {record.version}"
    elif PurePosixPath(agent_path).is_absolute():
        problem = "the agent was not in a Git repository when it was recorded"
    elif not _have_commit(repo, commit):
        if fetch_missing:
            try_git(["fetch", "--quiet", "--no-tags", "--depth=1", "origin", commit], repo)
        if not _have_commit(repo, commit):
            problem = (
                f"commit {commit[:7]} is not in this copy of the repository "
                "(run with --fetch-missing)"
            )
    if problem is not None or repo is None or commit is None:
        return no_reader(problem or "unknown")

    prefix = "" if agent_path in ("", ".") else agent_path.rstrip("/") + "/"
    git_repo, git_commit = repo, commit

    def read(path: str) -> str:
        data = git_bytes(["show", f"{git_commit}:{prefix}{path}"], git_repo)
        if data is None:
            raise Unavailable(f"not found at commit {git_commit[:7]}")
        text = _decode(data)
        if sha256_text(text) != record.content.files.get(path):
            raise Unavailable(
                f"the file at commit {git_commit[:7]} differs from version {record.version}"
            )
        return text

    return read


def _have_commit(repo: Path, commit: str) -> bool:
    return try_git(["cat-file", "-e", f"{commit}^{{commit}}"], repo) is not None


def no_reader(reason: str) -> Reader:
    def read(path: str) -> str:
        raise Unavailable(reason)

    return read


# ---------- comparing ----------


def compare(
    agent: str,
    old: RecordContent | None,
    new: RecordContent,
    *,
    old_files: Reader,
    new_files: Reader,
    to_fingerprint: str,
    from_fingerprint: str | None = None,
    from_version: int | None = None,
    to_version: int | None = None,
) -> ChangeSummary:
    """What changed from ``old`` to ``new``. ``old`` None means a first version."""
    ids = {
        "agent": agent,
        "from_version": from_version,
        "to_version": to_version,
        "from_fingerprint": from_fingerprint,
        "to_fingerprint": to_fingerprint,
    }
    if old is None:
        return ChangeSummary(**ids, first_version=True, overview=_overview(new))
    changes = [*_field_changes(old, new), *_file_changes(old, new, old_files, new_files)]
    changes.sort(key=lambda c: (-_RANK[c.impact], _CATEGORY_ORDER.index(c.category), c.item))
    top = max((c.impact for c in changes), key=_RANK.__getitem__, default=None)
    return ChangeSummary(**ids, impact=top, changes=changes)


def _overview(new: RecordContent) -> str:
    model = f"model {new.model.provider}/{new.model.name}" if new.model else "no model"
    return (
        f"new agent, first version: {model}, {len(new.declared_tools)} tool(s), "
        f"{len(new.prompts)} prompt file(s), {len(new.files)} file(s)"
    )


def _shown(value: object, key: str = "") -> str:
    """A value as text, hidden if it looks like a secret."""
    text = json.dumps(value) if isinstance(value, str | bool) else str(value)
    secret_name = bool(key and isinstance(value, str) and value.strip() and SECRET_NAME.search(key))
    return HIDDEN if scan_text(text, "value") or secret_name else text


# Fixed impact for field changes: (category, kind) -> impact. Anything missing is low.
_FIELD_RULES: dict[tuple[Category, Kind], Impact] = {
    ("model", "changed"): "high",
    ("model", "added"): "high",
    ("model", "removed"): "high",
    ("tools", "added"): "high",
    ("tools", "removed"): "medium",
    ("env", "added"): "medium",  # the agent can now read another secret
    ("dependencies", "added"): "medium",
}


def _change(
    category: Category,
    kind: Kind,
    item: str,
    before: str | None = None,
    after: str | None = None,
    impact: Impact | None = None,
) -> Change:
    level = impact or _FIELD_RULES.get((category, kind), "low")
    return Change(category=category, kind=kind, item=item, before=before, after=after, impact=level)


def _field_changes(old: RecordContent, new: RecordContent) -> list[Change]:
    out: list[Change] = []
    if old.description != new.description:
        out.append(
            _change(
                "agent", "changed", "description", _shown(old.description), _shown(new.description)
            )
        )
    if old.entrypoint != new.entrypoint:
        out.append(
            _change("agent", "changed", "entrypoint", old.entrypoint, new.entrypoint, "medium")
        )
    if old.max_steps != new.max_steps:
        level: Impact = "medium" if new.max_steps > old.max_steps else "low"
        out.append(
            _change("agent", "changed", "max_steps", str(old.max_steps), str(new.max_steps), level)
        )

    before_model = f"{old.model.provider}/{old.model.name}" if old.model else None
    after_model = f"{new.model.provider}/{new.model.name}" if new.model else None
    if before_model != after_model:
        kind: Kind = "added" if old.model is None else "removed" if new.model is None else "changed"
        out.append(_change("model", kind, "model", before_model, after_model))
    out += _mapping_changes(
        "model",
        old.model.settings if old.model else {},
        new.model.settings if new.model else {},
        prefix="settings.",
        impact="medium",
    )
    out += _mapping_changes("config", old.config, new.config)
    out += _set_changes("tools", old.declared_tools, new.declared_tools)
    out += _set_changes("env", old.env, new.env)
    out += _dependency_changes(old.dependencies, new.dependencies)
    return out


def _mapping_changes(
    category: Category,
    old: Mapping[str, object],
    new: Mapping[str, object],
    *,
    prefix: str = "",
    impact: Impact | None = None,
) -> list[Change]:
    out = []
    for key in sorted(old.keys() | new.keys()):
        before = _shown(old[key], key) if key in old else None
        after = _shown(new[key], key) if key in new else None
        if key not in old:
            out.append(_change(category, "added", prefix + key, None, after, impact))
        elif key not in new:
            out.append(_change(category, "removed", prefix + key, before, None, impact))
        elif old[key] != new[key] or type(old[key]) is not type(new[key]):
            out.append(_change(category, "changed", prefix + key, before, after, impact))
    return out


def _set_changes(category: Category, old: Iterable[str], new: Iterable[str]) -> list[Change]:
    before, after = set(old), set(new)
    return [_change(category, "added", x) for x in sorted(after - before)] + [
        _change(category, "removed", x) for x in sorted(before - after)
    ]


_PACKAGE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)(.*)")


def _package(requirement: str) -> tuple[str, str]:
    """``"HTTPX[http2] >= 0.27"`` -> ``("httpx", "[http2]>=0.27")``.

    Package names are compared the way Python's installer does: case and the characters
    ``-``, ``_``, ``.`` don't matter.
    """
    match = _PACKAGE.fullmatch(requirement)
    name, rest = (match[1], match[2]) if match else (requirement, "")
    return re.sub(r"[-_.]+", "-", name).lower(), "".join(rest.split())


def _dependency_changes(old: list[str], new: list[str]) -> list[Change]:
    before = dict(_package(r) for r in old)
    after = dict(_package(r) for r in new)
    out = []
    for name in sorted(before.keys() | after.keys()):
        if name not in before:
            out.append(_change("dependencies", "added", name, None, after[name] or "any version"))
        elif name not in after:
            out.append(_change("dependencies", "removed", name, before[name] or "any version"))
        elif before[name] != after[name]:
            out.append(
                _change(
                    "dependencies",
                    "changed",
                    name,
                    before[name] or "any version",
                    after[name] or "any version",
                )
            )
    return out


# ---------- files ----------


def _kind_of_file(path: str, old: RecordContent, new: RecordContent) -> Category:
    if path in old.prompts or path in new.prompts:
        return "prompts"
    entry_files = {e.split(":", 1)[0] for e in (old.entrypoint, new.entrypoint)}
    if PurePosixPath(path).suffix in CODE_SUFFIXES or path in entry_files:
        return "code"
    return "files"


def _line_counts(old_text: str, new_text: str, *, show: bool) -> LineCounts:
    diff = list(
        difflib.unified_diff(old_text.splitlines(), new_text.splitlines(), lineterm="", n=1)
    )[2:]  # drop the "---" / "+++" header lines
    added = sum(1 for line in diff if line.startswith("+"))
    removed = sum(1 for line in diff if line.startswith("-"))
    if not show:
        return LineCounts(added=added, removed=removed)
    shown = [
        line[0] + HIDDEN if line[:1] in "+- " and scan_text(line, "line") else line
        for line in diff[:MAX_LINES]
    ]
    return LineCounts(
        added=added, removed=removed, lines=shown, not_shown=max(0, len(diff) - MAX_LINES)
    )


def _file_changes(
    old: RecordContent, new: RecordContent, old_files: Reader, new_files: Reader
) -> list[Change]:
    # agent.toml is left out: its contents are already compared field by field above.
    before = {p: h for p, h in old.files.items() if p != "agent.toml"}
    after = {p: h for p, h in new.files.items() if p != "agent.toml"}
    removed = sorted(before.keys() - after.keys())
    added = sorted(after.keys() - before.keys())

    out: list[Change] = []
    # Renamed: a removed and an added file with exactly the same content.
    for old_path in list(removed):
        same = [p for p in added if after[p] == before[old_path]]
        if len(same) == 1:
            added.remove(same[0])
            removed.remove(old_path)
            category = _kind_of_file(same[0], old, new)
            out.append(_change(category, "renamed", same[0], old_path, same[0], "low"))

    pending: list[tuple[Change, Category]] = []
    changed = sorted(p for p in before.keys() & after.keys() if before[p] != after[p])
    groups: tuple[tuple[Kind, list[str]], ...] = (
        ("added", added),
        ("removed", removed),
        ("changed", changed),
    )
    for kind, paths in groups:
        for path in paths:
            category = _kind_of_file(path, old, new)
            note, counts = "", None
            try:
                old_text = "" if kind == "added" else old_files(path)
                new_text = "" if kind == "removed" else new_files(path)
                counts = _line_counts(old_text, new_text, show=category == "prompts")
            except Unavailable as exc:
                note = f"line changes unavailable: {exc}"
            change = Change(
                category=category,
                kind=kind,
                item=path,
                impact="low",
                lines=counts,
                note=note,
            )
            pending.append((change, category))

    # Code and prompts: the total changed lines in the category decide the level (6A).
    # Other files (data, docs) stay low.
    for category in ("prompts", "code", "files"):
        group = [c for c, cat in pending if cat == category]
        level: Impact = "low"
        if category == "prompts":
            level = _scope_impact(group, floor="medium")
        elif category == "code":
            level = _scope_impact(group, floor="low")
        out += [c.model_copy(update={"impact": level}) for c in group]
    return out


def _scope_impact(group: list[Change], *, floor: Impact) -> Impact:
    if any(c.lines is None for c in group):
        level: Impact = "medium"
    else:
        total = sum(c.lines.total for c in group if c.lines is not None)
        level = "low" if total <= SMALL else "medium" if total <= MEDIUM else "high"
    return level if _RANK[level] >= _RANK[floor] else floor
