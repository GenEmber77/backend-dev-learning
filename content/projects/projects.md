---
id: p1
title: orderflow-core, a typed and tested domain package
summary: Start the portfolio service as a plain Python package with a domain model, strict Mypy, ruff and a Pytest suite at full coverage.
after_day: 1
effort: 2–3 h
level: Foundation
tools: [uv, pyproject.toml, dataclasses, Decimal, Mypy strict, Pytest, ruff]
---

## Scenario

A retailer wants a small order service: customers place orders with line items, orders are paid, shipped or cancelled, and every paid order gets an invoice. Over the week you'll grow it into an API, a worker and an AWS deployment. Today it's the core: rules that are easy to test and impossible to misuse.

Create a **new public GitHub repository** called `orderflow`. It becomes the evidence you show in interviews.

## Requirements

- `uv` project with a src layout, a committed `uv.lock`, ruff, Mypy (strict) and Pytest configured in `pyproject.toml`.
- `Money` (Decimal amount and currency), `LineItem`, `Order` and `Status` in `orderflow/domain.py`, with no framework imports.
- Transitions: pending → paid → shipped, and pending or paid → cancelled. Anything else raises `InvalidTransition` and changes nothing.
- Totals round half-up to cents; adding different currencies is an error; quantity must be positive.
- An `OrderRepository` Protocol and an `InMemoryOrders` fake in `orderflow/repository.py`.
- A `csv_import.py` that reads `customer_id,sku,quantity,unit_price` rows into orders and reports bad rows with line numbers instead of crashing.

## Milestones

1. `uv init --package orderflow`, add dev tools, configure them, first commit.
2. Domain model with dataclasses and `StrEnum`; no floats anywhere.
3. Tests first for transitions (parametrized over every pair), rounding and validation.
4. Repository Protocol and fake, with tests.
5. CSV importer with `tmp_path` tests for good and bad files.
6. README: what it is, how to run the checks.

## Acceptance criteria

- [ ] `uv run ruff check . && uv run ruff format --check .` passes.
- [ ] `uv run mypy` passes with `strict = true` and no `# type: ignore` without an error code.
- [ ] `uv run pytest --cov=orderflow --cov-fail-under=95` passes.
- [ ] A parametrized test covers all 16 from/to status combinations.
- [ ] The CSV importer returns typed orders plus a list of `(line_number, reason)` errors.
- [ ] No `float` in the domain module.

## Stretch goals

- Add `hypothesis` property tests for `Money` (day 7 shows how).
- Add a `pre-commit` configuration running ruff and Mypy.
- Support discount lines with a percentage, rounding once at the order total.

## Hints

The lesson 1 code is a working starting point. For the CSV importer, `csv.DictReader` gives you rows and `reader.line_num` gives line numbers. Catch `InvalidOperation` from `Decimal("abc")` and `ValueError` from `int("x")`.

---
id: p2
title: orderflow-api in FastAPI, with a Flask port
summary: Put an HTTP API in front of the domain with validation, correct status codes, dependency injection, an API key, tests and OpenAPI; then serve the same endpoints from Flask.
after_day: 2
effort: 3–4 h
level: Core
tools: [FastAPI, Pydantic 2, pydantic-settings, TestClient, Flask, httpx]
---

## Scenario

The mobile team needs an API to create and track orders. They'll generate their client from your OpenAPI document, so request and response shapes must be explicit, validated and documented.

## Requirements

- Endpoints: `POST /orders`, `GET /orders/{id}`, `GET /customers/{customer_id}/orders` (cursor pagination), `POST /orders/{id}/pay`, `/ship` and `/cancel`, `GET /healthz`.
- Pydantic models for input and output; money as decimal strings in JSON.
- Status codes: 201 on create, 404 for unknown orders, 409 for invalid transitions (problem-details JSON), 422 for invalid input, 401 without a valid `X-API-Key` (except `/healthz`).
- Settings from `ORDERFLOW_*` environment variables.
- Request-ID middleware that echoes `X-Request-ID`.
- The same order endpoints in a Flask blueprint with an app factory, sharing the Pydantic models.

## Milestones

1. `schemas.py` and `settings.py`.
2. FastAPI routes using the `InMemoryOrders` fake through `Depends(get_repo)`.
3. Exception handler for `InvalidTransition`; API-key dependency on the router.
4. Tests with `TestClient` and dependency overrides.
5. Flask app factory and blueprint, with its own tests.
6. Run both and compare responses for the same requests.

## Acceptance criteria

