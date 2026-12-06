---
id: readiness
code: Job ready
title: Job-readiness practice exam
summary: 40 scenario questions across the whole job post, 5 per area, with an explanation for every answer. About 60 minutes.
minutes: 60
pass: 75
after_day: 7
vendor: both
domains:
  python: Python and Mypy
  testing: Pytest and testing
  api: Flask and FastAPI
  postgres: PostgreSQL
  docker: Docker
  messaging: SQS and Kafka
  aws: S3 and AWS
  terraform: Terraform
---

@python
? A teammate writes `def add_tag(tag: str, tags: list[str] = []) -> list[str]:` and appends to `tags`. After a few calls, unrelated orders share tags. What's the fix?
- Use a tuple default instead and convert inside
* Default to `None` and create a new list inside the function when it's `None`
- Mark the function with `@staticmethod`
- Add `from __future__ import annotations`
> Default values are evaluated once, at definition time, so one list is shared by every call. `None` plus a new list per call fixes it.

? An invoice total is computed with floats and is sometimes off by a cent. What's the right change?
- Round the float to 2 places at each step
* Use `Decimal` built from strings and quantize to cents with an explicit rounding mode
- Multiply by 100 and use `float` cents
- Use `numpy.float64`
> Binary floats can't represent most decimal fractions exactly. `Decimal("9.99")` with `quantize(Decimal("0.01"), ROUND_HALF_UP)` is exact and explicit.

? Mypy strict reports `Returning Any from function declared to return "Order"` on a line that returns `json.loads(body)`. What's the best fix?
- Add `# type: ignore[no-any-return]`
- Change the return type to `Any`
* Validate the data with a Pydantic model (or a typed parser) and return the typed object
- Turn off `warn_return_any`
> `json.loads` returns `Any`. Validate untrusted data once at the boundary so everything inward is typed.

? Which construct lets Mypy accept any class that has `get` and `add` methods with the right signatures, without inheritance?
- `TypedDict`
- `abc.ABC` with `@abstractmethod`
* `typing.Protocol`
- `typing.NamedTuple`
> Protocols give structural typing. ABCs require explicit subclassing.

? A service's CPU sits at 100% on one core while parsing large files in four threads, and throughput doesn't improve with more threads. Why, and what helps?
- The GIL is released during parsing; add more threads
* Only one thread runs Python bytecode at a time in standard CPython, so CPU-bound work needs processes (or moving it to a worker service)
- Threads can't read files in Python
- Use `asyncio.gather` to parallelise the parsing
> Threads help when waiting on I/O. CPU-bound Python work scales with processes, such as `ProcessPoolExecutor` or more worker containers.

@testing
? A fixture starts a PostgreSQL container, which takes 4 seconds. The suite has 300 tests that need a database. How should it be scoped?
- Function scope, so each test gets a clean container
* Session scope for the container, with a function-scoped transaction rolled back after each test
- Module scope with no cleanup
- No fixture; start the container inside each test
> Expensive resources at session scope, cheap isolation (a rolled-back transaction) per test.

? Code under test calls `orderflow.billing.charge`, which it imported with `from orderflow.payments import charge`. Which target should `patch()` use?
- `orderflow.payments.charge`
* `orderflow.billing.charge`
- `charge`
- `unittest.mock.charge`
> Patch the name where it's looked up. `orderflow.billing` holds its own reference to `charge`.

? Which two practices make a time-dependent rule ("pending orders expire after 24 hours") reliably testable? (Choose two.)
* Inject a clock function into the code under test
* Freeze or set time in the test with a library such as time-machine when the signature can't change
- Use `time.sleep(86400)` in the test
- Run the test only at midnight
- Mark the test as `xfail`
> An injected clock is simplest; patching the clock globally is the fallback. Both make the boundary cases deterministic.

