---
lesson: 7
day: 3
title: PostgreSQL essentials for application developers
summary: Types, constraints and indexes that fit a service, reading EXPLAIN ANALYZE, transactions and isolation, preventing lost updates, and the SKIP LOCKED work-queue pattern.
time: 2 h
tools: [PostgreSQL 17, psql, EXPLAIN ANALYZE, indexes, transactions, row locks]
project: p3
---

## Why it matters

Most backend performance problems and data bugs turn out to be database problems: a missing index, a lost update between two requests, a migration that locks a busy table. The job post names PostgreSQL, and on AWS that usually means Amazon RDS or Aurora PostgreSQL. You don't need to be a DBA, but you do need to design a schema, read a query plan, and reason about concurrent transactions.

## Key concepts

- **Pick types that carry meaning:** `uuid` for IDs, `text` (with a `CHECK` if you need a limit), `numeric(12,2)` for money, `timestamptz` for every point in time, `jsonb` for genuinely schemaless data, `boolean`, `integer` or `bigint`.
- **Constraints are your last line of defence:** `NOT NULL`, `CHECK`, `UNIQUE`, foreign keys. Application validation can be bypassed by a script or a bug; constraints can't.
- **Indexes:** B-tree (the default) for equality, ranges and sorting; a **composite** index works left to right; **partial** indexes cover a subset of rows; **GIN** indexes `jsonb` and arrays. Every index slows writes and takes space, so index for real queries.
- **MVCC:** readers don't block writers and writers don't block readers. Each transaction sees a snapshot. Updates create new row versions, which `VACUUM` (autovacuum) cleans up later.
- **Isolation levels:** PostgreSQL defaults to **Read Committed** (each statement sees data committed before it started). **Repeatable Read** keeps one snapshot for the whole transaction. **Serializable** detects anomalies and makes you retry.
- **Lost updates** happen when two requests read, change in Python, and write back. Fix with an atomic `UPDATE ... WHERE`, a row lock (`SELECT ... FOR UPDATE`), or an optimistic `version` column.

## Tutorial: the orderflow schema

Start PostgreSQL in Docker and open psql:

```bash
docker run --name pg -e POSTGRES_USER=app -e POSTGRES_PASSWORD=dev -e POSTGRES_DB=orderflow \
  -p 5432:5432 -d postgres:17
docker exec -it pg psql -U app orderflow
```

```sql
CREATE TABLE orders (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id     text NOT NULL CHECK (length(customer_id) BETWEEN 1 AND 64),
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'paid', 'shipped', 'cancelled')),
    total           numeric(12, 2) NOT NULL CHECK (total >= 0),
    idempotency_key text UNIQUE,
    version         integer NOT NULL DEFAULT 1,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE order_items (
    order_id   uuid NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    line_no    integer NOT NULL,
    sku        text NOT NULL,
    quantity   integer NOT NULL CHECK (quantity > 0),
    unit_price numeric(12, 2) NOT NULL CHECK (unit_price > 0),
    PRIMARY KEY (order_id, line_no)
);

-- "my latest orders" for one customer: equality first, then the sort column
CREATE INDEX orders_customer_created_idx ON orders (customer_id, created_at);

-- the worker only ever looks for paid orders, a small slice of the table
CREATE INDEX orders_paid_idx ON orders (created_at) WHERE status = 'paid';
```

Some psql commands you'll use daily: `\dt` lists tables, `\d orders` describes one, `\di` lists indexes, `\x` toggles expanded output, `\timing` shows query time, `\q` quits.

Load some data and look at a plan:

```sql
INSERT INTO orders (customer_id, status, total, created_at)
SELECT 'c-' || (n % 5000),
       (ARRAY['pending', 'paid', 'shipped', 'cancelled'])[1 + n % 4],
       (n % 500) + 0.99,
       now() - make_interval(mins => n)
FROM generate_series(1, 200000) AS n;
ANALYZE orders;

EXPLAIN (ANALYZE, BUFFERS)
SELECT id, total, created_at FROM orders
WHERE customer_id = 'c-42'
ORDER BY created_at DESC
LIMIT 20;
```

