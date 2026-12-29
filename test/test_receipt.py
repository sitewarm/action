"""Tests for the deploy receipt step, the Check fallback and receipt-fail-on, against a fake HTTPS server.
Needs bash, jq, curl, openssl and python3: python3 -m unittest discover -s test -v"""
import http.server
import json
import os
import pathlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from extract_step import step_script  # noqa: E402

ACTION = str(ROOT / "action.yml")
FIX = HERE / "fixtures"
TOKEN = "swr_" + "A" * 43
SEND = "Send the deploy receipt"
FINISH = "Finish the receipt"
VALIDATE = "Validate the inputs"
SHA = "0123456789abcdef0123456789abcdef01234567"

_CERT_DIR = None


def cert_files():
    """A self-signed certificate for localhost, made once per run with openssl."""
    global _CERT_DIR
    if _CERT_DIR is None:
        d = pathlib.Path(tempfile.mkdtemp())
        conf = d / "o.cnf"
        conf.write_text("[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n[dn]\nCN=localhost\n"
                        "[v3]\nsubjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:TRUE\n")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(d / "key"), "-out", str(d / "crt"),
                        "-days", "2", "-config", str(conf)], check=True, capture_output=True)
        _CERT_DIR = d
    return _CERT_DIR / "crt", _CERT_DIR / "key"


