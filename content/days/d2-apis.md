---
lesson: 4
day: 2
title: Building an HTTP API with FastAPI
summary: Path operations, Pydantic v2 request and response models, dependency injection, error handling, settings and tests, applied to the orderflow API.
time: 2 h
tools: [FastAPI, Pydantic 2, pydantic-settings, Uvicorn, TestClient]
project: p2
---

## Why it matters

FastAPI is the most common choice for new Python services, and Flask runs a great many existing ones; the job post names both. FastAPI's appeal is that one set of type hints drives request validation, response serialisation, the OpenAPI document and your editor's autocomplete. You'll be productive in it within a day if you understand three ideas: Pydantic models at the edges, dependencies for everything shared, and the difference between `def` and `async def` (lesson 5).

## Key concepts

- **Path operations** are functions decorated with `@app.get`, `@app.post` and so on. Path parameters, query parameters and the JSON body are all declared as typed function parameters.
- **Pydantic models** validate input (`OrderIn`) and shape output (`OrderOut`). Invalid input gets an automatic **422** response listing every problem. The return type annotation becomes the response model, so fields you don't declare never leak.
- **Dependencies** (`Depends`) inject anything a handler needs: a repository, a database session, settings, the current user. Tests swap them with `app.dependency_overrides`.
- **`Annotated`** keeps types and FastAPI metadata together: `limit: Annotated[int, Query(ge=1, le=100)] = 20`.
- **Status codes that matter:** 200 OK, 201 Created (with the new resource), 204 No Content, 400 Bad Request, 401 Unauthorized (no or bad credentials), 403 Forbidden (known caller, not allowed), 404 Not Found, 409 Conflict (state clash), 422 Unprocessable (validation), 429 Too Many Requests, 500 and 503.
- **OpenAPI for free:** `/docs` (Swagger UI) and `/openapi.json` are generated from your code.

## Tutorial: the orderflow API

```bash
uv add "fastapi[standard]" pydantic-settings
```

```python
# src/orderflow/schemas.py
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field

from orderflow.domain import Order, Status


class LineItemIn(BaseModel):
    sku: str = Field(min_length=1, max_length=64)
    quantity: int = Field(gt=0, le=1000)
    unit_price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)


class OrderIn(BaseModel):
    customer_id: str = Field(min_length=1, max_length=64)
    items: list[LineItemIn] = Field(min_length=1, max_length=100)


class OrderOut(BaseModel):
    id: UUID
    customer_id: str
    status: Status
    total: Decimal
    created_at: datetime

    @classmethod
    def from_domain(cls, order: Order) -> OrderOut:
        return cls(id=order.id, customer_id=order.customer_id, status=order.status,
                   total=order.total().amount, created_at=order.created_at)
```

```python
# src/orderflow/api.py
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from orderflow.domain import InvalidTransition, LineItem, Money, Order
from orderflow.repository import InMemoryOrders, OrderRepository
from orderflow.schemas import OrderIn, OrderOut

app = FastAPI(title="orderflow", version="0.1.0")
_orders = InMemoryOrders()                     # replaced by PostgreSQL on day 3


def get_repo() -> OrderRepository:
    return _orders


Repo = Annotated[OrderRepository, Depends(get_repo)]


@app.post("/orders", status_code=status.HTTP_201_CREATED)
def create_order(body: OrderIn, repo: Repo) -> OrderOut:
    order = Order(
        customer_id=body.customer_id,
        items=[LineItem(i.sku, i.quantity, Money(i.unit_price)) for i in body.items],
    )
    repo.add(order)
    return OrderOut.from_domain(order)


@app.get("/orders/{order_id}")
def get_order(order_id: UUID, repo: Repo) -> OrderOut:
    order = repo.get(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    return OrderOut.from_domain(order)


@app.get("/customers/{customer_id}/orders")
def list_orders(
    customer_id: str, repo: Repo, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> list[OrderOut]:
    return [OrderOut.from_domain(o) for o in repo.list_for_customer(customer_id, limit)]


@app.post("/orders/{order_id}/pay")
def pay_order(order_id: UUID, repo: Repo) -> OrderOut:
    order = repo.get(order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order not found")
    order.pay()                                 # may raise InvalidTransition
    repo.add(order)
    return OrderOut.from_domain(order)


@app.exception_handler(InvalidTransition)
async def on_invalid_transition(request: Request, exc: InvalidTransition) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        media_type="application/problem+json",   # RFC 9457 problem details
        content={"type": "about:blank", "title": "Conflict", "status": 409, "detail": str(exc)},
    )
```