- [ ] Every endpoint has at least one success test and one failure test.
- [ ] `/openapi.json` documents the request bodies, response models and field limits.
- [ ] Pagination returns `next_cursor` and the next page has no duplicates or gaps (tested with 45 orders and a page size of 20).
- [ ] FastAPI and Flask return identical JSON bodies for create and get.
- [ ] Mypy strict passes for both apps.
- [ ] No business rules live in route handlers: handlers parse, call the domain, map errors.

## Stretch goals

- Swap the API key for JWT verification (PyJWT) with a test that uses a locally generated key.
- Add an async endpoint that calls a fake "credit check" service with `httpx.AsyncClient` and a timeout, tested with respx.
- Generate a TypeScript client from `openapi.json` to see the contract from the mobile team's side.

## Hints

Keep `app.dependency_overrides.clear()` in fixture teardown, or overrides leak between tests. For the cursor, base64-encode `created_at.isoformat()` and the ID; decode it in the handler and return 400 if it's malformed.

---
id: p3
title: Persist orderflow in PostgreSQL
summary: Replace the fake repository with SQLAlchemy 2.0 and psycopg 3, add Alembic migrations, prevent double payment under concurrency, and run integration tests against PostgreSQL.
after_day: 3
effort: 3–4 h
level: Core
tools: [PostgreSQL 17, SQLAlchemy 2.0, psycopg 3, Alembic, Pytest, Testcontainers]
---

## Scenario

Orders must survive restarts, and the finance team has already seen a double-payment bug in another system. Your persistence layer has to be correct under concurrent requests, and schema changes must be reviewable.

## Requirements

- SQLAlchemy models for `orders` and `order_items` with `timestamptz`, `numeric(12,2)`, check constraints and the `(customer_id, created_at)` index.
- `SqlOrders` implementing the same `OrderRepository` Protocol; the API's `get_repo` switches to it.
- Alembic manages the schema from the first table; `alembic check` passes.
- Paying an order locks the row (or uses a conditional update) so two concurrent pays give one 200 and one 409.
- An `Idempotency-Key` header on `POST /orders` backed by a unique column.
- Integration tests against PostgreSQL with a transaction rolled back after each test.

## Milestones

1. Start PostgreSQL in Docker; models and repository; switch the API.
2. Alembic init, first migration, `upgrade`/`downgrade` round trip.
3. Integration fixtures and repository tests marked `integration`.
4. Concurrency: implement and prove the double-pay protection.
5. Idempotency key, including the concurrent-retry case.
6. A second migration (`paid_at` with a concurrent index) written to be safe on a large table.

## Acceptance criteria

- [ ] `uv run pytest -m integration` passes against a fresh database created only by migrations.
- [ ] Listing a page of 20 orders with items runs exactly 2 SQL queries (asserted in a test with an event listener or by counting `echo` output).
- [ ] A test fires two pay requests at once (threads) and gets exactly one 200 and one 409.
- [ ] Two `POST /orders` with the same idempotency key create one row; the second returns 200 with the same ID.
- [ ] `alembic downgrade base && alembic upgrade head` works.
- [ ] `EXPLAIN ANALYZE` for the customer listing shows an index scan (paste it in the README).

## Stretch goals

- Async variant of the repository with `AsyncSession`, used by an async endpoint.
- Optimistic locking with `version_id_col` and a 409 on `StaleDataError`.
- Keyset pagination in SQL with a composite `(created_at, id)` comparison.

## Hints

To count queries, attach a listener: `event.listen(engine, "before_cursor_execute", counter)`. For the concurrent-pay test, use `concurrent.futures.ThreadPoolExecutor` with two workers calling the API through `TestClient` (each request gets its own session).

---
id: p4
title: Containerise orderflow and add CI
summary: A multi-stage non-root image, a Compose stack with PostgreSQL, a local AWS emulator and an optional Kafka broker, JSON logs, health endpoints and a GitHub Actions pipeline.
after_day: 4
effort: 3 h
level: Core
tools: [Docker, Docker Compose, moto server, Apache Kafka, GitHub Actions, uv]
---

## Scenario

A new teammate should be able to clone the repository and have the whole system running in one command, and nothing should reach `main` without passing lint, types, tests and an image build.

## Requirements

- Dockerfile from lesson 10: multi-stage, uv, cached dependency layer, non-root user, exec-form `CMD`, graceful shutdown.
- `compose.yaml` with `db`, `aws` (moto), `migrate`, `bootstrap`, `api`, `worker` and a `kafka` profile.
- JSON logs with request ID; `/healthz` and `/readyz`.
- Worker skeleton that exits cleanly on `SIGTERM`.
- CI workflow: ruff, format check, Mypy, `alembic check`, Pytest with a PostgreSQL service and coverage gate, image build.