? A test passes alone and fails in the full suite. The API tests use `app.dependency_overrides`. What's the most likely cause?
- Pytest randomises test order by default
* Overrides set in one test aren't cleared, so a later test runs with the wrong dependency
- TestClient is not thread-safe
- Coverage instrumentation changes behaviour
> Clear `dependency_overrides` in fixture teardown so each test starts from a clean app.

? Which kind of test is best suited to catching a breaking change to the JSON shape of `OrderEvent` before consumers break?
- An end-to-end test through the Compose stack
* A contract test comparing the event's JSON Schema with a committed snapshot
- A load test
- A mock that asserts `publish` was called
> A schema snapshot turns an accidental breaking change into a visible diff in review.

@api
? An `async def` FastAPI endpoint calls `boto3` to upload to S3. Under load, latency rises for every endpoint on that worker. What's the fix?
- Increase `--workers` and leave the code alone
* Make that endpoint a plain `def` (runs in the thread pool) or call boto3 with `await asyncio.to_thread(...)`
- Switch boto3 to use HTTP/2
- Add `BackgroundTasks` to every endpoint
> boto3 blocks. Inside `async def` it stalls the event loop that every request on that worker shares.

? A client sends `{"quantity": "abc"}` to a FastAPI endpoint whose body model declares `quantity: int`. What does the client get?
- 400 with an HTML error page
* 422 with JSON describing which field failed and why
- 500 from a `ValueError`
- 200 with `quantity` set to 0
> Pydantic validates before the handler runs and FastAPI returns the errors as a 422.

? A Flask view works when called through the app, but a helper that reads `current_app.config` fails when imported by a script. Why?
- Flask 3 removed `current_app`
* `current_app` only works inside an application or request context, which a plain script doesn't push
- The config key is lowercase
- Blueprints can't use config
> Push a context with `with app.app_context():`, or pass config values in explicitly.

? Which pair correctly matches framework to production server?
- FastAPI with Gunicorn's sync workers; Flask with Uvicorn
* FastAPI (ASGI) with Uvicorn; Flask (WSGI) with Gunicorn
- Both run only on the built-in development servers
- FastAPI with uWSGI only
> ASGI apps need an ASGI server; WSGI apps need a WSGI server.

? Paying an order that's already been shipped should return which response from the API?
- 200 with the unchanged order
- 404 Not Found
- 422 Unprocessable Content
* 409 Conflict with a problem-details body explaining the invalid transition
> The request is valid and the order exists; it conflicts with the current state.

@postgres
? `GET /customers/{id}/orders?page=500` uses `OFFSET 10000 LIMIT 20` and gets slower the deeper the page. What's the standard fix?
- Add an index on `id` only
* Keyset (cursor) pagination: filter on the last row's `(created_at, id)` and use an index on `(customer_id, created_at)`
- Increase `work_mem`
- Cache every page in Redis
> OFFSET reads and discards all skipped rows. A keyset filter jumps straight to the right place in the index.

? Two workers must claim different pending jobs from a table without blocking each other. Which query fits?
- `SELECT ... FOR UPDATE NOWAIT`
* `SELECT ... FOR UPDATE SKIP LOCKED LIMIT 10`
- `SELECT ... FOR SHARE`
- `LOCK TABLE jobs IN EXCLUSIVE MODE`
> SKIP LOCKED skips rows another transaction holds, so each worker gets its own batch.

? You must add an index to a 200-million-row `orders` table in production with no write downtime. How?
- `CREATE INDEX` during a quiet hour
* `CREATE INDEX CONCURRENTLY`, outside a transaction (an Alembic `autocommit_block`)
- `REINDEX TABLE orders`
- Add the index to a replica and fail over
> A plain CREATE INDEX blocks writes for the whole build. CONCURRENTLY doesn't, at the cost of a slower build.

? A list endpoint runs one query for 50 orders, then 50 more queries for their items. What's the SQLAlchemy fix?
- Use `session.query()` instead of `select()`
* Add `.options(selectinload(OrderRow.items))` to the query
- Turn on `pool_pre_ping`
- Increase `pool_size` to 50
> That's the N+1 pattern from lazy loading. `selectinload` fetches all items in one extra query.

