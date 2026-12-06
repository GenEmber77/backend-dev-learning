---
lesson: 1
day: 1
title: Modern Python for backend engineers
summary: Set up a project the way current Python teams do, with uv, pyproject.toml and a src layout, then the language features and traps that matter in a service.
time: 2 h
tools: [Python 3.13+, uv, pyproject.toml, ruff, dataclasses, Decimal]
project: p1
---

## Why it matters

The job post says the platform is "primarily built in Python". On day one in a Python team you'll be judged on whether your code *looks* like the rest of the codebase: a proper package layout, locked dependencies, typed dataclasses, context managers, no floats for money. With 19 years behind you, the concepts are familiar. This lesson is about the Python way of expressing them, and the handful of traps that catch engineers who arrive from other languages.

## Key concepts

- **One file describes the project.** `pyproject.toml` holds the name, the Python version, runtime dependencies, dev dependencies and the settings for ruff, Mypy and Pytest. Older projects use `setup.py` and `requirements.txt`; you'll still read them, but new work starts from `pyproject.toml`.
- **Virtual environments isolate each project.** A `.venv` folder holds the interpreter link and the installed packages. Never install project packages into the system Python.
- **uv** (from Astral, the makers of ruff) replaces pip, pip-tools, virtualenv and pyenv with one fast tool. It writes a cross-platform `uv.lock` so every machine and CI run installs exactly the same versions. Poetry and PDM do the same job; the ideas carry over.
- **src layout.** Code lives in `src/<package>/`, tests in `tests/`. Tests then import the *installed* package, which catches packaging mistakes that a flat layout hides.
- **ruff** is the linter and formatter (it replaces flake8, isort and black in most new projects).
- **Which Python?** Python 3.15 is the newest release (October 2026). For a service, use the newest version that all your libraries publish wheels for; 3.13 is a safe default in late 2026, and AWS base images and Lambda runtimes lag a little behind python.org.

| Tool | Job | Command you'll type most |
|---|---|---|
| uv | Python versions, venvs, dependencies, lock file | `uv sync`, `uv add`, `uv run` |
| ruff | Lint and format | `uv run ruff check --fix .` and `uv run ruff format .` |
| Mypy | Static type checking (lesson 2) | `uv run mypy` |
| Pytest | Tests (lesson 3) | `uv run pytest` |

## Tutorial: start the orderflow project

Through the week you'll build **orderflow**, a small order service: an API takes orders, stores them in PostgreSQL, publishes events to a queue, and a worker writes invoices to S3. Today it's a plain Python package.

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh      # or: brew install uv / winget install astral-sh.uv
uv init --package orderflow && cd orderflow
uv python pin 3.13
uv add --dev pytest pytest-cov mypy ruff
uv run python -c "import orderflow; print('ok')"
```

`uv init --package` creates `src/orderflow/__init__.py` and a `pyproject.toml` with a build backend, so the package is installed into `.venv` in editable mode. Add tool settings to the same file:

```toml
[project]
name = "orderflow"
version = "0.1.0"
requires-python = ">=3.13"
dependencies = []

[dependency-groups]
dev = ["pytest", "pytest-cov", "mypy", "ruff"]

[tool.ruff]
line-length = 100
target-version = "py313"

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "SIM", "RUF"]   # pyflakes, isort, bugbear, pyupgrade...
```

Commit `uv.lock`. CI then runs `uv sync --locked`, which fails if the lock file is out of date instead of silently resolving new versions.

### The domain model

```python
# src/orderflow/domain.py
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from uuid import UUID, uuid4

CENT = Decimal("0.01")


class Status(StrEnum):
    PENDING = "pending"
    PAID = "paid"
    SHIPPED = "shipped"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Money:
    amount: Decimal
    currency: str = "AUD"

    def __add__(self, other: Money) -> Money:
        if other.currency != self.currency:
            raise ValueError(f"cannot add {other.currency} to {self.currency}")
        return Money(self.amount + other.amount, self.currency)

    def times(self, quantity: int) -> Money:
        return Money(self.amount * quantity, self.currency)

    def rounded(self) -> Money:
        return Money(self.amount.quantize(CENT, rounding=ROUND_HALF_UP), self.currency)


@dataclass(frozen=True, slots=True)
class LineItem:
    sku: str
    quantity: int
    unit_price: Money

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")

    @property
    def total(self) -> Money:
        return self.unit_price.times(self.quantity)


