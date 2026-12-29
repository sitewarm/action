"""Tests for the embedded scripts of action.yml. Needs bash, jq and python3; run: python3 -m unittest discover -s test -v"""
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from extract_step import step_script  # noqa: E402

ACTION = str(ROOT / "action.yml")
FIX = HERE / "fixtures"


def run_script(script: str, env: dict, path_prefix: str = "") -> subprocess.CompletedProcess:
    full = {"PATH": (path_prefix + ":" if path_prefix else "") + os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")}
    full.update(env)
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=full)


EVIDENCE = re.compile(r"\n\n### Evidence from the runner\n.*?(?=\n\n\*\*Incomplete run|\n\nThe verdict follows)", re.S)


def without_evidence(files: dict) -> dict:
    """The goldens predate the evidence section (added in v1.2.0): they still prove that everything else is byte for byte what it was."""
    return {k: (EVIDENCE.sub("", v) if k == "summary.md" else v) for k, v in files.items()}


def render(report: str, prev: str | None, fail_on: str = "5xx,noindex,regression", with_stdout: bool = False) -> dict:
    """Runs the 'Build the verdict' step on a fixture and returns the files it writes."""
    tmp = pathlib.Path(tempfile.mkdtemp())
    if prev:
        (tmp / "sitewarm-prev.json").write_text((FIX / prev).read_text())
    out = tmp / "sitewarm-out"
    env = {"RUNNER_TEMP": str(tmp), "GITHUB_OUTPUT": str(tmp / "gho"), "REPORT": str(FIX / report), "FAIL_ON": fail_on,
           "SITE_URL": "https://example.com", "SHA": "0123456789abcdef0123456789abcdef01234567", "OUT": str(out)}
    r = run_script(step_script(ACTION, "Build the verdict"), env)
    assert r.returncode == 0, r.stderr
    files = {n: (out / n).read_text() for n in ("summary.md", "title.txt", "conclusion.txt")}
    if with_stdout:
        files["stdout"] = r.stdout
    return files


class BenignOutputIsUnchanged(unittest.TestCase):
    def test_matches_golden_made_from_v1_0_1(self):
        got = without_evidence(render("benign-report.json", "benign-prev.json"))
        want = json.loads((FIX / "benign.golden.json").read_text())
        self.assertEqual(got, want)


class SummaryEscaping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = render("hostile-report.json", "hostile-prev.json")
        cls.lines = cls.out["summary.md"].split("\n")

    def test_plain_text_has_no_html_mentions_or_link_syntax(self):
        for line in self.lines:
            unescaped_ticks = line.replace("\\`", "")
            self.assertEqual(unescaped_ticks.count("`") % 2, 0, "unbalanced code span: " + line)
            plain = re.sub(r"`[^`]*`", "", unescaped_ticks)
            for bad in ("<", ">", "@"):
                self.assertNotIn(bad, plain, line)
            for m in re.finditer(r"[\[\]]", plain):
                self.assertEqual(plain[m.start() - 1], "\\", "unescaped bracket in: " + line)

    def test_a_backtick_in_a_url_cannot_break_the_code_span(self):
        text = self.out["summary.md"]
        self.assertNotIn("a`b", text)
        self.assertIn("`/a'b @user [x](http://evil.test) <img src=x>`", text)  # literal inside a code span

    def test_cells_stay_in_their_columns(self):
        rows = [l for l in self.lines if l.startswith("| `")]
        self.assertGreaterEqual(len(rows), 1)
        for row in rows:
            self.assertEqual(len(re.findall(r"(?<!\\)\|", row)), 6, row)

    def test_escapes_are_present_not_just_deletions(self):
        text = self.out["summary.md"]
        for want in ("&lt;b&gt;x&lt;/b&gt;", "\\[click\\]", "&#64;everyone", "&#64;here", "\\`tick", "\\|", "&lt;script&gt;"):
            self.assertIn(want, text)

    def test_the_verdict_is_still_computed(self):
        self.assertEqual(self.out["conclusion.txt"].strip(), "failure")  # HIT -> miss is a regression, and a noindex page
        self.assertIn("1 regressions", self.out["title.txt"])


