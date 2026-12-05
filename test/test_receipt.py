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
    base = {"receipt_id": "r1", "run_id": "1", "site": {"id": "s", "hostname": "example.com", "url": "https://localhost/app/sites/s/deploys/r1"},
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


def send(reply, policy="", report="benign-report.json", token=TOKEN, endpoint=None, retry="0", max_time="2"):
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
        full = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp")}
        full.update(env)
        r = subprocess.run(["bash", "-c", step_script(ACTION, SEND)], capture_output=True, text=True, env=full)
        return r.returncode, r.stdout + r.stderr, (out / "summary.md").read_text(), (out / "receipt-policy.txt").read_text(), list(Fake.log)
    finally:
        h.close()


def unescaped_pipes(line):
    return len(re.findall(r"(?<!\\)\|", line))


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
        self.assertIn("[Open this deploy in sitewarm](https://localhost/app/sites/s/deploys/r1)", summary)
        rows = [l for l in summary.split("\n") if l.startswith("| `")]
        self.assertEqual(len(rows), 2)  # recovered pages are not "worst pages"
        self.assertTrue(rows[0].startswith("| `/b`"), rows)  # an error status ranks before a cache regression
        self.assertNotIn("/c", "".join(rows))
        self.assertTrue(all(unescaped_pipes(r) == 6 for r in rows), rows)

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
                              site={"id": "s", "hostname": "example.com", "url": "https://evil.test/app/sites/s)\n![x](https://evil.test/p.png"})
        rc, out, summary, _, _ = send({"body": hostile})
        self.assertEqual(rc, 0, out)
        section = summary.split("### Deploy history", 1)[1]
        self.assertNotIn("evil.test/app", section)  # another host: no link at all
        self.assertNotIn("[Open this deploy", section)
        for line in section.split("\n"):
            plain = re.sub(r"`[^`]*`", "", line.replace("\\`", ""))
            for bad in ("<", ">", "@"):
                self.assertNotIn(bad, plain, line)
            for m in re.finditer(r"[\[\]]", plain):
                self.assertEqual(plain[m.start() - 1], "\\", "unescaped bracket in: " + line)
            self.assertEqual(plain.count("`"), 0, line)
        rows = [l for l in section.split("\n") if l.startswith("| `")]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(unescaped_pipes(r) == 6 for r in rows), rows)
        self.assertNotIn("<script>", section)

    def test_a_link_is_used_only_for_https_on_the_same_host_as_the_endpoint(self):
        for url, want in (("https://localhost/app/sites/s/deploys/r1", True), ("https://LOCALHOST:8443/app/sites/s", True),
                          ("http://localhost/app/sites/s", False), ("https://localhost.evil.test/app/x", False),
                          ("https://localhost/other", False), ("https://localhost/app/x?a=b", False), ("https://localhost/app/x y", False),
                          ("javascript:alert(1)", False), (None, False), (7, False), ("https://example.com/", False)):
            _, _, summary, _, _ = send({"body": ok_response(site={"id": "s", "hostname": "h", "url": url})})
            self.assertEqual("[Open this deploy in sitewarm](" in summary, want, url)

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
    def finish(self, check_response, reason=""):
        tmp = pathlib.Path(tempfile.mkdtemp())
        out = tmp / "out"
        out.mkdir()
        if check_response is not None:
            (out / "check-response.json").write_text(check_response)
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
        self.assertIn("if: always() && steps.validate.outputs.mode == 'local' && steps.guard.outputs.run == 'true' && inputs.site-token != ''", block)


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


if __name__ == "__main__":
    unittest.main()
