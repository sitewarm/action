# Spec: evidence in the Check (v1.2.0)

Reason: the synthetic ICP panel (2026-12-24) objection "false cache reds from a single vantage point" asks to see what was measured before believing a red or a warning. v1.2.0 made cache a warning; this shows the evidence behind both.

## Design

- Local mode only, in the `Build the verdict` step. The Check summary and the job summary get a section "Evidence from the runner" after "URLs to look at".
- Candidates: every URL that is not a HIT without problems, excluding `skipped-robots` and `incomplete` (nothing was requested or answered). Red ones (by the effective `fail-on`) first, then warnings; at most 10, the rest counted.
- Per URL: PoP, status, CDN; cache headers (the CDN cache status under its own header name, `age`, `cache-control`, `vary`, `x-robots-tag` when it is the noindex cause); `Set-Cookie` as presence only; redirect chain; request sequence; TTFB first and last; state in the previous Production deploy (from the receipt already read on the runner).
- Sequence: from `initial_state`, `state`, `attempts` and `time_to_hit_ms`. Distinct cases: `1 request`; `A -> B over N requests` (with "HIT on request N of N" or the last status); and `A on the first and on the last of N requests` when first and last agree.
- Pages that were not a HIT on the first request and were a HIT after the CLI repeated it are listed (up to 5), whenever the section is shown.
- The section is absent when every checked page is a HIT and none was warmed by a repeat.

## Fields used (CLI 1.0.2: `internal/report/report.go` of sitemap_warmup at tag `v1.0.2`, read only)

Used: `pop`, `http_status`, `cdn`, `cache_status_raw`, `other_cdns[].raw`, `age`, `cache_control`, `vary`, `set_cookie` (bool), `indexability`, `indexability_detail`, `redirects[]` and `final_url`, `initial_state`, `state`, `attempts`, `time_to_hit_ms`, `ttfb_first_ms`, `ttfb_final_ms`.

Header names are fixed text chosen by the Action from `cdn`: cloudflare `cf-cache-status`; cloudfront, fastly and akamai `x-cache`; the Vercel CDN `x-vercel-cache`; anything else `cache-status`.

## Gaps (documented, not invented)

The CLI keeps only the first and the last request (`Outcome.First`, `Outcome.Last`); the report has no list of the requests in between and no per-request status. It has no `Location` value (only `redirects[].url` and `status`, plus `final_url`), no `X-Robots-Tag` unless the page is `noindex`, and no `Set-Cookie` value. A newer CLI that reports more needs a new pin (the Action only downloads pinned versions) and a change here.

## Privacy and redaction

- Nothing new leaves the runner. The receipt step is unchanged; `ReceiptIsUnchangedByEvidence` in `test/test_receipt.py` compares its payload with goldens made from the receipt step before the evidence section, asserts that it has only the contract fields and no header value, and that the step script reads none of the evidence fields.
- Evidence is built from an allowlist of report fields, so a field the CLI does not define (a `headers` map, an `authorization` key) can never be printed.
- A header whose name matches `cookie|auth|token|key|secret|passw|session|credential|bearer|jwt|sid` is dropped; a value that has `token|key|secret|password|auth*|session*|sid|jwt|cookie` followed by `=` or `:` becomes `name=[redacted]`, and `bearer <value>` becomes `bearer [redacted]`. The same scrub is applied to the Cause column and to redirect targets.

## Compatibility

- jq 1.7.1 (`/usr/bin/jq` on macOS): no 1.8-only builtins. Non-ASCII is written as `\u2192`, so `action.yml` stays ASCII.
- The verdict, the title, the conclusion, the annotations and the marker for the next run are unchanged. The goldens made from v1.0.1 still hold once the new section is removed (`without_evidence` in the tests).

## Tests

`EvidenceInTheCheck` (`test/test_action.py`; fixtures `evidence-report.json`, `evidence-prev.json`, `evidence-hostile-report.json`), `ReceiptIsUnchangedByEvidence` (`test/test_receipt.py`), the fixture hash of `Build the verdict`, and the goldens compared through `without_evidence`.