class CacheProblemsAreWarningsByDefault(unittest.TestCase):
    """Owner decision 2026-12-24: red only for real breakage; MISS, BYPASS and HIT-to-not-HIT are a warning (neutral)."""

    def test_default_a_cache_regression_is_neutral_with_a_warning_annotation(self):
        out = render("cache-only-report.json", "cache-only-prev.json", fail_on="", with_stdout=True)
        self.assertEqual(out["conclusion.txt"].strip(), "neutral")
        self.assertIn("Warning, not a failure: 2 pages are no longer served from cache", out["summary.md"])
        self.assertIn("HIT to miss (warning)", out["summary.md"])
        self.assertIn("Add `regression` or `miss` to `fail-on`", out["summary.md"])
        self.assertIn("::warning title=sitewarm::2 page(s) that were served from cache in the previous deploy are not now.", out["stdout"])

    def test_default_without_a_previous_receipt_a_miss_is_neutral_with_a_warning(self):
        out = render("cache-only-report.json", None, fail_on="", with_stdout=True)
        self.assertEqual(out["conclusion.txt"].strip(), "neutral")
        self.assertIn("::warning title=sitewarm::2 page(s) are not served from cache.", out["stdout"])

    def test_explicit_regression_keeps_the_strict_verdict(self):
        out = render("cache-only-report.json", "cache-only-prev.json", fail_on="5xx,noindex,regression", with_stdout=True)
        self.assertEqual(out["conclusion.txt"].strip(), "failure")
        self.assertNotIn("::warning", out["stdout"])
        self.assertNotIn("(warning)", out["summary.md"])

    def test_explicit_miss_makes_a_miss_red(self):
        self.assertEqual(render("cache-only-report.json", None, fail_on="5xx,noindex,miss")["conclusion.txt"].strip(), "failure")

    def test_breakage_is_red_by_default_and_has_no_cache_warning(self):
        out = render("breakage-report.json", "cache-only-prev.json", fail_on="", with_stdout=True)
        self.assertEqual(out["conclusion.txt"].strip(), "failure")
        self.assertNotIn("::warning", out["stdout"])

    def test_all_hit_is_green_and_silent(self):
        out = render("benign-report.json", None, fail_on="none", with_stdout=True)  # not a state name: nothing fails, nothing is a cache warning here
        self.assertNotIn("page(s) that were served from cache", out["stdout"])


class IncompleteRunIsAWarning(unittest.TestCase):
    """Owner decision 2026-12-24: a run that did not check every URL is a warning (neutral), not a failure."""

    def test_default_all_hit_but_incomplete_is_neutral_not_green_with_a_warning(self):
        out = render("incomplete-report.json", None, fail_on="", with_stdout=True)
        self.assertEqual(out["conclusion.txt"].strip(), "neutral")
        self.assertIn("Warning, not a failure: the run ended before 1 URL was checked", out["summary.md"])
        self.assertIn("**Incomplete run (warning):** 1 URL(s)", out["summary.md"])
        self.assertIn("Add `incomplete` to `fail-on` to make it red.", out["summary.md"])
        self.assertIn("::warning title=sitewarm::The run ended before 1 URL(s) were checked. This is a warning, not a failure", out["stdout"])

    def test_the_old_strict_default_list_also_stays_neutral(self):
        self.assertEqual(render("incomplete-report.json", None, fail_on="5xx,noindex,client-error")["conclusion.txt"].strip(), "neutral")

    def test_explicit_incomplete_makes_it_red_without_the_warning(self):
        out = render("incomplete-report.json", None, fail_on="5xx,noindex,incomplete", with_stdout=True)
        self.assertEqual(out["conclusion.txt"].strip(), "failure")
        self.assertIn("`incomplete` is in `fail-on`, so this turns the Check red.", out["summary.md"])
        self.assertNotIn("::warning", out["stdout"])

    def test_real_breakage_still_wins_over_an_incomplete_note(self):
        out = render("breakage-report.json", "cache-only-prev.json", fail_on="", with_stdout=True)
        self.assertEqual(out["conclusion.txt"].strip(), "failure")
        self.assertNotIn("Incomplete run", out["summary.md"])


