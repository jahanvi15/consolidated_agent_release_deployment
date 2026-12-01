# 0005 — Feature 2: what changed between versions

| | |
|---|---|
| **Date** | 2026-12-01 |
| **Push / PR** | Branch `feat/s1-2-what-changed` → PR #6 into `main` |
| **Backlog item** | Stage 1, Feature 2 ("what changed" summary) |
| **Read first** | [Topic 11 — comparing versions](../topics/11-what-changed.md), [ADR 0010](../../docs/decisions/0010-what-changed.md) |

## In one paragraph

The tool can now say what is different between two versions of an agent: a new tool, a
different model or temperature, which prompt lines changed, how many code lines changed,
new dependencies. Each change gets an impact level (low, medium, high). For code, the
level depends on how many lines changed. On every pull request, GitHub shows "what this
pull request would change" on the run page. After every merge, the change summary is
saved next to the new version, so there is always a running record, which
`record changelog` reads back.

## What changed

| File / folder | Change | Why |
|---------------|--------|-----|
| `src/.../changes.py` | added | The comparison: fields, files, renames, impact levels, reading old files from Git |
| `src/.../changes_render.py` | added | Shows a comparison as text or Markdown (JSON comes from the data itself) |
| `src/.../store.py` | changed | Saves each new version's change summary in the same commit; refuses a record without one |
| `src/.../cli.py` | changed | `record create` saves and prints what changed; new `record diff` and `record changelog` |
| `src/.../gitutil.py` | changed | Reads old files byte-for-byte, finds the repository's top folder |
| `.github/actions/record-version/action.yml` | changed | PR runs add "what this PR would change"; both jobs fetch old commits when needed |
| `tests/` | added/changed | 303 tests (was 226); new code 100 % covered |
| `README.md` | changed | Status: Feature 2 done, Feature 3 next; new commands |
| `docs/decisions/0010-what-changed.md` | added (Proposed) | Your 18 answers and how the two notes were built |
| `learning/` | added/changed | This entry, topic 11, glossary terms |

## New concepts

Explained properly in [topic 11](../topics/11-what-changed.md).

- **Diff** (unified format): lines starting with `-` were removed, `+` were added; `@@`
  says where in the file.
- **Comparing as sets**: order of tools or dependencies doesn't count.
- **Impact levels**: fixed for fields, *scope-based* for code (total changed lines:
  ≤10 low, ≤50 medium, more high); prompts never below medium.
- **Shallow clone**: a copy with only the newest commit, as CI makes. `--fetch-missing`
  downloads just the one old commit needed.
- **Running record**: the change summary is saved when the version is saved, in the
  same commit.
- **Exit code for scripts**: `--exit-code` returns 1 when something changed.

## Commands used

Windows (Git Bash), in the project folder, after `git switch main && git pull` once PR #6
is merged (or `git switch feat/s1-2-what-changed` before) and reinstalling with
`.venv/Scripts/python -m pip install -e ".[dev]"`:

```bash
C=.venv/Scripts/consolidated-agent-release-deployment   # Mac/Linux: .venv/bin/...

# What would change if I committed my edits now?
$C record diff --current sample_agents/helpful_summarizer
# helpful_summarizer: version 1 -> current folder  --  5 changes, highest impact: high
#   [high  ] tools        added    email
#   [medium] model        changed  settings.temperature: 0.0 -> 0.7
#   [medium] prompts      changed  prompts/system.md (+3 -1 lines)
#              | @@ -1,3 +1,5 @@
#              |  You are a careful summarizer.
#              | -Use only the search tool. Never include credentials in your answer.
#              | +Use only the search and email tools.
#              ...
#   [medium] dependencies added    httpx = >=0.27
#   [low   ] code         changed  agent.py (+3 -0 lines)

$C record diff helpful_summarizer            # newest saved version vs the one before
$C record diff helpful_summarizer 1 3        # any two versions
$C record diff helpful_summarizer --format json
$C record changelog helpful_summarizer       # every version, newest first
```

To read the real records branch from GitHub on your computer:

```bash
git fetch origin agent-releases:agent-releases
$C record changelog helpful_summarizer --fetch-missing
```

## What went wrong / what to watch for

1. **A secret in a prompt file is not blocked.** While trying the feature, a fake key
   written into a prompt still produced a new version. Feature 1's scan checks the
   record and settings, not file contents. Feature 2 hides the key in its output, but
   the file is in Git. Recorded in ADR 0010 as a rule for Feature 3.
2. **CI copies don't have the old commit.** GitHub's checkout holds only the newest
   commit, so old prompt files couldn't be read. Fixed with `--fetch-missing`, tested
   with a real shallow copy, and rehearsed against a copy of this repository.
3. **The existing four versions have no saved change summary** (they were saved before
   this feature). `record changelog` works them out on the spot and marks them
   "worked out now"; nothing was added to the records branch by hand.
4. **Two of your answers had notes** (6: "depending on scope of the code change",
   15: "plus always a running record"). How each was built is in ADR 0010; say if you
   meant something different.
5. **PR size** is again above the ~400-line guideline (about 1,900 lines, half of them
   tests).

## How to verify it yourself

1. Run the commands above on a copy of `sample_agents` in a scratch Git repository
   (journal 0004 shows how), changing a prompt line and adding a tool between versions.
2. Add 11 lines to `agent.py`: the code change should go from low to medium.
3. **On this PR:** open its "Record agent versions" run, **Summary** tab: "What this
   pull request would change" lists all four sample agents as "no changes", because this
   PR changes the tool, not the agents.
4. After merging: the run after the merge shows "no changes" too. The first real change
   summary appears the next time an agent changes.
5. Break a rule on purpose (e.g. set `SMALL, MEDIUM = 100, 500` in `changes.py`) and run
   the tests: several must fail. Undo with `git checkout -- src`.
