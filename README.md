# sitewarm

After a Production deploy, this action runs the [sitewarm](https://github.com/sitewarm/sitewarm) CLI on the GitHub Actions runner over the pages you choose and posts a GitHub Check named `sitewarm`: which pages the CDN serves from cache, which answer with an error or `noindex`, why, and what changed since your previous Production deploy.

It is measured from the GitHub Actions runner, from one CDN point of presence (the Check prints it). It does not say anything about other regions.

## Use it

Create `.github/workflows/sitewarm.yml` in the repository that deploys your site:

```yaml
name: sitewarm
on:
  deployment_status:

permissions:
  contents: read
  checks: write
  deployments: read

jobs:
  receipt:
    if: github.event.deployment_status.state == 'success'
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4 # pin to a commit SHA
      - uses: sitewarm/action@v1
        with:
          site-url: https://www.example.com
          urls-file: .github/sitewarm-urls.csv
```

`.github/sitewarm-urls.csv` lists your most important pages, most important first (20 to 50 is a good size):

```csv
path
/
/about
/blog
/products/best-seller
```

Vercel and Cloudflare create `deployment_status` events for every deploy. The action runs only when the state is `success` and the environment is `production` (case does not matter). Workflows for `deployment_status` run from your default branch, so merge the file there first. If your host does not create deployments, run the action as a step after your own deploy job instead.

## Inputs

| Input | Default | What it does |
|---|---|---|
| `mode` | `local` | `local` (this page) or `hosted` (see "Hosted mode"). Never inferred from `api-key`. |
| `site-url` | required in local mode | Origin of the site, for example `https://www.example.com`. |
| `urls-file` | empty | CSV in your repo with a `path` or `url` column. If empty, the first URLs of the sitemap are used, which are not necessarily your most important pages. |
| `sitemap-url` | `site-url` + `/sitemap.xml` | Used when `urls-file` is empty. |
| `top` | `30` | How many URLs to check, 1 to 50. |
| `environment` | `production` | Deployment environment that triggers the check. |
| `fail-on` | empty (local uses `5xx,noindex,client-error`) | What turns the Check red. Unset, only real breakage is red: a 5xx or unreachable page, a page that answers with a 4xx (such as a 404 in your sitemap), or a `noindex` page. Cache problems and redirect errors are not red. Add `regression` (a page that was a HIT is not now), `miss` or `incomplete` for a stricter Check; an explicit value is honored as written. |
| `version` | `1.1.1` | sitewarm CLI release, without the leading `v`. Only versions pinned in the action together with their SHA-256 are accepted (today: `1.0.2`, `1.1.1`). Anything that is not a semantic version fails, and a valid version that is not pinned fails with the list of pinned ones; neither makes any request. Empty means the default. A new CLI version arrives with a new release of the action. The download is verified against the pinned SHA-256 before it runs. |
| `site-token` | empty | Optional, local mode only. A sitewarm site token (`swr_...`) from your site page. Store it as a secret. See [Deploy history](#deploy-history-optional). Setting it in hosted mode fails the step. |
| `receipt-endpoint` | `https://sitewarm.dev/api/ingest/deploy-receipts` | Where the receipt goes when `site-token` is set. Must be `https`. |
| `receipt-fail-on` | `never` | Local mode, needs `site-token`. `never`: a receipt that cannot be sent never fails the step. `regression`: fail the step when sitewarm reports new regressions since the previous receipt, or when the receipt could not be saved. `not-warm`: also fail when a checked page is not served from cache. The Check is always published first. See [Failure policy](#failure-policy). |
| `github-token` | the workflow token | Needs `checks: write`, `deployments: read` and `contents: read`. |

Output: `conclusion` (`success`, `neutral` or `failure`). `run-id`, `hit-ratio` and `report-url` are empty in local mode.

### The CLI download (local mode)

Local mode runs the open-source [sitewarm CLI](https://github.com/sitewarm/sitewarm) on the runner. The step "Download and verify the sitewarm CLI" does this, and nothing else is fetched at that point:

- **What:** one archive, `sitewarm_<version>_linux_<amd64|arm64>.tar.gz`, from the GitHub release `v<version>` of `sitewarm/sitewarm` (`https://github.com/sitewarm/sitewarm/releases/download/v<version>/...`). The default is `1.1.1`; `1.0.2` is also pinned.
- **How it is verified:** the SHA-256 of each archive is written in `action.yml` (the pin table), so it is fixed by the release of the action you use, not read from the download site. The archive is checked with `sha256sum -c` before anything is extracted or run; a mismatch fails the step. The release's own `checksums.txt` is never used, because a file served next to the archive proves integrity but not authenticity.
- **Which versions:** only versions in the pin table. Any other version, including a newer one, fails before any request is made. A new CLI version arrives with a new release of the action. Pin the action by commit SHA to freeze the CLI too.
- **Platform:** Linux runners, `x64` or `arm64`.
- **Not sent anywhere:** the download is a plain GET of a public release asset; it carries no token and no data about your repository.

## Hosted mode

`mode: hosted` starts a run in the sitewarm service for a site you have verified there, waits for it and fails the step by its verdict. It needs `node` 20 or later on the runner and no `GITHUB_TOKEN` permission.

```yaml
      - uses: sitewarm/action@v1
        with:
          mode: hosted
          api-url: https://sitewarm.dev/api/v1
          api-key: ${{ secrets.SITEWARM_API_KEY }}
          site: www.example.com
```

Hosted inputs: `api-key`, `api-url` (https), `site` or `sitemap-url`, `wait` (default `true`), `timeout` (default `15m`) and `fail-on` (cache states and `noindex`, or `none`; unset, the service default applies). They must be empty in local mode, and `site-url` and `urls-file` must be empty in hosted mode: a mismatch fails the step before any request. `top`, `environment`, `version` and `github-token` have defaults, so they are ignored in hosted mode rather than rejected. `conclusion` is empty when the inputs are rejected (no run happened); the step itself fails. An empty `api-key` fails too, and never turns into a local run; this is what happens on pull requests from forks, where secrets are empty. Use one key per repository with only the scopes `sites:read`, `warm-runs:read` and `warm-runs:write` (plus `cache-reports:read` for `report-url`).

### First run in hosted mode

Before the first workflow run, three things must exist in the sitewarm service; the action creates none of them:

1. **A verified site** for the host you want to warm. A run on an unverified site fails once with the service's message and a pointer to verify it; the action never retries and has no "run anyway" input.
2. **A registered sitemap** on that site. With one sitemap, `site` is enough; with several, set `sitemap-url` to the one you want (it must match a registered sitemap). With none, the step fails and tells you to register one.
3. **An API key** with only `sites:read`, `warm-runs:read` and `warm-runs:write` (add `cache-reports:read` if you want `report-url`). Store it as the repository secret `SITEWARM_API_KEY`, one key per repository, and pass it as `api-key`. The action masks it before doing anything else and never prints it; do not echo it or put it in a URL.

Then add the step after your deploy (see "Use it" for the triggers). Minimal workflow:

```yaml
name: warm after deploy
on:
  workflow_dispatch:
jobs:
  warm:
    runs-on: ubuntu-latest
    permissions: {}
    steps:
      - uses: sitewarm/action@v1
        with:
          mode: hosted
          api-url: https://sitewarm.dev/api/v1
          api-key: ${{ secrets.SITEWARM_API_KEY }}
          site: www.example.com
```

`permissions: {}` is enough: hosted mode needs no `GITHUB_TOKEN` scope. The first run is the baseline for your own comparisons; the step fails by the service's verdict (`fail-on`, or the service default when unset) and, with `wait: true`, prints the run id, hit ratio and a job summary.

### In CI

- **Fork pull requests** get no secrets, so `api-key` is empty and the step fails by design instead of running something else. Run the step on `push`, `deployment_status` or `workflow_dispatch`, not on `pull_request`. Never combine `pull_request_target` with a checkout of code from the fork and this key.
- **Pin the action** by commit SHA in workflows where a moved tag would matter, and let Dependabot update it.
- **Timeouts:** `timeout` (default `15m`) bounds the wait, not the run. If it is reached, the step fails and the run keeps going on the service; it is not canceled.
- **Re-runs** of the same attempt replay the first trigger (one idempotency key per repository, run, attempt and job), so "Re-run jobs" does not start a second run.
- **Failures you may see**, and what to do: `401` check the key; `403` the key lacks one of the scopes above; `409 site-not-verified` verify the site, then re-run; "does not support sitemaps listing yet" the host behind `api-url` is older than the action, check `api-url` or wait for the host to be updated; `report-url` empty with a warning means the host has no report route or the key lacks `cache-reports:read`, and the verdict is unaffected.
- **A host that is not ready** for hosted mode fails the step with one of the messages above and changes nothing on your site.

## What the Check says

- **Green:** every checked page is served from cache and nothing got worse.
- **Neutral (warning):** nothing is broken, but some pages are not served from cache (a MISS, a bypass, a bot challenge, or a page that was a HIT in the previous deploy and is not now) or nothing could be verified. The step prints a `warning` annotation and the job summary says which pages and why, with the likely cause and a fix when the response headers show one. This is a warning on purpose: the Check is measured from one runner at one point of presence, so a cold cache there is not proof that the deploy broke anything.
- **Red:** real breakage: a page that answers with a 5xx or cannot be reached, a page that answers with a 4xx (a 404 for a URL in your sitemap is a broken page, as in the sitewarm engine), or a page that is `noindex`.

To make cache problems red too, set `fail-on: 5xx,noindex,client-error,regression` (a page that was a HIT and is not now) or add `miss`. A `fail-on` you set yourself is always honored as written, so `fail-on: 5xx,noindex` makes a 4xx page a warning again.

The first run is the baseline and compares nothing. The comparison uses the state after the CLI's warm-up retries, so a purge during the deploy does not turn every page red.

## Evidence in the Check

Before you believe a red or a warning, the Check summary and the job summary show what the runner saw for the URLs behind it: red ones first, then warnings, at most 10 (the rest are counted). Pages the run never requested (`robots.txt`, an incomplete run) have nothing to show and are not listed.

For each URL, under "Evidence from the runner":

- the PoP the runner reached, the HTTP status and the CDN;
- the cache headers as the runner saw them: the CDN's cache status under its own header name (`cf-cache-status`, `x-cache`, `x-vercel-cache`), `age`, `cache-control`, `vary`, and `x-robots-tag` when it is what makes the page `noindex`; a `Set-Cookie` header is reported only as present;
- the redirect chain, when there is one;
- the request sequence the CLI recorded: first state, last state and the number of requests, for example `MISS` -> `HIT` over 2 requests (HIT on request 2 of 2), or `ERROR` on the first and on the last of 4 requests. A page that was not a HIT on the first request and was a HIT after the CLI repeated it is listed separately, so a one-off MISS is easy to tell from a MISS that stays;
- the state of the same URL in the previous Production deploy, when there is a previous receipt.

Privacy: this is shown only in the Check and the job summary, in your repository. Nothing new is sent to sitewarm: the receipt payload is exactly what "What is sent" lists, and a test compares it with the payload from before the evidence section. A header whose name suggests a credential (`set-cookie`, `authorization`, anything with token, key, secret, password or session in its name) is never printed, and a value that looks like a token, key, secret, password or bearer credential is replaced with `[redacted]`.

What it cannot show, because the pinned CLI (1.0.2 and 1.1.1) does not report it: the status and headers of the requests between the first and the last, the `Location` value of a redirect (the chain is shown), and `X-Robots-Tag` unless it makes the page `noindex`. These are shown as absent and never guessed. It is still one runner at one PoP: the evidence tells you what that runner saw, not what other PoPs serve. See `docs/specs/evidence-in-the-check.md`.

## Deploy history (optional)

Set `site-token` to also send the result of each deploy to sitewarm. sitewarm keeps the history, compares the deploy with the previous one, and the action shows the answer in the Check and in the job summary. Give the job `checks: write`:

```yaml
permissions:
  contents: read
  checks: write
  deployments: read

jobs:
  receipt:
    runs-on: ubuntu-latest
    steps:
      - uses: sitewarm/action@v1
        with:
          site-url: https://www.example.com
          site-token: ${{ secrets.SITEWARM_SITE_TOKEN }}
```

The token is a site token (`swr_...`) from your site page. Store it as a secret. The action masks it in the logs, never prints it, keeps it off command lines, and sends it only to `receipt-endpoint` over HTTPS. Redirects are not followed.

What is sent: the repository name, commit SHA and ref, the run id, the environment, the CLI version, the runner's PoP, and for each checked URL and profile its URL, HTTP status, cache state, indexability, canonical URL, TTFB and whether it was warmed. No header values, cookies or page bodies are sent (the header evidence in the Check stays on the runner, see [Evidence in the Check](#evidence-in-the-check)).

What you get back, under "Deploy history" in the Check and the job summary:

- how many pages sitewarm measured and how many of them are served from cache (the warm share);
- how many regressions are new since the previous receipt, how many pages recovered, and how many flip between HIT and not HIT;
- a table of the worst pages (at most 10): pages that now return an error, became `noindex`, are no longer a HIT, or changed canonical;
- the site name. The answer has no link to a page for this deploy yet, so the action shows none.

Everything that comes from the answer is escaped and put in code spans before it is written to the Check, so a URL in it is never turned into a link. The first receipt of a site is the baseline and compares nothing. An answer larger than 256 KiB is ignored. Failed sends are retried at most twice, and the waits never go past 60 seconds in total, whatever the server asks for.

### Without `checks: write`

The Check is created with the workflow token. If the token cannot write checks (this applies with or without `site-token`), the action prints a warning, writes the same result to the job summary, and adds a line saying how to fix it: give the job `permissions: checks: write` (with `contents: read` and `deployments: read`), or pass a `github-token` that has them. The deploy and the step are not affected.

### Failure policy

By default, deploy history never changes your deploy. A wrong token, a refused receipt (HTTP 401, 413, 429), a server error (5xx), a network error or a timeout only add a warning and a note to the summary, and the Check is published as usual.

To make a bad result fail the step on purpose, set `receipt-fail-on`:

| Value | The step fails when |
|---|---|
| `never` (default) | never |
| `regression` | sitewarm reports new regressions since the previous receipt, or the receipt could not be saved, so the result is unknown |
| `not-warm` | the same, or any checked page is not served from cache |

The step fails only after the Check is published, so the Check and the summary are always there. `receipt-fail-on` needs `site-token` and local mode. Any other value fails the step before anything runs. The `fail-on` input is different: it decides what turns the Check red and never fails the step. `receipt-fail-on: regression` is a strict opt-in: sitewarm counts a page that stopped being a HIT as a regression, so it can fail the step on a cache change alone. Leave it at `never` if you only want real breakage to be red.

## Limits

- Linux runners only.
- One vantage point: the runner. A HIT here says nothing about other points of presence.
- Canonical URLs are not measured yet.
- The previous deploy is found through your repository's deployments and the Checks of that commit; if they are missing (a new repository, an old Check removed), the run is a baseline again.
- Runner IP addresses are shared. A bot protection rule can answer them with a challenge; the Check shows that as `challenged`.

## Good behavior

The CLI sends an honest `User-Agent` that names `sitewarm`, never presents itself as a search engine crawler, and respects `robots.txt` for sitemap URLs. Only check sites you own or are allowed to test.

## License

Apache-2.0.