class Fake(http.server.BaseHTTPRequestHandler):
    log: list = []
    reply: dict = {}

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        type(self).log.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": json.loads(raw) if raw else None})
        r = type(self).reply
        time.sleep(r.get("delay", 0))
        data = json.dumps(r.get("body", {})).encode() if not isinstance(r.get("body"), bytes) else r["body"]
        try:
            self.send_response(r.get("status", 200))
            self.send_header("Content-Type", r.get("ctype", "application/json"))
            self.send_header("Content-Length", str(len(data)))
            for k, v in r.get("headers", {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass


def ok_response(**over):
    base = {"receipt_id": "r1", "run_id": "1", "site": {"id": "s", "hostname": "example.com", "url": "https://example.com/"},
            "baseline": False, "compared_to": {"receipt_id": "r0", "commit_sha": "f" * 40, "finished_at": "2026-11-01T00:00:00Z"},
            "accepted_urls": 4, "dropped_urls": 0, "diff": [], "summary": {"regressions": 0, "recovered": 0, "unstable": 0, "unchanged": 4}}
    base.update(over)
    return base


def entry(kind="cache-regression", url="https://example.com/a", frm="hit", to="miss", cause="no-store", unstable=False, profile="desktop"):
    return {"kind": kind, "url": url, "profile": profile, "from": frm, "to": to, "cause": cause, "unstable": unstable, "alerted": False}


class Harness:
    def __init__(self, reply):
        Fake.log = []
        Fake.reply = reply
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        crt, key = cert_files()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(crt), str(key))
        self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.endpoint = f"https://localhost:{self.port}/api/ingest/deploy-receipts"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def send(reply, policy="", report="benign-report.json", token=TOKEN, endpoint=None, retry="0", max_time="2", extra_env=None, path_prefix=""):
    """Runs the receipt step against the fake server. Returns (returncode, stdout+stderr, summary, policy_reason, requests)."""
    h = Harness(reply)
    try:
        tmp = pathlib.Path(tempfile.mkdtemp())
        out = tmp / "out"
        out.mkdir()
        (out / "summary.md").write_text("MAIN SUMMARY\n")
        event = tmp / "event.json"
        event.write_text("{}")
        env = {"SITE_TOKEN": token, "ENDPOINT": endpoint or h.endpoint, "POLICY": policy, "REPORT": str(FIX / report), "SHA": SHA, "ENV_NAME": "Production",
               "OUT": str(out), "GITHUB_EVENT_NAME": "push", "GITHUB_EVENT_PATH": str(event), "GITHUB_REF": "refs/heads/main",
               "GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1",
               "CURL_CA_BUNDLE": str(cert_files()[0]), "SITEWARM_RECEIPT_MAX_TIME": max_time, "SITEWARM_RECEIPT_RETRY": retry}
        full = {"PATH": (path_prefix + ":" if path_prefix else "") + os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")}
        full.update(env)
        full.update(extra_env or {})
        send.last_out = out
        r = subprocess.run(["bash", "-c", step_script(ACTION, SEND)], capture_output=True, text=True, env=full)
        return r.returncode, r.stdout + r.stderr, (out / "summary.md").read_text(), (out / "receipt-policy.txt").read_text(), list(Fake.log)
    finally:
        h.close()


def unescaped_pipes(line):
    return len(re.findall(r"(?<!\\)\|", line))


@unittest.skipUnless(shutil.which("openssl") and shutil.which("curl") and shutil.which("jq"), "needs openssl, curl and jq")
class ReceiptIsUnchangedByEvidence(unittest.TestCase):
    """v1.2.0 shows cache headers in the Check only. The receipt contract says "no header values": the payload must not change."""
    URL_KEYS = {"url", "profile", "cache", "warmed", "status", "indexability", "canonical", "ttfb_ms"}
    TOP_KEYS = {"schema", "run", "commit", "repo", "environment", "client", "measured_from", "urls"}

    def check(self, report, golden):
        rc, out, _, _, reqs = send({"body": ok_response()}, report=report)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(reqs), 1)
        body = reqs[0]["body"]
        self.assertEqual(body, json.loads((FIX / golden).read_text()))  # golden made with the receipt step before the evidence section
        self.assertEqual(set(body), self.TOP_KEYS)
        self.assertEqual(set(body["measured_from"]), {"kind", "pop"})
        for u in body["urls"]:
            self.assertLessEqual(set(u), self.URL_KEYS)
        return json.dumps(body).lower()

    def test_payload_has_exactly_the_contract_fields_and_equals_the_v1_2_0_golden(self):
        wire = self.check("evidence-report.json", "evidence.receipt-request.golden.json")
        for leaked in ("cf-cache-status", "x-vercel-cache", "cache-control", "no-store", "vary", "cookie", "cache_status_raw", "x-robots-tag", "age", "attempts", "initial_state", "redirects"):
            self.assertNotIn(leaked, wire)

    def test_rogue_header_like_fields_in_the_report_never_reach_the_receipt(self):
        wire = self.check("evidence-hostile-report.json", "evidence-hostile.receipt-request.golden.json")
        for secret in ("supersecret123", "secretjwt", "k_live_999", "topsecret", "tok_777", "abc123xyz", "hunter2", "qwerty", "authorization", "set_cookie"):
            self.assertNotIn(secret, wire)

    def test_the_receipt_step_does_not_read_any_header_field(self):
        script = step_script(ACTION, SEND)
        for field in (".cache_status_raw", ".cache_control", ".age", ".vary", ".set_cookie", ".other_cdns", ".redirects", ".attempts", ".initial_state", ".indexability_detail", ".final_url"):
            self.assertNotIn(field, script)


@unittest.skipUnless(shutil.which("openssl") and shutil.which("curl") and shutil.which("jq"), "needs openssl, curl and jq")
class ReceiptPosting(unittest.TestCase):
    def test_success_shows_the_summary_and_the_worst_pages_and_links_to_the_panel(self):
        d = [entry(), entry("status-regression", "https://example.com/b", "200", "503", None), entry("recovered", "https://example.com/c", "miss", "hit", None)]
        rc, out, summary, reason, reqs = send({"body": ok_response(diff=d, summary={"regressions": 2, "recovered": 1, "unstable": 0, "unchanged": 1})})
        self.assertEqual(rc, 0, out)
        self.assertEqual(reason, "")
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["auth"], "Bearer " + TOKEN)
        self.assertEqual(reqs[0]["path"], "/api/ingest/deploy-receipts")
        self.assertEqual(reqs[0]["body"]["schema"], 1)
        self.assertIn("MAIN SUMMARY", summary)
        self.assertIn("### Deploy history", summary)
        self.assertIn("**2 new regressions**, 1 recovered", summary)
        self.assertIn("4 pages measured by sitewarm; warm:", summary)
        self.assertIn("Site: `example.com`", summary)
        self.assertNotIn("Open this deploy", summary)  # the answer has no link to a deploy page, so none is shown
        rows = [l for l in summary.split("\n") if l.startswith("| `")]
        self.assertEqual(len(rows), 2)  # recovered pages are not "worst pages"
        self.assertTrue(rows[0].startswith("| `/b`"), rows)  # an error status ranks before a cache regression
        self.assertNotIn("/c", "".join(rows))
        self.assertTrue(all(unescaped_pipes(r) == 5 for r in rows), rows)

    def test_the_first_receipt_is_a_baseline(self):
        rc, out, summary, _, _ = send({"body": ok_response(baseline=True, compared_to=None)})
        self.assertEqual(rc, 0, out)
        self.assertIn("this is the baseline", summary)
        self.assertNotIn("new regressions", summary)

    def test_a_regression_does_not_fail_by_default(self):
        d = [entry()]
        rc, out, summary, reason, _ = send({"body": ok_response(diff=d, summary={"regressions": 1, "recovered": 0, "unstable": 0, "unchanged": 3})})
        self.assertEqual(rc, 0, out)
        self.assertEqual(reason, "")
        self.assertIn("**1 new regressions**", summary)

    def test_receipt_fail_on_regression_asks_for_a_failure_only_on_a_new_regression(self):
        d = [entry()]
        _, _, _, reason, _ = send({"body": ok_response(diff=d, summary={"regressions": 1, "recovered": 0, "unstable": 0, "unchanged": 3})}, policy="regression")
        self.assertEqual(reason, "1 new regressions since the last receipt")
        _, _, _, reason, _ = send({"body": ok_response()}, policy="regression")
        self.assertEqual(reason, "")

    def test_receipt_fail_on_not_warm_also_counts_pages_that_are_not_hits(self):
        report = json.loads((FIX / "benign-report.json").read_text())
        not_hits = [r for r in report["results"] if r["state"] not in ("hit", "skipped-robots", "incomplete")]
        self.assertGreater(len(not_hits), 0, "the fixture needs a page that is not a HIT")
        _, _, _, reason, _ = send({"body": ok_response()}, policy="not-warm")
        self.assertIn(f"{len(not_hits)} pages not served from cache", reason)
        _, _, _, reason, _ = send({"body": ok_response()}, policy="regression")
        self.assertEqual(reason, "")  # regression alone ignores pages that were never warm

    def test_401_says_what_to_check_and_never_fails_by_default(self):
        rc, out, summary, reason, _ = send({"status": 401, "ctype": "application/problem+json",
                                            "body": {"code": "token-invalid", "action": "Check the sitewarm token secret."}})
        self.assertEqual(rc, 0, out)
        self.assertEqual(reason, "")
        self.assertIn("HTTP 401, token-invalid", summary)
        self.assertIn("Check that the site token secret is set and not revoked", summary)
        self.assertIn("This does not fail the deploy", summary)
        self.assertIn("::warning title=sitewarm::The deploy receipt was not saved (HTTP 401)", out)

    def test_413_and_429_and_5xx_are_non_fatal_and_say_so(self):
        for status, code, hint in ((413, "payload-too-large", "lower `top`"), (429, "rate-limited", "this hour"), (503, "internal", "sitewarm side")):
            rc, out, summary, reason, _ = send({"status": status, "ctype": "application/problem+json", "body": {"code": code, "action": "Retry later."},
                                                "headers": {"Retry-After": "1"}})
            self.assertEqual(rc, 0, (status, out))
            self.assertEqual(reason, "", status)
            self.assertIn(f"HTTP {status}, {code}", summary)
            self.assertIn(hint, summary)
            self.assertIn("This does not fail the deploy", summary)

    def test_a_5xx_is_retried_and_the_same_receipt_is_sent_again(self):
        _, _, _, _, reqs = send({"status": 503, "body": {"code": "internal"}}, retry="1")
        self.assertEqual(len(reqs), 2)
        self.assertEqual(reqs[0]["body"], reqs[1]["body"])

    def test_a_timeout_is_non_fatal_by_default(self):
        started = time.time()
        rc, out, summary, reason, _ = send({"delay": 5, "body": ok_response()}, max_time="1")
        self.assertLess(time.time() - started, 4)
        self.assertEqual(rc, 0, out)
        self.assertEqual(reason, "")
        self.assertIn("network error or timeout", summary)
        self.assertIn("This does not fail the deploy", summary)

    def test_an_unreachable_server_is_the_same_as_a_timeout(self):
        rc, out, summary, reason, _ = send({}, endpoint="https://localhost:1/api/ingest/deploy-receipts")
        self.assertEqual(rc, 0, out)
        self.assertEqual(reason, "")
        self.assertIn("network error or timeout", summary)

    def test_when_the_user_opted_in_a_failed_receipt_fails_the_step_later_and_says_so(self):
        for pol in ("regression", "not-warm"):
            for reply in ({"status": 503, "body": {}}, {"delay": 5, "body": {}}, {"status": 401, "body": {"code": "token-invalid"}}):
                rc, out, summary, reason, _ = send(reply, policy=pol, max_time="1")
                self.assertEqual(rc, 0, out)  # this step itself never fails: the Check is published first
                self.assertIn("the receipt was not saved", reason)
                self.assertIn(f"`receipt-fail-on: {pol}` is set", summary)

    def test_the_token_is_masked_and_never_printed_or_sent_to_another_path_or_host(self):
        rc, out, summary, _, reqs = send({"status": 401, "body": {"code": "token-invalid", "action": "x"}})
        self.assertEqual([l for l in out.splitlines() if TOKEN in l], [f"::add-mask::{TOKEN}"])
        self.assertNotIn(TOKEN, summary)
        self.assertEqual([r["auth"] for r in reqs], ["Bearer " + TOKEN])

    def test_a_redirect_is_not_followed_so_the_token_stays_on_the_endpoint(self):
        other = Harness({"body": {}})
        try:
            rc, out, summary, _, reqs = send({"status": 307, "headers": {"Location": f"https://localhost:{other.port}/steal"}, "body": {}})
            self.assertEqual(rc, 0, out)
            self.assertEqual([r["path"] for r in Fake.log if r["path"] == "/steal"], [])
            self.assertIn("HTTP 307", summary)
        finally:
            other.close()

    def test_only_https_is_accepted_for_the_endpoint(self):
        for ep in ("http://localhost:1/x", "ftp://example.com/x", "//example.com/x", "example.com", "https://"):
            rc, out, summary, reason, reqs = send({}, endpoint=ep)
            self.assertEqual(rc, 0, ep)
            self.assertEqual(reqs, [], ep)
            self.assertIn("receipt-endpoint must start with https://", out, ep)
            self.assertNotIn(TOKEN, out.replace(f"::add-mask::{TOKEN}", ""), ep)

    def test_a_wrong_looking_token_is_not_sent_and_not_echoed(self):
        rc, out, summary, _, reqs = send({}, token="not-a-token-xyz")
        self.assertEqual(reqs, [])
        self.assertIn("does not look like a sitewarm site token", out)
        self.assertEqual([l for l in out.splitlines() if "not-a-token-xyz" in l], ["::add-mask::not-a-token-xyz"])
        self.assertNotIn("not-a-token-xyz", summary)

    def test_hostile_strings_from_the_response_stay_inert(self):
        evil = "https://example.com/a|b`c <img src=x onerror=alert(1)> [click](http://evil.test) @everyone\\x"
        d = [entry(url=evil, frm="<b>x</b>|y", to="[z](http://evil.test)@here`", cause="<script>"),
             entry("weird-kind <i>", "https://example.com/d", "a", "b", "ok_cause")]
        hostile = ok_response(diff=d, summary={"regressions": 2, "recovered": 0, "unstable": 0, "unchanged": 0},
                              compared_to={"receipt_id": "r0", "commit_sha": "<img src=x>@a`b|c", "finished_at": "x"},
                              site={"id": "s", "hostname": "evil.test)\n![x](https://evil.test/p.png", "url": "https://evil.test/p.png"})
        rc, out, summary, _, _ = send({"body": hostile})
        self.assertEqual(rc, 0, out)
        section = summary.split("### Deploy history", 1)[1]
        self.assertNotIn("Site:", section)  # a hostname that is not a plain hostname is not shown
        self.assertNotIn("p.png", section)
        for line in section.split("\n"):
            plain = re.sub(r"`[^`]*`", "", line.replace("\\`", ""))
            for bad in ("<", ">", "@"):
                self.assertNotIn(bad, plain, line)
            for m in re.finditer(r"[\[\]]", plain):
                self.assertEqual(plain[m.start() - 1], "\\", "unescaped bracket in: " + line)
            self.assertEqual(plain.count("`"), 0, line)
        rows = [l for l in section.split("\n") if l.startswith("| `")]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(unescaped_pipes(r) == 5 for r in rows), rows)
        self.assertNotIn("<script>", section)

    def test_the_site_is_shown_as_a_plain_hostname_and_never_as_a_link_to_a_deploy(self):
        for host, want in (("example.com", True), ("www.example.co.uk", True), ("x y", False), ("a/b", False), ("<b>", False), (None, False), (7, False)):
            _, _, summary, _, _ = send({"body": ok_response(site={"id": "s", "hostname": host, "url": "https://example.com/"})})
            self.assertEqual("Site: `" in summary, want, host)
            self.assertNotIn("](", summary.split("### Deploy history", 1)[1], host)

    def test_a_response_with_no_earlier_receipt_is_not_called_a_baseline(self):
        # Real answers: another environment, or a re-run of the only stored commit, give baseline false and compared_to null.
        _, _, summary, _, _ = send({"body": ok_response(baseline=False, compared_to=None)})
        self.assertIn("Nothing was compared", summary)
        self.assertNotIn("baseline", summary)

    def test_bare_urls_from_the_answer_are_never_left_for_github_to_autolink(self):
        d = [entry(url="https://example.com/a", frm="https://evil.test/from", to="http://evil.test/to www.evil.test", cause=None)]
        _, _, summary, _, _ = send({"status": 200, "body": ok_response(diff=d, summary={"regressions": 1, "recovered": 0, "unstable": 0, "unchanged": 0})})
        section = summary.split("### Deploy history", 1)[1]
        self.assertIn("`https://evil.test/from`", section)
        self.assertEqual(re.findall(r"(?:https?://|www\.)\S+", re.sub(r"`[^`]*`", "", section)), [])
        _, _, summary, _, _ = send({"status": 500, "ctype": "application/problem+json", "body": {"code": "internal", "action": "See https://evil.test/x or www.evil.test"}})
        section = summary.split("### Deploy history", 1)[1]
        self.assertIn("Server note: `See https://evil.test/x or www.evil.test`", section)
        self.assertEqual(re.findall(r"(?:https?://|www\.)\S+", re.sub(r"`[^`]*`", "", section)), [])

    def test_a_200_that_is_not_the_expected_answer_is_an_unknown_result_that_fails_when_opted_in(self):
        malformed = ({"ctype": "text/html", "body": b"<html>proxy page</html>"}, {"body": {}}, {"body": {"summary": {}}}, {"body": {"summary": {"regressions": 0}}},
                     {"body": {"summary": {"regressions": "0"}, "diff": []}}, {"body": [1]}, {"body": b""})
        for reply in malformed:
            for pol in ("regression", "not-warm"):
                rc, out, summary, reason, _ = send(reply, policy=pol)
                self.assertEqual(rc, 0, out)
                self.assertEqual(reason, "the answer from sitewarm was not understood, so the result could not be confirmed", (reply, pol))
                self.assertIn("not in the expected format", summary)
                self.assertIn(f"`receipt-fail-on: {pol}` is set", summary)
            rc, out, summary, reason, _ = send(reply, policy="")
            self.assertEqual((rc, reason), (0, ""))  # default: still never fails
            self.assertIn("This does not fail the deploy", summary)
            self.assertNotIn("Passed", summary)

    def test_an_answer_over_256_kib_is_ignored_and_counts_as_unknown(self):
        huge = json.dumps(ok_response(diff=[entry(url="https://example.com/" + "x" * 900) for _ in range(400)])).encode()
        self.assertGreater(len(huge), 262144)
        rc, out, summary, reason, _ = send({"body": huge}, policy="regression")
        self.assertEqual(rc, 0, out)
        self.assertIn("larger than 256 KiB", summary)
        self.assertIn("too large", reason)
        rc, out, summary, reason, _ = send({"body": huge})
        self.assertEqual((rc, reason), (0, ""))
        self.assertIn("larger than 256 KiB", summary)
        self.assertNotIn("x" * 50, summary)

    def test_the_token_is_not_on_any_command_line_and_its_header_file_is_removed(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        log = tmp / "args.log"
        real = shutil.which("curl")
        shim = tmp / "curl"
        shim.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\nfor a in "$@"; do case "$a" in @*) f="${{a#@}}"; [ -f "$f" ] && stat -f %Lp "$f" 2>/dev/null >> "{log}.mode" || stat -c %a "$f" >> "{log}.mode";; esac; done\nexec "{real}" "$@"\n')
        shim.chmod(0o755)
        rc, out, _, _, reqs = send({"body": ok_response()}, path_prefix=str(tmp))
        self.assertEqual(rc, 0, out)
        self.assertEqual(reqs[0]["auth"], "Bearer " + TOKEN)  # still sent, as a header
        self.assertNotIn(TOKEN, log.read_text())
        self.assertNotIn("Authorization", log.read_text())
        self.assertIn("600", (tmp / "args.log.mode").read_text())
        self.assertEqual([f.name for f in send.last_out.iterdir() if f.name.startswith("hdr.") or f.name == "receipt-headers.txt"], [])

    def test_a_long_retry_after_never_makes_the_step_wait_past_the_budget(self):
        started = time.time()
        rc, out, summary, reason, reqs = send({"status": 429, "body": {"code": "rate-limited"}, "headers": {"Retry-After": "3600"}}, retry="5",
                                              extra_env={"SITEWARM_RECEIPT_RETRY_MAX_TIME": "3"})
        self.assertLess(time.time() - started, 6)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(reqs), 1)  # a 10 second wait does not fit in a 3 second budget
        self.assertIn("HTTP 429, rate-limited", summary)
        started = time.time()
        _, _, _, _, reqs = send({"status": 429, "body": {}, "headers": {"Retry-After": "1"}}, retry="2")
        self.assertEqual(len(reqs), 3)
        self.assertLess(time.time() - started, 10)

    def test_a_huge_or_malformed_diff_is_capped_and_a_non_json_body_is_survived(self):
        d = [entry(url=f"https://example.com/p{i}") for i in range(60)]
        _, _, summary, _, _ = send({"body": ok_response(diff=d, summary={"regressions": 60, "recovered": 0, "unstable": 0, "unchanged": 0})})
        rows = [l for l in summary.split("\n") if l.startswith("| `")]
        self.assertEqual(len(rows), 10)
        self.assertIn("and 50 more in sitewarm.", summary)
        rc, out, summary, reason, _ = send({"ctype": "text/html", "body": b"<html>Bad gateway <script>x</script></html>", "status": 502})
        self.assertEqual(rc, 0, out)
        self.assertIn("HTTP 502", summary)
        self.assertNotIn("<script>", summary)
        for bad in ({"body": ok_response(diff="nope", summary={"regressions": "many"})}, {"body": [1, 2]}, {"body": {"summary": 3}}):
            rc, out, summary, _, _ = send(bad)
            self.assertEqual(rc, 0, out)
            self.assertIn("### Deploy history", summary)


