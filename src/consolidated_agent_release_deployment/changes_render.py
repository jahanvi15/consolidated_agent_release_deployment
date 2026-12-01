"""Show a ``ChangeSummary`` as terminal text or as Markdown for GitHub.

JSON needs no code here: ``ChangeSummary.to_json()`` is the real result, and these two
are only ways of displaying it.
"""

from __future__ import annotations

from consolidated_agent_release_deployment.changes import Change, ChangeSummary

_ARROW = "->"


def _title(s: ChangeSummary) -> str:
    to = f"version {s.to_version}" if s.to_version else "current folder"
    if s.first_version:
        return f"{s.agent}: {to} (first version)"
    return f"{s.agent}: version {s.from_version} {_ARROW} {to}"


def _describe(c: Change) -> str:
    if c.kind == "renamed":
        return f"{c.before} {_ARROW} {c.after}"
    text = c.item
    if c.kind == "changed" and (c.before is not None or c.after is not None):
        text += f": {c.before} {_ARROW} {c.after}"
    elif c.kind == "added" and c.after is not None:
        text += f" = {c.after}"
    elif c.kind == "removed" and c.before is not None:
        text += f" (was {c.before})"
    if c.lines is not None:
        text += f" (+{c.lines.added} -{c.lines.removed} lines)"
    if c.note:
        text += f" ({c.note})"
    return text


def verdict(s: ChangeSummary) -> str:
    if s.first_version:
        return s.overview
    if not s.changes:
        return "no changes"
    count = len(s.changes)
    return f"{count} change{'s' if count != 1 else ''}, highest impact: {s.impact}"


def to_text(s: ChangeSummary) -> str:
    lines = [f"{_title(s)}  --  {verdict(s)}"]
    for c in s.changes:
        lines.append(f"  [{c.impact:<6}] {c.category:<12} {c.kind:<8} {_describe(c)}")
        if c.lines and c.lines.lines:
            lines += [f"             | {line}" for line in c.lines.lines]
            if c.lines.not_shown:
                lines.append(f"             | ... {c.lines.not_shown} more lines")
    return "\n".join(lines) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def to_markdown(s: ChangeSummary) -> str:
    out = [f"#### {_cell(_title(s))}", "", f"**{_cell(verdict(s))}**", ""]
    if not s.changes:
        return "\n".join(out)
    out += ["| Impact | Category | Change | Details |", "|---|---|---|---|"]
    for c in s.changes:
        out.append(f"| {c.impact} | {c.category} | {c.kind} | {_cell(_describe(c))} |")
    for c in s.changes:
        if c.lines and c.lines.lines:
            # A fence longer than any run of backticks in the content can't be closed early.
            fence = "`" * max(3, _longest_backtick_run(c.lines.lines) + 1)
            body = list(c.lines.lines)
            if c.lines.not_shown:
                body.append(f"... {c.lines.not_shown} more lines")
            out += [
                "",
                f"<details><summary>Prompt lines: {_cell(c.item)}</summary>",
                "",
                f"{fence}diff",
                *body,
                fence,
                "",
                "</details>",
            ]
    return "\n".join(out) + "\n"


def _longest_backtick_run(lines: list[str]) -> int:
    longest = 0
    for line in lines:
        run = 0
        for ch in line:
            run = run + 1 if ch == "`" else 0
            longest = max(longest, run)
    return longest
