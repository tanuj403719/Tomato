# The image of our Python programs: the API, the outbox publisher, the dispatch worker, the
# migrations and the cleanup. All of them share one image, so they always have the same
# version. compose.production.yaml says which program a container runs.
#
# There are two stages. The first one has the tools to install packages. The second one takes
# only the result, so the finished image is smaller and offers an intruder fewer tools.

FROM python:3.12.16-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.10.12 /uv /usr/local/bin/uv
WORKDIR /srv/tomato
# Use the Python of this image, and translate the packages in advance: programs start faster.
ENV UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
# Only these two files decide which packages are needed. While they do not change, Docker
# reuses the result, and a new release is built within seconds.
COPY pyproject.toml uv.lock ./
# --locked: exactly the versions we have tested. --no-dev: without the test tools.
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.12.16-slim
WORKDIR /srv/tomato
COPY --from=builder /srv/tomato/.venv .venv
COPY alembic.ini ./
COPY migrations migrations
COPY app app
# Print every line at once, otherwise the last lines before a crash would be lost.
ENV PATH=/srv/tomato/.venv/bin:$PATH PYTHONUNBUFFERED=1
RUN python -m compileall -q app migrations
# A user without rights, who does not own the program files. Someone who takes over the program
# could not change it.
USER 10001:10001

# The API. Nothing here is secret: all passwords arrive when a container starts.
#
# --no-proxy-headers: only our own TRUSTED_PROXIES decides whose X-Forwarded-For counts.
# --timeout-keep-alive: longer than the 60 seconds after which Nginx closes an unused
#   connection. Otherwise a request could arrive in the moment in which we close it.
# --timeout-graceful-shutdown: running requests may finish. Live connections end at once.
# --no-access-log: Nginx writes one line for each request already.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-proxy-headers", "--no-server-header", "--no-access-log", \
     "--timeout-keep-alive", "75", "--timeout-graceful-shutdown", "10"]
