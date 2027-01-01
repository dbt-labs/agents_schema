import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ACTION = (
    Path(__file__).resolve().parents[1] / ".github" / "actions" / "agents-schema-snowflake-semantic" / "action.yml"
)


def _script() -> str:
    steps = yaml.safe_load(ACTION.read_text())["runs"]["steps"]
    return next(step["run"] for step in steps if "snowflake-semantic" in step.get("run", ""))


def _views_passed_to_the_cli(semantic_views: str) -> list[str]:
    """Run the action's real shell step with a stand-in `uvx` and return the `--semantic-view` values it passes."""
    with tempfile.TemporaryDirectory() as tmp:
        fake_uvx = Path(tmp) / "uvx"
        # One NUL-terminated argument per record, so a name with newlines or quotes survives intact.
        fake_uvx.write_text('#!/bin/bash\nprintf "%s\\0" "$@"\n')
        fake_uvx.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_ACTION_PATH": "/action",
            "AGENTS_SCHEMA_SEMANTIC_VIEWS": semantic_views,
        }
        # The same flags GitHub uses for `shell: bash`.
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", _script()],
            env=env,
            capture_output=True,
            check=False,
        )
    assert done.returncode == 0, done.stderr.decode()
    args = done.stdout.decode().split("\0")[:-1]
    return [args[i + 1] for i, arg in enumerate(args) if arg == "--semantic-view"]


class SemanticViewListTests(unittest.TestCase):
    def test_one_name_per_line_becomes_one_argument_each(self):
        self.assertEqual(
            _views_passed_to_the_cli("MY_DB.MY_SCHEMA.REVENUE\nOTHER_DB.S.COSTS"),
            ["MY_DB.MY_SCHEMA.REVENUE", "OTHER_DB.S.COSTS"],
        )

    def test_surrounding_whitespace_and_blank_lines_are_dropped(self):
        self.assertEqual(
            _views_passed_to_the_cli("  MY_DB.S.A  \n\n\t MY_DB.S.B\t\r\n   \n"),
            ["MY_DB.S.A", "MY_DB.S.B"],
        )

    def test_a_quoted_identifier_reaches_the_cli_with_its_quotes(self):
        # Quotes are what keep the case and spaces of a Snowflake identifier; xargs removed them.
        self.assertEqual(
            _views_passed_to_the_cli('"MY_DB"."my schema"."Revenue Model"'),
            ['"MY_DB"."my schema"."Revenue Model"'],
        )

    def test_an_apostrophe_or_backslash_in_a_name_is_kept(self):
        self.assertEqual(
            _views_passed_to_the_cli("\"MY_DB\".\"S\".\"O'Brien\"\nMY_DB.S.BACK\\SLASH"),
            ["\"MY_DB\".\"S\".\"O'Brien\"", "MY_DB.S.BACK\\SLASH"],
        )

    def test_inner_spaces_and_glob_characters_are_not_expanded_or_split(self):
        self.assertEqual(_views_passed_to_the_cli('"DB"."S"."a  b *"'), ['"DB"."S"."a  b *"'])


if __name__ == "__main__":
    unittest.main()