@unittest.skipUnless(shutil.which("jq"), "needs jq")
class FinishStep(unittest.TestCase):
    def finish(self, check_response, reason="", with_summary=True):
        tmp = pathlib.Path(tempfile.mkdtemp())
        out = tmp / "out"
        out.mkdir()
        if check_response is not None:
            (out / "check-response.json").write_text(check_response)
        if with_summary:
            (out / "summary.md").write_text("x\n")
        (out / "receipt-policy.txt").write_text(reason)
        gss = tmp / "summary"
        gss.write_text("")
        env = {"PATH": os.environ["PATH"], "OUT": str(out), "GITHUB_STEP_SUMMARY": str(gss)}
        r = subprocess.run(["bash", "-c", step_script(ACTION, FINISH)], capture_output=True, text=True, env=env)
        return r.returncode, r.stdout + r.stderr, gss.read_text()

    def test_no_checks_permission_says_how_to_grant_it_and_does_not_fail(self):
        for body in ('{"message":"Resource not accessible by integration","status":"403"}', "", None):
            rc, out, summary = self.finish(body)
            self.assertEqual(rc, 0, out)
            self.assertIn("permissions: checks: write", summary)
            self.assertIn("job summary", summary)

    def test_the_note_does_not_depend_on_site_token_and_needs_a_result_to_talk_about(self):
        text = pathlib.Path(ACTION).read_text()
        block = re.search(r"    - name: " + FINISH + r"\n(?:      .*\n|\n)*", text).group(0)
        self.assertNotIn("site-token", block)
        rc, out, summary = self.finish("", with_summary=False)  # the scan never ran: no summary, so no note
        self.assertEqual((rc, summary), (0, ""))

    def test_a_created_check_adds_nothing(self):
        rc, out, summary = self.finish('{"id": 123, "name": "sitewarm"}')
        self.assertEqual((rc, summary), (0, ""))

    def test_the_policy_fails_the_step_after_everything_else_and_only_then(self):
        rc, out, _ = self.finish('{"id": 1}', "2 new regressions since the last receipt")
        self.assertEqual(rc, 1)
        self.assertIn("::error title=sitewarm::receipt-fail-on stopped this step: 2 new regressions since the last receipt.", out)
        self.assertEqual(self.finish('{"id": 1}', "")[0], 0)

    def test_the_finish_step_runs_after_the_check_and_even_if_an_earlier_step_failed(self):
        text = pathlib.Path(ACTION).read_text()
        order = [m.group(1) for m in re.finditer(r"^    - name: (.+)$", text, re.M)]
        self.assertEqual(order.index(FINISH), order.index("Publish the Check") + 1)
        block = re.search(r"    - name: " + FINISH + r"\n(?:      .*\n|\n)*", text).group(0)
        self.assertIn("\n      if: always() && steps.validate.outputs.mode == 'local' && steps.guard.outputs.run == 'true'\n", block)


