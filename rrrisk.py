#!/usr/bin/env python3
# Copyright (c) 2026 Yes Awoo, LLC
# SPDX-License-Identifier: MIT
"""Rate a change from the .rrrisk files that cover it. The format is in SPEC.md.

A .rrrisk file covers its folder and everything under it. For each changed path the script climbs to the
repository root, collects every profile on the way, and takes the highest level; the change gets the
highest level of any path. Profiles are read from the base AND the head, so a change cannot lower its own
rating. Everything is read from git objects: no working tree, no network, nothing executed.

    rrrisk.py diff --base origin/main --head HEAD   rate the change between two commits
    rrrisk.py pr 123                                the same for a GitHub PR (gh and git fetch: needs network)
    rrrisk.py paths shop/pages/cart.html            rate paths against one commit (--ref, default HEAD); - reads stdin
    rrrisk.py check --require 'services/*'          fail on invalid profiles, on folders without one, and on
                                                    profiles nobody has reviewed in the last 6 months

Rating commands print text, or JSON with --json, and exit 0 whatever the level: this is a signal, not a gate.
A rating never depends on today's date. Only `check` does.
Exit 2 means there is NO rating. Treat that as unknown, never as low. `check` exits 1 when it finds a problem.
"""

import argparse
import calendar
import datetime
import decimal
import fnmatch
import functools
import json
import re
import subprocess
import sys
import unicodedata

NAME = ".rrrisk"
LEVELS = ("low", "medium", "high", "critical")
UNPROFILED = "high"  # no profile anywhere above the path
INVALID = "critical"  # a profile we cannot read says nothing, so assume the worst
LOWERED = "high"  # the least a change that lowers or removes a profile gets
COST = "downtime_cost_per_hour"
MONEY = re.compile(r"((?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,3})?) ([A-Z]{3})")  # 250 EUR
REVIEW_MONTHS = 6  # a review is good for this long
NOTICE_DAYS = 30  # and `check` warns this long before it runs out
MAX_BYTES = 2048
MAX_WHY = 200
SAMPLE = 5
LOOKALIKE = re.compile(r"\.r*isk", re.IGNORECASE)


class Unrated(Exception):
    """No rating can be given."""


class Invalid(Exception):
    """A profile that does not follow the format."""


def rank(level):
    return LEVELS.index(level) + 1


def highest(levels):
    return max(levels, key=rank)


def parse(data):
    """The profile in `data` (bytes) as {level, why, here, cost, reviewed}. Raises Invalid."""
    if len(data) > MAX_BYTES:
        raise Invalid(f"larger than {MAX_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Invalid("not UTF-8") from None
    fields = {}
    for number, line in enumerate(text.split("\n"), 1):
        # Control, format (bidi, zero width) and line-separator characters can make a file read as something else.
        if any(unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cn") for char in line):
            raise Invalid(f"line {number}: control or invisible character")
        if not line.strip() or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-z_]+): (\S(?:.*\S)?)", line)
        if not match:
            raise Invalid(f"line {number}: expected `key: value`")
        key, value = match.groups()
        if key in fields:
            raise Invalid(f"line {number}: `{key}` is given twice")
        if key not in ("risk", "why", "here", COST, "reviewed"):
            raise Invalid(f"line {number}: unknown key")
        fields[key] = value

    for key in ("risk", "why"):
        if key not in fields:
            raise Invalid(f"`{key}` is missing")
    level = fields["risk"]
    if level not in LEVELS:
        raise Invalid(f"`risk` must be one of {', '.join(LEVELS)}")
    if len(fields["why"]) > MAX_WHY:
        raise Invalid(f"`why` is longer than {MAX_WHY} characters")
    here = fields.get("here")
    if here is not None:
        if here not in LEVELS:
            raise Invalid(f"`here` must be one of {', '.join(LEVELS)}")
        if rank(here) <= rank(level):
            raise Invalid("`here` must be higher than the folder's level")
    cost = fields.get(COST)
    if cost is not None and not MONEY.fullmatch(cost):
        raise Invalid(f"`{COST}` must be an amount and a currency code, for example `250 EUR`")
    reviewed = fields.get("reviewed")
    if reviewed is not None and not parse_date(reviewed):
        raise Invalid("`reviewed` must be a date written YYYY-MM-DD")
    return {"level": level, "why": fields["why"], "here": here, "cost": cost, "reviewed": reviewed}