@dataclass(slots=True)
class Order:
    customer_id: str
    items: list[LineItem] = field(default_factory=list)
    status: Status = Status.PENDING
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def total(self) -> Money:
        return sum((item.total for item in self.items), start=Money(Decimal("0"))).rounded()
```

What each choice buys you:

- `@dataclass(frozen=True, slots=True)` gives `__init__`, `__eq__` and `__repr__` for free; `frozen` makes value objects immutable and hashable, `slots` saves memory and stops typos like `order.stauts = ...` from creating a new attribute.
- `field(default_factory=list)` avoids the **mutable default** trap: `items: list[LineItem] = []` would be rejected by dataclasses, and in a plain function `def f(x=[])` the same list is shared across every call.
- `Decimal("19.99")`, never `Decimal(19.99)` and never `float`. `0.1 + 0.2 == 0.30000000000000004` in binary floating point. Construct Decimals from strings.
- `datetime.now(UTC)` gives an **aware** datetime. `datetime.utcnow()` returns a naive one and is deprecated; mixing naive and aware datetimes raises `TypeError` at the worst moment.
- `StrEnum` members compare equal to their string values, so they serialise cleanly to JSON and database columns.

### Idioms you'll see in every review

```python
from collections.abc import Iterator
from contextlib import contextmanager
import logging
import time

log = logging.getLogger(__name__)          # module-level logger, never print()


@contextmanager
def timed(label: str) -> Iterator[None]:
    start = time.perf_counter()
    try:
        yield
    finally:                                # runs even if the body raises
        log.info("%s took %.1f ms", label, (time.perf_counter() - start) * 1000)


def chunks(items: list[str], size: int) -> Iterator[list[str]]:
    for i in range(0, len(items), size):    # a generator: lazy, constant memory
        yield items[i : i + size]


class OrderError(Exception):
    """Base class, so callers can catch everything from this package."""


class InvalidTransition(OrderError):
    pass


def parse_quantity(raw: str) -> int:
    try:
        return int(raw)
    except ValueError as exc:
        raise OrderError(f"bad quantity {raw!r}") from exc   # keep the original cause
```

Pattern matching (`match`) is useful for dispatching on message types, which you'll do on day 5:

```python
def describe(event: dict[str, object]) -> str:
    match event:
        case {"type": "order.paid", "order_id": str(order_id)}:
            return f"paid {order_id}"
        case {"type": "order.cancelled", "order_id": str(order_id), "reason": str(reason)}:
            return f"cancelled {order_id}: {reason}"
        case _:
            return "unknown event"
```

## Traps from other languages

| Trap | What happens | Do this |
|---|---|---|
| `def add(item, bucket=[])` | One list shared by every call | Default to `None`, or use `field(default_factory=list)` |
| `x is 1000` | Identity, not equality; may be `False` | `==` for values, `is` only for `None`, `True`, `False` and sentinels |
| `float` money | Rounding errors in totals | `Decimal` from strings, quantize at the boundary |
| Naive `datetime` | Wrong times across zones, comparison errors | Aware datetimes in UTC everywhere, `timestamptz` in Postgres |
| Bare `except:` | Swallows `KeyboardInterrupt` and bugs | Catch specific exceptions, log with `log.exception` |
| Threads for CPU work | The GIL lets one thread run Python bytecode at a time | Processes for CPU-bound work, `asyncio` or threads for I/O |

**About the GIL.** In the standard CPython build only one thread executes Python bytecode at a time, so threads speed up I/O-bound work (network, disk, database) but not CPU-bound loops. Since 3.13 there's an optional free-threaded build, but most production services still scale with several processes per container, or more containers, plus `asyncio` for I/O.

## On the job

> In a code review, a senior Python engineer looks first at the boundaries: what types cross them, where money and time are converted, where exceptions are caught. Keep the domain module free of frameworks (no FastAPI, no SQLAlchemy imports) so it is fast to test and easy to reuse from the API, the worker and scripts.

## Hands-on lab (45 min)

1. Create the project with the commands above and add the `domain.py` module.
2. Add an `Order.add_item(item)` method that refuses items in a different currency from the existing ones.
3. Add `Order.pay()`, `Order.ship()` and `Order.cancel()` that move between states and raise `InvalidTransition` for anything else (pending → paid → shipped; pending or paid → cancelled).
4. Run `uv run ruff check --fix . && uv run ruff format .` and read what ruff changed.
5. In a Python shell, prove the traps to yourself: `0.1 + 0.2`, `Decimal(0.1)` against `Decimal("0.1")`, and a function with a list default called twice.

## Check yourself

```quiz
? What does `uv sync --locked` do in CI?
- Upgrades every dependency to its newest version
* Installs exactly what `uv.lock` records, and fails if the lock file no longer matches `pyproject.toml`
- Creates a new lock file from scratch
- Installs only the development dependencies
> `--locked` turns a stale lock file into an error, so CI never quietly installs versions nobody reviewed.