Read the plan from the innermost node outwards. You want `Index Scan Backward using orders_customer_created_idx` with a handful of rows and a few milliseconds. Drop the index and run it again: you'll see a `Seq Scan` over 200,000 rows and a `Sort`. Things to look for in any plan:

| You see | It usually means |
|---|---|
| `Seq Scan` on a big table with a selective filter | A missing or unusable index |
| Estimated rows far from actual rows | Stale statistics: run `ANALYZE`, or the predicate is hard to estimate |
| `Sort` with `external merge Disk` | Sorting more than `work_mem`; an index on the sort column may avoid it |
| `Nested Loop` with many loops over a big inner scan | An index is missing on the join column |

Note that the B-tree on `(customer_id, created_at)` serves `ORDER BY created_at DESC` by reading backwards; you don't need a `DESC` index for one sort direction.

### Paginate with keys, not OFFSET

`OFFSET 10000` still reads and throws away 10,000 rows. Keyset (cursor) pagination uses the last row you returned:

```sql
SELECT id, total, created_at FROM orders
WHERE customer_id = 'c-42'
  AND (created_at, id) < ('2026-12-01 10:00:00+00', 'ffffffff-ffff-ffff-ffff-ffffffffffff')
ORDER BY created_at DESC, id DESC
LIMIT 20;
```

### Two requests, one order: preventing lost updates

Request A and request B both load order 42 as `pending`. A marks it `paid`, B marks it `cancelled`, and the last write wins silently. Three fixes, from simplest:

```sql
-- 1. Atomic conditional update: the state check happens inside the write
UPDATE orders SET status = 'paid', updated_at = now(), version = version + 1
WHERE id = $1 AND status = 'pending'
RETURNING id, status;
-- zero rows returned means someone else got there first: answer 409 Conflict

-- 2. Pessimistic: lock the row for the rest of the transaction
BEGIN;
SELECT * FROM orders WHERE id = $1 FOR UPDATE;   -- a second transaction waits here
-- ...apply the domain rules in Python, then UPDATE...
COMMIT;

-- 3. Optimistic: carry the version you read, and refuse if it changed
UPDATE orders SET status = 'cancelled', version = version + 1
WHERE id = $1 AND version = $2;
```

### A work queue in a table: SKIP LOCKED

Several workers can pull jobs from one table without double-processing and without waiting on each other:

```sql
BEGIN;
SELECT id FROM orders
WHERE status = 'paid'
ORDER BY created_at
LIMIT 10
FOR UPDATE SKIP LOCKED;          -- rows locked by another worker are skipped, not waited on
-- process them, update their status...
COMMIT;
```

You'll use this pattern again on day 5 for the transactional outbox.

### Transactions in practice

- Keep transactions **short**. Never hold one open while calling an HTTP service or waiting on a queue.
- Long-running transactions stop autovacuum from cleaning up and hold locks; watch `pg_stat_activity` for `idle in transaction`.
- Set a `statement_timeout` for the application role (for example `ALTER ROLE app SET statement_timeout = '5s';`) so a runaway query can't hold a connection forever.

## On the job

> When an endpoint gets slow, the first three things to check are the query plan, the number of queries per request (N+1, next lesson), and connection pool waits. `pg_stat_statements` on RDS shows the slowest and most frequent queries across the whole service.

## Hands-on lab (45 min)

1. Create both tables and indexes, load the 200,000 rows, and compare `EXPLAIN ANALYZE` with and without `orders_customer_created_idx`.
2. Open two psql sessions. In both, `BEGIN;` then `SELECT ... FOR UPDATE` on the same order. Watch the second one wait until the first commits.
3. Repeat with `FOR UPDATE SKIP LOCKED LIMIT 5` on paid orders in both sessions and confirm they get different rows.
4. Try the conditional `UPDATE ... WHERE status = 'pending' RETURNING` twice on the same order and see the second return zero rows.
5. Add a `jsonb` column `metadata` and a GIN index, then query `WHERE metadata @> '{"channel": "mobile"}'`.