## Milestones

1. Dockerfile and `.dockerignore`; image under 300 MB.
2. Compose file and bootstrap module; `docker compose up -d --build` reaches healthy.
3. Logging, health endpoints and worker skeleton.
4. CI workflow green on a pull request.
5. README "Run it locally" section.

## Acceptance criteria

- [ ] `docker run --rm orderflow:dev id` shows a non-root UID.
- [ ] After a code-only change, the rebuild reuses the dependency layer (`CACHED` in the output).
- [ ] `docker compose down -v && docker compose up -d --build` gives a working API with tables, a queue, a DLQ and a bucket, with no manual steps.
- [ ] `docker compose stop worker` finishes in under 5 seconds and logs "worker stopped".
- [ ] `/readyz` returns 503 while the database is stopped and 200 when it's back.
- [ ] A pull request that breaks a type fails the Mypy step in CI.

## Stretch goals

- Build a `linux/arm64` image with buildx and check it with `docker image inspect`.
- Add `docker scout cves` or Trivy to CI as a non-blocking report.
- A `compose.deps.yaml` with only dependencies, for running the API from your IDE with a debugger.

## Hints

If the image is big, `docker history` shows which layer. If `migrate` fails in Compose, run it alone with `docker compose run --rm migrate` to see the error.

---
id: p5
title: Events, workers and the outbox
summary: Publish order events reliably with a transactional outbox, process them in an SQS worker with a dead-letter queue, make processing idempotent, and add a Kafka variant.
after_day: 5
effort: 3–4 h
level: Advanced
tools: [Amazon SQS, Apache Kafka, confluent-kafka, transactional outbox, moto, PostgreSQL]
---

## Scenario

Finance wants an invoice for every paid order, generated outside the request path so payments stay fast. Missing invoices are unacceptable, and so are duplicate invoices.

## Requirements

- `OrderEvent` Pydantic model with ID, type, version, timestamp and order ID.
- Outbox table and model; `pay_order` writes the status change and the event in one transaction.
- Relay loop that publishes unsent outbox rows to SQS using `FOR UPDATE SKIP LOCKED`.
- Worker: long polling, deletes only after success, idempotent handling via `processed_messages`, DLQ after 3 failures, clean shutdown.
- Kafka variant: the relay can publish to `orders.events` keyed by order ID, and a consumer group processes them with manual commits.
- The invoice handler (a stub that logs, until project 6) is called exactly once per paid order even with duplicates.

## Milestones

1. Event model and outbox migration.
2. `pay_order` service function used by the API.
3. Relay and SQS publisher; worker loop with idempotency.
4. DLQ behaviour with a deliberately failing order.
5. Kafka producer and consumer behind a setting.
6. Tests at unit, integration (PostgreSQL plus moto) and Compose level.

## Acceptance criteria

- [ ] Killing the relay between publish and commit produces a duplicate message, and the worker skips it (shown in logs and a test).
- [ ] A failed payment (409) writes no outbox row.
- [ ] A message that always fails ends up in the DLQ after 3 receives.
- [ ] With Kafka, events for one order arrive in order to one consumer, and two consumers in a group split the partitions.
- [ ] `OrderEvent.model_json_schema()` is checked against a committed contract file in CI.
- [ ] The worker logs every message with `message_id` and `order_id`.

## Stretch goals

- FIFO queue with `MessageGroupId` per order.
- Retries with tenacity for a simulated flaky invoice dependency, with jitter.
- A small script that redrives the DLQ against the emulator.

## Hints

Make the handler a plain function `handle(session, event)` so it's easy to unit test; the worker loop is just plumbing around it. Use the moto `mock_aws` decorator for SQS tests that don't need Compose.

---
id: p6
title: Invoices in S3 and orderflow on AWS with Terraform
summary: Generate invoices into S3 with presigned downloads, then deploy the API, worker, database, queue and bucket to AWS with Terraform and a GitHub Actions pipeline using OIDC.
after_day: 6
effort: 4–6 h
level: Advanced
tools: [Amazon S3, Terraform, Amazon ECR, ECS Fargate, ALB, RDS PostgreSQL, Secrets Manager, GitHub OIDC]
---

## Scenario

Leadership wants orderflow running in AWS for a pilot, reproducible from code, deployable by merging to `main`, and cheap enough to tear down every night.

## Requirements