? Why is `Decimal("19.99")` preferred over `Decimal(19.99)`?
- It is faster
* The float literal 19.99 is already inexact in binary, and `Decimal(19.99)` copies that error
- `Decimal` cannot take numbers, only strings
- They are identical
> Building a Decimal from a float preserves the float's binary approximation. Build from a string or an integer.

? A dataclass is declared with `frozen=True, slots=True`. What do you get?
- A mutable class with faster attribute access
* Immutable, hashable instances with no per-instance `__dict__`
- A class that can only be created once
- A class that is automatically validated at runtime
> `frozen` blocks assignment after `__init__` and makes instances hashable; `slots` removes `__dict__`. Neither validates types at runtime; that is Pydantic's job.

? A service spends most of its time waiting on PostgreSQL and HTTP calls. What does the GIL mean for it?
- Threads won't help at all
* Threads or asyncio still help, because the GIL is released while waiting on I/O
- It must be rewritten with multiprocessing
- Python cannot be used for I/O-bound services
> The GIL limits parallel execution of Python bytecode, not waiting. I/O-bound services scale well with asyncio or threads, plus multiple processes.
```

## Go deeper

- [uv: working on projects](https://docs.astral.sh/uv/guides/projects/)
- [Writing your pyproject.toml](https://packaging.python.org/en/latest/guides/writing-pyproject-toml/)
- [dataclasses](https://docs.python.org/3/library/dataclasses.html) and [decimal](https://docs.python.org/3/library/decimal.html)
- [Ruff rules](https://docs.astral.sh/ruff/rules/)

---
lesson: 2
day: 1
title: Type hints and Mypy in strict mode
summary: Annotate like a typed-Python team, run Mypy strict, read its errors, and use Protocol, TypedDict, Literal and generics where they pay off.
time: 2 h
tools: [Mypy, typing, Protocol, TypedDict, Literal, generics]
project: p1
---

## Why it matters

Mypy is in the job post, which tells you the team runs a type checker in CI and expects new code to pass it. Type hints don't change how Python runs; they let a tool find `None` errors, wrong argument types and broken refactors before the code ships. In a large service they are also the best documentation you have.

## Key concepts

- **Annotations are not enforced at runtime.** `def f(x: int)` happily accepts a string when called. Mypy checks statically; Pydantic (day 2) validates at runtime at the edges of the system.
- **Modern syntax** (Python 3.10+): `list[int]`, `dict[str, Order]`, `X | None` instead of `Optional[X]`, abstract types from `collections.abc` (`Iterable`, `Sequence`, `Mapping`, `Callable`, `Iterator`).
- **Accept wide, return narrow.** Take `Iterable[LineItem]` or `Sequence[...]` as parameters so callers can pass lists, tuples or generators; return the concrete `list[...]`.
- **Strict mode** turns on the checks a typed team expects: every function annotated, no implicit `Any`, no missing generic parameters, warnings for unused `# type: ignore`.
- **Narrowing.** After `if order is None: raise NotFound()`, Mypy knows `order` is an `Order`. `isinstance`, `match` and `assert_never` narrow too.

```toml
[tool.mypy]
python_version = "3.13"
strict = true
warn_unreachable = true
files = ["src", "tests"]

[[tool.mypy.overrides]]
module = ["confluent_kafka.*"]          # a library without type information
ignore_missing_imports = true
```

## Tutorial: the types you'll actually use