## Check yourself

```quiz
? Which type should store an order's creation time?
- `timestamp` (without time zone)
* `timestamptz`
- `text` in ISO 8601 format
- `bigint` milliseconds since the epoch
> `timestamptz` stores an absolute instant and converts on the way in and out. `timestamp` without zone silently loses the offset.

? A query filters `WHERE customer_id = $1 ORDER BY created_at DESC LIMIT 20`. Which index fits best?
- An index on `created_at` alone
- An index on `(created_at, customer_id)`
* An index on `(customer_id, created_at)`
- Separate indexes on each column
> Equality columns go first, then the sort column. PostgreSQL can read the index backwards for `DESC`.

? Two API requests read an order as `pending` and both try to change its status. What prevents the second from silently overwriting the first?
- Running both in Read Committed isolation
* A conditional `UPDATE ... WHERE status = 'pending'` (or `SELECT ... FOR UPDATE`, or a version check)
- Adding an index on `status`
- Calling `VACUUM` after each update
> Read Committed alone allows lost updates. Put the state check inside the write, or lock or version the row.

? What does `FOR UPDATE SKIP LOCKED` give a pool of workers?
- Faster sequential scans
* Each worker locks a different set of rows without waiting for the others
- Rows are deleted automatically after the transaction
- It disables MVCC for the table
> Locked rows are skipped instead of waited on, which makes a table work as a concurrent job queue.
```

## Go deeper

