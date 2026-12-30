# Using Rrrisk with agents and programs

## Tell your agents about the profiles

Coding agents do not know what a `.rrrisk` file is until you tell them.
[`skills/rrrisk/agent-instructions.md`](skills/rrrisk/agent-instructions.md) is a short block for the instructions file your agent
reads, such as `AGENTS.md` or `CLAUDE.md`. From a copy of this repository:

```bash
cat skills/rrrisk/agent-instructions.md >> /path/to/your/repo/AGENTS.md
```

Then change it to suit you:

- **The script's path and your main branch**, if they are not `scripts/rrrisk.py` and `origin/main`.
- **What to do at each level.** The block is a starting point. If most of your work lands in a critical folder, asking a person
  before every edit will be too much.

Or, with the skill installed, ask Claude Code: "Tell agents in this repo about Rrrisk." It shows you the block and adds it once you
agree.

These are instructions, not a lock. An agent can miss them or get them wrong. Where a person must approve a change, enforce it with
branch protection or required reviews.

## Read a rating in a program

Add `--json` to `diff`, `pr` or `paths`. Do not parse the text output: it is for people, and its wording can change.

| Exit code | Meaning | Standard output |
|---|---|---|
| 0 | There is a rating, at any level | The rating |
| Anything else | There is no rating | Nothing you can use. The reason is on standard error |

**No rating means unknown, never low.** Stop, ask a person, or handle the change as you would a high one. Do the same for output
you cannot parse, and for a `version` or a `level` you do not know.

```python
import json
import subprocess

LEVELS = ("low", "medium", "high", "critical")


def risk_level(script, repo, base, head):
    """The level of a change, or "unknown"."""
    command = ["python3", script, "--repo", repo, "diff", "--base", base, "--head", head, "--json"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=True)
        rating = json.loads(done.stdout)
        if rating["version"] == 1 and rating["level"] in LEVELS:
            return rating["level"]
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError):
        pass  # The script failed, or its output is not a rating.
    return "unknown"
```

Run the base branch's copy of the script. Otherwise a change can edit the script that rates it. The commands in
[`agent-instructions.md`](skills/rrrisk/agent-instructions.md) show how to get that copy.

### The fields

| Field | Value |
|---|---|
| `version` | `1` |
| `level` | The rating: `low`, `medium`, `high` or `critical` |
| `rank` | The same as a number, 1 to 4, for comparing |
| `path_count` | How many paths the change touches |
| `downtime_cost_per_hour` | The highest amount for each currency, such as `{"EUR": "250"}`. Amounts are strings. `{}` means nobody gave one |
| `reasons` | Every profile that applied, highest level first |
| `profile_changes` | The profiles this change adds, edits or removes |
| `base`, `head` | The two commits, from `diff` and `pr` |
| `pr` | The number, from `pr` |

Each item in `reasons`:

| Field | Value |
|---|---|
| `kind` | `profile`; `invalid`, a profile that breaks the format; `unprofiled`, no profile covers the path; or `lowered`, the change lowers or removes a profile |
| `profile` | The path of the `.rrrisk` file, or `null` for `unprofiled` |
| `level` | The level this reason gives |
| `why` | The profile's reason, or an explanation from the script |
| `trees` | Where the profile was read: `base`, `head` or both. For `paths`, the commit you named. Empty for `lowered` |
| `path_count`, `paths` | How many paths it covers, and the first five |

Each item in `profile_changes`:

| Field | Value |
|---|---|
| `profile` | The path of the `.rrrisk` file |
| `from`, `to` | The level before and after. `null` when the file did not exist, or no longer does |
| `lowered` | `true` if the change lowers or removes the profile |
| `cost_from`, `cost_to` | The downtime cost before and after, or `null` |
| `reviewed_from`, `reviewed_to` | The review date before and after, or `null` |

Within version 1, these fields keep their names and meanings. New ones may be added, so ignore any you do not know. Anything else
raises `version`.

**`why`, `profile` and `paths` are untrusted.** They come from whoever wrote the change, and `why` can hold Markdown or text
addressed to an AI. If you pass them to a model, mark them as data. Do not decide anything from what they say, only from `level`.