```python
from collections.abc import Iterable, Sequence
from typing import Literal, Protocol, TypedDict, assert_never
from uuid import UUID

from orderflow.domain import LineItem, Money, Order, Status

Currency = Literal["AUD", "NZD", "USD"]          # only these strings type-check


class OrderEvent(TypedDict):                     # the shape of a JSON dict
    type: Literal["order.paid", "order.cancelled"]
    order_id: str
    version: int


class OrderRepository(Protocol):                 # structural: any class with these methods fits
    def get(self, order_id: UUID) -> Order | None: ...
    def add(self, order: Order) -> None: ...
    def list_for_customer(self, customer_id: str, limit: int = 20) -> Sequence[Order]: ...


class InMemoryOrders:                            # no inheritance needed to satisfy the Protocol
    def __init__(self) -> None:
        self._rows: dict[UUID, Order] = {}

    def get(self, order_id: UUID) -> Order | None:
        return self._rows.get(order_id)

    def add(self, order: Order) -> None:
        self._rows[order.id] = order

    def list_for_customer(self, customer_id: str, limit: int = 20) -> list[Order]:
        found = [o for o in self._rows.values() if o.customer_id == customer_id]
        return sorted(found, key=lambda o: o.created_at, reverse=True)[:limit]


def order_total(items: Iterable[LineItem]) -> Money:
    total = Money(Decimal("0"))
    for item in items:
        total = total + item.total
    return total


def label(status: Status) -> str:
    match status:
        case Status.PENDING:
            return "Awaiting payment"
        case Status.PAID:
            return "Paid"
        case Status.SHIPPED:
            return "On its way"
        case Status.CANCELLED:
            return "Cancelled"
        case _:
            assert_never(status)                 # Mypy errors here if you add a Status and forget it
```

(`Decimal` comes from `decimal`; imports are trimmed for space.)

Generics with the Python 3.12+ syntax:

```python
def first[T](items: Sequence[T]) -> T | None:
    return items[0] if items else None


type Page[T] = tuple[list[T], str | None]        # items plus the next cursor
```

### Reading Mypy errors

| Error | Usual cause | Fix |
|---|---|---|
| `Item "None" of "Order \| None" has no attribute "status"` | You used a value that might be `None` | Check for `None` first and raise or return |
| `Missing type arguments for generic type "dict"` | Bare `dict` or `list` in strict mode | `dict[str, int]` |
| `Returning Any from function declared to return "int"` | A value came from an untyped library or `json.loads` | Validate it (Pydantic) or `cast` after checking |
| `Function is missing a return type annotation` | Strict mode wants every signature typed | Add `-> None` or the real type |
| `Argument 1 has incompatible type "str"; expected "UUID"` | A real bug, often an ID passed as text | Convert at the boundary: `UUID(raw)` |
| `Unused "type: ignore" comment` | The ignore is no longer needed | Delete it |

Use `reveal_type(expr)` to ask Mypy what it thinks a type is; it prints during the check and is removed afterwards. When you must silence an error, use a code: `# type: ignore[attr-defined]`, never a bare ignore.

### Typing third-party libraries

- **Pydantic 2** and **SQLAlchemy 2.0** ship good type information; add `plugins = ["pydantic.mypy"]` for better checks of model constructors.
- **boto3** is untyped on its own. Install `boto3-stubs[s3,sqs]` as a dev dependency and annotate clients: `from mypy_boto3_sqs import SQSClient`.
- For a library with no types at all, add a module override with `ignore_missing_imports`, and wrap it in one small typed module of your own.

### Adding Mypy to an untyped codebase

Turn strict on for new packages and relax it for old ones, then tighten module by module:

```toml
[[tool.mypy.overrides]]
module = ["orderflow.legacy.*"]
disallow_untyped_defs = false
check_untyped_defs = true
```

## On the job

> Typed Python teams treat `Any` as a leak. Data enters as `Any` from JSON, environment variables, HTTP bodies and database rows; the job is to validate it once at the edge and pass typed objects inward. If you see `cast()` everywhere, the validation is in the wrong place.

## Hands-on lab (45 min)

1. Add the `[tool.mypy]` settings above and run `uv run mypy`. Fix everything in `domain.py`.
2. Paste this into `src/orderflow/broken.py` and fix all five errors without `# type: ignore`:
   ```python
   import json
   from orderflow.domain import Order
   def load(path):
       return json.load(open(path))
   def find(orders: dict, order_id: str) -> Order:
       return orders.get(order_id)
   def count(items: list) -> int:
       return len(items) + "1"
   ```
3. Write the `OrderRepository` Protocol and `InMemoryOrders`. Add a function that takes an `OrderRepository` and prove that Mypy accepts `InMemoryOrders()` for it.
4. Add a fifth `Status` member temporarily and watch `assert_never` catch the missing `match` branch.

## Check yourself