- Worker writes `invoices/YYYY/MM/<order-id>.csv` to S3 (deterministic key); `GET /orders/{id}/invoice` returns a 15-minute presigned URL or 404 if not ready.
- Terraform in `infra/envs/dev` with an S3 backend using `use_lockfile`.
- SQS queue and DLQ, S3 bucket with Block Public Access, TLS-only policy and lifecycle rules.
- ECR, ECS cluster, API service behind an ALB, worker service, RDS PostgreSQL with a managed secret, CloudWatch log group.
- Separate execution and task roles; the task role is limited to the one queue and the `invoices/` prefix.
- Migrations run as a one-off task.
- GitHub Actions deploy job with OIDC; no AWS keys stored in GitHub.

## Milestones

1. S3 invoice code with moto tests.
2. Terraform for messaging and storage; apply, check, destroy.
3. Terraform for compute, database and IAM; first deploy by hand.
4. Migration task; end-to-end check through the ALB.
5. OIDC role and deploy workflow.
6. Alarms for DLQ depth and API 5xx; destroy.

## Acceptance criteria

- [ ] `terraform plan` after apply shows no changes.
- [ ] An order created through the ALB URL gets an invoice in S3 within a minute of payment, downloadable through the presigned URL.
- [ ] The task role policy names exact actions and ARNs (no `*` actions or resources).
- [ ] The deploy workflow runs on merge to `main` and the repository has no AWS access-key secrets.
- [ ] Stopping an API task doesn't cause failed requests at the ALB (two tasks, health checks, deregistration delay).
- [ ] `terraform destroy` leaves no billable resources (checked in the console or with `aws resourcegroupstaggingapi get-resources --tag-filters Key=Project,Values=orderflow`).

## Stretch goals

- Private subnets with VPC endpoints for ECR, S3, SQS, Secrets Manager and CloudWatch Logs instead of public IPs.
- HTTPS on the ALB with an ACM certificate and your own domain.
- Autoscale the worker on `ApproximateNumberOfMessagesVisible`.
- Split Terraform into `modules/` and add a `staging` environment.

## Hints

Do the first deploy by hand so you understand each step before automating it. If tasks won't start, `aws ecs describe-tasks` shows the stopped reason. Keep an eye on cost: destroy at the end of every session.

---
id: p7
title: Production hardening and your interview pack
summary: Add the safeguards and observability a production service needs, then package orderflow and your preparation into material you can walk an interviewer through.
after_day: 7
effort: 3–4 h
level: Capstone
tools: [Hypothesis, OWASP API Top 10, idempotency keys, CloudWatch alarms, OpenTelemetry, system design]
---

## Scenario

You're about to interview for a backend role on a Python and AWS platform. Orderflow is your proof: it should look like a service a team would be glad to inherit, and you should be able to explain every decision in it.

## Requirements

- Property-based tests for money; a contract test for events; clock injection for time rules.
- Ownership checks on every order lookup (fake auth is fine), body and page-size limits.
- Timeouts on all AWS and HTTP clients; the worker's read timeout exceeds the long poll.
- CloudWatch alarms in Terraform: API 5xx share, p95 latency, DLQ depth, queue age.
- A runbook for "invoices not arriving".
- README with an architecture diagram, local setup, deploy steps, design decisions (short ADRs) and "what I'd do next".
- Your interview pack (private notes): five STAR stories, the receipt-processing design, answers to the quick-fire questions, and your questions for them.

## Milestones

1. Testing upgrades from lesson 19.
2. Security and resilience changes from lesson 20, with tests.
3. Alarms and runbook.
4. README and three ADRs (for example: "SQS over Kafka for invoices", "outbox over direct publish", "ECS Fargate over Lambda").
5. Mock interview: 25-minute coding exercise and 30-minute system design, timed.
6. Job-readiness practice exam on this site, scoring at least 80%.

## Acceptance criteria

- [ ] A test proves one customer can't read another customer's order (404).
- [ ] Every `boto3.client` and `httpx` client in the code has explicit timeouts.
- [ ] The alarms exist in Terraform and one of them has been triggered on purpose in the dev environment.
- [ ] The README lets a stranger run the stack locally in under 15 minutes.
- [ ] You can explain, without notes, why each AWS service in the diagram is there and what its IAM permissions are.
- [ ] Practice exam score of 80% or more in exam mode.

## Stretch goals

- OpenTelemetry auto-instrumentation with traces visible in AWS X-Ray.
- A Locust load test with results (requests per second and p95) in the README.
- Record a five-minute video walkthrough of orderflow to share with recruiters.

## Hints

ADRs are short: context, decision, consequences, each a paragraph. Interviewers often ask "why not X?", and the ADRs are your prepared answers.
