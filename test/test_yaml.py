"""action.yml must load in a strict YAML parser, as the runner does.

v1.1.0 shipped three output descriptions with an unquoted ": " inside a plain
scalar ("Hosted mode only: ..."), which strict parsers reject. These tests keep
that from coming back.
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ACTION = Path(__file__).resolve().parent.parent / "action.yml"
KEY_VALUE = re.compile(r"^(\s*)(?:-\s+)?[A-Za-z0-9_.-]+:\s+(.*)$")
BLOCK_START = re.compile(r":\s*[|>][+-]?\d*\s*$")


def plain_scalars_with_colon_space(text):
    """Line numbers of plain (unquoted) values that contain ': ' outside block scalars."""
    bad, block_indent = [], None
    for number, line in enumerate(text.splitlines(), 1):
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if not line.strip() or indent > block_indent:
                continue
            block_indent = None
        if BLOCK_START.search(line):
            block_indent = indent
            continue
        match = KEY_VALUE.match(line)
        if not match:
            continue
        value = match.group(2)
        if value[:1] in ("'", '"', "|", ">", "{", "[", "#", "&", "*"):
            continue
        value = value.split(" #", 1)[0]
        if ": " in value or value.endswith(":"):
            bad.append(number)
    return bad


class StrictYaml(unittest.TestCase):
    def test_no_plain_value_holds_colon_space(self):
        self.assertEqual(plain_scalars_with_colon_space(ACTION.read_text()), [])

    def test_the_checker_catches_the_v1_1_0_bug(self):
        sample = "outputs:\n  run-id:\n    description: Hosted mode only: id of the warm run.\n"
        self.assertEqual(plain_scalars_with_colon_space(sample), [3])

    def test_block_scalars_are_ignored(self):
        sample = "runs:\n  steps:\n    - run: |\n        echo \"a: b\"\n      shell: bash\n"
        self.assertEqual(plain_scalars_with_colon_space(sample), [])

    @unittest.skipUnless(shutil.which("ruby"), "ruby not installed")
    def test_loads_in_ruby_psych(self):
        result = subprocess.run(
            ["ruby", "-ryaml", "-e", "YAML.load_file(ARGV[0])", str(ACTION)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