@unittest.skipUnless(shutil.which("jq") and shutil.which("gzip") and shutil.which("base64"), "needs jq, gzip and base64")
class PreviousMarker(unittest.TestCase):
    """The previous Production state is read from a marker line in the summary of an earlier Check. A URL in a page cannot forge it."""

    @staticmethod
    def marker(state):
        import base64
        import gzip
        return "<!-- sitewarm-receipt:v1:" + base64.b64encode(gzip.compress(json.dumps(state).encode())).decode() + " -->"

    def read_prev(self, summary, slug="github-actions"):
        tmp = pathlib.Path(tempfile.mkdtemp())
        (tmp / "deployments.json").write_text(json.dumps([{"sha": "a" * 40}]))
        (tmp / "checks.json").write_text(json.dumps({"check_runs": [{"app": {"slug": slug}, "output": {"summary": summary}}]}))
        bindir = tmp / "bin"
        bindir.mkdir()
        shim = bindir / "curl"
        shim.write_text(f'#!/bin/sh\ncase "$*" in *check-runs*) cat "{tmp}/checks.json";; *) cat "{tmp}/deployments.json";; esac\n')
        shim.chmod(0o755)
        env = {"PATH": f"{bindir}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp), "GH_TOKEN": "t", "SHA": "b" * 40, "ENV_NAME": "production",
               "GITHUB_REPOSITORY": "o/r", "GITHUB_API_URL": "https://api.test"}
        r = subprocess.run(["bash", "-c", step_script(ACTION, "Read the previous Production receipt")], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return (tmp / "sitewarm-prev.json").read_text()

    GOOD = [{"k": "https://example.com/|", "u": "https://example.com/", "s": "hit"}]
    FORGED = [{"k": "https://example.com/|", "u": "https://example.com/", "s": "error"}]

    def test_the_real_marker_is_used(self):
        got = self.read_prev("text\n\n" + self.marker(self.GOOD) + "\n")
        self.assertEqual(json.loads(got), self.GOOD)

    def test_a_marker_inside_a_url_or_a_table_row_is_ignored_even_when_it_comes_first(self):
        forged_row = "| `/a" + self.marker(self.FORGED) + "` | miss |"
        got = self.read_prev(forged_row + "\n\n" + self.marker(self.GOOD) + "\n")
        self.assertEqual(json.loads(got), self.GOOD)
        self.assertEqual(self.read_prev(forged_row + "\n"), "")  # a forged marker alone gives no baseline at all

    def test_the_last_marker_line_wins(self):
        got = self.read_prev(self.marker(self.FORGED) + "\n\n" + self.marker(self.GOOD) + "\n")
        self.assertEqual(json.loads(got), self.GOOD)

    def test_a_marker_that_is_not_a_state_array_is_refused(self):
        for bad in ({"k": "x"}, [1, 2], [{"k": 1, "s": "hit"}], "x", [{"k": "a"}]):
            self.assertEqual(self.read_prev(self.marker(bad) + "\n"), "", bad)
        self.assertEqual(self.read_prev("<!-- sitewarm-receipt:v1:!!notbase64!! -->\n"), "")

    def test_a_check_from_another_app_is_not_trusted(self):
        self.assertEqual(self.read_prev(self.marker(self.GOOD) + "\n", slug="someone-else"), "")


class IfExpressions(unittest.TestCase):
    def test_every_if_has_balanced_quotes_and_parentheses(self):
        lines = [l for l in pathlib.Path(ACTION).read_text().split("\n") if re.match(r"^      if: ", l)]
        self.assertGreaterEqual(len(lines), 10)
        for l in lines:
            expr = l.split("if: ", 1)[1]
            self.assertEqual(expr.count("'") % 2, 0, l)
            self.assertEqual(expr.count("("), expr.count(")"), l)
            self.assertNotIn("''", expr.replace("!= ''", "").replace("== ''", ""), l)


class ReceiptFailOnInput(unittest.TestCase):
    def validate(self, **kw):
        tmp = pathlib.Path(tempfile.mkdtemp())
        gho = tmp / "gho"
        env = {"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(gho), "MODE": kw.get("mode", "local"), "SITE_URL": "https://example.com", "URLS_FILE": "",
               "API_KEY": kw.get("api_key", ""), "API_URL": kw.get("api_url", ""), "SITE": kw.get("site", ""), "SITEMAP_URL": "", "WAIT": "", "TIMEOUT": "",
               "SITE_TOKEN": kw.get("token", ""), "RECEIPT_FAIL_ON": kw.get("fail_on", "")}
        r = subprocess.run(["bash", "-c", step_script(ACTION, VALIDATE)], capture_output=True, text=True, env=env)
        return r.returncode, r.stdout + r.stderr

    def test_accepted_values_and_the_default(self):
        for v in ("", "never", "regression", "not-warm"):
            rc, out = self.validate(token=TOKEN, fail_on=v)
            self.assertEqual(rc, 0, (v, out))
        self.assertEqual(self.validate(fail_on="")[0], 0)  # default needs no token

    def test_anything_else_fails_early_and_is_not_echoed(self):
        for v in ("Regression", "always", "5xx", "regression,not-warm", "never ", "x\n::error::y"):
            rc, out = self.validate(token=TOKEN, fail_on=v)
            self.assertNotEqual(rc, 0, repr(v))
            self.assertIn("receipt-fail-on must be never, regression or not-warm", out)
            self.assertNotIn("::error::y", out)

    def test_it_needs_a_site_token_and_local_mode(self):
        rc, out = self.validate(fail_on="regression")
        self.assertNotEqual(rc, 0)
        self.assertIn("receipt-fail-on needs site-token", out)
        rc, out = self.validate(mode="hosted", fail_on="not-warm", api_key="k" * 20, api_url="https://x.test/v1", site="example.com")
        self.assertNotEqual(rc, 0)
        self.assertIn("receipt-fail-on is only for mode: local", out)


@unittest.skipUnless(shutil.which("openssl") and shutil.which("curl") and shutil.which("jq"), "needs openssl, curl and jq")
class ReceiptFromCli111(unittest.TestCase):
    """CLI 1.1.1 reports canonical and warmed (and cookie names, which are not part of the contract)."""

    def test_payload_keeps_the_contract_keys_carries_canonical_and_warmed_and_no_cookie_names(self):
        rc, out, _, _, reqs = send({"body": ok_response()}, report="cli-1.1.1-report.json")
        self.assertEqual(rc, 0, out)
        body = reqs[0]["body"]
        self.assertEqual(set(body), ReceiptIsUnchangedByEvidence.TOP_KEYS)
        for u in body["urls"]:
            self.assertLessEqual(set(u), ReceiptIsUnchangedByEvidence.URL_KEYS)
            self.assertIn("warmed", u)
        self.assertIn("https://example.com/", [u.get("canonical") for u in body["urls"]])  # reported by 1.1.1, already in the payload contract
        wire = json.dumps(body).lower()
        for leaked in ("sess", "set_cookie", "cookie", "no-store", "method", "x-robots-tag"):
            self.assertNotIn(leaked, wire)


if __name__ == "__main__":
    unittest.main()
