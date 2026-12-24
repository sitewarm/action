"""Every jq program in action.yml must compile.

v1.0.1 and v1.1.0 shipped `title: (...) + ...` as a jq object value without
parentheses around the whole value. jq only takes a restricted expression
there, so the program failed to compile and the Check step failed on every
push. These tests extract each jq program from the run: scripts and compile
it with `jq -n` (exit status 3 means a compile error; a runtime error on the
null input is fine, only the syntax is under test).
"""
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ACTION = Path(__file__).resolve().parent.parent / "action.yml"
TWO_ARG_OPTS = {"--arg", "--argjson", "--slurpfile", "--rawfile"}
JQ_WORD = re.compile(r"(?<![\w./-])jq(?=[ \t\\])")


def run_scripts(text):
    """Every `run: |` block body of action.yml, dedented."""
    lines, scripts, i = text.split("\n"), [], 0
    while i < len(lines):
        m = re.match(r"^(\s*)(?:-\s+)?run:\s*\|[+-]?\s*$", lines[i])
        if not m:
            i += 1
            continue
        base, body, i = len(m.group(1)), [], i + 1
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > base):
            body.append(lines[i])
            i += 1
        indent = min((len(l) - len(l.lstrip()) for l in body if l.strip()), default=0)
        scripts.append("\n".join(l[indent:] for l in body))
    return scripts


def read_word(s, i):
    """Read one shell word starting at s[i]; returns (raw_text, end_index)."""
    start = i
    while i < len(s) and s[i] not in " \t\n;|&)":
        c = s[i]
        if c == "\\":
            i += 2
        elif c == "'":
            i = s.index("'", i + 1) + 1
        elif c == '"':
            i += 1
            while s[i] != '"':
                if s[i] == "\\":
                    i += 2
                elif s.startswith("$(", i):
                    i = skip_paren(s, i + 2)
                else:
                    i += 1
            i += 1
        elif s.startswith("$(", i):
            i = skip_paren(s, i + 2)
        else:
            i += 1
    return s[start:i], i


def skip_paren(s, i):
    while s[i] != ")":
        if s[i] in " \t\n":
            i += 1
        elif s[i] == "\\":
            i += 2
        elif s[i] in ";|&":
            i += 1
        else:
            _, i = read_word(s, i) if s[i] not in "(" else (None, skip_paren(s, i + 1) - 1)
            if i < len(s) and s[i] == ")":
                break
    return i + 1


def skip_blanks(s, i):
    while i < len(s) and (s[i] in " \t" or s.startswith("\\\n", i)):
        i += 2 if s.startswith("\\\n", i) else 1
    return i


def jq_programs(script):
    """(declared variables, program text, line) for each jq call whose program is a literal."""
    found = []
    for m in JQ_WORD.finditer(script):
        i, names = m.end(), []
        while True:
            i = skip_blanks(script, i)
            if i >= len(script) or script[i] in "\n;|&)":
                break
            word, i = read_word(script, i)
            if word.startswith("-"):
                if word in TWO_ARG_OPTS:
                    name, i = read_word(script, skip_blanks(script, i))
                    _, i = read_word(script, skip_blanks(script, i))
                    names.append((word, name))
                continue
            if len(word) > 1 and word.startswith("'") and word.endswith("'"):
                found.append((names, word[1:-1], script.count("\n", 0, m.start()) + 1))
            break
    return found


def jq_binaries():
    """Every distinct jq on this machine. jq 1.8 accepts `{k: a + b}`; 1.7.x (the GitHub runner) does not."""
    found = []
    for path in (os.environ.get("JQ"), "/usr/bin/jq", shutil.which("jq")):
        if path and os.access(path, os.X_OK) and os.path.realpath(path) not in [os.path.realpath(f) for f in found]:
            found.append(path)
    return found


def compile_error(names, program, jq=None):
    cmd = [jq or jq_binaries()[0], "-n"]
    for opt, name in names:
        if opt == "--rawfile":
            cmd += ["--arg", name, ""]
        else:
            cmd += ["--argjson", name, "[]" if opt == "--slurpfile" else "null"]
    r = subprocess.run(cmd + [program], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return r.stderr.strip() or "compile error" if r.returncode == 3 else None


@unittest.skipUnless(jq_binaries(), "jq not installed")
class JqPrograms(unittest.TestCase):
    def test_the_extractor_finds_the_programs(self):
        programs = [p for s in run_scripts(ACTION.read_text()) for p in jq_programs(s)]
        self.assertGreaterEqual(len(programs), 15)
        self.assertTrue(any("conclusion: $cc" in p for _, p, _ in programs), "verdict program not found")
        self.assertTrue(any("schema: 1" in p for _, p, _ in programs), "receipt program not found")

    def test_every_jq_program_compiles(self):
        failures = []
        for script in run_scripts(ACTION.read_text()):
            for names, program, line in jq_programs(script):
                for jq in jq_binaries():
                    error = compile_error(names, program, jq)
                    if error:
                        failures.append(f"{jq}, script line {line}: {error.splitlines()[0]}")
        self.assertEqual(failures, [])

    def test_the_checker_catches_the_v1_1_0_bug(self):
        bad = "jq -n '{title: (1 | tostring) + \"/\" + \"x\"}'"
        good = "jq -n '{title: ((1 | tostring) + \"/\" + \"x\")}'"
        (names, program, _), = jq_programs(bad)
        if not any(compile_error(names, program, jq) for jq in jq_binaries()):
            self.skipTest("every jq here is 1.8 or newer, which accepts the unparenthesized form")
        (names, program, _), = jq_programs(good)
        for jq in jq_binaries():
            self.assertIsNone(compile_error(names, program, jq))

    def test_options_with_values_are_declared(self):
        sample = "jq -r --argjson n 1 --arg s \"$X\" --slurpfile f \"$F\" '$n + ($s | length) + ($f | length)' x.json"
        (names, program, _), = jq_programs(sample)
        self.assertEqual([n for _, n in names], ["n", "s", "f"])
        self.assertIsNone(compile_error(names, program))


if __name__ == "__main__":
    unittest.main()
