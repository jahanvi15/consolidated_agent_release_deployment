"""Tests for "what changed" (Feature 2, ADR 0010): rules, impact levels, files, safety."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from consolidated_agent_release_deployment.changes import (
    HIDDEN,
    MAX_LINES,
    Change,
    ChangeSummary,
    Reader,
    Unavailable,
    compare,
    folder_reader,
    git_reader,
    no_reader,
)
from consolidated_agent_release_deployment.changes_render import to_markdown, to_text, verdict
from consolidated_agent_release_deployment.gitutil import git
from consolidated_agent_release_deployment.version_record import (
    ModelInfo,
    RecordContent,
    Source,
    load_agent,
    new_record,
    sha256_text,
)
from tests.conftest import commit_all

FP = "sha256:" + "0" * 64
FP2 = "sha256:" + "1" * 64


def content(**overrides: Any) -> RecordContent:
    base: dict[str, Any] = {
        "description": "test agent",
        "entrypoint": "agent.py:run",
        "declared_tools": ["search"],
        "max_steps": 5,
        "model": ModelInfo(provider="fake", name="m1", settings={"temperature": 0.0}),
        "prompts": ["prompts/system.md"],
        "config": {"style": "short"},
        "env": ["SEARCH_API_KEY"],
        "dependencies": ["httpx>=0.27"],
        "files": {
            "agent.toml": sha256_text("toml"),
            "agent.py": sha256_text("code"),
            "prompts/system.md": sha256_text("prompt"),
        },
    }
    return RecordContent(**{**base, **overrides})


def reader(files: Mapping[str, str]) -> Reader:
    def read(path: str) -> str:
        if path not in files:
            raise Unavailable("file not found")
        return files[path]

    return read


def diff(
    old: RecordContent | None,
    new: RecordContent,
    old_files: Mapping[str, str] | None = None,
    new_files: Mapping[str, str] | None = None,
) -> ChangeSummary:
    return compare(
        "a",
        old,
        new,
        old_files=reader(old_files or {}),
        new_files=reader(new_files or {}),
        from_version=1 if old else None,
        to_version=2 if old else 1,
        from_fingerprint=FP if old else None,
        to_fingerprint=FP2,
    )


def only(summary: ChangeSummary) -> Change:
    assert len(summary.changes) == 1, summary.changes
    return summary.changes[0]


# ---------- overall ----------


def test_first_version_is_described_not_listed() -> None:
    s = diff(None, content())
    assert s.first_version
    assert s.changed
    assert s.changes == []
    assert s.impact is None
    assert s.overview == (
        "new agent, first version: model fake/m1, 1 tool(s), 1 prompt file(s), 3 file(s)"
    )


def test_first_version_without_a_model() -> None:
    assert "no model" in diff(None, content(model=None)).overview


def test_nothing_changed() -> None:
    s = diff(content(), content())
    assert (s.changes, s.impact, s.changed) == ([], None, False)


def test_changes_are_sorted_by_impact_then_category() -> None:
    s = diff(content(), content(config={"style": "long"}, declared_tools=["search", "email"]))
    assert [(c.impact, c.category) for c in s.changes] == [("high", "tools"), ("low", "config")]
    assert s.impact == "high"


def test_json_round_trip() -> None:
    s = diff(content(), content(declared_tools=["email"]))
    assert ChangeSummary.from_json(s.to_json()) == s


# ---------- field rules and impact levels ----------


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"description": "new"}, ("agent", "changed", "description", "low")),
        ({"entrypoint": "main.py:start"}, ("agent", "changed", "entrypoint", "medium")),
        ({"max_steps": 9}, ("agent", "changed", "max_steps", "medium")),
        ({"max_steps": 2}, ("agent", "changed", "max_steps", "low")),
        (
            {"model": ModelInfo(provider="fake", name="m2", settings={"temperature": 0.0})},
            ("model", "changed", "model", "high"),
        ),
        (
            {"model": ModelInfo(provider="fake", name="m1", settings={"temperature": 0.5})},
            ("model", "changed", "settings.temperature", "medium"),
        ),
        ({"config": {"style": "long"}}, ("config", "changed", "style", "low")),
        ({"config": {}}, ("config", "removed", "style", "low")),
        ({"env": ["SEARCH_API_KEY", "MAIL_KEY"]}, ("env", "added", "MAIL_KEY", "medium")),
        ({"env": []}, ("env", "removed", "SEARCH_API_KEY", "low")),
        ({"declared_tools": ["search", "email"]}, ("tools", "added", "email", "high")),
        ({"declared_tools": []}, ("tools", "removed", "search", "medium")),
        (
            {"dependencies": ["httpx>=0.27", "rich"]},
            ("dependencies", "added", "rich", "medium"),
        ),
        ({"dependencies": []}, ("dependencies", "removed", "httpx", "low")),
        ({"dependencies": ["httpx>=0.28"]}, ("dependencies", "changed", "httpx", "low")),
    ],
)
def test_field_rules(overrides: dict[str, Any], expected: tuple[str, str, str, str]) -> None:
    c = only(diff(content(), content(**overrides)))
    assert (c.category, c.kind, c.item, c.impact) == expected


def test_model_added_or_removed_is_high() -> None:
    added = only(diff(content(model=None), content(model=ModelInfo(provider="p", name="n"))))
    assert (added.kind, added.after, added.impact) == ("added", "p/n", "high")
    gone = diff(content(), content(model=None))
    assert ("removed", "fake/m1", "high") in [(c.kind, c.before, c.impact) for c in gone.changes]
    assert "settings.temperature" in [c.item for c in gone.changes]


def test_values_are_shown_with_their_type() -> None:
    c = only(diff(content(config={"n": 1}), content(config={"n": "1"})))
    assert (c.before, c.after) == ("1", '"1"')


def test_list_order_does_not_matter() -> None:
    old = content(declared_tools=["a", "b"], env=["X", "Y"])
    assert diff(old, content(declared_tools=["b", "a"], env=["Y", "X"])).changes == []


def test_dependencies_are_matched_by_package_name() -> None:
    old = content(dependencies=["HTTPX >= 0.27", "Foo_Bar"])
    new = content(dependencies=["httpx>=0.28", "foo-bar[extra]"])
    changes = {c.item: (c.kind, c.before, c.after) for c in diff(old, new).changes}
    assert changes == {
        "httpx": ("changed", ">=0.27", ">=0.28"),
        "foo-bar": ("changed", "any version", "[extra]"),
    }


def test_secret_values_are_hidden() -> None:
    old = content(config={"api_key": "FAKE-old", "note": "plain"})
    new = content(config={"api_key": "FAKE-new", "note": "FAKE-sk-0000000000000000"})
    changes = {c.item: (c.before, c.after) for c in diff(old, new).changes}
    assert changes == {"api_key": (HIDDEN, HIDDEN), "note": ('"plain"', HIDDEN)}


# ---------- files ----------


def files(**paths: str) -> dict[str, str]:
    return {"agent.toml": sha256_text("toml"), **{p: sha256_text(t) for p, t in paths.items()}}


def test_prompt_lines_are_shown() -> None:
    old = content(files=files(**{"prompts/system.md": "a\nb\nc\n"}))
    new = content(files=files(**{"prompts/system.md": "a\nB\nc\nd\n"}))
    c = only(
        diff(old, new, {"prompts/system.md": "a\nb\nc\n"}, {"prompts/system.md": "a\nB\nc\nd\n"})
    )
    assert (c.category, c.kind, c.impact) == ("prompts", "changed", "medium")
    assert c.lines is not None
    assert (c.lines.added, c.lines.removed) == (2, 1)
    assert c.lines.lines == ["@@ -1,3 +1,4 @@", " a", "-b", "+B", " c", "+d"]


def test_secret_lines_in_prompts_are_hidden() -> None:
    old = content(files=files(**{"prompts/system.md": "a\n"}))
    new = content(files=files(**{"prompts/system.md": "a\nkey FAKE-sk-0000000000000000\n"}))
    c = only(
        diff(
            old,
            new,
            {"prompts/system.md": "a\n"},
            {"prompts/system.md": "a\nkey FAKE-sk-0000000000000000\n"},
        )
    )
    assert c.lines is not None
    assert c.lines.lines[-1] == "+" + HIDDEN


def test_long_prompt_diffs_are_capped() -> None:
    new_text = "".join(f"line {i}\n" for i in range(MAX_LINES + 50))
    old = content(files=files(**{"prompts/system.md": ""}))
    new = content(files=files(**{"prompts/system.md": new_text}))
    c = only(diff(old, new, {"prompts/system.md": ""}, {"prompts/system.md": new_text}))
    assert c.lines is not None
    assert len(c.lines.lines) == MAX_LINES
    assert c.lines.not_shown == 51  # 250 added lines + 1 "@@" line - 200 shown
    assert c.impact == "high"


@pytest.mark.parametrize(
    ("lines", "impact"), [(10, "low"), (11, "medium"), (50, "medium"), (51, "high")]
)
def test_code_impact_depends_on_scope(lines: int, impact: str) -> None:
    new_text = "".join(f"x{i} = {i}\n" for i in range(lines))
    old = content(files=files(**{"agent.py": ""}))
    new = content(files=files(**{"agent.py": new_text}))
    c = only(diff(old, new, {"agent.py": ""}, {"agent.py": new_text}))
    assert (c.category, c.impact) == ("code", impact)
    assert c.lines is not None
    assert c.lines.lines == []  # code shows counts only


def test_code_scope_is_the_total_across_files() -> None:
    six = "".join(f"x{i}\n" for i in range(6))
    old = content(files=files(**{"a.py": "", "b.py": ""}))
    new = content(files=files(**{"a.py": six, "b.py": six}))
    s = diff(old, new, {"a.py": "", "b.py": ""}, {"a.py": six, "b.py": six})
    assert [c.impact for c in s.changes] == ["medium", "medium"]  # 12 lines in total


def test_unknown_size_counts_as_medium_with_a_note() -> None:
    old = content(files=files(**{"agent.py": "x"}))
    new = content(files=files(**{"agent.py": "y"}))
    c = only(diff(old, new))  # readers have no content
    assert (c.impact, c.lines) == ("medium", None)
    assert c.note == "line changes unavailable: file not found"


def test_added_and_removed_files() -> None:
    old = content(files=files(**{"old.py": "a\nb\n"}))
    new = content(files=files(**{"new.py": "c\n"}))
    s = diff(old, new, {"old.py": "a\nb\n"}, {"new.py": "c\n"})
    got = {(c.kind, c.item): c.lines.total if c.lines else None for c in s.changes}
    assert got == {("added", "new.py"): 1, ("removed", "old.py"): 2}


def test_renamed_file_is_detected() -> None:
    old = content(files=files(**{"lib/a.py": "same"}))
    new = content(files=files(**{"lib/b.py": "same"}))
    c = only(diff(old, new))
    assert (c.kind, c.before, c.after, c.impact) == ("renamed", "lib/a.py", "lib/b.py", "low")


def test_other_files_stay_low() -> None:
    big = "x\n" * 500
    old = content(files=files(**{"data.csv": ""}))
    new = content(files=files(**{"data.csv": big}))
    c = only(diff(old, new, {"data.csv": ""}, {"data.csv": big}))
    assert (c.category, c.impact) == ("files", "low")


def test_agent_toml_is_compared_by_fields_only() -> None:
    old = content(files={"agent.toml": sha256_text("a")})
    new = content(files={"agent.toml": sha256_text("b")})
    assert diff(old, new).changes == []


# ---------- readers ----------


def test_folder_reader(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_bytes(b"one\r\ntwo\r\n")
    (tmp_path / "b.bin").write_bytes(b"\xff\xfe")
    read = folder_reader(tmp_path)
    assert read("a.md") == "one\ntwo\n"
    with pytest.raises(Unavailable, match="binary file"):
        read("b.bin")
    with pytest.raises(Unavailable, match="file not found"):
        read("missing.md")


def make_record(repo: Path, agent: str = "helpful_summarizer", **source: Any) -> Any:
    _, agent_content = load_agent(repo / "agents" / agent)
    src = Source(platform="local", agent_path=f"agents/{agent}", **source)
    return new_record(agent, agent_content, version=1, created_by="t", source=src)


def test_git_reader_reads_the_recorded_commit(repo: Path) -> None:
    record = make_record(repo, commit=git(["rev-parse", "HEAD"], repo))
    prompt = repo / "agents" / "helpful_summarizer" / "prompts" / "system.md"
    old_text = prompt.read_text()
    prompt.write_text("changed later\n")
    commit_all(repo)
    assert git_reader(repo, record, fetch_missing=False)("prompts/system.md") == old_text


def test_git_reader_refuses_content_that_does_not_match_the_record(repo: Path) -> None:
    prompt = repo / "agents" / "helpful_summarizer" / "prompts" / "system.md"
    prompt.write_text("not committed\n")  # the record sees this, the commit doesn't
    record = make_record(repo, commit=git(["rev-parse", "HEAD"], repo))
    with pytest.raises(Unavailable, match="differs from version 1"):
        git_reader(repo, record, fetch_missing=False)("prompts/system.md")


@pytest.mark.parametrize(
    ("source", "use_repo", "message"),
    [
        ({}, True, "no commit was recorded for version 1"),
        ({"commit": "a" * 40}, False, "not inside a Git repository"),
        ({"commit": "a" * 40}, True, "commit aaaaaaa is not in this copy"),
    ],
)
def test_git_reader_explains_why_it_cannot_read(
    repo: Path, source: dict[str, str], use_repo: bool, message: str
) -> None:
    record = make_record(repo, **source)
    read = git_reader(repo if use_repo else None, record, fetch_missing=False)
    with pytest.raises(Unavailable, match=message):
        read("prompts/system.md")


def test_git_reader_for_an_agent_recorded_outside_git(repo: Path) -> None:
    _, agent_content = load_agent(repo / "agents" / "runaway_loop")
    src = Source(platform="local", agent_path="/somewhere/else", commit="a" * 40)
    record = new_record("runaway_loop", agent_content, version=1, created_by="t", source=src)
    with pytest.raises(Unavailable, match="not in a Git repository when it was recorded"):
        git_reader(repo, record, fetch_missing=False)("agent.py")


def test_git_reader_file_missing_at_commit(repo: Path) -> None:
    record = make_record(repo, commit=git(["rev-parse", "HEAD"], repo))
    with pytest.raises(Unavailable, match="not found at commit"):
        git_reader(repo, record, fetch_missing=False)("nope.md")


def test_no_reader() -> None:
    with pytest.raises(Unavailable, match="because"):
        no_reader("because")("x")


# ---------- display ----------


def test_text_output() -> None:
    old = content(files=files(**{"prompts/system.md": "a\n"}))
    new = content(files=files(**{"prompts/system.md": "b\n"}), declared_tools=["search", "email"])
    text = to_text(diff(old, new, {"prompts/system.md": "a\n"}, {"prompts/system.md": "b\n"}))
    assert text.splitlines()[0] == "a: version 1 -> version 2  --  2 changes, highest impact: high"
    assert "  [high  ] tools        added    email" in text
    assert "             | -a" in text


def test_text_shows_hidden_line_count() -> None:
    new_text = "x\n" * (MAX_LINES + 5)
    old = content(files=files(**{"prompts/system.md": ""}))
    new = content(files=files(**{"prompts/system.md": new_text}))
    s = diff(old, new, {"prompts/system.md": ""}, {"prompts/system.md": new_text})
    assert "| ... 6 more lines" in to_text(s)
    assert "... 6 more lines" in to_markdown(s)


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        (diff(content(), content()), "no changes"),
        (diff(content(), content(max_steps=1)), "1 change, highest impact: low"),
    ],
)
def test_verdict(summary: ChangeSummary, expected: str) -> None:
    assert verdict(summary) == expected


def test_markdown_output_escapes_and_fences() -> None:
    old = content(config={"sep": "a|b"}, files=files(**{"prompts/system.md": "x\n"}))
    new = content(config={"sep": "c"}, files=files(**{"prompts/system.md": "````\n"}))
    md = to_markdown(diff(old, new, {"prompts/system.md": "x\n"}, {"prompts/system.md": "````\n"}))
    assert '| low | config | changed | sep: "a\\|b" -> "c" |' in md
    assert "`````diff" in md  # one backtick longer than the longest run in the content
    assert "<details><summary>Prompt lines: prompts/system.md</summary>" in md


def test_markdown_for_first_version_and_current_folder() -> None:
    s = compare(
        "a", None, content(), old_files=no_reader(""), new_files=no_reader(""), to_fingerprint=FP
    )
    assert to_markdown(s).startswith("#### a: current folder (first version)")


def test_describe_added_removed_and_renamed() -> None:
    old = content(config={"gone": 1}, files=files(**{"a.py": "same"}))
    new = content(config={"new": 2}, files=files(**{"b.py": "same"}))
    text = to_text(diff(old, new))
    assert "added    new = 2" in text
    assert "removed  gone (was 1)" in text
    assert "renamed  a.py -> b.py" in text


def test_prompt_size_unknown_is_medium() -> None:
    old = content(files=files(**{"prompts/system.md": "a"}))
    new = content(files=files(**{"prompts/system.md": "b"}))
    assert only(diff(old, new)).impact == "medium"
