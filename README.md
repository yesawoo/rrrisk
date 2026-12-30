# Rrrisk

Risk profiles for the folders in your repository.

A `.rrrisk` file says how much is at stake in its folder. A script gives each change the highest level it touches. Say it with
a growl.

```
risk: high
why: Names, addresses and order history of real customers.
reviewed: 2026-12-30
```

The rating says what a mistake could cost where the change lands. It does not read the code, find bugs, or approve or block
anything. A change rated low can still be wrong.

**Status:** draft. The format may still change.

## Getting started

You need Python 3.9 or later and Git. There is nothing to install.

1. **Copy the script.** Put `rrrisk.py` in your repository, for example in `scripts/`.

2. **Write the profiles.** Put a `.rrrisk` file in the folders that matter. Start with the root at `low`, because its level
   applies to everything below it, then add the folder you would least like to break.

   To have Claude Code propose them, copy the `skills/rrrisk` folder to `.claude/skills/rrrisk` in your repository, then ask:

   > Set up Rrrisk for this repo.

   It suggests a level and a reason for each folder, and you decide. Put the date you decided in `reviewed`. The skill is optional. The script itself uses no AI.

3. **Commit, then check them.** The script reads commits, so it does not see files you have not committed.

   ```bash
   python3 scripts/rrrisk.py check
   ```

4. **Rate your branch.**

   ```bash
   python3 scripts/rrrisk.py diff --base origin/main --head HEAD
   ```

## Example

`examples/demo.sh` builds a small invented shop in a temporary folder and rates a branch that edits three of its files:

```
risk: high  (3 changed paths)
downtime_cost_per_hour: 250 EUR  (highest of the profiles that give one)
  high      shop/accounts/.rrrisk [base, head]: Names, addresses and order history of real customers.
            shop/accounts/export.py
  medium    shop/.rrrisk [base, head]: Public storefront. A mistake shows, and is quick to fix.
            shop/accounts/export.py, shop/pages/cart.html
  low       .rrrisk [base, head]: Docs and tooling. Nothing in this folder is live.
            docs/setup.md, shop/accounts/export.py, shop/pages/cart.html
```

## Commands

| Command | What it does |
|---|---|
| `diff --base <commit> --head <commit>` | Rates the change between two commits |
| `pr <number>` | Rates a GitHub pull request. Needs the `gh` command line tool and the network |
| `paths <path>...` | Rates paths against one commit. `-` reads them from standard input |
| `check --require 'services/*'` | Fails on invalid profiles, on matching folders that have none, and on overdue reviews |

Add `--json` to a rating for machines. Ratings exit 0 at every level. Exit 2 means there is no rating: read it as unknown,
never as low. `check` exits 1 when it finds a problem.

## Keeping profiles current

Look at every profile again at least every 6 months, because a folder's risk changes as the code does. When someone has looked,
they set `reviewed` to that day, even if nothing else changed. An ordinary edit does not count as a review.

- `check` lists profiles whose review is due within 30 days, and fails once one is overdue or has no date.
- `check --warn-overdue` lists them without failing. Use it on pull requests, so an old profile does not hold up unrelated work,
  and run plain `check` on a schedule.
- Ratings ignore the date. An overdue profile still counts in full.

With the skill, ask Claude Code: "Which risk profiles need a review?"

## With coding agents and programs

[agents.md](agents.md) has a block to paste into `AGENTS.md` or `CLAUDE.md`, so agents look up the level before they edit and know
what to do with it. It also documents the `--json` output.

## In CI

[`examples/github-actions.yml`](examples/github-actions.yml) checks the profiles and shows the rating on each pull request, and
looks for overdue reviews once a week.

It runs the base branch's copy of the script, so editing the script in a pull request does not change that pull request's
rating. A pull request can still edit the workflow itself, so treat the result as information unless changes to your workflows
need a trusted reviewer. When you upgrade the script, merge the new version before you use anything new in a profile.

## More

- [SPEC.md](SPEC.md): the file format and every rule
- [agents.md](agents.md): setting up agents, and the JSON output
- [`skills/rrrisk/SKILL.md`](skills/rrrisk/SKILL.md): the Claude skill
- Tests: `python3 test_rrrisk.py`

## License

[MIT](LICENSE)
