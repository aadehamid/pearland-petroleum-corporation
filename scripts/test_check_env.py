#!/usr/bin/env python3
"""The three check scripts set one release cutoff for uv before they start any program."""
import os
import re
import subprocess
import unittest

# Drop inherited GIT_* variables from pre-push hooks before the git call below.
for _name in [n for n in os.environ if n.startswith("GIT_")]:
    del os.environ[_name]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = "scripts/check_env.sh"
ENTRY_SCRIPTS = ["scripts/check.sh", "scripts/check_quint.sh", "scripts/check_web_e2e.sh"]
GO_TO_ROOT = 'cd "$(git rev-parse --show-toplevel)"'
SOURCE_LINE = ". scripts/check_env.sh"


def tracked_shell_scripts():
    out = subprocess.run(
        ["git", "-C", ROOT, "ls-files", "-z", "scripts/*.sh", "scripts/hooks/*"],
        check=True, capture_output=True, text=True,
    ).stdout
    return [name for name in out.split("\0") if name]


def code_lines(name):
    """Lines that are neither blank nor a comment, stripped."""
    with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
        stripped = [line.strip() for line in handle]
    return [line for line in stripped if line and not line.startswith("#")]


class CheckEnv(unittest.TestCase):
    def test_cutoff_is_one_fixed_utc_instant(self):
        lines = code_lines(ENV_FILE)
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(
            lines[0],
            r'^export UV_EXCLUDE_NEWER="[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"$',
        )

    def test_the_entry_scripts_are_every_tracked_check_script(self):
        found = sorted(
            name for name in tracked_shell_scripts()
            if re.fullmatch(r"scripts/check[^/]*\.sh", name) and name != ENV_FILE
        )
        self.assertEqual(found, ENTRY_SCRIPTS)

    def test_each_entry_script_sources_the_cutoff_right_after_it_moves_to_the_root(self):
        for name in ENTRY_SCRIPTS:
            with self.subTest(script=name):
                lines = code_lines(name)
                self.assertEqual(lines[:3], ["set -euo pipefail", GO_TO_ROOT, SOURCE_LINE])
                self.assertEqual(lines.count(SOURCE_LINE), 1)

    def test_no_other_tracked_shell_script_runs_uv(self):
        for name in tracked_shell_scripts():
            if name in ENTRY_SCRIPTS or name == ENV_FILE:
                continue
            with self.subTest(script=name):
                users = [line for line in code_lines(name) if re.search(r"(^|[\s;&|(\"'])uvx?(\s|$)", line)]
                self.assertEqual(users, [])


if __name__ == "__main__":
    unittest.main()