```quiz
? What happens at runtime when you call `def f(x: int) -> int` with a string?
- Python raises a TypeError before the function runs
* Nothing special; annotations are not enforced at runtime
- Mypy raises an exception
- The string is converted to an int
> Annotations are metadata. Static checkers read them; runtime validation needs a library such as Pydantic.

? Why would you declare `OrderRepository` as a `Protocol` rather than an abstract base class?
- Protocols are faster at runtime
* Any class with matching methods satisfies it, without inheriting from it, which keeps fakes and real implementations decoupled
- Abstract base classes don't work with Mypy
- Protocols validate arguments at runtime
> Protocols give structural typing: if it has the methods, it fits. That suits fakes in tests and adapters around third-party code.

? Mypy reports `Item "None" of "Order | None" has no attribute "status"`. What is the best fix?
- Add `# type: ignore`
- Change the return type of `get` to `Order`
* Check for `None` first and handle it, for example by raising a not-found error
- Turn off strict mode
> The error found a real case: the order may not exist. Handling it narrows the type for the rest of the function.

? Which setting makes Mypy complain about a `# type: ignore` that no longer hides anything?
- `ignore_missing_imports`
* `warn_unused_ignores`, which `strict = true` turns on
- `check_untyped_defs`
- `warn_unreachable`
> Stale ignores hide future errors. Strict mode includes `warn_unused_ignores`.
```

## Go deeper

- [Mypy cheat sheet](https://mypy.readthedocs.io/en/stable/cheat_sheet_py3.html)
- [Mypy configuration file](https://mypy.readthedocs.io/en/stable/config_file.html)
- [typing: Protocol, TypedDict, Literal](https://docs.python.org/3/library/typing.html)
- [Using Mypy with an existing codebase](https://mypy.readthedocs.io/en/stable/existing_code.html)

---
lesson: 3
day: 1
title: Testing with Pytest
summary: Pytest the way backend teams use it - plain asserts, fixtures with scopes and teardown, parametrize, built-in fixtures, mocks used sparingly, and coverage in CI.
time: 2 h
tools: [Pytest, fixtures, parametrize, monkeypatch, pytest-cov, unittest.mock]
project: p1
---

## Why it matters

Pytest is the default test runner in Python, and the job post names it. Interviewers often ask you to write a test live, or to explain how you'd test code that talks to a database or a queue. Good fixtures are what make a test suite fast and pleasant; bad ones make it slow and flaky.

## Key concepts

- **Discovery:** files named `test_*.py`, functions named `test_*`, classes named `Test*` (no `__init__`). Use a plain `assert`; Pytest rewrites it to show both sides when it fails.
- **Fixtures** are functions that provide test inputs and resources. A test asks for one by naming it as a parameter. Fixtures can use other fixtures.
- **Scope** decides how often a fixture runs: `function` (default, once per test), `module`, `package` or `session` (once per run, for expensive things like a database container).
- **Yield fixtures** run setup before `yield` and teardown after it, even when the test fails.
- **`conftest.py`** holds fixtures shared by every test in its folder and below. No import needed.
- **Parametrize** runs one test function with many inputs, each reported as its own test.
- **Markers** label tests (`@pytest.mark.integration`) so you can select or skip them with `-m`.

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-ra --strict-markers --strict-config"
markers = ["integration: needs PostgreSQL or Docker"]
```

## Tutorial: testing the domain

```python
# tests/test_domain.py
from decimal import Decimal

import pytest

from orderflow.domain import InvalidTransition, LineItem, Money, Order, Status


@pytest.fixture
def item() -> LineItem:
    return LineItem(sku="SKU-1", quantity=2, unit_price=Money(Decimal("9.99")))


@pytest.fixture
def order(item: LineItem) -> Order:            # a fixture using another fixture
    return Order(customer_id="c-1", items=[item])


def test_total_adds_line_items(order: Order) -> None:
    assert order.total() == Money(Decimal("19.98"))


@pytest.mark.parametrize(
    ("amount", "expected"),
    [("0.005", "0.01"), ("0.004", "0.00"), ("2.675", "2.68")],
    ids=["half-up", "down", "binary-trap"],
)
def test_rounding_is_half_up(amount: str, expected: str) -> None:
    assert Money(Decimal(amount)).rounded().amount == Decimal(expected)


def test_quantity_must_be_positive() -> None:
    with pytest.raises(ValueError, match="positive"):
        LineItem(sku="SKU-1", quantity=0, unit_price=Money(Decimal("1")))


def test_cannot_ship_unpaid_order(order: Order) -> None:
    with pytest.raises(InvalidTransition):
        order.ship()
    assert order.status is Status.PENDING      # a failed transition changes nothing
```

`"2.675"` is the interesting case: as a float, `round(2.675, 2)` gives `2.67` because 2.675 is stored as 2.67499999.... As a Decimal from a string it rounds to `2.68`.

### Fixtures with teardown and scope