? Which column type should store "when the order was paid"?
- `timestamp without time zone` in local Sydney time
* `timestamptz`
- `varchar(32)` holding an ISO string
- `date`
> `timestamptz` stores an absolute instant. With SQLAlchemy, declare it as `DateTime(timezone=True)`.

@docker
? A Dockerfile has `COPY . .` followed by `RUN uv sync --locked`. Every code change reinstalls all dependencies. What's the fix?
- Use `--no-cache` on every build
* Copy `pyproject.toml` and `uv.lock` first, install dependencies, then copy the source and install the project
- Switch to an Alpine base image
- Add `.git` to the image
> The dependency layer stays cached until the lock file changes.

? ECS stops a task and the logs show no graceful shutdown; the container is killed after 30 seconds. The Dockerfile ends with `CMD uvicorn orderflow.api:app --host 0.0.0.0`. Why?
- Fargate doesn't send SIGTERM
* The shell form runs under `/bin/sh -c`, which doesn't forward SIGTERM to Uvicorn
- Uvicorn ignores SIGTERM unless `--reload` is set
- The health check failed
> Use the exec form (`CMD ["uvicorn", ...]`) so Uvicorn is PID 1 and receives the signal.

? Which two belong in a production Python image? (Choose two.)
* A non-root user set with `USER`
* Only the virtual environment and the files needed at runtime, copied from a build stage
- The `.env` file with local secrets
- Compilers and the uv cache
- The test suite and `.git` folder
> Small, non-root images with no secrets or build tools reduce both size and attack surface.

? In Docker Compose, the API container fails to connect to `localhost:5432`, while psql on the laptop connects fine. What's wrong?
- PostgreSQL needs `listen_addresses = '*'`
* Inside the Compose network, the database is reachable by service name, `db:5432`
- The port mapping must be `5432:5433`
- Compose doesn't support PostgreSQL
> `localhost` inside a container is the container itself.

? Your laptop is Apple Silicon and the ECS task definition says `cpu_architecture = "X86_64"`. Tasks fail with `exec format error`. What happened?
- The ECR repository is in the wrong region
* The image was built for arm64; build for the target platform with `docker buildx build --platform linux/amd64` (or switch the task to ARM64)
- Fargate doesn't support Python
- The task role is missing a permission
> Images are architecture-specific. Build what you deploy.

@messaging
? An SQS consumer's handler takes up to 2 minutes, and the queue's visibility timeout is 30 seconds. What happens?
- SQS waits for the delete before showing the message again
* The message becomes visible again during processing and another consumer handles it too
- The message goes straight to the DLQ
- SQS extends the timeout automatically
> Set the visibility timeout above the worst case, or extend it with `ChangeMessageVisibility` while working.

? A handler throws on one malformed message every time. With a redrive policy of `maxReceiveCount = 5`, what happens?
- The queue stops delivering all messages
* After 5 receives without deletion, SQS moves it to the dead-letter queue, and other messages keep flowing
- SQS deletes it after 5 tries
- The producer gets an error
> The DLQ isolates poison messages. Alarm on its depth and redrive after a fix.

? An API commits an order and then publishes to Kafka. A crash between the two loses events. Which pattern fixes it?
- Publish first, then commit
- Wrap both in a try/except and retry the publish
* Transactional outbox: write the event to an outbox table in the same transaction; a relay publishes it
- Use Kafka's `acks=all`
> You can't commit to PostgreSQL and Kafka atomically. The outbox makes the event part of the database transaction.

? A topic has 12 partitions and a consumer group has 3 consumers. Lag keeps growing. What's the quickest way to add parallelism?
- Add more partitions to a different topic
* Add consumers to the group, up to 12
- Commit offsets more often
- Lower the retention
> Each partition goes to one consumer in a group. With 12 partitions, up to 12 consumers can share the work.