- [PostgreSQL: data types](https://www.postgresql.org/docs/current/datatype.html)
- [Using EXPLAIN](https://www.postgresql.org/docs/current/using-explain.html)
- [Transaction isolation](https://www.postgresql.org/docs/current/transaction-iso.html)
- [SELECT: the locking clause](https://www.postgresql.org/docs/current/sql-select.html#SQL-FOR-UPDATE-SHARE)
- [Indexes: multicolumn and partial](https://www.postgresql.org/docs/current/indexes.html)

---
lesson: 8
day: 3
title: SQLAlchemy 2.0 and psycopg 3
summary: Typed ORM models, sessions and transactions, a repository behind the Protocol from day 1, avoiding N+1 queries, connection pools, async sessions and plain SQL with psycopg.
time: 2 h
tools: [SQLAlchemy 2.0, psycopg 3, sessions, connection pooling, selectinload]
project: p3
---

## Why it matters

Most Python services talk to PostgreSQL through SQLAlchemy, and version 2.0 changed the style: typed `Mapped[...]` models and `select()` everywhere. Code reviews will flag 1.x-style `session.query()` in new code, sessions held across requests, and lazy loading in loops.

## Key concepts

- **Engine:** one per process. Owns the **connection pool**.
- **Session:** a unit of work. It tracks objects you load or add, and flushes changes as SQL when you `commit()` (or before a query that needs them). One session per request or per message, never shared between threads.
- **Driver URL:** `postgresql+psycopg://user:pass@host:5432/db` uses psycopg 3 (`uv add "sqlalchemy>=2" "psycopg[binary]"`).
- **Typed models:** `Mapped[int]` is `NOT NULL`, `Mapped[int | None]` is nullable. Mypy understands them without a plugin.
- **Loading strategy:** relationships load lazily by default, which causes **N+1 queries** when you loop. Use `selectinload()` (one extra query for all children) or `joinedload()` (a join).
- **Pool size matters:** connections = processes × (`pool_size` + `max_overflow`). RDS instances have a `max_connections` limit that many containers can exhaust; RDS Proxy or PgBouncer helps.

## Tutorial: the database layer

```python
# src/orderflow/db.py
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class OrderRow(Base):
    __tablename__ = "orders"
    __table_args__ = (Index("orders_customer_created_idx", "customer_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    customer_id: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    items: Mapped[list[ItemRow]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="ItemRow.line_no"
    )


class ItemRow(Base):
    __tablename__ = "order_items"

    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), primary_key=True
    )
    line_no: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int]
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    order: Mapped[OrderRow] = relationship(back_populates="items")
```

One trap in that model: a bare `Mapped[datetime]` maps to `timestamp` **without** time zone. Always write `DateTime(timezone=True)`.

### A repository that satisfies the day 1 Protocol

```python
# src/orderflow/sql_repository.py
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from orderflow.db import ItemRow, OrderRow
from orderflow.domain import LineItem, Money, Order, Status


def to_domain(row: OrderRow) -> Order:
    return Order(
        id=row.id,
        customer_id=row.customer_id,
        status=Status(row.status),
        created_at=row.created_at,
        items=[LineItem(i.sku, i.quantity, Money(i.unit_price)) for i in row.items],
    )


class SqlOrders:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, order_id: uuid.UUID) -> Order | None:
        row = self.session.get(OrderRow, order_id, options=[selectinload(OrderRow.items)])
        return to_domain(row) if row else None

    def add(self, order: Order) -> None:
        row = self.session.get(OrderRow, order.id)
        if row is None:
            row = OrderRow(id=order.id, customer_id=order.customer_id, created_at=order.created_at)
            row.items = [
                ItemRow(line_no=n, sku=i.sku, quantity=i.quantity, unit_price=i.unit_price.amount)
                for n, i in enumerate(order.items, start=1)
            ]
            self.session.add(row)
        row.status = order.status.value
        row.total = order.total().amount

    def list_for_customer(self, customer_id: str, limit: int = 20) -> list[Order]:
        stmt = (
            select(OrderRow)
            .where(OrderRow.customer_id == customer_id)
            .order_by(OrderRow.created_at.desc())
            .limit(limit)
            .options(selectinload(OrderRow.items))   # 2 queries in total, not 1 + N
        )
        return [to_domain(row) for row in self.session.scalars(stmt)]
```

The repository never commits. The caller owns the transaction, so one request can change several things atomically.

### Wiring it into FastAPI

```python
# src/orderflow/database.py
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from orderflow.settings import get_settings

engine = create_engine(
    get_settings().database_url,
    pool_size=5,            # steady connections per process
    max_overflow=5,         # extra connections under bursts
    pool_pre_ping=True,     # replace connections the server closed (RDS failover, idle timeouts)
    pool_recycle=1800,
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_session() -> Iterator[Session]:
    with SessionLocal() as session:   # closes the session and rolls back anything uncommitted
        yield session


DbSession = Annotated[Session, Depends(get_session)]
```

```python
@app.post("/orders", status_code=201)
def create_order(body: OrderIn, session: DbSession) -> OrderOut:
    order = Order(customer_id=body.customer_id,
                  items=[LineItem(i.sku, i.quantity, Money(i.unit_price)) for i in body.items])
    SqlOrders(session).add(order)
    session.commit()                  # commit before answering, so a 201 means "saved"
    return OrderOut.from_domain(order)
```

Commit explicitly in the handler (or a service function) rather than in the dependency's teardown: if the commit fails, the client gets an error instead of a 201 for data that was never saved.

### Spotting N+1

Create the engine with `echo=True` in development, then list 20 orders and touch `row.items` in a loop without `selectinload`: you'll see one `SELECT` for orders and twenty for items. With `selectinload` it's two queries, whatever the page size.

### Concurrency with the ORM

For the "pay" transition, lock the row so two requests can't race:

```python
row = session.scalars(
    select(OrderRow).where(OrderRow.id == order_id).with_for_update()
).one_or_none()
```

SQLAlchemy also supports optimistic locking with a `version_id_col` in `__mapper_args__`; a stale update then raises `StaleDataError`, which you'd map to 409.

### Async sessions

```python
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

async_engine = create_async_engine("postgresql+psycopg://app:dev@localhost:5432/orderflow")
AsyncSessionLocal = async_sessionmaker(async_engine, expire_on_commit=False)


async def latest(customer_id: str) -> list[OrderRow]:
    async with AsyncSessionLocal() as session:
        result = await session.scalars(
            select(OrderRow).where(OrderRow.customer_id == customer_id)
            .options(selectinload(OrderRow.items)).limit(20)
        )
        return list(result)
```

In async code a lazy load can't run implicitly and raises `MissingGreenlet`. Eager-load what you need, every time.

### Plain SQL with psycopg 3

For reports or bulk work, skip the ORM:

```python
import psycopg
from psycopg.rows import dict_row

with psycopg.connect("postgresql://app:dev@localhost:5432/orderflow", row_factory=dict_row) as conn:
    rows = conn.execute(
        "SELECT status, count(*) AS n, sum(total) AS revenue FROM orders "
        "WHERE created_at >= %s GROUP BY status",
        (since,),
    ).fetchall()
# leaving the "with" block commits (or rolls back on an exception) and closes the connection
```

Always pass values as parameters (`%s` with a tuple). Never build SQL with f-strings: that's how SQL injection happens. psycopg sends the values separately from the SQL text.

## On the job

> Most connection-pool incidents look like "the API got slow, then started returning 500s" with `QueuePool limit of size 5 overflow 5 reached` in the logs. Causes: a slow query holding connections, a session left open across an external HTTP call, or more containers than the database's `max_connections` allows.

## Hands-on lab (60 min)

1. `uv add "sqlalchemy>=2" "psycopg[binary]"`, write `db.py` and `sql_repository.py`, and create the tables with `Base.metadata.create_all(engine)` for now (tomorrow's migrations replace this).
2. Switch the FastAPI app's `get_repo` to use `SqlOrders(session)` and run your day 2 API tests against PostgreSQL. Which tests needed changing?
3. Turn on `echo=True`, remove `selectinload` from `list_for_customer`, and count the queries for a page of 20. Put it back.
4. Implement `pay` with `with_for_update()` and prove with two threads (or two psql sessions plus the API) that a double payment returns 409.
5. Write the revenue report with psycopg and compare it to the same query through SQLAlchemy's `select(func.count(), func.sum(...))`.

## Check yourself

```quiz
? How should sessions be scoped in a web service?
- One global session shared by all requests
* One session per request (or per message), closed when the request ends
- One session per database table
- One session per thread, kept for the life of the process
> Sessions track state and hold a connection while in a transaction. Per-request sessions keep requests isolated.

? A page lists 50 orders and shows each order's items. With default lazy loading, how many queries run?
- 1
- 2
* 51: one for the orders and one per order for its items
- 50
> That's the N+1 problem. `selectinload` makes it 2 queries.

? What does `pool_pre_ping=True` do?
- Pings the database every second
* Tests a pooled connection before use and replaces it if the server closed it
- Opens all connections at startup
- Retries failed queries
> It avoids errors after failovers or idle-connection timeouts, at the cost of a tiny check per checkout.

? Why commit inside the handler instead of in the dependency's cleanup code?
- Dependencies can't run SQL
* So a failed commit becomes an error response, rather than the client receiving a success for data that was never saved
- Commits are faster in handlers
- FastAPI forbids yield dependencies
> The client should only see 201 once the data is durable.
```

## Go deeper

- [SQLAlchemy 2.0 unified tutorial](https://docs.sqlalchemy.org/en/20/tutorial/)
- [ORM declarative mapping with Mapped](https://docs.sqlalchemy.org/en/20/orm/declarative_tables.html)
- [Relationship loading techniques](https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html)
- [Connection pooling](https://docs.sqlalchemy.org/en/20/core/pooling.html)
- [psycopg 3: passing parameters](https://www.psycopg.org/psycopg3/docs/basic/params.html)

---
lesson: 9
day: 3
title: Migrations with Alembic and tests against a real database
summary: Generate, review and run Alembic migrations, change a busy table without downtime, and test the repository against PostgreSQL with a rollback per test.
time: 2 h
tools: [Alembic, zero-downtime migrations, Testcontainers, pytest fixtures]
project: p3
---

## Why it matters

Schema changes are where backend work meets production risk. A careless `ALTER TABLE` can lock the orders table for minutes. Teams expect you to write migrations that are reviewed, reversible where possible, and safe to run while the old version of the code is still serving traffic.

## Key concepts

- **Alembic** keeps an ordered chain of migration scripts, each with `upgrade()` and `downgrade()`, and records the current revision in the `alembic_version` table.
- **Autogenerate** compares your SQLAlchemy models with the database and drafts a migration. It's a draft: it misses renames (it sees a drop and an add), some constraint changes and anything outside the models. Always read it.
- **Expand and contract:** change the schema in steps that are each compatible with the running code. Add the new thing, deploy code that uses both, backfill, switch, then remove the old thing in a later release.
- **Locks:** most `ALTER TABLE` forms take an `ACCESS EXCLUSIVE` lock. Even a fast one can queue behind a long transaction and block every query after it. Set `lock_timeout` so a migration fails fast instead.
- **Test with the real database.** An in-memory SQLite database doesn't behave like PostgreSQL (types, locking, `ON CONFLICT`, `SKIP LOCKED`). Run integration tests against PostgreSQL in Docker.

## Tutorial: Alembic for orderflow

```bash
uv add alembic
uv run alembic init migrations
```

Delete the `sqlalchemy.url` line from `alembic.ini`, then point `migrations/env.py` at your models and settings:

```python
# migrations/env.py (the parts you change)
from orderflow.db import Base
from orderflow.settings import get_settings

config = context.config
if not config.get_main_option("sqlalchemy.url"):          # tests can set their own URL
    config.set_main_option("sqlalchemy.url", get_settings().database_url)
target_metadata = Base.metadata
```

Create and apply the first migration:

```bash
uv run alembic revision --autogenerate -m "create orders and order_items"
# read migrations/versions/xxxx_create_orders_and_order_items.py before going on
uv run alembic upgrade head
uv run alembic current           # which revision is the database on?
uv run alembic history
uv run alembic downgrade -1      # step back one
uv run alembic check             # fails if the models and migrations have drifted (good in CI)
```

### A migration that's safe on a busy table

Add a `paid_at` column and an index for it, without blocking writes:

```python
"""add orders.paid_at"""
import sqlalchemy as sa
from alembic import op

revision = "7c1d2e3f4a5b"
down_revision = "1a2b3c4d5e6f"


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s'")          # fail fast rather than queue behind traffic
    op.add_column("orders", sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True))
    with op.get_context().autocommit_block():        # CONCURRENTLY can't run in a transaction
        op.create_index(
            "orders_paid_at_idx", "orders", ["paid_at"],
            postgresql_concurrently=True, if_not_exists=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("orders_paid_at_idx", table_name="orders", postgresql_concurrently=True)
    op.drop_column("orders", "paid_at")
```

### What's safe and what isn't

| Change | Risk on a large, busy table | Safer approach |
|---|---|---|
| Add a nullable column | Instant | Just do it |
| Add a column with a constant default | Instant since PostgreSQL 11 | Just do it |
| `CREATE INDEX` | Blocks writes for the whole build | `CREATE INDEX CONCURRENTLY` |
| `SET NOT NULL` on an existing column | Full table scan under an exclusive lock | Add `CHECK (col IS NOT NULL) NOT VALID`, then `VALIDATE CONSTRAINT`, then `SET NOT NULL` |
| Rename a column | Old code breaks the moment it runs | Add new column, write both, backfill, read new, drop old (expand and contract) |
| Change a column type | Often rewrites the whole table | New column plus backfill in batches |
| Backfill millions of rows in one `UPDATE` | Long lock, huge WAL, replication lag | Batches of a few thousand, committed separately |

Run migrations as a **separate step before the new code is deployed** (on day 6 it's a one-off ECS task), never from every app container at startup where several would race.

### Testing against PostgreSQL

Start a test database once per test session, apply the real migrations, and wrap every test in a transaction that's rolled back:

```python
# tests/integration/conftest.py
import os
from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session

TEST_URL = os.environ.get(
    "ORDERFLOW_TEST_DATABASE_URL", "postgresql+psycopg://app:dev@localhost:5432/orderflow_test"
)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.upgrade(cfg, "head")               # the schema comes from the migrations under test
    eng = create_engine(TEST_URL)
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with engine.connect() as conn:
        outer = conn.begin()
        with Session(bind=conn, join_transaction_mode="create_savepoint") as s:
            yield s                            # code under test may call commit(): it commits a savepoint
        outer.rollback()                       # nothing survives the test
```

```python
# tests/integration/test_sql_repository.py
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from orderflow.domain import LineItem, Money, Order
from orderflow.sql_repository import SqlOrders

pytestmark = pytest.mark.integration


def test_round_trip(session: Session) -> None:
    order = Order(customer_id="c-1", items=[LineItem("A", 2, Money(Decimal("9.99")))])
    SqlOrders(session).add(order)
    session.commit()
    loaded = SqlOrders(session).get(order.id)
    assert loaded is not None
    assert loaded.total() == Money(Decimal("19.98"))
```

Create the test database once: `docker exec pg createdb -U app orderflow_test`. Then run `uv run pytest -m integration`.

If you'd rather not manage a container yourself, **Testcontainers** starts one from the test session (`uv add --dev "testcontainers[postgres]"`):

```python
from testcontainers.postgres import PostgresContainer


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    with PostgresContainer("postgres:17", driver="psycopg") as pg:
        yield pg.get_connection_url()
```

## On the job

> In a migration review, ask three questions: does it take a lock that blocks traffic on a big table, is it compatible with the code version currently running, and can it be rolled back or rolled forward if the deploy fails? Many teams also run `alembic check` in CI so a model change without a migration fails the build.

## Hands-on lab (60 min)

1. Initialise Alembic, autogenerate the first migration, read it, and apply it to a fresh database. Drop the `create_all` call from yesterday.
2. Write the `paid_at` migration above by hand, run `upgrade`, `downgrade -1` and `upgrade` again.
3. Plan a rename of `customer_id` to `account_id` as expand and contract: list the migrations and the code releases in order, without writing them all.
4. Build the integration fixtures, write tests for `get`, `add` (insert and update) and `list_for_customer`, and run them with `-m integration`.
5. Add a test that two `SqlOrders.add` calls with the same `idempotency_key` raise `IntegrityError`.

## Check yourself

```quiz
? Autogenerate produced a migration that drops `customer_id` and adds `account_id`. You meant a rename. What do you do?
- Run it; the data is copied automatically
* Edit it: autogenerate can't detect renames, and running it as is would lose the column's data
- Delete the models and regenerate
- Run `alembic check` to fix it
> Autogenerate is a draft. Renames look like a drop plus an add. Rewrite it (and on a live system, rename by expand and contract).

? Why use `CREATE INDEX CONCURRENTLY` on a production table?
- It builds the index faster
* It doesn't block writes while the index builds
- It works inside a transaction
- It compresses the index
> It takes longer and can't run inside a transaction, but inserts and updates keep flowing.

? What does `join_transaction_mode="create_savepoint"` achieve in the test fixture?
- It disables commits
* The code under test can call `commit()`, which only releases a savepoint, so the outer transaction can still roll everything back
- It runs each test in a new database
- It makes tests run in parallel
> Tests stay isolated and fast without truncating tables between them.

? Where should production migrations run?
- In every app container at startup
* As one separate step before the new application version is deployed
- By hand from a developer's laptop
- Only during maintenance windows, with the app stopped
> One runner avoids races between containers, and running first means the schema is ready (and backwards-compatible) when new code starts.
```

## Go deeper

- [Alembic tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html)
- [What autogenerate does and doesn't detect](https://alembic.sqlalchemy.org/en/latest/autogenerate.html#what-does-autogenerate-detect-and-what-does-it-not-detect)
- [PostgreSQL: ALTER TABLE notes on locking](https://www.postgresql.org/docs/current/sql-altertable.html)
- [SQLAlchemy: joining a session into an external transaction](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html#joining-a-session-into-an-external-transaction-such-as-for-test-suites)
- [Testcontainers for Python](https://testcontainers-python.readthedocs.io/)
