---
lesson: 19
day: 7
title: A testing strategy that scales
summary: What to test at each level of a service like orderflow, fakes versus mocks, property-based tests with Hypothesis, async tests, time and HTTP in tests, parallel runs, flaky tests and Mypy across a large codebase.
time: 2 h
tools: [Pytest, Hypothesis, AnyIO pytest plugin, httpx ASGITransport, respx, pytest-xdist]
project: p7
---

## Why it matters

By now you can write tests. The next level, and a common senior-level interview topic, is designing a suite: which tests to write at which level, how to keep a few thousand of them fast and trustworthy, and how to stop flaky tests from eroding everyone's confidence.

## Key concepts

- **Most tests should be fast and isolated.** Push logic into plain functions and domain objects so it can be tested without HTTP, databases or AWS.
- **Fewer, broader tests at the edges** prove the wiring: the API with a real database, the worker with a real queue emulator.
- **Test doubles:**
  - a **fake** is a working lightweight implementation (`InMemoryOrders`);
  - a **stub** returns canned answers;
  - a **mock** records calls so you can assert on them.
  Prefer fakes for your own interfaces; mock only at the outer edges (email, payment providers), and assert on outcomes rather than call sequences.
- **Property-based testing** generates hundreds of inputs and checks rules that must always hold. It finds the edge cases you didn't think of.
- **Determinism:** inject the clock, seed randomness, never depend on test order or real network.

## Tutorial: the orderflow test plan

| Level | Runs against | Examples | Share of tests |
|---|---|---|---|
| Unit | Pure Python | Money arithmetic, status transitions, invoice rendering, event models | Most |
| API | `TestClient` with fake repositories | Status codes, validation, error mapping, auth | Many |
| Integration | PostgreSQL in Docker, moto | Repository queries, migrations, outbox and idempotency, S3 and SQS adapters | Some |
| Contract | JSON Schema snapshots | `OrderEvent` shape, OpenAPI document | A few |
| End to end | The Compose stack or a staging environment | Create, pay, invoice appears | A handful |

### Property-based tests with Hypothesis

```python
# tests/test_money_properties.py
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from orderflow.domain import LineItem, Money, Order

amounts = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("100000"), places=2,
                      allow_nan=False, allow_infinity=False)


@given(amounts, amounts)
def test_addition_is_commutative(a: Decimal, b: Decimal) -> None:
    assert Money(a) + Money(b) == Money(b) + Money(a)


@given(st.lists(st.tuples(amounts, st.integers(min_value=1, max_value=100)), max_size=30))
def test_total_equals_sum_of_lines(lines: list[tuple[Decimal, int]]) -> None:
    order = Order(customer_id="c-1",
                  items=[LineItem(f"SKU-{i}", qty, Money(p)) for i, (p, qty) in enumerate(lines)])
    expected = sum((p * qty for p, qty in lines), Decimal("0"))
    assert order.total().amount == expected.quantize(Decimal("0.01"))
```

When a property fails, Hypothesis shrinks the input to the smallest failing example and replays it on the next run.

### Time: inject a clock

```python
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

Clock = Callable[[], datetime]


def is_overdue(order: Order, now: Clock = lambda: datetime.now(UTC)) -> bool:
    return order.status is Status.PENDING and now() - order.created_at > timedelta(hours=24)


def test_pending_order_is_overdue_after_a_day() -> None:
    order = Order(customer_id="c-1", created_at=datetime(2026, 12, 1, tzinfo=UTC))
    assert is_overdue(order, now=lambda: datetime(2026, 12, 2, 1, tzinfo=UTC))
    assert not is_overdue(order, now=lambda: datetime(2026, 12, 1, 23, tzinfo=UTC))
```

Libraries such as `time-machine` or `freezegun` can patch the clock globally when you can't change the signature, but an injected clock is simpler and faster.

### Async endpoints and outbound HTTP

```python
import httpx
import pytest
import respx

from orderflow.demo_async import app


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_awaiting_endpoint() -> None:
    transport = httpx.ASGITransport(app=app)            # calls the app in-process, no server
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/awaiting")
    assert response.status_code == 200


@respx.mock
def test_credit_check_handles_timeouts() -> None:
    respx.get("http://billing/api/credit/c-1").mock(side_effect=httpx.ConnectTimeout("slow"))
    with pytest.raises(httpx.ConnectTimeout):
        httpx.get("http://billing/api/credit/c-1")
```