Run it and open `http://127.0.0.1:8000/docs`:

```bash
uv run fastapi dev src/orderflow/api.py      # auto-reload for development
```

Two details that surprise people:

- **Decimals come back as JSON strings**: `"total": "19.98"`. Pydantic 2 does this on purpose so money keeps its precision; clients should parse it as a decimal, not a float.
- **The domain stays framework-free.** The API converts `OrderIn` to domain objects and domain objects to `OrderOut`. When the database arrives tomorrow, only `get_repo` changes.

### Settings from the environment

```python
# src/orderflow/settings.py
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ORDERFLOW_", env_file=".env")

    database_url: str = "postgresql+psycopg://app:dev@localhost:5432/orderflow"
    events_queue: str = "orderflow-events"     # a queue name; the URL is looked up at startup
    invoice_bucket: str = "orderflow-invoices"
    api_key: str = "dev-only-key"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()                           # ORDERFLOW_DATABASE_URL etc. override defaults
```

### Routers and a simple API key

As the service grows, split routes with `APIRouter(prefix="/orders", tags=["orders"])` and `app.include_router(router)`. Dependencies can guard a whole router:

```python
import secrets

from fastapi import APIRouter
from fastapi.security import APIKeyHeader

api_key_header = APIKeyHeader(name="X-API-Key")


def require_api_key(
    key: Annotated[str, Depends(api_key_header)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> None:
    if not secrets.compare_digest(key, settings.api_key):   # constant-time comparison
        raise HTTPException(status_code=401, detail="invalid API key")


router = APIRouter(prefix="/orders", tags=["orders"], dependencies=[Depends(require_api_key)])
```

For user-facing APIs you'd verify a JWT from your identity provider (Cognito, Auth0, Entra ID) in the same kind of dependency, and return the user object for handlers to use.

### Testing the API

```python
# tests/test_api.py
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from orderflow.api import app, get_repo
from orderflow.repository import InMemoryOrders

NEW_ORDER = {"customer_id": "c-1", "items": [{"sku": "A", "quantity": 2, "unit_price": "9.99"}]}


@pytest.fixture
def client() -> Iterator[TestClient]:
    repo = InMemoryOrders()                     # a fresh fake per test
    app.dependency_overrides[get_repo] = lambda: repo
    with TestClient(app) as c:                  # "with" also runs startup and shutdown
        yield c
    app.dependency_overrides.clear()


def test_create_then_fetch(client: TestClient) -> None:
    created = client.post("/orders", json=NEW_ORDER)
    assert created.status_code == 201
    assert created.json()["total"] == "19.98"
    fetched = client.get(f"/orders/{created.json()['id']}")
    assert fetched.json()["status"] == "pending"


def test_rejects_an_order_with_no_items(client: TestClient) -> None:
    response = client.post("/orders", json={"customer_id": "c-1", "items": []})
    assert response.status_code == 422


def test_paying_twice_is_a_conflict(client: TestClient) -> None:
    order_id = client.post("/orders", json=NEW_ORDER).json()["id"]
    assert client.post(f"/orders/{order_id}/pay").status_code == 200
    assert client.post(f"/orders/{order_id}/pay").status_code == 409
```

## On the job

> Resist putting business rules in route handlers. A handler should parse input, call one domain or service function, and map the result or exception to HTTP. That keeps the rules testable without HTTP and lets the queue worker on day 5 reuse them.

## Hands-on lab (60 min)

