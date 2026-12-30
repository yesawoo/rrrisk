#!/usr/bin/env python3
"""Tests for rrrisk.py and the examples in the documentation. They build small git repositories: no network."""

import contextlib
import datetime
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import rrrisk

# Inside a git hook, variables such as GIT_DIR point at the caller's repository. Without this, the tests would commit there.
for name in subprocess.run(
    ["git", "rev-parse", "--local-env-vars"], check=True, capture_output=True, text=True
).stdout.split():
    os.environ.pop(name, None)


def profile(level, here=None, why="because", cost=None, reviewed=None):
    text = f"risk: {level}\nwhy: {why}\n" + (f"here: {here}\n" if here else "")
    text += f"downtime_cost_per_hour: {cost}\n" if cost else ""
    return text + (f"reviewed: {reviewed}\n" if reviewed else "")


class ParseTest(unittest.TestCase):
    def test_every_level(self):
        for level in rrrisk.LEVELS:
            self.assertEqual(rrrisk.parse(profile(level).encode())["level"], level)

    def test_comments_blank_lines_and_here(self):
        text = "# a note\n\nwhy: Holds member data: names\nhere: critical\nrisk: high\n"
        self.assertEqual(
            rrrisk.parse(text.encode()), {"level": "high", "why": "Holds member data: names", "here": "critical", "cost": None,
             "reviewed": None},
        )

    def test_downtime_cost(self):
        for cost in ("0 EUR", "250 USD", "1200.50 JPY", "0.125 KWD"):
            self.assertEqual(rrrisk.parse(profile("low", cost=cost).encode())["cost"], cost)
        for cost in ("250", "EUR", "250EUR", "EUR 250", "250 eur", "-1 EUR", "1,200 EUR", "1e3 EUR", "$5", "05 EUR",
                     ".5 EUR", "5. EUR", "250  EUR", "250 EURO", "NaN EUR", "\u0665 EUR", "1.2345 EUR", "9" * 13 + " EUR"):
            with self.subTest(cost), self.assertRaises(rrrisk.Invalid):
                rrrisk.parse(profile("low", cost=cost).encode())

    def test_review_date(self):
        self.assertEqual(rrrisk.parse(profile("low", reviewed="2028-02-29").encode())["reviewed"], "2028-02-29")
        for text in ("2027-02-29", "2027-13-01", "2027-1-1", "20270101", "2027-W01-1", "01-02-2027", "yesterday",
                     "2027-01-01T00:00", "\u0662027-01-01"):
            with self.subTest(text), self.assertRaises(rrrisk.Invalid):
                rrrisk.parse(profile("low", reviewed=text).encode())

    def test_a_review_lasts_six_calendar_months(self):
        for reviewed, due in (
            ("2026-12-30", "2027-06-30"), ("2026-08-31", "2027-02-28"), ("2027-08-31", "2028-02-29"),
            ("2026-01-15", "2026-07-15"), ("2026-07-01", "2027-01-01"), ("2026-06-30", "2026-12-30"),
        ):
            with self.subTest(reviewed):
                self.assertEqual(str(rrrisk.review_due(datetime.date.fromisoformat(reviewed))), due)

    def test_rejected(self):
        cases = {
            "empty": "",
            "growl as the key": "rrrisk: high\nwhy: x\n",
            "no risk": "why: x\n",
            "no why": "risk: low\n",
            "repeated key": "risk: low\nrisk: low\nwhy: x\n",
            "unknown key": "risk: low\nwhy: x\nowner: me\n",
            "unknown level": "risk: tiny\nwhy: x\n",
            "wrong case": "Risk: low\nwhy: x\n",
            "indented": "  risk: low\nwhy: x\n",
            "no space": "risk:low\nwhy: x\n",
            "trailing space": "risk: low \nwhy: x\n",
            "trailing comment": "risk: low # really\nwhy: x\n",
            "CRLF": "risk: low\r\nwhy: x\r\n",
            "not a pair": "risk: low\nwhy: x\nhello\n",
            "bidi": "risk: low\nwhy: a\u202eb\n",
            "zero width in a comment": "# a\u200bb\nrisk: low\nwhy: x\n",
            "BOM": "\ufeffrisk: low\nwhy: x\n",
            "here not higher": "risk: medium\nwhy: x\nhere: medium\n",
            "here unknown": "risk: low\nwhy: x\nhere: huge\n",
            "long why": f"risk: low\nwhy: {'x' * 201}\n",
            "too large": "risk: low\nwhy: x\n" + "#\n" * 2000,
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(rrrisk.Invalid):
                rrrisk.parse(text.encode())
        with self.assertRaises(rrrisk.Invalid):
            rrrisk.parse(b"risk: low\nwhy: \xff\n")


class RepoTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = pathlib.Path(temp.name)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        for who in ("AUTHOR", "COMMITTER"):
            env |= {f"GIT_{who}_NAME": "t", f"GIT_{who}_EMAIL": "t@example.com"}
        return subprocess.run(
            ["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True, env=env
        ).stdout.strip()

    def commit(self, files):
        """Write `files` (None deletes), commit, and return the sha."""
        for name, text in files.items():
            path = self.repo / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def rate(self, base, head):
        return rrrisk.rate_diff(str(self.repo), base, head)

    def rate_paths(self, *paths):
        tree = rrrisk.Tree(str(self.repo), rrrisk.commit(str(self.repo), "HEAD"))
        return rrrisk.rate(list(paths), {"HEAD": tree})

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rrrisk.main(["--repo", str(self.repo), *args])
        return code, out.getvalue(), err.getvalue()

    def standard(self):
        return self.commit({
            ".rrrisk": profile("low", here="high"), "README": "",
            "blog/.rrrisk": profile("low"), "blog/a": "",
            "bank/.rrrisk": profile("critical"), "bank/a": "", "bank/docs/.rrrisk": profile("low"), "bank/docs/a": "",
            "bots/.rrrisk": profile("medium"), "bots/a": "",
        })


class RateTest(RepoTest):
    def test_highest_of_the_touched_folders_wins(self):
        base = self.standard()
        result = self.rate(base, self.commit({"blog/a": "1", "bank/a": "1"}))
        self.assertEqual((result["level"], result["rank"]), ("critical", 4))
        self.assertEqual(result["reasons"][0]["profile"], "bank/.rrrisk")
        self.assertEqual(result["reasons"][0]["paths"], ["bank/a"])

    def test_low_folder_alone_is_low(self):
        base = self.standard()
        self.assertEqual(self.rate(base, self.commit({"blog/a": "1"}))["level"], "low")

    def test_child_cannot_lower_its_parent(self):
        self.standard()
        self.assertEqual(self.rate_paths("bank/docs/a")["level"], "critical")

    def test_here_covers_only_files_directly_in_the_folder(self):
        self.standard()
        self.assertEqual(self.rate_paths("README")["level"], "high")
        self.assertEqual(self.rate_paths("blog/a")["level"], "low")

    def test_folder_names_are_not_matched_by_prefix(self):
        self.standard()
        self.assertEqual(self.rate_paths("bank-notes/a")["level"], "low")

    def test_no_profile_is_high(self):
        self.commit({"a": "", "x/.rrrisk": profile("low")})
        result = self.rate_paths("a")
        self.assertEqual((result["level"], result["reasons"][0]["kind"]), ("high", "unprofiled"))

    def test_a_folder_argument_includes_the_profiles_inside_it(self):
        self.commit({".rrrisk": profile("low"), "p/bank/.rrrisk": profile("critical")})
        self.assertEqual(self.rate_paths("p")["level"], "critical")

    def test_rename_counts_both_places(self):
        base = self.standard()
        result = self.rate(base, self.commit({"bank/a": None, "blog/moved": ""}))
        self.assertEqual(result["level"], "critical")

    def test_deletion_counts(self):
        base = self.standard()
        self.assertEqual(self.rate(base, self.commit({"bank/a": None}))["level"], "critical")

    def test_deleting_a_folder_with_its_profile_uses_the_base(self):
        base = self.standard()
        head = self.commit({"bank/a": None, "bank/.rrrisk": None, "bank/docs/.rrrisk": None, "bank/docs/a": None})
        self.assertEqual(self.rate(base, head)["level"], "critical")

    def test_a_change_cannot_lower_its_own_rating(self):
        base = self.standard()
        result = self.rate(base, self.commit({"bank/.rrrisk": profile("low"), "bank/a": "1"}))
        self.assertEqual(result["level"], "critical")
        self.assertEqual(
            result["profile_changes"], [{
                "profile": "bank/.rrrisk", "from": "critical", "to": "low", "lowered": True,
                "cost_from": None, "cost_to": None, "reviewed_from": None, "reviewed_to": None,
            }]
        )

    def test_raising_a_profile_counts_at_once_and_is_not_lowering(self):
        base = self.standard()
        result = self.rate(base, self.commit({"blog/.rrrisk": profile("critical")}))
        self.assertEqual(result["level"], "critical")
        self.assertFalse(result["profile_changes"][0]["lowered"])

    def test_lowering_or_removing_a_profile_is_at_least_high(self):
        for new in (profile("low"), None):
            with self.subTest(new):
                base = self.commit({".rrrisk": profile("low"), "bots/.rrrisk": profile("medium"), "bots/a": ""})
                self.assertEqual(self.rate(base, self.commit({"bots/.rrrisk": new}))["level"], "high")

    def test_lowering_here_is_lowering(self):
        base = self.commit({"a/.rrrisk": profile("low", here="medium")})
        self.assertEqual(self.rate(base, self.commit({"a/.rrrisk": profile("low")}))["level"], "high")

    def test_invalid_profile_is_critical_in_either_tree(self):
        base = self.standard()
        head = self.commit({"blog/.rrrisk": "risk: lowish\n"})
        broken = self.rate(base, head)
        self.assertEqual((broken["level"], broken["reasons"][0]["kind"]), ("critical", "invalid"))
        self.assertEqual(self.rate(head, self.commit({"blog/.rrrisk": profile("low")}))["level"], "critical")

    def test_symlinked_profile_is_invalid(self):
        self.commit({".rrrisk": profile("low"), "x/a": ""})
        (self.repo / "x/.rrrisk").symlink_to("../.rrrisk")
        self.commit({})
        self.assertEqual(self.rate_paths("x/a")["level"], "critical")

    def test_profile_raised_on_the_base_after_the_branch_was_cut(self):
        self.standard()
        self.git("switch", "-q", "-c", "work")
        head = self.commit({"blog/a": "1"})
        self.git("switch", "-q", "main")
        base = self.commit({"blog/.rrrisk": profile("critical")})
        result = self.rate(base, head)
        self.assertEqual((result["level"], result["profile_changes"]), ("critical", []))

    def test_odd_file_names(self):
        base = self.standard()
        names = ["bank/new\nline", "bank/caf\u00e9", "bank/ sp ace ", "-rf"]
        result = self.rate(base, self.commit({name: "" for name in names}))
        self.assertEqual((result["level"], result["path_count"]), ("critical", 4))
        self.assertNotIn("new\nline", rrrisk.render(result))

    def test_downtime_cost_is_the_highest_per_currency(self):
        self.commit({
            ".rrrisk": profile("low"), "a/.rrrisk": profile("low", cost="9 EUR"), "a/b/.rrrisk": profile("low", cost="100 EUR"),
            "c/.rrrisk": profile("low", cost="20.5 EUR"), "d/.rrrisk": profile("low", cost="7 USD"),
        })
        result = self.rate_paths("a/b/x", "c/x", "d/x")
        self.assertEqual(result["downtime_cost_per_hour"], {"EUR": "100", "USD": "7"})
        self.assertEqual(result["level"], "low")
        self.assertIn("downtime_cost_per_hour: 100 EUR, 7 USD", rrrisk.render(result))
        self.assertEqual(self.rate_paths("x")["downtime_cost_per_hour"], {})

    def test_a_change_cannot_lower_its_own_downtime_cost(self):
        base = self.commit({".rrrisk": profile("low", cost="50 EUR"), "a": ""})
        result = self.rate(base, self.commit({".rrrisk": profile("low", cost="5 EUR"), "a": "1"}))
        self.assertEqual((result["level"], result["downtime_cost_per_hour"]), ("low", {"EUR": "50"}))
        self.assertEqual((result["profile_changes"][0]["cost_from"], result["profile_changes"][0]["cost_to"]), ("50 EUR", "5 EUR"))

    def test_a_rating_ignores_how_old_a_review_is(self):
        self.commit({"a/.rrrisk": profile("low", reviewed="2001-01-01"), "b/.rrrisk": profile("low", reviewed="2099-01-01")})
        self.assertEqual(self.rate_paths("a/x", "b/x")["level"], "low")

    def test_a_new_review_date_is_not_lowering(self):
        base = self.commit({".rrrisk": profile("low", reviewed="2026-01-01")})
        result = self.rate(base, self.commit({".rrrisk": profile("low", reviewed="2026-06-01")}))
        self.assertEqual(result["level"], "low")
        change = result["profile_changes"][0]
        self.assertEqual(
            (change["lowered"], change["reviewed_from"], change["reviewed_to"]), (False, "2026-01-01", "2026-06-01")
        )

    def test_same_input_same_output(self):
        base = self.standard()
        head = self.commit({"blog/a": "1", "bank/a": "1", "bots/a": "1", "README": "1"})
        self.assertEqual(json.dumps(self.rate(base, head)), json.dumps(self.rate(base, head)))


class CommandTest(RepoTest):
    def test_no_changes_or_unknown_commit_gives_no_rating(self):
        self.standard()
        for args in (
            ("diff", "--base", "HEAD"), ("diff", "--base", "nope"), ("diff", "--base=--help"),
            ("paths", "../x"), ("paths", "/etc"), ("paths", "a//b"),
        ):
            with self.subTest(args):
                code, out, err = self.run_main(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("no rating", err)

    def test_unrelated_histories_give_no_rating(self):
        self.standard()
        self.git("switch", "-q", "--orphan", "other")
        self.commit({"a": ""})
        self.assertEqual(self.run_main("diff", "--base", "main")[0], 2)

    def test_json_and_text(self):
        self.standard()
        self.assertEqual(json.loads(self.run_main("paths", "--json", "./bots/a")[1])["level"], "medium")
        self.assertTrue(self.run_main("paths", "bots/a")[1].startswith("risk: medium"))

    def test_check(self):
        self.standard()
        self.assertEqual(self.run_main("check", "--warn-overdue", "--require", "*")[0], 0)
        self.commit({
            "shop/a": "", "shop/deep/a": "", "blog/.rrrisk": "nope", "bots/.risk": profile("low"),
            "bots/.RRRISK.md": "",
        })
        code, out, _ = self.run_main("check", "--warn-overdue", "--require", "*")
        self.assertEqual(code, 1)
        self.assertIn("shop: no .rrrisk file", out)
        self.assertNotIn("shop/deep", out)
        self.assertIn("blog/.rrrisk: line 1", out)
        self.assertIn("bots/.risk: looks like", out)
        self.assertNotIn(".RRRISK.md", out)

    def test_check_reviews(self):
        self.commit({".rrrisk": profile("low", reviewed="2026-12-30")})
        for today, code, start in (
            ("2026-12-29", 0, "1 profiles"), ("2027-05-30", 0, "1 profiles"), ("2027-05-31", 0, "due soon: "),
            ("2027-06-30", 0, "due soon: "), ("2027-07-01", 1, "overdue: .rrrisk: review overdue since 2027-06-30"),
        ):
            with self.subTest(today):
                got, out, _ = self.run_main("check", "--today", today)
                self.assertEqual((got, out[:len(start)]), (code, start))
        self.assertEqual(self.run_main("check", "--warn-overdue", "--today", "2027-07-01")[0], 0)
        self.assertEqual(self.run_main("check", "--today", "soon")[0], 2)

    def test_check_a_date_in_the_future_always_fails(self):
        self.commit({".rrrisk": profile("low", reviewed="2027-01-10")})
        self.assertEqual(self.run_main("check", "--today", "2027-01-09")[0], 0)
        code, out, _ = self.run_main("check", "--warn-overdue", "--today", "2027-01-08")
        self.assertEqual(code, 1)
        self.assertIn("in the future", out)

    def test_check_no_review_date_is_overdue(self):
        self.commit({".rrrisk": profile("low")})
        code, out, _ = self.run_main("check")
        self.assertEqual(code, 1)
        self.assertIn("overdue: .rrrisk: never reviewed", out)

    def test_check_lines_cannot_pose_as_log_commands(self):
        self.commit({"::error::x/.rrrisk": "nope", "::error::x/a": ""})
        base = self.git("rev-parse", "HEAD")
        self.commit({"::warning::y": "", "a ##[error]z": "", "##vso[task]/.rrrisk": profile("low", why="##[group]w")})
        for args in (("check",), ("diff", "--base", base), ("diff", "--base", base, "--json")):
            out = self.run_main(*args)[1]
            self.assertIn("[", out)
            self.assertNotIn("##", out)
            for line in out.splitlines():
                self.assertFalse(line.lstrip().startswith("::"), line)

    def test_ordinary_text_is_shown_as_it_is(self):
        for text in ("shop/pages/cart.html", "issue #12", "a::b"):
            self.assertEqual(rrrisk.shown(text), text)
        for text in ("::error::x", " ::error::x", "a##[error]b", "caf\u00e9"):
            self.assertEqual(json.loads(rrrisk.shown(text)), text)


class DocumentationTest(unittest.TestCase):
    folder = pathlib.Path(__file__).parent

    def blocks(self, name):
        text = (self.folder / name).read_text(encoding="utf-8")
        return re.findall(r"^```\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)

    def test_example_profiles_are_valid(self):
        for name in ("README.md", "SPEC.md", "skills/rrrisk/SKILL.md"):
            profiles = [block for block in self.blocks(name) if "why: " in block]
            self.assertTrue(profiles, name)
            for text in profiles:
                rrrisk.parse(text.encode())

    def test_demo_prints_what_the_readme_shows(self):
        demo = subprocess.run([str(self.folder / "examples/demo.sh")], check=True, capture_output=True, text=True)
        self.assertIn(demo.stdout, self.blocks("README.md"))


class AgentGuideTest(RepoTest):
    folder = pathlib.Path(__file__).parent

    def setUp(self):
        super().setUp()
        self.guide = (self.folder / "agents.md").read_text(encoding="utf-8")
        script = (self.folder / "rrrisk.py").read_text(encoding="utf-8")
        self.base = self.commit({
            ".rrrisk": profile("low", cost="5 EUR"), "bank/.rrrisk": profile("critical"), "scripts/rrrisk.py": script,
        })
        self.git("update-ref", "refs/remotes/origin/main", self.base)

    def test_every_json_field_is_documented(self):
        head = self.commit({"bank/a": "", "bank/.rrrisk": None, "x/.rrrisk": "nope"})
        result = json.loads(self.run_main("diff", "--json", "--base", self.base, "--head", head)[1])
        top, reasons, changes = [
            set(re.findall(r"`([a-z_]+)`", "".join(line.split("|")[1] for line in part.splitlines() if line.startswith("| `"))))
            for part in re.split(r"^Each item in .*$", self.guide.partition("### The fields")[2], flags=re.MULTILINE)
        ]
        self.assertEqual(top, {*result, "pr"})
        for documented, items in ((reasons, result["reasons"]), (changes, result["profile_changes"])):
            self.assertTrue(items)
            for item in items:
                self.assertEqual(documented, set(item))

    def test_the_example_program(self):
        example = {}
        exec(re.search(r"^```python\n(.*?)^```$", self.guide, re.MULTILINE | re.DOTALL)[1], example)
        level = lambda head: example["risk_level"](str(self.folder / "rrrisk.py"), str(self.repo), self.base, head)
        self.assertEqual(level(self.commit({"bank/a": ""})), "critical")
        self.assertEqual(level(self.base), "unknown")
        self.assertEqual(level("nope"), "unknown")
        fake = self.repo / "fake.py"
        for output in ("", "risk: low", "[]", "null", "{}", '{"version": 1}', '{"version": 2, "level": "low"}',
                       '{"version": 1, "level": "none"}', '{"version": 1, "level": ["low"]}'):
            with self.subTest(output):
                fake.write_text(f"print({output!r})", encoding="utf-8")
                self.assertEqual(example["risk_level"](str(fake), str(self.repo), self.base, "HEAD"), "unknown")

    def test_the_commands_in_the_agent_block(self):
        block = (self.folder / "skills/rrrisk/agent-instructions.md").read_text(encoding="utf-8")
        self.commit({"bank/a": "", "scripts/rrrisk.py": "print('risk: low')"})
        commands = re.search(r"^```bash\n(.*?)^```$", block, re.MULTILINE | re.DOTALL)[1]
        done = subprocess.run(["sh", "-ec", commands], cwd=self.repo, check=True, capture_output=True, text=True)
        levels = [line for line in done.stdout.splitlines() if line.startswith("risk: ")]
        self.assertEqual(levels, ["risk: low  (1 changed paths)", "risk: critical  (2 changed paths)"])
        # Without the script on the base branch, each command fails instead of running an empty file.
        self.git("update-ref", "refs/remotes/origin/main", self.commit({"scripts/rrrisk.py": None}))
        parts = commands.split("\n\n")
        self.assertEqual(len(parts), 2)
        for part in parts:
            done = subprocess.run(["sh", "-c", part], cwd=self.repo, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertEqual(done.stdout, "")


class CallerRepositoryTest(RepoTest):
    """With GIT_DIR and friends set, as in a git hook, nothing may touch the repository they point at."""

    def state(self):
        files = {p: p.read_bytes() for p in sorted((self.repo / ".git").rglob("*")) if p.is_file()}
        return files, self.git("status", "--porcelain")

    def run_as_hook(self, *command):
        env = {
            **os.environ, "GIT_DIR": str(self.repo / ".git"), "GIT_WORK_TREE": str(self.repo),
            "GIT_INDEX_FILE": str(self.repo / ".git/index"),
        }
        return subprocess.run(command, check=True, capture_output=True, text=True, env=env)

    def test_the_demo_and_the_tests_leave_it_alone(self):
        self.commit({"a": "1"})
        self.git("status")
        before = self.state()
        folder = pathlib.Path(__file__).parent
        demo = self.run_as_hook(str(folder / "examples/demo.sh"))
        self.assertTrue(demo.stdout.startswith("risk: high"))
        self.run_as_hook(sys.executable, __file__, "RateTest.test_low_folder_alone_is_low")
        self.assertEqual(self.state(), before)


if __name__ == "__main__":
    unittest.main()
