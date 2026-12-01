"""Shared test helpers ("fixtures"). pytest finds this file automatically."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from consolidated_agent_release_deployment.changes import ChangeSummary, compare, no_reader
from consolidated_agent_release_deployment.gitutil import git
from consolidated_agent_release_deployment.version_record import VersionRecord
from sample_agents.harness import AGENTS_DIR

# A fixed identity for test commits, so tests never depend on the machine's Git setup.
IDENTITY = ["-c", "user.name=Test User", "-c", "user.email=test@example.invalid"]


def commit_all(repo: Path, message: str = "change") -> str:
    git(["add", "-A"], repo)
    git([*IDENTITY, "commit", "--quiet", "-m", message], repo)
    return git(["rev-parse", "HEAD"], repo)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A fresh Git repository (no network) containing a copy of the sample agents."""
    root = tmp_path / "repo"
    shutil.copytree(AGENTS_DIR, root / "agents", ignore=shutil.ignore_patterns("__pycache__"))
    git(["init", "--quiet", "--initial-branch=main"], tmp_path / "repo")
    git(["config", "user.name", "Test User"], root)
    commit_all(root, "add agents")
    return root


def summary_for(record: VersionRecord, previous: VersionRecord | None = None) -> ChangeSummary:
    """The change summary that must be saved with ``record`` (no file contents read)."""
    return compare(
        record.agent,
        previous.content if previous else None,
        record.content,
        old_files=no_reader("not needed in this test"),
        new_files=no_reader("not needed in this test"),
        from_version=previous.version if previous else None,
        to_version=record.version,
        from_fingerprint=previous.fingerprint if previous else None,
        to_fingerprint=record.fingerprint,
    )
