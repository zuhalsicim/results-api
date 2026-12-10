---
title: results-api
colorFrom: gray
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
license: apache-2.0
short_description: Read-only API over my results, every number traced
---

# results-api

[![ci](https://github.com/zuhalsicim/results-api/actions/workflows/ci.yml/badge.svg)](https://github.com/zuhalsicim/results-api/actions/workflows/ci.yml)

A small read-only API over the results of my public projects. My site reads its numbers from here, and every number can be followed back to the file it came from.

- `/v1/projects` gives one headline result per project. Each number is computed from a committed result file at a pinned commit, and the build fails if it cannot be traced.
- `/v1/sql-under-compression/...` serves the per-question results of [sql-under-compression](https://github.com/zuhalsicim/sql-under-compression) from a SHA-256-checked snapshot of its [Hugging Face dataset](https://huggingface.co/datasets/ZuhalSicim/sql-under-compression), and recomputes on request whether a smaller test run would have seen the 4-bit loss.

Live at `https://zuhalsicim-results-api.hf.space`, docs at [`/docs`](https://zuhalsicim-results-api.hf.space/docs).

```console
$ curl -s 'https://zuhalsicim-results-api.hf.space/v1/sql-under-compression/power?n=200&seed=42'
```

The reasons behind each choice are in [DECISIONS.md](DECISIONS.md).

## Endpoints

| Endpoint | What it returns |
|---|---|
| `GET /v1/projects` | Headline, number, unit and proof URL of each project, with every figure's inputs: file, JSON pointer, raw value, file SHA-256 and a link to the file at the pinned commit. |
| `GET /v1/sql-under-compression/summary` | Correct answers per precision, lost and gained questions against f16, and the exact sign test p-value. |
| `GET /v1/sql-under-compression/questions` | Answers one by one, paginated. `precision` (`f16`, `q8_0`, `q5_k_m`, `q4_k_m`), `outcome` (`correct`, `wrong`, `lost`, `gained`; the last two compare with f16), `limit` (1 to 100, default 20), `cursor` (the `next_cursor` of the previous page). |
| `GET /v1/sql-under-compression/power` | For `n` questions (1 to 1034) drawn with `seed` (default 42): the lost/gained split of that one sample, its sign test, and the exact probability that `n` questions drawn without replacement detect the 4-bit loss. |
| `GET /healthz` | `{"status": "ok"}` for probes. Not rate limited. |
| `GET /metrics` | Prometheus metrics. |
| `GET /docs`, `GET /openapi.json` | Swagger UI and the OpenAPI 3.1 document. |

Errors are [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details with `Content-Type: application/problem+json`. A validation error lists each bad parameter:

```json
{"type": "about:blank", "title": "Unprocessable Entity", "status": 422,
 "detail": "Invalid request parameters.",
 "errors": [{"parameter": "limit", "detail": "Input should be less than or equal to 100"}]}
```

Unknown query parameters are errors too, so a misspelt `precison=f16` is not silently ignored.

### The power endpoint

On all 1,034 questions, q4_k_m lost 59 questions that f16 answered correctly and gained 26 (sign test p = 0.00045). My first run used 200 questions and did not see the loss. `/power` answers how likely that was: it adds up the exact multivariate hypergeometric probability of every lost/gained split that `n` different questions of the 1,034 can show and that the sign test flags at alpha = 0.05 with more lost than gained. For `n = 200` the answer is 0.246, so a 200-question run had about one chance in four to see the loss.

The [dataset card](https://huggingface.co/datasets/ZuhalSicim/sql-under-compression) and [my article](https://huggingface.co/blog/ZuhalSicim/4-bit-loss-200-questions-could-not-see) say 27 % for 200 questions. Same data, same test, one difference: they draw with replacement (a bootstrap of 20,000 runs), which models a new 200-question benchmark whose questions behave like the measured ones. Summed exactly, with replacement gives 0.269, and a test checks that. Without replacement no question can come twice, so the split varies less; at 200 questions the expected split (11.4 lost, 5.0 gained) is below what the test flags, so less variation means fewer samples cross the line. At `n = 1034` the two differ most: without replacement the sample is the whole set, so 1.0, while the bootstrap's 94 % is the chance for a fresh 1,034-question run. The response says which one it computes: `"sampling": "without_replacement"`.

It draws its one sample with the same rule as the benchmark, `random.Random(seed).sample(range(1034), n)`, so `n=200&seed=42` picks the same 200 questions as that first run (CI checks this against the run's result file). It scores them with the answers of the full run, whose q4_k_m answers differ slightly from the first run's because they depended on question order, as the benchmark README explains.

The work per request is bounded whatever `n` is: at most 60 x 27 terms. On my laptop the slowest `n` (535) takes 32 ms the first time; results are cached per `n`, and a repeated request takes about 2 ms end to end.

## Where the numbers come from

**Projects.** [`sources/projects.toml`](sources/projects.toml) says for each figure which values it is computed from (`path#/json/pointer` in the project repository), how (`+ - * /` only), to how many decimals, and which value I published. [`scripts/build_data.py`](scripts/build_data.py) reads every input with `git show <commit>:<path>`, so uncommitted changes never count, and writes [`projects.json`](src/results_api/data/projects.json). It stops when a file or key is missing, a value is not a number, a result differs from the published value, an input is unused, or a headline contains a number typed in by hand instead of a `{figure}` placeholder.

```console
$ uv run python scripts/build_data.py --repos-dir ~/repos            # rebuild
$ uv run python scripts/build_data.py --repos-dir DIR --fetch --check  # what CI runs
```

In CI the `trace` job clones the eleven repositories from GitHub (blobless, so only the files read are downloaded) and fails if the rebuilt file differs from the committed one. Battery fade, resumable eval and release-gate are not listed: their headline numbers are computed at runtime or only written in a README, not stored in a result file.

**SQL results.** [`scripts/fetch_snapshot.py`](scripts/fetch_snapshot.py) downloads the dataset at revision `3f4a85f` over HTTPS and records each file's SHA-256 in `snapshot.json`. At startup the API checks the digests, checks that every question has one answer per precision, recomputes the counts from the per-question rows and compares them with the published `summary.csv`. Any mismatch stops the start.

## Architecture

```text
request
  -> SecurityHeadersMiddleware   security headers, CSP, Cache-Control on every response
  -> ObservabilityMiddleware     request id, JSON access log, Prometheus metrics, last-resort 500
  -> CORSMiddleware              https://zuhalsicimkaradavut.com (+ localhost when enabled)
  -> RateLimitMiddleware         token bucket per client address, 429 with Retry-After
  -> RequestLimitsMiddleware     no request bodies (413), query string <= 512 bytes (414)
  -> FastAPI routes              validated query models -> in-memory data -> Pydantic responses
```

All data is loaded once at startup (about 0.05 s) and read only afterwards; there is no database and nothing is written. The middlewares are plain ASGI classes, which see the response start message directly and avoid the limitations Starlette documents for `BaseHTTPMiddleware`.

| File | Role |
|---|---|
| `src/results_api/main.py` | App factory: loads data, wires routes and middleware. |
| `src/results_api/api.py` | The `/v1` routes and their query models. |
| `src/results_api/models.py` | Every response body as a Pydantic model. |
| `src/results_api/snapshot.py` | Loads and checks the dataset snapshot, pagination. |
| `src/results_api/power.py` | Sign test, exact detection probability, the seeded sample. |
| `src/results_api/problems.py` | RFC 9457 error bodies and handlers. |
| `src/results_api/security.py` | Security headers and request size limits. |
| `src/results_api/ratelimit.py` | Token bucket and client address. |
| `src/results_api/observability.py` | JSON logs, metrics, unhandled errors. |
| `src/results_api/tracing.py` | Optional OpenTelemetry tracing. |
| `src/results_api/docs.py` | Swagger UI page that works under a strict CSP. |
| `src/results_api/settings.py` | The three environment settings. |

## Security

- **Validation everywhere.** Query parameters are Pydantic models with bounds and `extra="forbid"`. Error bodies repeat the parameter name and the rule, never the rejected input.
- **Bounded work.** Page size at most 100, `n` at most 1034, seed at most 2^32 - 1, query string at most 512 bytes, no request bodies, at most 100 concurrent connections (uvicorn answers 503 above that), request headers limited to 16 KiB by uvicorn's h11 parser.
- **Rate limit.** 60 requests at once per client, refilled at one per second. The client is the connecting address, or with `RESULTS_API_TRUSTED_PROXY_HOPS=n` the `n`-th entry from the right of `X-Forwarded-For`, which is the one my own proxy wrote; entries further left come from the client and are ignored. IPv6 clients count per /64. At most 10,000 clients are tracked (about 4 MB), longest idle first out. The limit is per process.
- **CORS.** Only `https://zuhalsicimkaradavut.com` may read responses from a browser, plus `http://localhost` and `http://127.0.0.1` on any port when `RESULTS_API_CORS_ALLOW_LOCALHOST=true`. GET only, no credentials. `Retry-After` and `X-Request-ID` are exposed so the site can read them. On the Space, Hugging Face's proxy answers CORS itself: it returns whatever `Origin` it is sent as `Access-Control-Allow-Origin` and adds `Access-Control-Expose-Headers: *`, so there any page can read the responses. The data is public and read-only and no request carries credentials, so a page learns nothing `curl` would not show; the allowlist holds wherever the app is served directly (the container, the Helm chart).
- **Headers.** `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` on JSON; the docs page gets its own policy that allows only its two pinned CDN files (with subresource integrity) and one same-origin script, no `'unsafe-inline'`. Also `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, a `Permissions-Policy` that denies camera, microphone and geolocation, and `Strict-Transport-Security: max-age=63072000; includeSubDomains`. No `Server` header.
- **Logs.** One JSON line per request with method, route template, status, duration and request id. No client address, query string or user agent. Addresses exist only as keys in the rate limiter's memory.
- **No secrets.** The API needs none, and the image contains none.
- **Container.** Base images pinned by digest, runs as user 1000, works with a read-only root filesystem and all capabilities dropped (CI runs it that way).

## Observability

`/metrics` exposes `http_requests_total{method,route,status}`, `http_request_duration_seconds{method,route}` (histogram) and `rate_limit_rejections_total`. Labels use the route template, and unknown paths and methods share one label value, so random requests cannot create new time series. The metrics contain counts and timings only.

Tracing with OpenTelemetry is off by default. `RESULTS_API_TRACING=console` prints a span per request to stdout (probes and scrapes excluded), which is how `docker-compose.yml` runs it.

## Run it

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```console
$ uv sync
$ uv run uvicorn --factory results_api.main:create_app --reload        # http://127.0.0.1:8000/docs
$ uv run python -m results_api                                         # as in the container, port 7860
$ docker compose up --build                                            # API on 7860, Prometheus on 9090
```

Checks, as CI runs them:

```console
$ uv run ruff check && uv run ruff format --check
$ uv run mypy
$ uv run vulture
$ uv run pytest                      # coverage of results_api and build_data must stay >= 90 %
$ uv export --frozen --format requirements-txt --no-emit-project -o requirements.txt
$ uv run pip-audit --strict --disable-pip --require-hashes -r requirements.txt
```

Two tests need clones of the source repositories and are skipped without them: `RESULTS_API_SOURCES=~/repos uv run pytest`.

| Setting | Default | Meaning |
|---|---|---|
| `RESULTS_API_TRUSTED_PROXY_HOPS` | `0` (`1` in the image) | Proxies in front that append to `X-Forwarded-For`. |
| `RESULTS_API_CORS_ALLOW_LOCALHOST` | `false` | Also allow localhost origins, for the site's dev server. |
| `RESULTS_API_TRACING` | `off` | `console` prints OpenTelemetry spans. |

## Deploy

**Hugging Face Space.** This README's front matter makes the repository a Docker Space on port 7860. Create the Space `ZuhalSicim/results-api` with the Docker SDK, then push:

```console
$ git remote add space https://huggingface.co/spaces/ZuhalSicim/results-api
$ git push space main
```

The Space builds the `Dockerfile`; no secrets or variables are needed. The image sets `RESULTS_API_TRUSTED_PROXY_HOPS=1`, which assumes the Space's proxy appends the client address to `X-Forwarded-For`. Hugging Face does not document its proxy chain, so after the first deploy I check it from outside:

```console
$ API=https://zuhalsicim-results-api.hf.space/v1/projects
$ for i in $(seq 100); do curl -s -o /dev/null -w '%{http_code}\n' $API; done | sort | uniq -c   # some 429
$ curl -s -o /dev/null -w '%{http_code}\n' -H 'X-Forwarded-For: 203.0.113.1' $API              # still 429
```

The second command must stay at 429: a header the client writes cannot choose a fresh bucket. Opening the URL from another network, a phone for example, must give 200 at the same time: clients do not share one bucket. If the phone gets 429, the proxy adds more than one entry and `RESULTS_API_TRUSTED_PROXY_HOPS` goes up by one as a Space variable; if the second command gets 200, the proxy does not append, and the variable goes to 0: one bucket for everyone behind the proxy, but none a client can pick.

Checked on 29 Nov 2026, from one machine and without a phone. Sent one after another, 100 requests barely outran the refill, so I sent 700 with 8 in parallel: 61 got 200 (the burst of 60 and one refill), and 20 requests with a forged `X-Forwarded-For` sent during the flood all got 429. Then I set the variable to 2 for a few minutes and repeated it: now all 20 forged requests got 200, because the value the client wrote sat exactly second from the right. So the proxy appends exactly one entry, the address it saw, and with the default of 1 that entry is the key: every client has its own bucket, and nothing the client writes counts. The variable is deleted again.

**Kubernetes.** The Helm chart in [`deploy/helm/results-api`](deploy/helm/results-api) runs the image as a non-root user with a read-only root filesystem and no capabilities, probes `/healthz`, sets resource requests and limits, and adds a NetworkPolicy that allows traffic in on the API port and nothing out. An HPA is available and off by default, because the rate limit is per pod.

```console
$ helm install results-api deploy/helm/results-api --set image.repository=REGISTRY/results-api --set image.tag=1.0.0
```

CI builds the image, runs it read-only and smoke-tests it ([`scripts/smoke_test.py`](scripts/smoke_test.py)), lints and schema-checks the chart (`helm lint --strict`, `kubeconform -strict`), installs it into a `kind` cluster and runs the same smoke test against the release.

## License

Code: Apache-2.0. The bundled dataset snapshot derives from Spider (Yu et al., 2018) and keeps its license, CC BY-SA 4.0.