class EvidenceInTheCheck(unittest.TestCase):
    """The Check shows what the runner saw for the URLs behind the verdict (v1.2.0). Runner only: see test_receipt for the receipt."""

    @classmethod
    def setUpClass(cls):
        cls.out = render("evidence-report.json", "evidence-prev.json", fail_on="")
        cls.text = cls.out["summary.md"]
        cls.sections = {m.group(1): m.group(0) for m in re.finditer(r"#### `([^`]+)`[^\n]*\n(?:- .*\n?)+", cls.text)}

    def test_each_driver_has_pop_status_and_the_cache_headers_the_cli_reports(self):
        s = self.sections["/about"]
        for want in ("PoP `AMS`", "status `200`", "CDN `cloudflare`", "`cf-cache-status: MISS`", "`age: 0`", "`cache-control: private, no-store`", "`vary: Cookie`"):
            self.assertIn(want, s)
        self.assertIn("`x-vercel-cache: BYPASS`", self.sections["/shop"])
        self.assertIn("`x-cache: MISS, MISS`", self.sections["/old"])
        self.assertIn("`x-robots-tag: noindex, nofollow`", self.sections["/"])
        self.assertIn("Redirects: `301 /old` → `/gone`", self.sections["/old"])

    def test_failures_come_first_then_warnings_and_unverified_urls_are_left_out(self):
        order = list(self.sections)
        self.assertEqual(order[:3], ["/", "/api/x", "/old"])  # red: noindex, 5xx, 4xx
        self.assertEqual(sorted(order[3:]), ["/about", "/shop", "/stale"])  # warnings
        self.assertNotIn("/robots-skipped", order)  # never requested
        self.assertNotIn("/inc", order)  # no response to show
        self.assertNotIn("/pricing", order)  # a HIT is not a problem
        self.assertIn("#### `/` HIT (red)", self.text)
        self.assertIn("#### `/about` MISS (warning)", self.text)

    def test_the_sequence_tells_a_repeated_miss_from_a_one_off(self):
        self.assertIn("`MISS` on the first and on the last of 4 requests", self.sections["/about"])
        self.assertIn("`ERROR` on the first and on the last of 4 requests", self.sections["/api/x"])
        self.assertIn("1 request: `BYPASS`", self.sections["/shop"])
        self.assertIn("`MISS` → `HIT` over 2 requests (HIT on request 2 of 2, 10050 ms after the first)", self.text)  # one-off MISS, a HIT on repeat
        self.assertIn("**Not a HIT on the first request, a HIT after the CLI repeated it** (1): `/pricing`", self.text)

    def test_the_previous_deploy_is_shown_from_the_receipt_already_read_on_the_runner(self):
        self.assertIn("Previous Production deploy: `HIT`", self.sections["/about"])
        self.assertNotIn("Previous Production deploy", self.sections["/api/x"])

    def test_a_set_cookie_is_only_ever_reported_as_present(self):
        self.assertIn("a `Set-Cookie` header was present (only that is recorded; its value is never read or shown)", self.sections["/about"])
        self.assertNotIn("set-cookie:", self.text.lower())

    def test_gaps_are_documented_not_invented(self):
        self.assertIn("Not in the report of the pinned CLI, so not shown and never guessed", self.text)
        self.assertNotIn("location:", self.text.lower())  # no Location value exists in the report; only the chain is shown

    def test_at_most_ten_urls_and_the_rest_are_counted(self):
        rows = [{"url": f"https://example.com/p{i}", "profile": "", "state": "miss", "http_status": 200, "attempts": 1, "initial_state": "miss"} for i in range(13)]
        many = FIX / "_many.json"
        many.write_text(json.dumps({"results": rows}))
        try:
            out = render("_many.json", None, fail_on="")
        finally:
            many.unlink()
        self.assertEqual(len(re.findall(r"^#### ", out["summary.md"], re.M)), 10)
        self.assertIn("and 3 more in the table above.", out["summary.md"])

    def test_no_problem_no_evidence_section(self):
        rows = [{"url": "https://example.com/", "profile": "", "state": "hit", "http_status": 200, "indexability": "indexable", "pop": "AMS", "attempts": 1, "initial_state": "hit"}]
        allhit = FIX / "_allhit.json"
        allhit.write_text(json.dumps({"results": rows}))
        try:
            out = render("_allhit.json", None, fail_on="")
        finally:
            allhit.unlink()
        self.assertEqual(out["conclusion.txt"].strip(), "success")
        self.assertNotIn("Evidence from the runner", out["summary.md"])

    def test_credentials_in_header_values_and_rogue_fields_are_never_printed(self):
        text = render("evidence-hostile-report.json", None, fail_on="")["summary.md"]
        for secret in ("SUPERSECRET123", "SECRETJWT", "k_live_999", "TOPSECRET", "tok_777", "abc123XYZ", "hunter2", "qwerty", "zzz999", "secret=abc"):
            self.assertNotIn(secret, text)
        self.assertIn("token=[redacted]", text)
        self.assertIn("password=[redacted]", text)
        self.assertIn("X-Api-Key=[redacted]", text)
        for name in ("authorization", "x-auth-token", "set-cookie"):
            self.assertNotIn(name + ":", text.lower())

    def test_hostile_values_stay_inside_code_spans(self):
        text = render("evidence-hostile-report.json", None, fail_on="")["summary.md"]
        for line in text.split("\n"):
            if line.startswith("- ") or line.startswith("#### "):
                self.assertEqual(line.count("`") % 2, 0, line)
        self.assertNotIn("evil`cdn", text)

    def test_the_check_still_fits_when_every_slot_is_used(self):
        self.assertLess(len(self.text.encode()), 58000)