? Which two statements about delivery guarantees are true? (Choose two.)
* SQS standard queues deliver at least once, so consumers must tolerate duplicates
* Committing a Kafka offset before processing gives at-most-once delivery
- Kafka transactions make writes to PostgreSQL exactly once
- SQS FIFO queues never deliver a message twice under any circumstances
- Idempotent producers remove the need for idempotent consumers
> Duplicates are normal in at-least-once systems. Kafka's exactly-once covers Kafka-to-Kafka processing only, and FIFO deduplication works within a 5-minute window.

@aws
? A worker on ECS gets `AccessDenied` when calling `s3:PutObject`. Where do you add the permission?
- The ECS execution role
* The task role, scoped to the bucket prefix the worker writes
- The bucket's ACL
- The ALB's security group
> Your code uses the task role. The execution role is for ECS pulling images, writing logs and reading injected secrets.

? A presigned GET URL generated with `ExpiresIn=604800` (7 days) under an ECS task role stops working after a few hours. Why?
- S3 limits presigned URLs to one hour
* The URL was signed with temporary credentials, and it stops working when they expire
- The bucket has versioning enabled
- The object was encrypted with SSE-S3
> Presigned URLs are only valid while the signing credentials are. Sign per request with short expiries.

? Users upload files of up to 50 MB. What's the best way to accept them in an ECS-hosted API?
- Stream them through the API to S3
- Raise the ALB body limit and store them on the task's disk
* Return a presigned POST with size and type conditions so the client uploads directly to S3
- Base64-encode them in a JSON body
> Direct uploads keep large bodies off your containers, and S3 enforces the conditions.

? A GitHub Actions workflow needs to deploy to AWS. What's the recommended way to give it credentials?
- An IAM user's access keys stored as repository secrets
* An IAM role trusted for GitHub's OIDC provider, restricted to the repository and branch, assumed with `configure-aws-credentials`
- The root account's credentials
- A long-lived session token in the workflow file
> OIDC gives short-lived credentials with no stored secret.

? Which alarm best tells you that order events are piling up because workers stopped?
- RDS `CPUUtilization`
- ALB `RequestCount`
* SQS `ApproximateAgeOfOldestMessage` on the main queue
- S3 `BucketSizeBytes`
> Queue age rises whenever consumers can't keep up or have stopped, and it maps directly to customer-visible delay.

@terraform
? Where should a team keep Terraform state for its AWS environments?
- In the git repository so it's reviewed
* In an encrypted, versioned S3 bucket with locking (`use_lockfile = true` on Terraform 1.10 and later)
- In each developer's working directory
- In a DynamoDB table only
> Remote, versioned and locked. DynamoDB-based locking is deprecated in favour of S3 native locking.

? A plan shows `-/+ resource "aws_db_instance" "main"` with `# forces replacement` next to `identifier`. What do you do?
* Stop: replacement destroys the database. Revert the change or plan a migration, and protect the resource with `prevent_destroy`
- Apply; Terraform snapshots the database first
- Run `terraform refresh` to clear the warning
- Add `-auto-approve`
> Replacing a stateful resource loses data unless you've planned for it.

? Five queues are defined with `count` from a list. Removing the first queue from the list makes Terraform plan to replace four queues. How should it have been written?
- With `depends_on`
* With `for_each` over a map or set keyed by queue name
- With five separate `count = 1` resources
- With a `dynamic` block
> `count` keys by index, so removing item 0 shifts every index. `for_each` keys by name.

? You rename `resource "aws_sqs_queue" "events"` to `"orders_events"`. How do you avoid destroying the queue?
- `terraform import`
* Add a `moved` block from the old address to the new one
- `terraform taint`
- Delete the state file and re-apply
> `moved` updates state addresses on the next plan, in every environment.

? Which value should never appear as a plain Terraform output?
- The ALB DNS name
- The SQS queue URL
* The database master password
- The ECR repository URL
> Secrets in outputs end up in logs and CI output. Keep them in Secrets Manager (RDS can manage the password) or mark outputs `sensitive = true`.
