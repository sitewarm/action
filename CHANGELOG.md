# Changelog

## 1.3.0 (2026-12-29)

- The default sitewarm CLI is now 1.1.1 (was 1.0.2). Both are pinned with their SHA-256 for `linux/amd64` and `linux/arm64`; the archive is verified before it is extracted, and any other version still fails before any request. Set `version: 1.0.2` to keep the previous CLI. The README now says exactly what is downloaded, from where and how it is verified ("The CLI download").
- Nothing else changes for you. The Check, the verdict, `fail-on` (the action always passes the CLI an explicit empty `--fail-on` and decides the verdict itself, so the CLI 1.1.1 change of its own default has no effect here) and the receipt keys are as in 1.2.0. The receipt carries `canonical` and `warmed` when the CLI reports them, which 1.1.1 does; both were already in the documented payload. Cookie names (`set_cookie_names`, new in the CLI report) are neither shown nor sent.
- The unit tests now run on every pull request and on `main` (CI only; nothing in the action changes).

## 1.2.0 (2026-12-27)

- The Check is red only for real breakage by default (`fail-on: 5xx,noindex,client-error`); cache problems and an incomplete run are a warning. See `docs/specs/red-only-breakage.md`.
- Evidence in the Check (local mode): the Check summary and the job summary show, for the URLs that drive the verdict (red first, then warnings, at most 10), the PoP, the status, the cache headers as the runner saw them (the CDN cache status, `age`, `cache-control`, `vary`, `x-robots-tag` when it is the noindex cause), the redirect chain and the request sequence the CLI recorded, so a one-off MISS is distinct from a MISS that stays. See the README and `docs/specs/evidence-in-the-check.md`.
- Nothing new is sent to sitewarm: the receipt payload is unchanged (tested against a golden made before the evidence section). `Set-Cookie` appears only as present; credential-looking headers are never printed and credential-looking values are redacted.
- Gap: the CLI records only the first and the last request, so the requests in between, `Location` values and `X-Robots-Tag` (unless it makes a page `noindex`) are not shown. This holds for CLI 1.0.2 and 1.1.1.

## 1.1.1 (action; unrelated to CLI 1.1.1)

- `action.yml` loads in strict YAML parsers; the jq verdict title compiles on jq 1.7.
