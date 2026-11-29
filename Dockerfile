# syntax=docker/dockerfile:1

# Both images are pinned by digest, so a rebuild uses exactly these bytes.
# Dependabot proposes new digests as pull requests.
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.15.1-slim-trixie@sha256:533b0b2f9b5d46fd097091cf826f27902f1d6c3bca714b6dc74551356aa97a51 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first: this layer stays cached while only the code changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.15.1-slim-trixie@sha256:533b0b2f9b5d46fd097091cf826f27902f1d6c3bca714b6dc74551356aa97a51
# Hugging Face Spaces run the container as user 1000.
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /app/.venv /app/.venv
# Bytecode is compiled at build time, so nothing is written at runtime and a read-only
# root filesystem works. The Space sits behind one proxy that appends to X-Forwarded-For.
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RESULTS_API_TRUSTED_PROXY_HOPS=1
USER 1000
EXPOSE 7860
# Docker's default interval and retries. /healthz answers in milliseconds, so 3 s is a hung
# process; the start takes about 2 s, so a failure in the first 10 s does not count.
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7860/healthz', timeout=2)"]
CMD ["python", "-m", "results_api"]
