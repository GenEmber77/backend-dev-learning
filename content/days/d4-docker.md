---
lesson: 10
day: 4
title: Docker images for Python services
summary: A multi-stage Dockerfile with uv that caches dependencies, runs as a non-root user, starts fast and shuts down cleanly; plus image size, scanning and CPU architecture.
time: 2 h
tools: [Docker, multi-stage builds, uv, BuildKit cache, non-root users, buildx]
project: p4
---

## Why it matters

Everything in this job post ends up in a container: the API, the workers, the migration job. You'll write and review Dockerfiles, debug "works on my machine" problems, and answer questions about image size, layer caching and why a container ignores Ctrl+C. A good Python image is small, rebuilds in seconds when only code changes, contains no compilers or secrets, and runs as a user that isn't root.

## Key concepts

- **Image and container:** an image is a stack of read-only layers; a container is a running instance with a thin writable layer on top.
- **Layer caching:** each instruction makes a layer. If an instruction and everything before it are unchanged, Docker reuses the cached layer. Copy the dependency files and install dependencies *before* copying source code, so code edits don't reinstall everything.
- **Multi-stage builds:** build in one stage (with tools and caches), copy only the result into a clean runtime stage.
- **Base image:** `python:3.13-slim` (Debian) is the usual choice. Alpine uses musl libc, so many wheels don't apply and builds get slow; distroless and hardened images are smaller still but have no shell for debugging.
- **PID 1 and signals:** the process started by `CMD` is PID 1 and receives `SIGTERM` on stop. Use the exec form (`CMD ["uvicorn", ...]`), not the shell form, or the signal goes to a shell that ignores it, and the orchestrator kills the container after its timeout.
- **No secrets in images.** Anything in a layer can be extracted, even if a later layer deletes it. Secrets arrive at runtime as environment variables or files injected by the platform.

## Tutorial: the orderflow image

```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0
WORKDIR /app

# 1. Dependencies only: this layer is reused until pyproject.toml or uv.lock changes
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

# 2. Then the project itself
COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable


FROM python:3.13-slim AS runtime
RUN groupadd --system app && useradd --system --gid app --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=build --chown=app:app /app/.venv /app/.venv
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER app
EXPOSE 8000
CMD ["uvicorn", "orderflow.api:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "20"]
```

Line by line, the decisions that matter:

- `COPY --from=ghcr.io/astral-sh/uv:latest` copies just the uv binary. In a real project pin a uv version tag so builds are repeatable.
- `--mount=type=cache` keeps uv's download cache between builds (BuildKit, the default builder) without putting it in a layer.
- `--no-install-project` installs third-party packages first; `--no-editable` then installs orderflow itself into `.venv` as a normal package, so the runtime stage needs only `.venv`.
- `UV_COMPILE_BYTECODE=1` compiles `.pyc` files at build time, which speeds up container start.
- `PYTHONUNBUFFERED=1` sends logs straight to stdout, so `docker logs` and CloudWatch see them immediately.
- The runtime stage has no uv, no compilers and no source tree, and runs as UID 10001.

`.dockerignore` keeps the build context small and secrets out:

```text
.git
.venv
.env
**/__pycache__
.mypy_cache
.pytest_cache
.ruff_cache
tests
dist
```

Build, run and inspect:

```bash
docker build -t orderflow:dev .
docker run --rm -p 8000:8000 orderflow:dev            # in-memory repo still works without a DB
docker run --rm orderflow:dev id                       # uid=10001(app) gid=...(app)
docker image ls orderflow                              # size
docker history orderflow:dev                           # size per layer
```

Change one line in `src/` and rebuild: only the last `COPY src` and `uv sync` steps run.

### Signals and graceful shutdown

When ECS stops a task, it sends `SIGTERM`, waits (30 seconds by default, `stopTimeout` in the task definition), then sends `SIGKILL`. Uvicorn handles `SIGTERM` by refusing new connections and finishing in-flight requests; `--timeout-graceful-shutdown` caps that wait so it ends before the platform's deadline. Test it:

```bash
docker run --name of -p 8000:8000 orderflow:dev &
docker stop of                     # watch the logs: "Shutting down", "Finished server process"
```

If you ever need a shell script as the entrypoint, end it with `exec "$@"` so the real process replaces the shell and gets the signals.

### Health checks

A Dockerfile `HEALTHCHECK` is used by Docker and Compose, but **ECS ignores it**; there you define the health check in the task definition, and the load balancer has its own target-group health check. Slim images don't include curl, so a Python one-liner is common:

```dockerfile
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
```

### Size, scanning and architecture

| Topic | What to know |
|---|---|
| Size | Slim base plus dependencies is typically 150–300 MB. Most of it is your dependencies; check `docker history` before switching base images. |
| Scanning | Amazon ECR can scan on push; locally use `docker scout cves orderflow:dev` or Trivy. Rebuild regularly so base-image security fixes land. |
| Architecture | Apple Silicon builds `arm64` by default. AWS Graviton (arm64) is cheaper per vCPU on Fargate. Build what you deploy: `docker buildx build --platform linux/arm64 -t orderflow:arm64 .` |
| Tags | Tag images with the git commit SHA. `latest` tells you nothing in an incident. |

## On the job

> The two Dockerfile mistakes reviewers catch most: `COPY . .` before installing dependencies (every code change reinstalls everything), and running as root. The third is a `.env` file or credentials baked into a layer because `.dockerignore` was missing.

## Hands-on lab (45 min)

1. Write the Dockerfile and `.dockerignore`, build the image, and note its size.
2. Change a line of code, rebuild, and confirm from the output that the dependency layer was `CACHED`.
3. Move `COPY src ./src` above the first `uv sync`, rebuild after a code change, and time the difference. Put it back.
4. Run `docker stop` on a running container and read the shutdown logs. Then change `CMD` to the shell form (`CMD uvicorn orderflow.api:app ...`) and see how long `docker stop` takes. Put it back.
5. Prove there's no `.env` in the image: `docker run --rm orderflow:dev ls -la /app`.

## Check yourself

```quiz
? Why copy `pyproject.toml` and `uv.lock` and install dependencies before copying the source code?
- uv requires that order
* So the dependency layer stays cached when only source code changes
- It makes the image smaller
- It's needed for multi-stage builds
> Docker reuses a layer if its inputs and all earlier layers are unchanged. Dependencies change far less often than code.

? `docker stop` takes 10 seconds and the logs show no graceful shutdown. The Dockerfile has `CMD uvicorn orderflow.api:app`. Why?
- Uvicorn doesn't support SIGTERM
* The shell form runs the command under `/bin/sh -c`, which doesn't pass SIGTERM on, so Docker eventually sends SIGKILL
- The container has no health check
- The image is too large
> Use the exec form, `CMD ["uvicorn", ...]`, so Uvicorn is PID 1 and receives the signal.

? An API key was copied into the image in one layer and deleted in the next. Is it safe?
- Yes, the deletion removes it
* No, earlier layers are still in the image and can be extracted
- Yes, if the image is private
- Only if the image is multi-stage
> Layers are additive. Keep secrets out of the build context entirely and inject them at runtime.

? Which health check does an ECS Fargate service use?
- The Dockerfile `HEALTHCHECK`
* The container health check in the task definition, plus the load balancer's target-group health check
- None; ECS doesn't check health
- Only Docker Compose health checks
> ECS ignores the Dockerfile instruction. Configure health in the task definition and the target group.
```

## Go deeper