def parse_date(text):
    """The date in `text`, or None if it is not a real one written YYYY-MM-DD."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        return datetime.date.fromisoformat(text)
    except ValueError:
        return None


def review_due(reviewed):
    """The last day a review done on `reviewed` still counts: the same day 6 months on, or that month's last day."""
    years, month = divmod(reviewed.month - 1 + REVIEW_MONTHS, 12)
    year, month = reviewed.year + years, month + 1
    return datetime.date(year, month, min(reviewed.day, calendar.monthrange(year, month)[1]))


def git(repo, *args):
    done = subprocess.run(["git", "-C", repo, *args], capture_output=True, check=False)
    if done.returncode:
        raise Unrated(f"git {args[0]} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def text_path(raw):
    return raw.decode("utf-8", "surrogateescape")


def commit(repo, ref):
    if ref.startswith("-"):
        raise Unrated(f"not a commit: {ref}")
    return git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}").decode().strip()


def folder_of(path):
    return path.rpartition("/")[0]


def contains(folder, path):
    return not folder or path == folder or path.startswith(folder + "/")


@functools.cache
def read_profile(repo, mode, blob):
    try:
        if mode not in ("100644", "100755"):
            raise Invalid("not a regular file")
        return parse(git(repo, "cat-file", "blob", blob))
    except Invalid as error:
        return {"level": INVALID, "why": None, "here": None, "cost": None, "reviewed": None, "error": str(error)}


class Tree:
    """The files of one commit, and its profiles by folder ('' is the root)."""

    def __init__(self, repo, sha):
        self.files = []
        self.profiles = {}
        for entry in git(repo, "ls-tree", "-r", "-z", "--full-tree", sha).split(b"\0"):
            if not entry:
                continue
            meta, _, raw = entry.partition(b"\t")
            mode, _, blob = meta.decode().split(" ")
            path = text_path(raw)
            self.files.append(path)
            if path.rpartition("/")[2] == NAME:
                self.profiles[folder_of(path)] = read_profile(repo, mode, blob)

    def covering(self, path):
        """(folder, level, profile) for each profile that applies to `path`. A folder also gets those inside it."""
        for folder, profile in self.profiles.items():
            if contains(folder, path) or contains(path, folder):
                direct = folder == folder_of(path) or contains(path, folder)
                yield folder, (profile["here"] if direct and profile["here"] else profile["level"]), profile


def clean_path(path):
    path = path.removeprefix("./").rstrip("/")
    if not path or path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/")):
        raise Unrated(f"not a path inside the repository: {path!r}")
    return path


def profile_changes(before, after, paths):
    """What a change to `paths` did to the profiles. Removing one counts as lowering it."""
    changes = []
    for folder in sorted(before.profiles.keys() | after.profiles.keys()):
        old, new = before.profiles.get(folder), after.profiles.get(folder)
        if old == new or profile_path(folder) not in paths:
            continue
        lowered = old is not None and (
            new is None
            or rank(new["level"]) < rank(old["level"])
            or rank(new["here"] or new["level"]) < rank(old["here"] or old["level"])
        )
        changes.append({
            "profile": profile_path(folder),
            "from": old and old["level"],
            "to": new and new["level"],
            "lowered": lowered,
            "cost_from": old and old["cost"],
            "cost_to": new and new["cost"],
            "reviewed_from": old and old["reviewed"],
            "reviewed_to": new and new["reviewed"],
        })
    return changes


def profile_path(folder):
    return f"{folder}/{NAME}" if folder else NAME


def highest_costs(costs):
    """The highest amount in each currency, as {"EUR": "250"}. Never added up and never converted."""
    best = {}
    for cost in costs:
        amount, currency = MONEY.fullmatch(cost).groups()
        if currency not in best or decimal.Decimal(amount) > decimal.Decimal(best[currency]):
            best[currency] = amount
    return dict(sorted(best.items()))