```python
# tests/conftest.py
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from orderflow.domain import LineItem, Money, Order


@pytest.fixture
def make_order() -> Callable[..., Order]:       # "factory as fixture": tests choose the details
    def _make(*items: LineItem, customer_id: str = "c-1") -> Order:
        return Order(customer_id=customer_id, items=list(items))
    return _make


@pytest.fixture(scope="session")
def export_dir(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    path = tmp_path_factory.mktemp("exports")   # one folder for the whole run
    yield path
    # teardown goes here; tmp_path_factory folders are cleaned up by Pytest itself
```

### Built-in fixtures worth knowing

| Fixture | Use it for |
|---|---|
| `tmp_path` | A fresh `pathlib.Path` folder per test |
| `monkeypatch` | Set environment variables or replace attributes for one test: `monkeypatch.setenv("ORDERFLOW_ENV", "test")` |
| `caplog` | Assert on log records: `assert "took" in caplog.text` |
| `capsys` | Capture stdout and stderr |
| `request` | Inspect the requesting test, or read `request.param` in a parametrized fixture |

### Mocks: use them at the edges only

`unittest.mock` replaces an object for the duration of a test. Patch the name **where it is looked up**, not where it was defined, and use `autospec=True` so the mock refuses calls the real object wouldn't accept:

```python
from unittest.mock import patch

def test_sends_receipt_email() -> None:
    with patch("orderflow.notify.send_email", autospec=True) as send:
        notify_paid(order_id="o-1", email="a@example.com")
    send.assert_called_once_with(to="a@example.com", subject="Order o-1 paid")
```

Prefer a **fake** (a small working implementation such as `InMemoryOrders`) for your own interfaces. Mocks that assert on call sequences make refactoring painful; fakes test behaviour.

### Running tests

```bash
uv run pytest -q                          # quiet
uv run pytest -x --lf                     # stop at first failure, rerun last failures first
uv run pytest -k "rounding and not trap"  # select by name
uv run pytest -m "not integration"        # skip tests that need Docker
uv run pytest --cov=orderflow --cov-report=term-missing --cov-fail-under=90
```

## On the job

> A strong answer to "how would you test this?" names three levels: fast unit tests of pure domain code with no I/O, API tests through the framework's test client with fakes for storage, and a smaller set of integration tests against real PostgreSQL and an AWS emulator. Day 3 and day 7 build the second and third levels.

## Hands-on lab (45 min)

1. Write `tests/test_domain.py` with the tests above and make them pass.
2. Parametrize one test over every from/to pair of statuses (16 combinations, allowed and not), using `ids` so the output reads well.
3. Add a test with `monkeypatch.setenv` and a function that reads `ORDERFLOW_CURRENCY` with a default of `AUD`.
4. Run with coverage and get `domain.py` to 100% line coverage. Then run `uv run mypy` again, since tests are type-checked too.

## Check yourself

```quiz
? A fixture opens a database connection that must be closed after each test, even if the test fails. How should it be written?
- Close the connection at the end of each test
* As a yield fixture: open, `yield` the connection, close it after the `yield`
- With `scope="session"` so it never closes
- Use `atexit` to close it
> Code after `yield` in a fixture is teardown and always runs.

? Where should shared fixtures for every test in `tests/` live?
- In `__init__.py`
- In each test file, copied
* In `tests/conftest.py`, which Pytest loads automatically
- In `pytest.ini`
> `conftest.py` fixtures are available to all tests in that folder and below, with no import.

? You patch `orderflow.email.send` but the code under test did `from orderflow.email import send` inside `orderflow.notify`. The real function still runs. Why?
- `autospec` was not set
* The code looks the name up in `orderflow.notify`, so you must patch `orderflow.notify.send`
- Pytest can't patch functions
- The patch needs `scope="session"`
> Patch where the name is used, not where it is defined.

? What does `--strict-markers` add?
- Runs only tests that have a marker
* Fails the run if a test uses a marker that isn't registered in the config
- Makes every marker skip its test
- Turns warnings into errors
> It catches typos such as `@pytest.mark.integraton` that would otherwise silently select nothing.
```

## Go deeper

- [How to use fixtures](https://docs.pytest.org/en/stable/how-to/fixtures.html)
- [Parametrizing tests](https://docs.pytest.org/en/stable/how-to/parametrize.html)
- [unittest.mock: where to patch](https://docs.python.org/3/library/unittest.mock.html#where-to-patch)
- [pytest-cov](https://pytest-cov.readthedocs.io/)
