# Spec: the Check is red only for real breakage

Owner decision 2026-12-24. Reason: the synthetic ICP panel's first objection is false reds from cache measured from a single vantage point.

## Current behavior (v1.1.0, `df9d9a9`)

- Local mode: `fail-on` unset means `5xx,noindex,regression`. `regression` counts a page that was a HIT in the previous Production receipt and is not now ("HIT to miss"), so a cache change alone turned the Check red (`conclusion: failure`).
- A plain MISS (no previous receipt, or already a MISS) was already neutral.
- `receipt-fail-on` defaults to `never`. Only an explicit `regression` or `not-warm` fails the step, after the Check is published.
- Hosted mode sends no `fail-on` when unset, so the service default applies (outside this repo).
- No `::warning` annotation for cache problems; only the Check text.

## Design

1. New local default `fail-on` = `5xx,noindex,client-error`. Red only for a 5xx or unreachable page (state `error`), a page that answers with a 4xx (state `client-error`), or a page that is `noindex`. Owner decision 2026-12-24: a sitemap page returning 404 stays red, matching the engine (sitemap_warmup `feat/red-only-breakage`, default `client-error,error,incomplete,noindex`). Cache stays a warning and `redirect-error` stays out of the default. `incomplete` (run cut short) is red in the engine but a warning here (owner decision 2026-12-24, see Incomplete runs). These already cover the "became an error" and "became noindex" regressions, so nothing real is lost.
2. Cache problems (MISS, bypass, HIT to not-HIT) give `neutral`, plus:
   - one `::warning title=sitewarm::` annotation (a HIT-to-not-HIT count, else a not-served-from-cache count);
   - the job summary and Check text: heading "Warning, not a failure: N pages are no longer served from cache", each such regression marked "(warning)", and a footer that says why and how to be strict.
3. Backward compatibility: any `fail-on` the user sets is honored exactly. `fail-on: 5xx,noindex,regression` restores the strict v1.1.0 behavior (byte-identical text, tested against the v1.0.1 golden); it does not include `client-error`, as before. The footer names the 4xx case only when `client-error` is in the list. `miss` still makes a MISS red.
4. `receipt-fail-on` is unchanged (opt-in); the README says `regression` is strict because sitewarm counts cache regressions.
5. Out of scope here: hosted-mode service default; the sitewarm SaaS verdict and alert (see `changes/red-only-breakage/intent.md` in sitemap_saas).

## Release

Changing the default is a behavior change: release as v1.2.0 and move `v1` (v1.1.1 is the YAML hotfix alone). Anyone who relied on the old red-on-cache default must set `fail-on: 5xx,noindex,client-error,regression`; anyone who wants a 404 to stay a warning must set `fail-on: 5xx,noindex`.

## Incomplete runs

Owner decision 2026-12-24: when a run is `incomplete` (it ended before every URL was checked), the Check is a warning, not a failure. Only real red-only breakage fails.

- Default (`fail-on` unset) and any explicit list without `incomplete`: a page the CLI reports as `incomplete` never turns the Check red. The conclusion is `neutral`, even when every checked page is a HIT (a partial run is never `success`).
- The summary heading is "Warning, not a failure: the run ended before N URLs were checked", with an "Incomplete run (warning)" note and one `::warning title=sitewarm::` annotation (it takes precedence over the cache annotations). Real breakage (5xx, 4xx, noindex) still fails and wins.
- `fail-on` containing `incomplete` is honored as written: the Check is red and the note says so; no warning annotation.
- The engine default (`client-error,error,incomplete,noindex`) is unchanged and is decided there; this only concerns the local-mode Action.

## Tests

`CacheProblemsAreWarningsByDefault` in `test/test_action.py`; the explicit-value golden, the 404 default (`client-error-*` fixtures) and the fixture hash of the changed step in `test/test_modes.py`; `IncompleteRunIsAWarning` (fixture `incomplete-report.json`) for the incomplete rule.