def rate(paths, trees, changes=()):
    """Rate `paths` against `trees`, a dict of name to Tree, plus the profile edits in `changes`."""
    if not paths:
        raise Unrated("no changed paths")
    reasons = {}
    costs = set()

    def add(kind, profile, level, tree, path, why):
        key = (kind, profile, level, why)
        reason = reasons.setdefault(key, {"trees": set(), "paths": set()})
        if tree:
            reason["trees"].add(tree)
        reason["paths"].add(path)

    for path in set(paths):
        for name, tree in trees.items():
            found = False
            for folder, level, profile in tree.covering(path):
                found = True
                if profile["cost"]:
                    costs.add(profile["cost"])
                if "error" in profile:
                    add("invalid", profile_path(folder), level, name, path, f"invalid profile: {profile['error']}")
                else:
                    add("profile", profile_path(folder), level, name, path, profile["why"])
            if not found:
                add("unprofiled", None, UNPROFILED, name, path, "no profile covers this path")

    for change in changes:
        if change["lowered"]:
            why = f"this change lowers or removes a profile (level {change['from']} to {change['to'] or 'none'})"
            add("lowered", change["profile"], LOWERED, None, change["profile"], why)

    listed = [
        {
            "kind": kind, "profile": profile, "level": level, "why": why,
            "trees": sorted(found["trees"]), "path_count": len(found["paths"]), "paths": sorted(found["paths"])[:SAMPLE],
        }
        for (kind, profile, level, why), found in reasons.items()
    ]
    listed.sort(key=lambda r: (-rank(r["level"]), r["profile"] or "", r["kind"], r["why"], r["trees"]))
    level = highest(r["level"] for r in listed)
    return {
        "version": 1, "level": level, "rank": rank(level),
        "path_count": len(set(paths)), COST: highest_costs(sorted(costs)),
        "reasons": listed, "profile_changes": list(changes),
    }


def rate_diff(repo, base_ref, head_ref):
    base, head = commit(repo, base_ref), commit(repo, head_ref)
    fork = git(repo, "merge-base", base, head).decode().split()[0]
    # Plumbing, so user configuration cannot change it. No rename detection: a rename is its old path and its new one.
    # .gitmodules can ask git to hide submodule changes, hence the last flag.
    raw = git(
        repo, "diff-tree", "-r", "-z", "--name-only", "--no-renames", "--no-relative", "--ignore-submodules=none", fork, head
    )
    paths = [text_path(path) for path in raw.split(b"\0") if path]
    trees = {"base": Tree(repo, base), "head": Tree(repo, head)}
    # Compared with the fork point, so a profile raised on the base meanwhile is not blamed on this change.
    changes = profile_changes(Tree(repo, fork), trees["head"], set(paths))
    return {**rate(paths, trees, changes), "base": base, "head": head}


def rate_pr(repo, number):
    """Rate a GitHub PR of the repository in `repo`. Only this function uses the network."""
    done = subprocess.run(
        ["gh", "pr", "view", str(number), "--json", "baseRefName,headRefOid"], cwd=repo, check=False,
        capture_output=True, text=True,
    )
    if done.returncode:
        raise Unrated(f"gh pr view failed: {done.stderr.strip()}")
    pr = json.loads(done.stdout)
    git(repo, "fetch", "--quiet", "--no-tags", "origin", f"refs/heads/{pr['baseRefName']}")
    base = commit(repo, "FETCH_HEAD")
    git(repo, "fetch", "--quiet", "--no-tags", "origin", f"refs/pull/{number}/head")
    if commit(repo, "FETCH_HEAD") != pr["headRefOid"]:
        raise Unrated("the PR head moved while it was being read; run it again")
    return {**rate_diff(repo, base, pr["headRefOid"]), "pr": number}


def check(tree, required):
    """Problems with the profiles of `tree`: invalid ones, near-miss names, and `required` folders without one."""
    problems = [f"{profile_path(f)}: {p['error']}" for f, p in tree.profiles.items() if "error" in p]
    folders = set()
    for path in tree.files:
        name = path.rpartition("/")[2]
        if name != NAME and LOOKALIKE.fullmatch(name):
            problems.append(f"{path}: looks like a risk profile, but only {NAME} is read")
        parts = path.split("/")[:-1]
        folders.update("/".join(parts[:end]) for end in range(1, len(parts) + 1))
    for pattern in required:
        wanted = pattern.split("/")
        for folder in folders:
            parts = folder.split("/")
            matches = len(parts) == len(wanted) and all(map(fnmatch.fnmatchcase, parts, wanted))
            if matches and folder not in tree.profiles:
                problems.append(f"{folder}: no {NAME} file (required by {pattern!r})")
    return sorted(set(problems))


