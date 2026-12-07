# 0010. "What changed": field and file comparison, impact levels, running record

- **Status:** Proposed
- **Date:** 2026-12-01
- **Decider:** Jahanvi Joshi (answers given 2026-12-01; to accept)

## Context

Feature 2 compares two versions of an agent and says what is different. Feature 3
(rule checks) and Feature 8 (sign-off) will read its result, e.g. "a high-impact change
needs review". Version records hold small values and file *fingerprints* only
(ADR 0008, 3C), so showing changed lines means reading old files back from Git.
Eighteen questions were asked; the chosen option for each is below.

## Decision

| # | Question | Chosen |
|---|----------|--------|
| 1 | Which two versions | Any two saved versions, plus "what would change": the folder now against the newest saved version |
| 2 | Compared against what, long term | The newest saved version now; ready to compare against "running in production" once Feature 5 exists |
| 3 | First version | "New agent, first version" with a one-line overview |
| 4 | How deep | Field level, plus changed lines for prompt files (code shows counts only) |
| 5 | Grouping | By category, with an impact level per change |
| 6 | Who sets impact levels | Fixed defaults in code, **scope-based for code changes** (owner's note) |
| 7 | List order | Ignored: tools, env, dependencies compared as sets |
| 8 | Dependencies | Matched by package name, so a new version rule is "changed" |
| 9 | Renamed files | Detected: same fingerprint, new path |
| 10 | Renamed agent | Treated as a new agent |
| 11 | Secrets in output | Lines and values that look like a secret are hidden |
| 12 | Size | At most 200 diff lines shown per prompt file, then "... N more lines" |
| 13 | Formats | JSON (the real result, `schema_version` 1), text and Markdown |
| 14 | On GitHub | Run summary page: on pull requests ("would change") and after merge ("changed") |
| 15 | Saved or computed | Computed on request, **plus always a running record** (owner's note) |
| 16 | Command | `record diff AGENT [FROM [TO]]`, `record diff --current PATH...` |
| 17 | Exit code | 0 by default; `--exit-code` gives 1 when something changed |
| 18 | Branch | New branch from `main` after PR #5 was merged; this is PR #6 |

How the two owner's notes were implemented:

- **6, scope-based:** code changes are rated by the total number of changed code lines
  in the comparison: up to 10 = low, up to 50 = medium, more = high. Prompts use the same
  scale but are never below medium. Unknown size (old file unreadable) = medium. Other
  files are low. Field changes have fixed levels: model changed, added or removed = high;
  tool added = high; tool removed, model setting changed, `max_steps` raised,
  entrypoint changed, env name added, dependency added = medium; everything else low.
- **15, running record:** every new version saves its change summary at
  `changes/<agent>/<version, 6 digits>.json` on `agent-releases`, in the **same commit**
  as its record and audit event. The store refuses a record without a matching summary
  (same agent, version and fingerprint). `record changelog AGENT` reads them all, and
  works out any missing ones (versions saved before this ADR) on the spot, marked as such.

Other details:

- Old files are read from Git at the record's `source.commit` and checked against the
  record's fingerprint before use; anything that doesn't match, or can't be found, is
  reported as "line changes unavailable: <reason>" and the field changes still show.
- CI copies hold only the newest commit. `--fetch-missing` downloads the one old commit
  needed (`git fetch --depth=1 origin <commit>`); the Action passes it on both jobs.
  The pull request job keeps read-only access; fetching needs no write permission.
- `agent.toml` is compared field by field, not as a file, so it never appears twice.

## Consequences

- The running record adds one small file per new version. It is not part of the audit
  hash chain; `audit verify` doesn't check it yet.
- Feature 1's secret scan checks the record and settings, not file contents, so a key
  written inside a prompt file is saved in Git (and hidden only in Feature 2's output).
  Candidate rule for Feature 3.
- Impact thresholds are code constants; Feature 3 is the natural place to make them
  editable per team.
- Comparing in a repository without network access to `origin` shows field changes but
  not line changes for commits that aren't present.
