# Changelog

## 1.3.0 (Unreleased)

- Evidence in the Check (local mode): the Check summary and the job summary show, for the URLs that drive the verdict (red first, then warnings, at most 10), the PoP, the status, the cache headers as the runner saw them (the CDN cache status, `age`, `cache-control`, `vary`, `x-robots-tag` when it is the noindex cause), the redirect chain and the request sequence the CLI recorded, so a one-off MISS is distinct from a MISS that stays. See the README and `docs/specs/evidence-in-the-check.md`.
- Nothing new is sent to sitewarm: the receipt payload is unchanged (tested against v1.2.0). `Set-Cookie` appears only as present; credential-looking headers are never printed and credential-looking values are redacted.
- Gap: CLI 1.0.2 records only the first and the last request, so the requests in between, `Location` values and `X-Robots-Tag` (unless it makes a page `noindex`) are not shown.
- Verdict, title, annotations and defaults are unchanged from 1.2.0. Stacked on 1.2.0, which is not released yet.

## 1.2.0 (Unreleased)

- The Check is red only for real breakage by default (`fail-on: 5xx,noindex,client-error`); cache problems and an incomplete run are a warning. See `docs/specs/red-only-breakage.md`.

## 1.1.1

- `action.yml` loads in strict YAML parsers; the jq verdict title compiles on jq 1.7.