def review_status(tree, today):
    """(errors, overdue, soon) for the review dates of the valid profiles of `tree`, each a list of messages."""
    errors, overdue, soon = [], [], []
    for folder, profile in sorted(tree.profiles.items()):
        if "error" in profile:
            continue
        name = profile_path(folder)
        if not profile["reviewed"]:
            overdue.append(f"{name}: never reviewed (no `reviewed` date)")
            continue
        reviewed = parse_date(profile["reviewed"])
        # One day of slack: it can already be tomorrow where the reviewer is.
        if reviewed > today + datetime.timedelta(days=1):
            errors.append(f"{name}: reviewed {reviewed}, which is in the future")
            continue
        due = review_due(reviewed)
        if today > due:
            overdue.append(f"{name}: review overdue since {due} (last reviewed {reviewed})")
        elif today >= due - datetime.timedelta(days=NOTICE_DAYS):
            soon.append(f"{name}: review due by {due} (last reviewed {reviewed})")
    return errors, overdue, soon


def shown(text):
    """`text` on one line and in ASCII, quoted if it could be mistaken for something else.

    Paths and reasons come from whoever wrote the change. GitHub Actions obeys `::command::` at the start of a log line and
    `##[command]` anywhere in one, so both are broken up. Other CI systems may have commands of their own.
    """
    if re.fullmatch(r"[ -~]*", text) and "##" not in text and not text.lstrip().startswith("::"):
        return text
    return json.dumps(text).replace("#", "\\u0023")


def render(result):
    lines = [f"risk: {result['level']}  ({result['path_count']} changed paths)"]
    if result[COST]:
        amounts = ", ".join(f"{amount} {currency}" for currency, amount in result[COST].items())
        lines.append(f"{COST}: {amounts}  (highest of the profiles that give one)")
    for reason in result["reasons"]:
        source = shown(reason["profile"] or "(no profile)")
        trees = f" [{', '.join(reason['trees'])}]" if reason["trees"] else ""
        lines.append(f"  {reason['level']:<8}  {source}{trees}: {shown(reason['why'])}")
        more = reason["path_count"] - len(reason["paths"])
        lines.append(f"            {', '.join(map(shown, reason['paths']))}{f' and {more} more' if more else ''}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=".", help="path to the git repository (default: the current one)")
    commands = parser.add_subparsers(dest="command", required=True)
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument("--json", action="store_true")
    diff = commands.add_parser("diff", parents=[output], help="rate the change between two commits")
    diff.add_argument("--base", default="origin/main")
    diff.add_argument("--head", default="HEAD")
    pr = commands.add_parser("pr", parents=[output], help="rate a GitHub PR (network)")
    pr.add_argument("number", type=int)
    some = commands.add_parser("paths", parents=[output], help="rate paths against one commit")
    some.add_argument("--ref", default="HEAD")
    some.add_argument("path", nargs="+", help="paths from the repository root, or - for one per line on stdin")
    checker = commands.add_parser("check", help="validate the profiles of a commit")
    checker.add_argument("--ref", default="HEAD")
    checker.add_argument("--require", action="append", default=[], metavar="PATTERN",
                         help="folders that must have a profile; * matches within one path segment")
    checker.add_argument("--warn-overdue", action="store_true",
                         help="report overdue reviews without failing, for checks that run on every change")
    checker.add_argument("--today", metavar="YYYY-MM-DD", help="the date to measure reviews against (default: today, UTC)")
    args = parser.parse_args(argv)

    try:
        if args.command == "check":
            tree = Tree(args.repo, commit(args.repo, args.ref))
            today = parse_date(args.today) if args.today else datetime.datetime.now(datetime.timezone.utc).date()
            if not today:
                raise Unrated(f"not a date: {args.today}")
            errors, overdue, soon = review_status(tree, today)
            errors = check(tree, args.require) + errors
            # Every line starts with a fixed word, so a CI job can search for it.
            for word, messages in (("error", errors), ("overdue", overdue), ("due soon", soon)):
                for message in messages:
                    print(f"{word}: {shown(message)}")
            print(f"{len(tree.profiles)} profiles, {len(errors)} errors, {len(overdue)} overdue, {len(soon)} due soon")
            return 1 if errors or (overdue and not args.warn_overdue) else 0
        if args.command == "diff":
            result = rate_diff(args.repo, args.base, args.head)
        elif args.command == "pr":
            result = rate_pr(args.repo, args.number)
        else:
            given = sys.stdin.read().splitlines() if args.path == ["-"] else args.path
            result = rate([clean_path(path) for path in given], {args.ref: Tree(args.repo, commit(args.repo, args.ref))})
    except (Unrated, OSError, ValueError) as error:
        print(f"no rating: {shown(str(error))}", file=sys.stderr)
        return 2
    # In JSON a # only occurs inside a string, so this changes no value. It keeps `##[command]` out of CI logs, as shown() does.
    print(json.dumps(result, indent=2).replace("##", "\\u0023\\u0023") if args.json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