- [Using uv in Docker](https://docs.astral.sh/uv/guides/integration/docker/)
- [Dockerfile reference](https://docs.docker.com/reference/dockerfile/)
- [Docker build cache](https://docs.docker.com/build/cache/)
- [Multi-stage builds](https://docs.docker.com/build/building/multi-stage/)
- [Uvicorn settings](https://www.uvicorn.org/settings/)

---
lesson: 11
day: 4
title: A local stack with Docker Compose
summary: Run the API, a worker, a migration job, PostgreSQL, Kafka and a local AWS emulator together, with health checks, start-up order and one command to reset everything.
time: 2 h
tools: [Docker Compose, PostgreSQL, moto server, Apache Kafka, health checks, profiles]
project: p4
---

## Why it matters

A good Compose file is how a new engineer gets the whole platform running on day one, and how integration tests get real dependencies. You'll use it for the rest of this week: PostgreSQL for orders, an AWS emulator for SQS and S3, and Kafka for the streaming variant on day 5.

## Key concepts

- **Services** are containers built from your Dockerfile or pulled from a registry. Compose puts them on one network where each is reachable by its service name (`db`, `aws`, `kafka`).
- **`depends_on` with conditions** controls start-up order: `service_healthy` waits for a health check, `service_completed_successfully` waits for a one-off job such as migrations.
- **Volumes** keep data between restarts; `docker compose down -v` deletes them for a clean slate.
- **Profiles** keep optional services (Kafka) off unless asked for.
- **A free AWS emulator.** LocalStack's free image was replaced in March 2026 by one that needs an account and auth token. **moto** in server mode is open source, needs no account and covers SQS and S3 well, which is all this course needs. AWS SDKs and the AWS CLI honour `AWS_ENDPOINT_URL`, so pointing the app at the emulator is one environment variable.

## Tutorial: compose.yaml for orderflow

```yaml
name: orderflow

x-app-env: &app-env
  ORDERFLOW_DATABASE_URL: postgresql+psycopg://app:dev@db:5432/orderflow
  ORDERFLOW_EVENTS_QUEUE: orderflow-events
  ORDERFLOW_INVOICE_BUCKET: orderflow-invoices
  AWS_ENDPOINT_URL: http://aws:5000
  AWS_DEFAULT_REGION: ap-southeast-2
  AWS_ACCESS_KEY_ID: test
  AWS_SECRET_ACCESS_KEY: test

services:
  db:
    image: postgres:17
    environment: {POSTGRES_USER: app, POSTGRES_PASSWORD: dev, POSTGRES_DB: orderflow}
    ports: ["5432:5432"]
    volumes: [pgdata:/var/lib/postgresql/data]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U app -d orderflow"]
      interval: 2s
      timeout: 3s
      retries: 30

  aws:
    image: motoserver/moto:5.1.22
    ports: ["5000:5000"]
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/moto-api/')"]
      interval: 2s
      retries: 30

  migrate:
    build: .
    command: ["alembic", "upgrade", "head"]
    environment: *app-env
    depends_on:
      db: {condition: service_healthy}

  bootstrap:
    build: .
    command: ["python", "-m", "orderflow.dev.bootstrap_aws"]
    environment: *app-env
    depends_on:
      aws: {condition: service_healthy}

  api:
    build: .
    ports: ["8000:8000"]
    environment: *app-env
    depends_on:
      migrate: {condition: service_completed_successfully}
      bootstrap: {condition: service_completed_successfully}
    develop:
      watch:
        - {action: rebuild, path: ./src}

  worker:
    build: .
    command: ["python", "-m", "orderflow.worker"]
    environment: *app-env
    depends_on:
      migrate: {condition: service_completed_successfully}
      bootstrap: {condition: service_completed_successfully}

  kafka:
    image: apache/kafka:4.3.0
    profiles: [kafka]
    ports: ["9092:9092"]
    environment:
      CLUSTER_ID: 4L6g3nShT-eMCtK--X86sw
      KAFKA_NODE_ID: 1
      KAFKA_PROCESS_ROLES: broker,controller
      KAFKA_LISTENERS: PLAINTEXT://:19092,CONTROLLER://:9093,PLAINTEXT_HOST://:9092
      KAFKA_ADVERTISED_LISTENERS: PLAINTEXT://kafka:19092,PLAINTEXT_HOST://localhost:9092
      KAFKA_LISTENER_SECURITY_PROTOCOL_MAP: CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT,PLAINTEXT_HOST:PLAINTEXT
      KAFKA_CONTROLLER_LISTENER_NAMES: CONTROLLER
      KAFKA_CONTROLLER_QUORUM_VOTERS: 1@kafka:9093
      KAFKA_INTER_BROKER_LISTENER_NAME: PLAINTEXT
      KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_MIN_ISR: 1
      KAFKA_NUM_PARTITIONS: 3

volumes:
  pgdata:
```

Kafka has two listeners on purpose: containers on the Compose network connect to `kafka:19092`, and programs on your laptop connect to `localhost:9092`. A broker tells clients which address to use next, so a single listener only works for one of the two.

moto keeps everything in memory, so a small bootstrap module creates the queue, its dead-letter queue and the bucket each time the stack starts:

```python
# src/orderflow/dev/bootstrap_aws.py  (also add an empty src/orderflow/dev/__init__.py)
import json
import os

import boto3


def main() -> None:
    region = os.environ.get("AWS_DEFAULT_REGION", "ap-southeast-2")
    sqs = boto3.client("sqs")                      # AWS_ENDPOINT_URL points it at the emulator
    s3 = boto3.client("s3")

    dlq_url = sqs.create_queue(QueueName="orderflow-events-dlq")["QueueUrl"]
    dlq_arn = sqs.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])[
        "Attributes"]["QueueArn"]
    sqs.create_queue(
        QueueName="orderflow-events",
        Attributes={
            "VisibilityTimeout": "30",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": dlq_arn, "maxReceiveCount": "3"}),
        },
    )
    s3.create_bucket(
        Bucket=os.environ.get("ORDERFLOW_INVOICE_BUCKET", "orderflow-invoices"),
        CreateBucketConfiguration={"LocationConstraint": region},
    )
    print("local AWS resources ready")


if __name__ == "__main__":
    main()
```

Add boto3 to the project with `uv add boto3` (and `uv add --dev "boto3-stubs[s3,sqs]"` for Mypy).

### Everyday commands

```bash
docker compose up -d --build                  # build and start everything in the background
docker compose ps                              # state and health of each service
docker compose logs -f api worker              # follow two services
docker compose exec db psql -U app orderflow   # a psql shell inside the database container
docker compose run --rm api pytest -m "not integration"   # one-off command in a fresh container
docker compose --profile kafka up -d kafka     # start the optional Kafka broker
docker compose watch                            # rebuild the API when src/ changes
docker compose down                             # stop and remove containers (keep data)
docker compose down -v                          # ...and delete the database volume too
```

From your laptop, point the AWS CLI at the emulator to look around:

```bash
export AWS_ENDPOINT_URL=http://localhost:5000 AWS_DEFAULT_REGION=ap-southeast-2 \
       AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test
aws sqs list-queues
aws s3 ls
```

### When things don't start

| Symptom | Likely cause |
|---|---|
| `connection refused` to `localhost:5432` from inside the API container | Inside the network, the database is `db:5432`; `localhost` is the container itself |
| API starts before tables exist | `depends_on` without a condition only waits for the container to *start*; use `service_completed_successfully` on `migrate` |
| Port is already allocated | Something on the host uses 5432 or 8000; change the left-hand port (`"5433:5432"`) |
| Old schema or data | The `pgdata` volume survived: `docker compose down -v` |
| Kafka client hangs on `localhost:19092` | That listener is for containers. From the host use `localhost:9092` |

## On the job

> Teams often keep two Compose files: `compose.yaml` for the full stack and a smaller one (or a profile) with just the dependencies, so you can run the API from your IDE with a debugger against containerised PostgreSQL and AWS emulators. Keep the emulator endpoint in configuration only; application code should never contain `localhost:5000`.

## Hands-on lab (60 min)

1. Write `compose.yaml` and the bootstrap module, then `docker compose up -d --build` and check `docker compose ps` shows everything healthy or completed.
2. Create an order through `http://localhost:8000/docs`, then find it with `docker compose exec db psql -U app orderflow -c "select * from orders"`.
3. List the queues and bucket with the AWS CLI against the emulator.
4. Start Kafka with the profile and create a topic: `docker compose exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:19092 --create --topic orders.events --partitions 3`.
5. Run `docker compose down -v` and `up` again, and confirm the migrate and bootstrap jobs rebuild everything from nothing.

## Check yourself

```quiz
? The API container can't connect to PostgreSQL at `localhost:5432`, but your laptop can. Why?
- PostgreSQL only accepts local connections
* Inside the Compose network, `localhost` is the API container itself; the database is reachable as `db:5432`
- The port mapping is wrong
- The API needs `network_mode: host`
> Services reach each other by service name. Port mappings are only for the host.

? Which `depends_on` condition makes the API wait until database migrations have finished?
- `service_started`
- `service_healthy` on `db`
* `service_completed_successfully` on the `migrate` job
- `restart: on-failure`
> A one-off job that exits 0 satisfies `service_completed_successfully`; anything else stops dependants from starting.

? Why does this course use moto server rather than LocalStack for local SQS and S3?
- moto is faster at S3 uploads
* Since March 2026 LocalStack's image needs an account and auth token; moto is open source with no account, and covers SQS and S3
- LocalStack doesn't support SQS
- AWS forbids emulators
> Either works if you have a LocalStack account. moto keeps the course free of sign-ups.

? Why does the Kafka service define two listeners?
- One for producers and one for consumers
* Clients inside the Compose network and clients on the host need different advertised addresses
- Kafka always needs two brokers
- One listener is for ZooKeeper
> Kafka tells clients which address to reconnect to, so containers get `kafka:19092` and the host gets `localhost:9092`.
```

## Go deeper

- [Compose file reference: services](https://docs.docker.com/reference/compose-file/services/)
- [Control start-up order in Compose](https://docs.docker.com/compose/how-tos/startup-order/)
- [Compose watch](https://docs.docker.com/compose/how-tos/file-watch/)
- [moto server mode](https://docs.getmoto.org/en/latest/docs/server_mode.html)
- [Apache Kafka Docker image](https://hub.docker.com/r/apache/kafka)
- [AWS SDKs: service-specific endpoints](https://docs.aws.amazon.com/sdkref/latest/guide/feature-ss-endpoints.html)

---
lesson: 12
day: 4
title: Config, logs, health checks and a CI pipeline
summary: Twelve-factor configuration, structured JSON logs with request IDs, liveness and readiness endpoints, graceful worker shutdown, and a GitHub Actions pipeline that lints, type-checks, tests and builds.
time: 2 h
tools: [pydantic-settings, logging, JSON logs, health endpoints, GitHub Actions, uv]
project: p4
---

## Why it matters

Being "competent" on a platform team means your service is easy to run: configured from the environment, logs you can search, health endpoints the load balancer understands, and a pipeline that stops broken code before it reaches `main`. These are small pieces of code that come up in every code review and every incident.

## Key concepts

- **Config from the environment** (the twelve-factor rule): the same image runs in dev, staging and prod with different variables. Secrets come from AWS Secrets Manager or Parameter Store, injected by ECS as environment variables, never committed or baked in.
- **Logs are an event stream to stdout.** The platform ships them (CloudWatch Logs on ECS). Write one JSON object per line with consistent keys so you can query them (CloudWatch Logs Insights). Never log secrets, tokens or full card numbers.
- **Correlation:** every log line carries the request ID (lesson 5) or message ID, so you can follow one order across the API and the worker.
- **Liveness vs readiness:** `/healthz` says the process is up; `/readyz` says it can serve (database reachable). Be careful pointing a load balancer at a check that depends on the database: if the database blips, every target fails at once.
- **Graceful shutdown** for workers: on `SIGTERM`, stop taking new messages, finish the current one, exit.
- **CI** runs on every push and pull request: lint, format check, type check, tests (with a real PostgreSQL), and an image build.

## Tutorial: JSON logs with request IDs

```python
# src/orderflow/logging_setup.py
import json
import logging
import sys
from datetime import UTC, datetime

from orderflow.context import request_id      # the ContextVar from lesson 5, moved to its own module

EXTRA_KEYS = ("order_id", "message_id", "status", "duration_ms")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id.get(),
        }
        for key in EXTRA_KEYS:                 # values passed with extra={...}
            if key in record.__dict__:
                entry[key] = record.__dict__[key]
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
```

```python
log.info("order paid", extra={"order_id": str(order.id), "status": "paid"})
# {"ts": "2026-12-07T01:02:03.456789+00:00", "level": "INFO", "logger": "orderflow.api",
#  "msg": "order paid", "request_id": "9f1c...", "order_id": "5b0e...", "status": "paid"}
```

Call `configure_logging(get_settings().log_level)` once at start-up (in the lifespan, or at the top of the worker's `main`). Libraries such as structlog or python-json-logger do the same with more features; the idea is identical. Then, in CloudWatch Logs Insights:

```text
fields ts, level, msg, order_id
| filter order_id = "5b0e..."
| sort ts asc
```

### Health endpoints

```python
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}                     # the process is up and serving HTTP


@app.get("/readyz", include_in_schema=False)
def readyz(session: DbSession) -> JSONResponse:
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse({"status": "database unavailable"}, status_code=503)
    return JSONResponse({"status": "ready"})
```

Point the ALB target group at `/healthz`. Use `/readyz` for deployment checks and dashboards. If an ALB finds every target unhealthy it routes to all of them anyway (it "fails open"), but you'll have lost the signal you needed.

### A worker that stops cleanly

```python
# src/orderflow/worker.py (shape only; day 5 fills in the queue)
import logging
import signal
import threading

from orderflow.logging_setup import configure_logging

log = logging.getLogger("orderflow.worker")
stop = threading.Event()


def handle_signal(signum: int, frame: object) -> None:
    log.info("signal %s received, finishing current batch", signum)
    stop.set()


def main() -> None:
    configure_logging()
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    while not stop.is_set():
        process_one_batch()                   # must return within the platform's stop timeout
    log.info("worker stopped")


def process_one_batch() -> None:
    stop.wait(1)                              # placeholder: replaced by SQS long polling on day 5


if __name__ == "__main__":
    main()
```

### The CI pipeline

```yaml
# .github/workflows/ci.yml
name: ci
on:
  push: {branches: [main]}
  pull_request:

jobs:
  test:
    runs-on: ubuntu-latest
    services:
      postgres:
        image: postgres:17
        env: {POSTGRES_USER: app, POSTGRES_PASSWORD: dev, POSTGRES_DB: orderflow_test}
        ports: ["5432:5432"]
        options: >-
          --health-cmd "pg_isready -U app -d orderflow_test"
          --health-interval 2s --health-timeout 3s --health-retries 30
    env:
      ORDERFLOW_TEST_DATABASE_URL: postgresql+psycopg://app:dev@localhost:5432/orderflow_test
      ORDERFLOW_DATABASE_URL: postgresql+psycopg://app:dev@localhost:5432/orderflow_test
    steps:
      - uses: actions/checkout@v6
      - uses: astral-sh/setup-uv@v7
        with: {enable-cache: true}
      - run: uv sync --locked
      - run: uv run ruff check .
      - run: uv run ruff format --check .
      - run: uv run mypy
      - run: uv run alembic upgrade head && uv run alembic check
      - run: uv run pytest --cov=orderflow --cov-report=term-missing --cov-fail-under=85

  image:
    runs-on: ubuntu-latest
    needs: test
    steps:
      - uses: actions/checkout@v6
      - uses: docker/setup-buildx-action@v3
      - uses: docker/build-push-action@v6
        with:
          context: .
          push: false
          tags: orderflow:${{ github.sha }}
          cache-from: type=gha
          cache-to: type=gha,mode=max
```

Fast checks run first so a lint error fails in seconds. The image job builds on every pull request, so a broken Dockerfile is caught before merge; day 6 adds the push to Amazon ECR and the deploy.

## On the job

> In an incident you'll search logs by order ID, request ID and time range, so make those keys consistent across the API and the worker from the start. Ask the team what they already use (structlog, OpenTelemetry, Datadog, CloudWatch) and match it rather than inventing a new format.

## Hands-on lab (60 min)

1. Add the JSON formatter and call `configure_logging` at start-up. Make a request and check `docker compose logs api` shows JSON with a request ID.
2. Add `/healthz` and `/readyz`. Stop the database (`docker compose stop db`) and watch `/readyz` return 503 while `/healthz` stays 200.
3. Add the worker skeleton and confirm `docker compose stop worker` logs "worker stopped" well before 10 seconds.
4. Push the CI workflow to your orderflow repository and get it green. Then break a type on purpose and watch the Mypy step fail.
5. Write a test for `JsonFormatter` with `caplog` or by formatting a `LogRecord` directly.

## Check yourself

```quiz
? Where should a service running on ECS write its logs?
- To a file in the container
* To stdout and stderr, one JSON object per line, for the platform to ship to CloudWatch Logs
- Directly to S3
- To a database table
> Containers are disposable; the platform collects stdout. Structured lines make the logs queryable.

? The ALB health check points at `/readyz`, which queries the database. The database fails over for 30 seconds. What happens?
- Only one target is affected
* Every target fails the check together, so the health signal no longer separates bad tasks from good ones
- The ALB restarts the database
- Nothing; ALBs ignore 503
> A dependency outage looks like every task being broken. Point the ALB at a liveness check and track readiness separately.

? Where do production secrets such as the database password come from?
- A `.env` file committed to the repository
- `ENV` lines in the Dockerfile
* A secrets store (Secrets Manager or Parameter Store) injected into the container at runtime
- Hard-coded defaults in `settings.py`
> Images and repositories are widely readable. The platform injects secrets when the task starts.

? Why run `alembic check` in CI?
- It applies migrations to production
* It fails the build if the models changed without a matching migration
- It formats migration files
- It speeds up tests
> Drift between models and migrations is caught at review time instead of at deploy time.
```

## Go deeper

- [The Twelve-Factor App: config and logs](https://12factor.net/config)
- [Python logging cookbook](https://docs.python.org/3/howto/logging-cookbook.html)
- [CloudWatch Logs Insights query syntax](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/CWL_QuerySyntax.html)
- [GitHub Actions: service containers](https://docs.github.com/en/actions/use-cases-and-examples/using-containerized-services/about-service-containers)
- [setup-uv action](https://github.com/astral-sh/setup-uv)