The `anyio` marker comes from the AnyIO pytest plugin, which is installed with FastAPI's dependencies; `pytest-asyncio` is the other common choice. `ASGITransport` doesn't run lifespan events, so set up any `app.state` the endpoint needs in the test, or use `TestClient` as a context manager for sync tests.

### Speed

- `pytest -n auto` (pytest-xdist) spreads tests across CPU cores. Integration tests then need one database per worker: use the `worker_id` fixture to name it (`orderflow_test_gw0`, `orderflow_test_gw1`, ...).
- `pytest --durations=10` lists the slowest tests.
- Session-scoped fixtures for expensive setup (containers, migrations); function-scoped transactions for isolation.

### Flaky tests

| Symptom | Usual cause | Fix |
|---|---|---|
| Fails around midnight or month end | Real clock | Inject or freeze time |
| Passes alone, fails in the full run | Shared state between tests (globals, a DB row, `dependency_overrides` not cleared) | Isolate with fixtures and rollback |
| Fails one run in fifty | Ordering assumptions (sets, dicts from the DB without `ORDER BY`), races with threads | Sort before asserting, wait on conditions rather than `sleep` |
| Fails only in CI | Network calls, timezone, missing env var | Block the network in tests, set `TZ=UTC`, use `monkeypatch.setenv` |

Quarantine a flaky test (mark it and open a ticket) the day you see it; don't let the team learn to ignore red builds.

### Mypy across a big codebase

- Strict for new packages; per-module overrides for old ones, tightened over time.
- Type-check the tests too. They're the first users of your APIs.
- Run Mypy in pre-commit and CI with the same configuration and the same version, pinned in the lock file.
- Treat `Any` from JSON, environment and SDK responses as untrusted: validate with Pydantic at the boundary.

## On the job

> "How would you test this?" in an interview is really "where would you put the seams?" Answer by moving logic out of handlers and adapters into pure functions, naming the few integration tests that prove the wiring, and saying how you keep the suite fast enough that people run it before every push.

## Hands-on lab (60 min)

1. `uv add --dev hypothesis respx pytest-xdist` and write the two property tests. Break `Money.rounded` (round half down) and watch Hypothesis find a counterexample.
2. Refactor one time-dependent function to take a clock and test both sides of the boundary.
3. Run the whole suite with `-n auto` and `--durations=10`. Make the integration fixtures use one database per xdist worker.
4. Write a contract test: compare `OrderEvent.model_json_schema()` with a JSON file in `tests/contracts/`, and regenerate the file deliberately when the change is intended.

## Check yourself

```quiz
? Which test double is best for your own `OrderRepository` interface in API tests?
- A mock that asserts `add` was called once with exact arguments
* A fake: a small in-memory implementation that behaves like the real one
- No double; always use the real database
- A stub that returns `None` for every call
> Fakes test behaviour and survive refactoring. Mocks that pin call sequences make every refactor break tests.

? A test passes alone but fails when the whole suite runs. What's the most likely cause?
- The test is too slow
* State leaks between tests, such as a global, a leftover database row or an override not cleared
- Pytest runs tests in random order by default
- Coverage is too low
> Isolation problems show up only in combination. Look for shared mutable state.

? What does Hypothesis do when it finds a failing input?
- Stops and prints a random example
* Shrinks it to a minimal failing example and remembers it for future runs
- Retries until the test passes
- Marks the test as flaky
> Shrinking turns a messy random failure into a clear, reproducible case.

? Why inject a clock instead of calling `datetime.now()` inside business logic?
- `datetime.now()` is slow
* Tests can set the time exactly, making time-dependent rules deterministic and easy to cover at the boundaries
- Mypy rejects `datetime.now()`
- It avoids time zones
> Hidden dependencies on the real clock are a top source of flaky tests.
```

## Go deeper