DOWNLOAD = "Download and verify the sitewarm CLI"
DEFAULT = "1.1.1"
PIN_AMD64 = "7dac7477c4a6de6f8483591d4bcc4cb23f3e542c5cc6085b94d9b3a26caf9f48"  # the default, 1.1.1
PIN_ARM64 = "7156904fa6d0723e319d0020e7928e5a434317ae455644f78f0da1909c7ff19a"
OLD_AMD64 = "8daad022e9eed93e435d843f0a9a984c6b70bd00615518571a48c308e5e70abc"  # 1.0.2, still pinned
OLD_ARM64 = "a2f5beaec3b6700fd53496b227115c23e7859b003aea1b80e561e03ce803a2fa"
SEMVER_ERROR = "version must be a semantic version"


def fake_archive(tmp: pathlib.Path) -> tuple[pathlib.Path, str]:
    """A tar.gz with a `sitewarm` shell stub, and its SHA-256."""
    import hashlib
    import io
    import tarfile

    path = tmp / "fake.tar.gz"
    data = b'#!/bin/sh\necho "sitewarm version stub"\n'
    with tarfile.open(path, "w:gz") as t:
        info = tarfile.TarInfo("sitewarm")
        info.size, info.mode = len(data), 0o755
        t.addfile(info, io.BytesIO(data))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