1. Build `schemas.py`, `settings.py` and `api.py` as above, with the `InMemoryOrders` repository from lesson 2 in `repository.py`.
2. Add `POST /orders/{id}/cancel` and `POST /orders/{id}/ship` with the same 404 and 409 behaviour.
3. Add cursor pagination to the customer listing: return `{"items": [...], "next_cursor": "..."}` where the cursor encodes the last `created_at` and `id`.
4. Write the three tests above plus tests for cancel, ship and pagination. Run Mypy strict on everything.
5. Open `/docs`, try the endpoints, and download `/openapi.json`. Notice that the `422` schema and your field limits are documented automatically.

## Check yourself

```quiz
? A client posts an order whose quantity is `-3`. With `quantity: int = Field(gt=0)` in the model, what does FastAPI return?
- 400 with a plain-text message
* 422 with a JSON list of validation errors, before your handler runs
- 500, because the domain raises ValueError
- 201, then the domain fixes the value
> Pydantic validates the body before the handler is called and FastAPI turns failures into a 422 response.

? How do you replace the real repository with a fake in tests without changing the application code?
* `app.dependency_overrides[get_repo] = lambda: fake_repo`
- Monkeypatch the `Depends` function
- Set an environment variable
- Subclass FastAPI in the test
> Dependency overrides exist for exactly this. Clear them after each test.

? Paying an order that is already paid should return which status code?
- 400 Bad Request
- 404 Not Found
* 409 Conflict
- 422 Unprocessable Content
> The request is well formed and the order exists, but it clashes with the order's current state.

? What does the return annotation `-> OrderOut` on a path operation do?
- Nothing at runtime; it's only for Mypy
* FastAPI uses it as the response model: it validates and serialises the result and documents it in OpenAPI
- It forces a 201 status code
- It disables automatic JSON conversion
> Since FastAPI 0.89 the return annotation doubles as `response_model`, so undeclared fields never leak.
```

## Go deeper

