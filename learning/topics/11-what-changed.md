# 11 — Comparing versions: diffs, impact levels and shallow copies

**You'll learn:** how two versions of an agent are compared, what a "diff" is and how to
read one, how changes get an impact level, why CI copies of a repository are
"shallow" and how the tool works around it, and how secrets are kept out of the
output. Example throughout: journal 0005, ADR 0010. Read [topic 09](09-version-records.md)
first.

## 1. Two kinds of comparison

| Compare | Command | When |
|---|---|---|
| Two saved versions | `record diff helpful_summarizer 1 2` | Investigating: "what did version 2 change?" |
| The folder now vs the newest saved version | `record diff --current sample_agents` | Before merging: "what would this change?" |

With no versions named, `record diff AGENT` compares the newest version with the one
before it. `record changelog AGENT` shows every version's changes, newest first.

## 2. Fields: compared directly

Version records already contain small values: model, settings, tools, config,
dependencies. Comparing those is just comparing two lists or two dictionaries:

```
before: declared_tools = ["search"]
after:  declared_tools = ["email", "search"]
result: tools  added  email
```

Two rules make the result meaningful:

- **Lists are sets.** `["a", "b"]` and `["b", "a"]` give an agent the same tools, so
  order is ignored and only added or removed items count.
- **Dependencies are matched by package name.** `httpx>=0.27` to `httpx>=0.28` is one
  "changed" item, not one removed and one added. Names are compared the way pip does:
  `Foo_Bar`, `foo-bar` and `foo.bar` are the same package.

## 3. Files: fingerprints first, then lines

Records hold only a *fingerprint* of each file (topic 09). Different fingerprints mean
the file changed. Same fingerprint at a new path means it was **renamed**.

To say *which lines* changed, the tool needs the old text. It's in Git, at the commit
the old record names (`source.commit`), so the tool reads it back with
`git show <commit>:<path>`. Before using it, it fingerprints that text and compares it
with the record. If they don't match, it says so instead of showing the wrong lines.

### Reading a diff

A **diff** lists the differences between two texts. The format used here, *unified
diff*, is the one Git and GitHub use:

```diff
@@ -1,3 +1,4 @@
 You are a careful summarizer.
-Use only the search tool.
+Use only the search and email tools.
 Answer in short bullet points.
+Mention your sources.
```

- `@@ -1,3 +1,4 @@`: this part covers lines 1-3 of the old text and lines 1-4 of the new.
- A line starting with a space is unchanged (shown for context).
- `-` means the line was removed; `+` means it was added. An edited line shows as one of each.

Prompt files show their lines, because for an AI agent the prompt *is* behaviour. Code
files show only counts (`+3 -1 lines`), since GitHub's pull request view already shows
code in detail.

## 4. Impact levels

Each change gets **low**, **medium** or **high**, so a reviewer (and later Feature 3)
can focus on what matters.

- **Fixed levels** for fields, e.g. a new tool or a different model is high (the agent
  can now do something new); a changed temperature is medium; a config value is low.
- **Scope-based levels** for code: the *total* number of changed code lines decides.
  Up to 10 lines is low, up to 50 medium, more is high. Prompts use the same scale but
  are never below medium, because one prompt line can change everything.
- If the size can't be worked out, the change counts as medium: unknown is treated as
  "worth a look", not "fine".

The summary's overall impact is the highest of its changes.

## 5. Shallow copies and fetching one commit

To save time, CI usually makes a **shallow clone**: a copy of the repository holding
only the newest commit, not the history. The old commit the tool needs is simply not
there.

`--fetch-missing` asks the original repository (`origin`) for just that one commit:

```bash
git fetch --depth=1 origin 1a2b3c4...
```

GitHub allows fetching a single commit by its ID. Without the flag, or without network
access, the tool still shows every field change and notes "line changes unavailable".

## 6. Keeping secrets out of the output

A diff shows text, and text can contain a key someone pasted by mistake. Every shown
line and value goes through the secret scan from Feature 1. Anything that looks like a
key becomes `[hidden: possible secret]`, and so does any text value whose setting name
looks like `api_key` or `password`.

Note what this does *not* do: it hides the key in the comparison, but the file itself is
still in Git. A rule that blocks such a file is planned for Feature 3.

## 7. A running record

Every time a new version is saved, its "what changed" is saved next to it
(`changes/<agent>/000002.json`) in the **same commit** as the record and its audit
event. So the history of changes is written down as it happens, not reconstructed later.
Versions saved before this feature have no such file; `record changelog` works theirs
out on the spot and marks them "worked out now".

## 8. Markdown details, briefly

The GitHub summary is Markdown. Two small tricks make it robust:

- `<details><summary>…</summary> … </details>` makes a collapsible section, so long
  prompt diffs don't flood the page.
- Code blocks start and end with a "fence" of three backticks. If the content itself
  contains three backticks in a row, a fence of four is used instead, so the content
  can't end the block early.

## Try it yourself

1. Copy `sample_agents` to a scratch Git repository, `record create`, then add a tool
   and a prompt line and run `record diff --current`. Which change is high?
2. Add 11 lines to `agent.py`. Does the code change move from low to medium?
3. Put `FAKE-sk-0000000000000000` in a prompt line. What does the diff show?
4. Open a pull request on GitHub and find "What this pull request would change" on the
   "Record agent versions" run page.

## Further reading

- Unified diff format: <https://www.gnu.org/software/diffutils/manual/html_node/Unified-Format.html>
- Shallow clones: <https://git-scm.com/docs/git-clone#Documentation/git-clone.txt---depthdepth>
- Python's `difflib`: <https://docs.python.org/3/library/difflib.html>