class PinTable(unittest.TestCase):
    def run_download(self, version: str, arch: str = "X64", pin_to_fake: bool = False, serve_fake: bool = True, pins=None):
        """Runs the download step against a fake curl that logs its arguments and copies a stub archive to -o."""
        tmp = pathlib.Path(tempfile.mkdtemp())
        bindir = tmp / "bin"
        bindir.mkdir()
        archive, fake_sha = fake_archive(tmp)
        log = tmp / "curl.log"
        curl = bindir / "curl"
        body = 'cp "$ARCHIVE" "$out"\n' if serve_fake else ""
        curl.write_text('#!/bin/sh\necho "$@" >> "$CURL_LOG"\nout=""\nwhile [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done\n' + body + "exit 0\n")
        curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
        script = step_script(ACTION, DOWNLOAD)
        if pin_to_fake:  # same script, the pin for this architecture replaced by the hash of the stub archive
            old = (pins or (PIN_AMD64, PIN_ARM64))[0 if arch == "X64" else 1]
            assert script.count(old) == 1
            script = script.replace(old, fake_sha)
        env = {"VERSION": version, "RUNNER_OS": "Linux", "RUNNER_ARCH": arch, "RUNNER_TEMP": str(tmp), "CURL_LOG": str(log), "ARCHIVE": str(archive)}
        r = run_script(script, env, str(bindir))
        return r, (log.read_text() if log.exists() else ""), tmp / "sitewarm-cli"

    def test_every_version_in_the_table_downloads_that_archive_and_checks_it(self):
        for v, pins in (("1.1.1", (PIN_AMD64, PIN_ARM64)), ("1.0.2", (OLD_AMD64, OLD_ARM64))):
            for arch, name in (("X64", "amd64"), ("ARM64", "arm64")):
                r, curl, d = self.run_download(v, arch, pin_to_fake=True, pins=pins)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(curl.strip().splitlines().__len__(), 1, curl)  # one request, for the archive only
                self.assertIn(f"https://github.com/sitewarm/sitewarm/releases/download/v{v}/sitewarm_{v}_linux_{name}.tar.gz", curl)
                self.assertNotIn("checksums.txt", curl)
                self.assertIn("sitewarm version stub", r.stdout)  # extracted and run
                self.assertEqual((d / "expected.sha256").read_text().split()[1], f"sitewarm_{v}_linux_{name}.tar.gz")

    def test_a_wrong_checksum_fails_and_nothing_is_extracted(self):
        for v in ("1.1.1", "1.0.2"):
            r, curl, d = self.run_download(v)  # the real pin against a stub archive
            self.assertNotEqual(r.returncode, 0, v)
            self.assertIn("FAILED", r.stdout + r.stderr, v)
            self.assertFalse((d / "sitewarm").exists(), v)
            self.assertNotIn("sitewarm version stub", r.stdout, v)

    def test_a_valid_version_that_is_not_in_the_table_fails_before_any_request(self):
        for v in ("1.0.1", "1.0.3", "1.1.0", "1.1.2", "1.2.0", "1.1.0-rc.1", "2.0.0", "0.0.1", "1.0.2-rc.1", "1.1.1+build.5", "10.20.30"):  # 1.1.0 was tagged on the wrong commit and is never pinned
            r, curl, _ = self.run_download(v)
            self.assertNotEqual(r.returncode, 0, v)
            self.assertEqual(curl, "", v)  # no request of any kind, checksums.txt included
            self.assertIn("::error title=sitewarm::", r.stdout, v)
            self.assertIn(f"version {v} is not pinned", r.stdout, v)
            self.assertIn("pinned: 1.0.2,1.1.1", r.stdout, v)
            self.assertNotIn(SEMVER_ERROR, r.stdout, v)

    def test_a_malformed_version_fails_before_any_request_and_is_never_echoed(self):
        for v in ("1.0", "1", "v1.0.2", "latest", " 1.0.2", "1.0.2 ", "1.0.2\n", " ", "01.0.0", "1.0.0-", "1.0.0-01", "1.0.0-rc..1",
                  "1.0.2/../../x", "../1.0.2", "1.0.2;id", "1.0.2$(id)", "1.0.2\n::set-output name=x::y", "1.0.2%2e%2e"):
            r, curl, _ = self.run_download(v)
            self.assertNotEqual(r.returncode, 0, repr(v))
            self.assertEqual(curl, "", repr(v))
            self.assertIn(SEMVER_ERROR, r.stdout, repr(v))
            self.assertNotIn("set-output", r.stdout, repr(v))
            self.assertNotIn("is not pinned", r.stdout, repr(v))

    def test_an_empty_override_means_the_pinned_default(self):
        r, curl, _ = self.run_download("", pin_to_fake=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"/v{DEFAULT}/sitewarm_{DEFAULT}_linux_amd64.tar.gz", curl)
        self.assertNotIn("checksums.txt", curl)

    def test_other_platforms_still_fail_before_any_request(self):
        r, curl, _ = self.run_download("1.0.2", "X86")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(curl, "")
        self.assertIn("Unsupported architecture", r.stdout)

    def test_the_table_is_well_formed_and_holds_the_default(self):
        script = step_script(ACTION, DOWNLOAD)
        m = re.search(r"^pins='([^']*)'$", script, re.M)
        self.assertIsNotNone(m)
        rows = [l.split(" ") for l in m.group(1).split("\n")]
        seen = set()
        for row in rows:
            self.assertEqual(len(row), 3, row)
            v, a, h = row
            self.assertRegex(v, r"^\d+\.\d+\.\d+$")
            self.assertIn(a, ("amd64", "arm64"))
            self.assertRegex(h, r"^[0-9a-f]{64}$")
            self.assertNotIn((v, a), seen)
            seen.add((v, a))
        for v in {r[0] for r in rows}:
            self.assertEqual({a for vv, a in seen if vv == v}, {"amd64", "arm64"}, v)  # every pinned version has both architectures
        default = re.search(r"\n  version:\n(?:    .*\n)*?    default: '([^']+)'\n", pathlib.Path(ACTION).read_text())
        self.assertIsNotNone(default)
        self.assertIn(default.group(1), {r[0] for r in rows})  # the input default is pinned
        self.assertEqual(default.group(1), DEFAULT)
        self.assertNotIn("1.1.0", {r[0] for r in rows})  # tagged on the wrong commit upstream: never pin it
        self.assertIn(f'default_version="{default.group(1)}"', script)

    def test_the_readme_version_row_names_exactly_the_pinned_versions_and_the_default(self):
        script = step_script(ACTION, DOWNLOAD)
        pinned = {l.split(" ")[0] for l in re.search(r"^pins='([^']*)'$", script, re.M).group(1).split("\n")}
        default = re.search(r'^default_version="([^"]+)"$', script, re.M).group(1)
        row = next(l for l in (ROOT / "README.md").read_text().split("\n") if l.startswith("| `version` |"))
        cells = [c.strip() for c in row.strip("|").split("|")]
        self.assertEqual(cells[1], f"`{default}`", "README default column differs from the pinned default")
        today = re.search(r"\(today: ([^)]*)\)", row)
        self.assertIsNotNone(today, "README version row lost its '(today: ...)' list")
        self.assertEqual(set(re.findall(r"`([^`]+)`", today.group(1))), pinned, "README lists other versions than the pin table")

    def test_no_request_ever_names_a_checksums_file(self):
        script = step_script(ACTION, DOWNLOAD)
        code = "\n".join(l for l in script.split("\n") if not l.lstrip().startswith("#"))  # the comments explain why it is not used
        self.assertNotIn("checksums.txt", code)
        self.assertIn("never downloads a CLI it has no SHA-256 for", script)
        self.assertNotIn("checksums.txt", (ROOT / "README.md").read_text().split("`version`")[1].split("\n")[0])


if __name__ == "__main__":
    unittest.main()


class Cli111Report(unittest.TestCase):
    """A report written by sitewarm CLI 1.1.1 (a real run against a local test server, host renamed) goes through the verdict step.
    1.1.1 only adds fields (canonical, warmed, method, set_cookie_names, duration_ms); the ones the action reads keep their meaning."""

    def test_the_verdict_and_the_evidence_are_built_and_cookie_names_are_not_shown(self):
        files = render("cli-1.1.1-report.json", None, fail_on="5xx,noindex,client-error")
        self.assertEqual(files["conclusion.txt"].strip(), "failure")  # the /a page answers X-Robots-Tag: noindex
        text = files["summary.md"]
        self.assertIn("### Evidence from the runner", text)
        self.assertIn("no-store", text)
        self.assertIn("`Set-Cookie`", text)  # shown as present only
        self.assertNotIn("sess", text.replace("session", ""))  # the cookie name from set_cookie_names never reaches the Check
        self.assertIn("pinned CLI", text)  # the gap note names no CLI version that could go stale
        self.assertNotIn("CLI 1.0.2", text)