- [FastAPI tutorial: user guide](https://fastapi.tiangolo.com/tutorial/)
- [Dependencies](https://fastapi.tiangolo.com/tutorial/dependencies/) and [testing dependencies with overrides](https://fastapi.tiangolo.com/advanced/testing-dependencies/)
- [Settings and environment variables](https://fastapi.tiangolo.com/advanced/settings/)
- [Pydantic 2 fields and validation](https://docs.pydantic.dev/latest/concepts/fields/)
- [RFC 9457: problem details for HTTP APIs](https://www.rfc-editor.org/rfc/rfc9457)

---
lesson: 5
day: 2
title: Async Python without the traps
summary: How the event loop works, when async def helps and when it blocks every request, calling sync libraries from async code, timeouts, middleware and running FastAPI in production.
time: 2 h
tools: [asyncio, httpx, Starlette middleware, contextvars, Uvicorn]
project: p2
---

## Why it matters

The most common FastAPI production bug is a blocking call inside an `async def` endpoint. Everything works in development, then under load every request queues behind one slow call. Interviewers love this topic because it separates people who copied a tutorial from people who understand the runtime.

## Key concepts

- **One thread, one event loop.** `async def` functions are coroutines. At each `await`, the coroutine pauses and the loop runs something else. Nothing else runs while a coroutine is busy *without* awaiting.
- **Blocking calls freeze the loop:** `time.sleep`, `requests.get`, `boto3` calls, sync database drivers, heavy CPU work. Inside `async def` these stall every request on that worker.
- **FastAPI's rule:** an `async def` endpoint runs on the event loop. A plain `def` endpoint runs in a **thread pool** (AnyIO's default limit is 40 threads), so blocking code there is fine up to that limit.
- **So:** use `async def` only when everything you call is awaitable (httpx's `AsyncClient`, async SQLAlchemy with psycopg or asyncpg, aioboto3). Otherwise use `def`. Mixing is allowed per endpoint.
- **Concurrency inside one request:** `asyncio.gather` or a `TaskGroup` runs several awaits at once, and `asyncio.timeout()` caps them.
- **Calling sync code from async:** `await asyncio.to_thread(fn, *args)` moves it to a thread.

| You call | In `async def` | In `def` |
|---|---|---|
| `await client.get(...)` (httpx async) | Correct | Not possible |
| `requests.get(...)` / boto3 / sync SQLAlchemy | Blocks the loop | Fine (thread pool) |
| `await asyncio.to_thread(boto3_call, ...)` | Fine | Not needed |
| CPU-heavy loop for 2 s | Blocks the loop | Ties up a thread; better in a worker process or queue |

## Tutorial: see the difference

```python
# src/orderflow/demo_async.py
import asyncio
import time

from fastapi import FastAPI

app = FastAPI()


@app.get("/blocking")
async def blocking() -> dict[str, str]:
    time.sleep(1)                  # wrong: freezes the event loop for 1 s
    return {"ok": "but slow for everyone"}


@app.get("/threaded")
def threaded() -> dict[str, str]:
    time.sleep(1)                  # fine: plain def runs in the thread pool
    return {"ok": "yes"}


@app.get("/awaiting")
async def awaiting() -> dict[str, str]:
    await asyncio.sleep(1)         # fine: yields to the loop while waiting
    return {"ok": "yes"}
```

Fire ten requests at each endpoint at once:

```python
# scripts/hammer.py
import asyncio
import sys
import time

import httpx


async def main(path: str) -> None:
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=30) as client:
        start = time.perf_counter()
        await asyncio.gather(*(client.get(path) for _ in range(10)))
        print(f"{path}: 10 requests in {time.perf_counter() - start:.1f} s")


asyncio.run(main(sys.argv[1]))
```

```bash
uv run uvicorn orderflow.demo_async:app          # one worker process
uv run python scripts/hammer.py /blocking         # about 10 s: requests ran one after another
uv run python scripts/hammer.py /threaded         # about 1 s
uv run python scripts/hammer.py /awaiting         # about 1 s
```

### Calling two services at once, with a deadline

Create one `httpx.AsyncClient` for the life of the app (it pools connections), and give every call a timeout:

```python
import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.http = httpx.AsyncClient(timeout=httpx.Timeout(2.0, connect=1.0))
    yield                                            # the app serves requests here
    await app.state.http.aclose()


app = FastAPI(lifespan=lifespan)


@app.get("/checkout/{customer_id}")
async def checkout_preview(customer_id: str, request: Request) -> dict[str, object]:
    http: httpx.AsyncClient = request.app.state.http
    async with asyncio.timeout(3):                  # whole-operation deadline
        async with asyncio.TaskGroup() as tg:       # cancels the other task if one fails
            customer = tg.create_task(http.get(f"http://customers/api/{customer_id}"))
            credit = tg.create_task(http.get(f"http://billing/api/credit/{customer_id}"))
    return {"customer": customer.result().json(), "credit": credit.result().json()}
```

### Sync libraries in async code

boto3 is synchronous. In an `async def` endpoint, push the call to a thread:

```python
response = await asyncio.to_thread(s3.put_object, Bucket=bucket, Key=key, Body=body)
```

Or keep that endpoint as plain `def`. Both are correct; blocking inside `async def` is not.

### Middleware: request IDs and timing

```python
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from fastapi import Request, Response

request_id: ContextVar[str] = ContextVar("request_id", default="-")
log = logging.getLogger("orderflow.http")


@app.middleware("http")
async def add_request_id(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    token = request_id.set(rid)                      # visible to every log call in this request
    start = time.perf_counter()
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = rid
        log.info("%s %s %s %.0fms", request.method, request.url.path,
                 response.status_code, (time.perf_counter() - start) * 1000)
        return response
    finally:
        request_id.reset(token)
```

A `ContextVar` is per-task, so concurrent requests never see each other's ID. A logging filter can copy it onto every record (lesson 12).

### BackgroundTasks are not a queue

`BackgroundTasks` runs a function after the response is sent, in the same process. If the container restarts, the work is lost and nobody knows. Use it for best-effort things like warming a cache. Anything that must happen (sending an invoice, charging a card) goes on SQS or Kafka (day 5).

### Running in production

```bash
uv run fastapi run src/orderflow/api.py --workers 2      # production mode, no reload
uv run uvicorn orderflow.api:app --host 0.0.0.0 --port 8000 --workers 2
```

Each worker is a separate process with its own event loop and memory. On ECS or Kubernetes, a common pattern is one or two workers per container and more containers for scale, so the orchestrator handles restarts and health checks.

## On the job

> If an endpoint's p99 latency jumps while CPU stays low, suspect a blocking call in async code. Look for sync clients (`requests`, boto3, sync DB sessions) inside `async def`. Asyncio's debug mode (`PYTHONASYNCIODEBUG=1`) logs callbacks that hold the loop for more than 100 ms.

## Hands-on lab (45 min)

1. Run the three demo endpoints and reproduce the timings with `hammer.py`.
2. Add the request-ID middleware to the orderflow API, then check the header in `curl -i` output.
3. Add the `lifespan` with a shared `httpx.AsyncClient` and an endpoint that calls `https://httpbin.org/delay/1` twice concurrently with a 1.5-second `asyncio.timeout`. Then lower the timeout to 0.5 seconds and return a 504 when `TimeoutError` is raised.
4. Write a test for the middleware with `TestClient`: send `X-Request-ID: test-123` and assert it comes back.

## Check yourself

```quiz
? An `async def` endpoint calls `requests.get()` to a service that takes 2 seconds. Ten requests arrive at once on one worker. Roughly how long does the last one wait?
- About 2 seconds
* About 20 seconds, because each call blocks the event loop and requests run one at a time
- About 0.2 seconds
- It raises an error immediately
> `requests` is blocking. Inside `async def` it stalls the only loop. Use httpx's AsyncClient, or make the endpoint a plain `def`.

? Your endpoint must call boto3, which is synchronous. Which is correct?
- Call boto3 directly inside `async def`
* Make the endpoint a plain `def`, or call boto3 through `await asyncio.to_thread(...)`
- Wrap the call in `asyncio.run()`
- Use `BackgroundTasks` for every boto3 call
> Plain `def` endpoints run in a thread pool; `to_thread` moves one call off the loop. Both keep the loop free.

? Why create one `httpx.AsyncClient` in the lifespan instead of one per request?
- The client is not thread-safe
* It reuses pooled connections, avoiding a new TCP and TLS handshake on every call
- FastAPI requires it
- It disables timeouts
> Connection reuse cuts latency and load on the upstream service.

? An order confirmation email must be sent even if the container restarts right after responding. Where should the work go?
- `BackgroundTasks`
- A thread started from the endpoint
* A durable queue such as SQS or Kafka, processed by a worker
- `asyncio.create_task`
> In-process background work disappears with the process. Durable work belongs on a queue.
```

## Go deeper

- [FastAPI: concurrency and async / await](https://fastapi.tiangolo.com/async/)
- [asyncio: TaskGroup and timeouts](https://docs.python.org/3/library/asyncio-task.html)
- [Developing with asyncio: debug mode](https://docs.python.org/3/library/asyncio-dev.html)
- [HTTPX async client](https://www.python-httpx.org/async/)
- [FastAPI lifespan events](https://fastapi.tiangolo.com/advanced/events/)

---
lesson: 6
day: 2
title: The same service in Flask, and choosing between them
summary: Flask's app factory, blueprints, request context, error handlers and tests, with Pydantic for validation; then how Flask and FastAPI differ in production.
time: 1.5 h
tools: [Flask 3, blueprints, Pydantic, Gunicorn, WSGI vs ASGI]
project: p2
---

## Why it matters

"Flask/FastAPI" in a job post usually means there's a Flask codebase that's been around for a while, plus newer FastAPI services. You need to read and change Flask code confidently, and to explain what moving an endpoint from one to the other would involve.

## Key concepts

- **WSGI vs ASGI.** Flask is a WSGI framework: one request per worker thread or process, served by Gunicorn or uWSGI. FastAPI (on Starlette) is ASGI: an event loop per process, served by Uvicorn. Flask 2+ allows `async def` views, but each runs in its own event loop inside a worker, so it doesn't give you FastAPI-style concurrency.
- **App factory.** `create_app()` builds and configures the app, so tests can create one with test settings and fakes.
- **Blueprints** group routes, like FastAPI routers.
- **Request context.** `request`, `g` and `current_app` are context-local proxies that point at the current request and app. They only work inside a request or app context.
- **No built-in validation.** Use Pydantic (as here), marshmallow, or a framework on top such as APIFlask or flask-smorest that also generates OpenAPI.

## Tutorial: orderflow on Flask

```python
# src/orderflow/flask_app.py
from uuid import UUID

from flask import Blueprint, Flask, abort, current_app, request
from flask.typing import ResponseReturnValue
from pydantic import ValidationError
from werkzeug.exceptions import HTTPException

from orderflow.domain import InvalidTransition, LineItem, Money, Order
from orderflow.repository import InMemoryOrders, OrderRepository
from orderflow.schemas import OrderIn, OrderOut

orders = Blueprint("orders", __name__, url_prefix="/orders")


def repo() -> OrderRepository:
    found: OrderRepository = current_app.extensions["orders_repo"]
    return found


@orders.post("")
def create_order() -> ResponseReturnValue:
    try:
        body = OrderIn.model_validate(request.get_json())
    except ValidationError as exc:
        return {"detail": exc.errors(include_url=False, include_context=False)}, 422
    order = Order(
        customer_id=body.customer_id,
        items=[LineItem(i.sku, i.quantity, Money(i.unit_price)) for i in body.items],
    )
    repo().add(order)
    return OrderOut.from_domain(order).model_dump(mode="json"), 201


@orders.get("/<uuid:order_id>")
def get_order(order_id: UUID) -> ResponseReturnValue:
    order = repo().get(order_id)
    if order is None:
        abort(404, description="order not found")
    return OrderOut.from_domain(order).model_dump(mode="json")


@orders.post("/<uuid:order_id>/pay")
def pay_order(order_id: UUID) -> ResponseReturnValue:
    order = repo().get(order_id)
    if order is None:
        abort(404, description="order not found")
    order.pay()
    repo().add(order)
    return OrderOut.from_domain(order).model_dump(mode="json")


def create_app(repository: OrderRepository | None = None) -> Flask:
    app = Flask(__name__)
    app.extensions["orders_repo"] = repository or InMemoryOrders()
    app.register_blueprint(orders)

    @app.errorhandler(InvalidTransition)
    def conflict(exc: InvalidTransition) -> ResponseReturnValue:
        return {"title": "Conflict", "status": 409, "detail": str(exc)}, 409

    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException) -> ResponseReturnValue:
        return {"title": exc.name, "status": exc.code, "detail": exc.description}, exc.code or 500

    return app
```

Points to notice:

- Returning a `dict` makes Flask send JSON; a `(body, status)` tuple sets the status.
- `model_dump(mode="json")` turns UUIDs, datetimes and Decimals into JSON-safe values, so both frameworks return identical bodies.
- `abort()` raises, and Mypy knows it never returns, so `order` is narrowed to `Order` after the check.
- The Pydantic models from `schemas.py` are shared with the FastAPI app.

```bash
uv add flask gunicorn
uv run flask --app "orderflow.flask_app:create_app()" run --debug --port 5001
uv run gunicorn -w 2 -b 0.0.0.0:5001 "orderflow.flask_app:create_app()"   # production
```

### Testing Flask

```python
# tests/test_flask_app.py
import pytest
from flask.testing import FlaskClient

from orderflow.flask_app import create_app
from orderflow.repository import InMemoryOrders

NEW_ORDER = {"customer_id": "c-1", "items": [{"sku": "A", "quantity": 2, "unit_price": "9.99"}]}


@pytest.fixture
def client() -> FlaskClient:
    return create_app(InMemoryOrders()).test_client()


def test_create_and_pay(client: FlaskClient) -> None:
    created = client.post("/orders", json=NEW_ORDER)
    assert created.status_code == 201
    order_id = created.get_json()["id"]
    assert client.post(f"/orders/{order_id}/pay").get_json()["status"] == "paid"
    assert client.post(f"/orders/{order_id}/pay").status_code == 409


def test_unknown_order_is_404(client: FlaskClient) -> None:
    response = client.get("/orders/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404
    assert response.get_json()["detail"] == "order not found"
```

## FastAPI or Flask?

| | FastAPI | Flask |
|---|---|---|
| Interface and server | ASGI, Uvicorn | WSGI, Gunicorn |
| Validation | Built in, from type hints (Pydantic) | Add-on (Pydantic, marshmallow) |
| OpenAPI docs | Generated automatically | Through an extension (APIFlask, flask-smorest) |
| Shared things for handlers | `Depends`, testable with overrides | `current_app`, `g`, extensions, app factory |
| High-concurrency I/O | Strong, with async drivers | Threads or processes per request |
| Ecosystem and age | Younger, fast-moving | Mature, many extensions, lots of existing code |

In an interview, avoid "FastAPI is faster" as the whole answer. A better answer: FastAPI gives typed validation and docs for free and suits I/O-heavy services with async drivers; Flask is simple, stable and everywhere; moving an endpoint is mostly mechanical when business logic lives outside the handlers.

## On the job

> When you change a Flask codebase, look for the app factory and extensions first (`db = SQLAlchemy()`, `init_app` calls), then the blueprints. Most "it works locally but not in tests" problems in Flask come from code that touches `current_app` or `request` outside a request context, usually at import time.

## Hands-on lab (45 min)

1. Build `flask_app.py`, then run both apps side by side (FastAPI on 8000, Flask on 5001) and post the same order to each. Compare the JSON.
2. Add the cancel and ship endpoints to the Flask blueprint and make the tests pass.
3. Add a `require_api_key` decorator for the blueprint (a `before_request` hook on the blueprint is the simplest) that returns 401 without a valid `X-API-Key`.
4. Run Mypy strict over the Flask module and fix anything it reports.

## Check yourself

```quiz
? Why do Flask apps use an application factory (`create_app()`)?
- Flask cannot start without one
* Tests and environments can each build an app with their own config and dependencies
- It makes routes async
- It enables OpenAPI generation
> The factory avoids a global app configured at import time, which is hard to test.

? Which server runs a Flask app in production?
- Uvicorn only
* A WSGI server such as Gunicorn
- `flask run`
- Hypercorn only
> `flask run` is the development server. Flask is WSGI, so Gunicorn or uWSGI serve it in production.

? Code reads `current_app.config` at import time and fails with "Working outside of application context". Why?
- The config key is missing
* `current_app` only points at an app inside an app or request context, which doesn't exist at import time
- Flask 3 removed `current_app`
- The blueprint wasn't registered
> Move the code into a function called during a request, or push an app context with `app.app_context()`.

? A team asks whether to rewrite a stable Flask service in FastAPI for speed. What's the best first step?
- Rewrite it; FastAPI is always faster
* Measure where the time goes; most latency is in the database or other services, not the framework
- Switch Gunicorn to Uvicorn
- Make every Flask view `async def`
> Framework overhead is rarely the bottleneck. Profile first, and migrate for reasons such as typing, docs or async I/O needs.
```

## Go deeper

- [Flask: application factories](https://flask.palletsprojects.com/en/stable/patterns/appfactories/)
- [Flask: blueprints](https://flask.palletsprojects.com/en/stable/blueprints/)
- [Flask: testing](https://flask.palletsprojects.com/en/stable/testing/)
- [Deploying Flask with Gunicorn](https://flask.palletsprojects.com/en/stable/deploying/gunicorn/)
- [APIFlask](https://apiflask.com/)