- [Hypothesis quick start](https://hypothesis.readthedocs.io/en/latest/quickstart.html)
- [FastAPI: async tests](https://fastapi.tiangolo.com/advanced/async-tests/)
- [respx](https://lundberg.github.io/respx/)
- [pytest-xdist](https://pytest-xdist.readthedocs.io/)
- [Martin Fowler: mocks aren't stubs](https://martinfowler.com/articles/mocksArentStubs.html)

---
lesson: 20
day: 7
title: Production readiness - performance, security, resilience, operations
summary: Find real bottlenecks, close the common API security holes, set timeouts and idempotency keys, choose the alarms that matter, and work through an incident on orderflow.
time: 2 h
tools: [py-spy, OWASP API Top 10, botocore Config, idempotency keys, CloudWatch alarms, OpenTelemetry]
project: p7
---

## Why it matters

"Competent" on a platform team means people trust you with production: your changes don't page anyone at 3 a.m., and when something breaks you can find out why. This lesson collects the habits that separate code that works from a service that runs.

## Key concepts

- **Performance:** measure before changing anything. In a typical Python service, latency is dominated by the database and other network calls, not Python itself.
- **Security:** most API breaches aren't clever. They're missing authorisation checks on objects, unvalidated input, leaked secrets and over-broad IAM.
- **Resilience:** every network call has a timeout; retries are bounded, jittered and only for idempotent operations; clients can safely retry `POST` with an idempotency key.
- **Observability:** logs say what happened, metrics say how much and how fast, traces say where the time went across services.
- **Operations:** alarms on symptoms customers feel, dashboards for diagnosis, runbooks for known failures.

## Performance

1. **Find the slow endpoint** from ALB metrics (`TargetResponseTime` p95 and p99) or traces.
2. **Count queries per request** (SQLAlchemy `echo`, or a counter in tests). N+1 is the most common cause.
3. **Check the plan** of the slowest query with `EXPLAIN (ANALYZE, BUFFERS)`; add or fix an index.
4. **Look for pool waits**: `QueuePool limit ... reached` means connections are held too long or there aren't enough.
5. **Profile CPU** only if the process is CPU-bound: `py-spy top --pid <pid>` or `py-spy record -o profile.svg --pid <pid>` works on a running container without code changes.
6. **Load test** with Locust or k6 against staging, watching p95 and error rate as concurrency rises.

Caching (ElastiCache for Redis or Valkey) helps read-heavy endpoints, but every cache needs an invalidation story. Start with HTTP caching headers and database indexes.

## Security: the OWASP API Top 10 in practice

The number one API risk is **broken object-level authorisation**: the endpoint checks that you're logged in, but not that the order is yours.

```python
@router.get("/orders/{order_id}")
def get_order(order_id: UUID, repo: Repo, user: CurrentUser) -> OrderOut:
    order = repo.get(order_id)
    if order is None or order.customer_id != user.customer_id:
        raise HTTPException(status_code=404, detail="order not found")   # 404 hides existence
    return OrderOut.from_domain(order)
```

| Risk | In orderflow |
|---|---|
| Object-level authorisation | Every lookup by ID checks ownership (above) |
| Authentication | Verify JWT signature, issuer, audience and expiry; never trust a user ID from the body |
| Property-level exposure | Response models list fields explicitly (`OrderOut`), so internal columns never leak |
| Resource consumption | Limits on page size, body size and item count (Pydantic), rate limits at AWS WAF or the ALB |
| Injection | Parameterised SQL only; no `eval`, no shell with user input |
| Secrets | Secrets Manager, never in code, images, logs or Terraform outputs |
| Dependencies | `uv lock --upgrade` on a schedule, `pip-audit` in CI, ECR image scanning |
| Least privilege | Task role scoped to one queue and one bucket prefix |

## Resilience

**Timeouts everywhere.** boto3's defaults are generous (60-second connect and read). Set your own, and remember long polling:

```python
import boto3
from botocore.config import Config

API_AWS = Config(connect_timeout=2, read_timeout=5, retries={"mode": "standard", "max_attempts": 4})
WORKER_SQS = Config(connect_timeout=2, read_timeout=30, retries={"mode": "standard"})  # > 20 s long poll

s3 = boto3.client("s3", config=API_AWS)
sqs = boto3.client("sqs", config=WORKER_SQS)
```

**Idempotency keys on create.** A mobile client times out and retries `POST /orders`. Without protection the customer gets two orders:

```python
from fastapi import Header, Response
from sqlalchemy.exc import IntegrityError


@app.post("/orders", status_code=201)
def create_order(
    body: OrderIn, session: DbSession, response: Response,
    idempotency_key: Annotated[str | None, Header(max_length=128)] = None,   # "Idempotency-Key"
) -> OrderOut:
    if idempotency_key:
        existing = find_by_idempotency_key(session, idempotency_key)
        if existing is not None:
            response.status_code = 200                # same answer as the first time
            return OrderOut.from_domain(existing)
    order = build_order(body)
    SqlOrders(session).add(order, idempotency_key=idempotency_key)
    try:
        session.commit()
    except IntegrityError:                             # a concurrent retry won the race
        session.rollback()
        existing = find_by_idempotency_key(session, idempotency_key or "")
        if existing is None:
            raise
        response.status_code = 200
        return OrderOut.from_domain(existing)
    return OrderOut.from_domain(order)
```

The unique constraint on `orders.idempotency_key` from day 3 is what makes this safe under concurrency.

**Degrade, don't collapse.** If the invoice service is down, orders should still be taken; the queue absorbs the backlog. Put non-essential calls behind short timeouts and fallbacks, and consider a circuit breaker for a dependency that fails slowly.

## Observability

- **Logs:** JSON with request ID, order ID and message ID (day 4).
- **Metrics:** RED for every service: **R**ate, **E**rrors, **D**uration. ALB, ECS, RDS and SQS publish most of these to CloudWatch already; add business metrics such as orders created per minute (CloudWatch embedded metric format logs, or the OpenTelemetry SDK).
- **Traces:** OpenTelemetry auto-instrumentation for FastAPI, SQLAlchemy, botocore and httpx sends spans to AWS X-Ray or another backend through the AWS Distro for OpenTelemetry collector, so one trace follows a request from the ALB through the database and onto the queue.

### The alarms that matter

| Alarm | Metric |
|---|---|
| API errors | ALB `HTTPCode_Target_5XX_Count` as a share of requests |
| API slow | ALB `TargetResponseTime` p95 or p99 |
| Nothing healthy | Target group `HealthyHostCount` below the minimum |
| Work not flowing | SQS `ApproximateAgeOfOldestMessage` on the main queue |
| Work failing | SQS `ApproximateNumberOfMessagesVisible` on the DLQ above 0 |
| Database under pressure | RDS `CPUUtilization`, `DatabaseConnections`, `FreeStorageSpace` |
| Kafka consumers behind | Consumer group lag (MSK publishes it to CloudWatch) |

## Incident walkthrough: "customers aren't getting invoices"

1. **Scope it.** Since when? All customers or some? Check the deploy history: did anything ship?
2. **Follow the flow.** Are orders being paid (API logs, `orders` table)? Is the outbox draining (`SELECT count(*), min(created_at) FROM outbox WHERE sent_at IS NULL`)? Is the queue's oldest message getting older? Is the DLQ filling?
3. **Look at the worker.** Running tasks and their stopped reasons; error logs filtered by `message_id`.
4. **Mitigate first.** Roll back the last deploy if it lines up, or scale the worker if it's a backlog. Customers care about invoices arriving, not the root cause.
5. **Fix, then replay.** Deploy the fix, redrive the DLQ, confirm the queue age falls to normal.
6. **Write it up** without blame: timeline, impact, root cause, what detected it, and actions (an alarm that would have caught it sooner is usually one).

## On the job

> In your first weeks, read the team's runbooks and recent postmortems, find the dashboards, and ask to shadow on-call. You'll learn the real architecture faster than from any diagram.

## Hands-on lab (60 min)

1. Add the idempotency-key logic to `POST /orders` and test it: two identical requests with the same key create one order; the second gets 200.
2. Add the ownership check behind a fake `CurrentUser` dependency and a test that another customer's order returns 404.
3. Add `botocore` `Config` objects to the API and worker clients and a test that the worker's read timeout exceeds the long-poll wait.
4. Write the CloudWatch alarm for DLQ depth in Terraform (`aws_cloudwatch_metric_alarm` on `ApproximateNumberOfMessagesVisible`, dimension `QueueName`).
5. Write a one-page runbook for "invoices not arriving" in your orderflow repository.

## Check yourself

```quiz
? `GET /orders/{id}` checks the caller is authenticated but not that the order belongs to them. Which OWASP API risk is this?
* Broken object-level authorisation
- Injection
- Security misconfiguration
- Unrestricted resource consumption
> It's the most common and most damaging API flaw. Check ownership on every object lookup.

? The worker uses long polling with `WaitTimeSeconds=20` and a boto3 `read_timeout` of 5 seconds. What happens?
- Messages are received faster
* Receives time out and are retried, wasting calls and logging errors, because the read timeout is shorter than the long poll
- SQS shortens the wait to 5 seconds automatically
- Nothing; the settings are unrelated
> The client's read timeout must be longer than the time SQS is allowed to hold the request open.

? A client retries `POST /orders` after a timeout. How do you prevent a duplicate order?
- Ask clients not to retry
- Use a FIFO queue
* Accept an `Idempotency-Key` header, store it with a unique constraint, and return the original order on a repeat
- Make the endpoint `PUT`
> The unique constraint handles even concurrent retries; the client always gets the same result.

? Invoices stopped arriving an hour ago, just after a deploy. What do you do first?
- Start reading the worker's code for the bug
* Mitigate: roll back the deploy (or otherwise restore service), then investigate
- Delete the DLQ to clear errors
- Restart the database
> Restore service first; the root cause can wait for the postmortem.
```

## Go deeper

- [OWASP API Security Top 10 (2023)](https://owasp.org/API-Security/editions/2023/en/0x11-t10/)
- [AWS Builders' Library: making retries safe with idempotent APIs](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/)
- [botocore configuration](https://botocore.amazonaws.com/v1/documentation/api/latest/reference/config.html)
- [py-spy](https://github.com/benfred/py-spy)
- [OpenTelemetry Python](https://opentelemetry.io/docs/languages/python/)
- [Recommended CloudWatch alarms](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Best_Practice_Recommended_Alarms_AWS_Services.html)

---
lesson: 21
day: 7
title: Interview readiness for this role
summary: How the interviews usually run, Python coding practice with a worked example, a system design walkthrough on AWS, quick-fire technical questions, stories from your 19 years, and questions to ask them.
time: 2 h
tools: [Python coding, system design, STAR stories, orderflow as a portfolio]
project: p7
---

## Why it matters

You now have the skills and a working project that touches every item in the job post. This lesson turns that into interview performance: answering clearly, showing judgement, and using orderflow as evidence instead of claims.

## How the process usually runs

| Stage | What they're checking | How to prepare |
|---|---|---|
| Recruiter or hiring-manager screen | Fit, motivation, salary range, notice period | A 60-second story: who you are, why this platform, what you built this week |
| Coding (live or take-home) | Idiomatic Python, tests, clarity under time pressure | Practise below; always add a couple of tests |
| System design | Trade-offs, AWS building blocks, failure handling | The walkthrough below; draw boxes, talk numbers |
| Technical deep dive | Real experience with the stack | Walk through orderflow and one production story |
| Behavioural | Collaboration, ownership, handling incidents and disagreement | Five STAR stories ready |

## Python coding: habits that score

- Clarify inputs, outputs and edge cases before typing.
- Start with a correct, simple solution; say its complexity; then improve if asked.
- Use the standard library well: `collections` (`Counter`, `defaultdict`, `deque`, `OrderedDict`), `heapq`, `bisect`, `itertools`, `functools.lru_cache`, `dataclasses`.
- Type hints and a few `pytest` tests, even in a live session, show how you'd work on the team.

A typical backend-flavoured exercise is a rate limiter:

```python
# token_bucket.py
import time
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class TokenBucket:
    rate: float                                   # tokens added per second
    capacity: float                               # burst size
    clock: Callable[[], float] = time.monotonic   # injectable for tests
    tokens: float = field(init=False)
    updated: float = field(init=False)

    def __post_init__(self) -> None:
        self.tokens = self.capacity
        self.updated = self.clock()

    def allow(self, cost: float = 1.0) -> bool:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now
        if self.tokens >= cost:
            self.tokens -= cost
            return True
        return False


def test_bucket_allows_a_burst_then_refills() -> None:
    now = [0.0]
    bucket = TokenBucket(rate=1, capacity=2, clock=lambda: now[0])
    assert bucket.allow() and bucket.allow()      # burst of 2
    assert not bucket.allow()                     # empty
    now[0] = 1.0                                  # one second later: one token back
    assert bucket.allow()
    assert not bucket.allow()
```

Then talk about the follow-ups an interviewer will ask: one bucket per API key in a `dict` (and evicting idle ones), thread safety (a `threading.Lock` around `allow`), and many processes or containers (move the state to Redis or let AWS WAF do it).

More practice in the same spirit: group log lines by request ID and find the slowest; merge overlapping time ranges; an LRU cache with `OrderedDict`; top-k products by revenue with `heapq`; parse a CSV of orders into typed objects and report bad rows; retry a function with exponential backoff and jitter.

## System design walkthrough

**Prompt:** "Customers upload receipts (images or PDFs, up to 20 MB). We extract the data and show it in their account. Design it on AWS."

1. **Requirements** (ask, then write them down): uploads per day and at peak, acceptable delay until data appears, retention, privacy, whether results can be reprocessed.
2. **Estimate:** say 200,000 uploads a day at about 2 MB is 400 GB a day; a peak of 20 a second. This tells you bodies must bypass the API.
3. **API:** `POST /receipts` returns a receipt ID and a presigned POST (size and type limits); `GET /receipts/{id}` returns status and extracted data.
4. **Flow:**

```text
Client --presigned POST--> S3 uploads/ --event--> SQS --> worker tasks (ECS) --> extraction
   |                                              |           |--> PostgreSQL (status, data)
   +--> API (ECS behind ALB) <--------------------+           |--> S3 results/ (large output)
                                                   DLQ <------+ (after N failures)
```

5. **Deep dives the interviewer will pick:**
   - *Duplicates:* S3 events and SQS are at least once, so the worker is idempotent: the receipt ID is the key, status changes are conditional updates.
   - *Failures:* retries with backoff for transient errors; DLQ plus alarm for poison files; a reprocess endpoint that re-enqueues.
   - *Scale:* workers autoscale on queue depth or age; the API stays small because uploads go straight to S3.
   - *Security:* private bucket, presigned URLs with short expiry, per-customer prefixes, ownership checks on every read, encryption, least-privilege task roles.
   - *Cost:* lifecycle rules move originals to cheaper storage after 30 days; Fargate Spot for workers if interruption is acceptable.
   - *Observability:* queue age, DLQ depth, processing time per receipt, extraction error rate.
6. **Evolution:** if several teams need receipt events, publish `receipt.processed` to SNS or Kafka instead of each team polling the database.

Use the same frame (requirements, estimates, API, data, flow, deep dives, evolution) for any design question.

## Quick-fire technical questions

| Question | A strong answer mentions |
|---|---|
| `async def` vs `def` in FastAPI? | Event loop vs thread pool; blocking calls in async freeze the worker |
| What does Mypy strict add? | Every function typed, no implicit `Any`, generics parameterised, unused ignores flagged |
| Fixture scopes? | function, class, module, package, session; yield for teardown; expensive setup at session scope |
| Prevent a lost update? | Conditional `UPDATE ... WHERE`, `SELECT ... FOR UPDATE`, or a version column |
| N+1 queries? | Lazy loading in a loop; fix with `selectinload` or `joinedload` |
| Zero-downtime column rename? | Expand and contract over several releases |
| SQS visibility timeout? | Hidden while processing, reappears if not deleted; set above worst-case time; DLQ after max receives |
| SQS vs Kafka? | Queue vs log, replay, consumer groups, ordering per key, operational cost |
| Exactly once? | At-least-once delivery plus idempotent consumers; Kafka transactions only within Kafka |
| Outbox pattern? | Event written in the same DB transaction, relayed later; consumers deduplicate |
| Presigned URL expiry? | `ExpiresIn` or the signing credentials' expiry, whichever is first |
| Task role vs execution role? | Your code's permissions vs ECS pulling images, logs and secrets |
| Terraform state? | Remote, encrypted, versioned, locked; never in git |
| `forces replacement` in a plan? | Destroy and recreate; dangerous for stateful resources; `prevent_destroy` |
| Small, safe Docker image? | Multi-stage, slim base, dependency layer cached, non-root, no secrets, exec-form CMD |
| GIL? | One thread runs bytecode at a time; fine for I/O with threads or asyncio; processes for CPU |

Use the [practice exam](../practice/readiness.html) on this site to rehearse these under time pressure.

## Stories from 19 years

Prepare five stories in **STAR** form (Situation, Task, Action, Result), each under two minutes, with numbers where you can:

1. A production incident you led or helped resolve, and what changed afterwards.
2. A design decision you made and the trade-off you accepted.
3. A disagreement with a colleague or stakeholder and how it ended.
4. Improving a legacy system without stopping the business (your migration and modernisation experience is valuable here).
5. Learning a new stack quickly: this week, with orderflow as the result.

Be straightforward about where your Python production experience is newer: "My core strength is 19 years of building and running production systems. I've spent focused time on this exact stack, and here's the service I built with it, with tests, typed code, Terraform and a CI pipeline."

## Questions to ask them

- What does a typical change look like from ticket to production, and how long does it take?
- How is on-call organised, and what were the last couple of incidents about?
- Where does the platform hurt most right now: tests, deploys, data, or something else?
- SQS or Kafka (or both): what decides which a new service uses?
- How strict is Mypy across the codebase today, and is there a plan to tighten it?
- What would make someone in this role successful after 90 days?

## A 30-60-90 plan you can describe

- **30 days:** local environment running, first changes merged, on-call shadowing, runbooks and dashboards read.
- **60 days:** owning a feature end to end, including Terraform and alarms; a small improvement to tests or CI.
- **90 days:** on the on-call rotation; leading a design discussion; one measurable reliability or performance improvement.

## Hands-on lab (75 min)

1. Do the token bucket from a blank file in 25 minutes, with tests and types. Then add a per-key limiter.
2. Talk through the receipt design out loud for 30 minutes with a timer, drawing it on paper. Record yourself if you can.
3. Write your five STAR stories as bullet points.
4. Take the job-readiness practice exam in exam mode and revisit any lesson where you scored under 80%.
5. Update orderflow's README: architecture diagram, how to run it, what you'd do next. It's your portfolio piece.

## Check yourself

```quiz
? In a system design interview, what should you do before drawing any boxes?
- Pick the database
* Clarify requirements and rough numbers (volume, latency, data size), because they drive every choice after
- Write the API code
- List every AWS service you know
> Estimates such as "400 GB a day" immediately rule designs in or out.

? Why should large uploads go to S3 through a presigned URL rather than through the API?
- S3 is the only place that can store PDFs
* It keeps large bodies off the API containers, so they stay small and fast, and S3 enforces size and type limits
- Presigned URLs never expire
- The ALB can't accept uploads
> The API only signs; S3 receives the bytes and triggers processing.

? Your token bucket must work across six API containers. What changes?
- Nothing; each container's dict is enough
* Shared state is needed, such as Redis with an atomic script, or the limit moves to the edge (AWS WAF rate rules)
- Use a bigger capacity
- Add a lock
> Per-process state gives each container its own limit, six times too generous.

? An interviewer asks about a production incident. What makes a strong answer?
- Blaming the team that caused it
- Describing the code in detail
* A clear STAR story: the impact, what you did first to restore service, the root cause, and what changed so it wouldn't recur
- Saying you've never had one
> Interviewers listen for calm prioritisation, ownership and learning.
```

## Go deeper

- [AWS Well-Architected Framework](https://docs.aws.amazon.com/wellarchitected/latest/framework/welcome.html)
- [Amazon Builders' Library](https://aws.amazon.com/builders-library/)
- [Python standard library: collections](https://docs.python.org/3/library/collections.html)
- [System design primer](https://github.com/donnemartin/system-design-primer)
