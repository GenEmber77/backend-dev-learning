---
lesson: 13
day: 5
title: Amazon SQS from Python
summary: Standard and FIFO queues, the receive, process, delete cycle, visibility timeouts, long polling, dead-letter queues and redrive, with boto3 and tests in moto.
time: 2 h
tools: [Amazon SQS, boto3, dead-letter queues, long polling, moto]
project: p5
---

## Why it matters

"SQS/Kafka" in the job post means work is split between an API that answers fast and workers that do the slow or failure-prone parts: generating invoices, calling payment providers, syncing to other systems. You need to know exactly what SQS guarantees (and doesn't), because most messaging bugs come from assuming exactly-once delivery or forgetting what happens when a worker crashes halfway through.

## Key concepts

- **At-least-once delivery.** A standard queue may deliver a message more than once and not always in order. Your consumer must be **idempotent** (lesson 15).
- **Receive, process, delete.** Receiving a message doesn't remove it. It becomes invisible for the **visibility timeout** (default 30 seconds, up to 12 hours). Delete it when you're done; if you don't (a crash or an exception), it reappears and someone else gets it.
- **Long polling:** `WaitTimeSeconds` up to 20 makes `ReceiveMessage` wait for messages instead of returning empty, which cuts cost and latency.
- **Dead-letter queue (DLQ):** a redrive policy with `maxReceiveCount` moves a message that keeps failing to another queue, so one poison message can't block or loop forever. You inspect, fix, then **redrive** it back.
- **FIFO queues** (names end in `.fifo`) keep order within a `MessageGroupId` and drop duplicates sent with the same `MessageDeduplicationId` within 5 minutes. Throughput per group is limited, and one stuck message blocks its group.
- **Limits worth remembering:** messages up to 1 MiB (raised from 256 KiB in August 2025), batches of 10, retention from 1 minute to 14 days (default 4 days), delivery delay up to 15 minutes.

| | Standard | FIFO |
|---|---|---|
| Delivery | At least once | Exactly-once *processing* within the 5-minute dedup window |
| Order | Best effort | Strict within a message group |
| Throughput | Nearly unlimited | Lower per queue; high-throughput mode raises it |
| Use for | Most background jobs | Per-entity sequences where order matters (one order's events) |

## Tutorial: publish and consume with boto3

```python
# src/orderflow/events.py
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

EventType = Literal["order.created", "order.paid", "order.cancelled", "order.shipped"]


class OrderEvent(BaseModel):
    id: UUID = Field(default_factory=uuid4)          # consumers deduplicate on this
    type: EventType
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    version: int = 1                                 # bump when the shape changes
    order_id: UUID
    data: dict[str, Any] = Field(default_factory=dict)
```

```python
# src/orderflow/sqs.py
from mypy_boto3_sqs import SQSClient

from orderflow.events import OrderEvent


def publish(sqs: SQSClient, queue_url: str, event: OrderEvent) -> str:
    response = sqs.send_message(
        QueueUrl=queue_url,
        MessageBody=event.model_dump_json(),
        MessageAttributes={"type": {"DataType": "String", "StringValue": event.type}},
    )
    return response["MessageId"]
```

The worker loop, replacing the placeholder from lesson 12:

```python
# src/orderflow/worker.py
import logging
import signal
import threading

import boto3
from pydantic import ValidationError

from orderflow.events import OrderEvent
from orderflow.handlers import handle_event        # your business logic: OrderEvent -> None
from orderflow.logging_setup import configure_logging
from orderflow.settings import get_settings

log = logging.getLogger("orderflow.worker")
stop = threading.Event()


def main() -> None:
    configure_logging()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    sqs = boto3.client("sqs")
    queue_url = sqs.get_queue_url(QueueName=get_settings().events_queue)["QueueUrl"]

    while not stop.is_set():
        response = sqs.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=10,
            WaitTimeSeconds=20,                     # long polling
            VisibilityTimeout=60,                   # longer than the slowest message takes
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        )
        for message in response.get("Messages", []):
            message_id = message["MessageId"]
            try:
                handle_event(OrderEvent.model_validate_json(message["Body"]))
            except ValidationError:
                log.exception("malformed message", extra={"message_id": message_id})
                continue                            # retries won't fix it; it'll reach the DLQ
            except Exception:
                log.exception("handler failed", extra={"message_id": message_id})
                continue                            # becomes visible again after the timeout
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=message["ReceiptHandle"])


if __name__ == "__main__":
    main()
```

What happens to a message that fails three times with `maxReceiveCount = 3`: it's received, not deleted, reappears 60 seconds later, fails again, and on the fourth receive attempt SQS moves it to the DLQ instead. Set the visibility timeout above your worst-case processing time; for a long job, extend it while you work with `change_message_visibility`.

On shutdown: `SIGTERM` sets `stop`, the current `receive_message` returns within 20 seconds, the batch finishes, and the loop ends. Set the ECS `stopTimeout` comfortably above 20 seconds plus one batch of work.

### FIFO: ordering per order

```python
sqs.send_message(
    QueueUrl=fifo_url,                           # ...orderflow-events.fifo
    MessageBody=event.model_dump_json(),
    MessageGroupId=str(event.order_id),           # events for one order stay in order
    MessageDeduplicationId=str(event.id),         # resends of the same event are dropped
)
```

### Testing with moto

```python
# tests/test_sqs.py
from uuid import uuid4

import boto3
from moto import mock_aws

from orderflow.events import OrderEvent
from orderflow.sqs import publish


@mock_aws
def test_publish_puts_the_event_on_the_queue() -> None:
    sqs = boto3.client("sqs", region_name="ap-southeast-2")
    url = sqs.create_queue(QueueName="test-events")["QueueUrl"]
    event = OrderEvent(type="order.paid", order_id=uuid4())

    publish(sqs, url, event)

    [message] = sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=1)["Messages"]
    assert OrderEvent.model_validate_json(message["Body"]).id == event.id
```

`mock_aws` patches boto3 inside the test, so nothing touches real AWS. `uv add --dev "moto[sqs,s3]"`.

### Redriving from the DLQ

After fixing a bug, move the failed messages back to the queue they came from:

```bash
aws sqs start-message-move-task --source-arn arn:aws:sqs:ap-southeast-2:123456789012:orderflow-events-dlq
aws sqs list-message-move-tasks --source-arn arn:aws:sqs:ap-southeast-2:123456789012:orderflow-events-dlq
```

### Other ways to consume SQS

- **Lambda event source mapping:** AWS polls the queue and invokes a function with batches. Return `batchItemFailures` so only failed messages are retried, not the whole batch.
- **SNS fan-out:** publish once to an SNS topic with several SQS queues subscribed, so each consumer team has its own queue and DLQ.
- **EventBridge** routes events by content rules to many targets, including SQS.

## On the job

> The two alarms every SQS consumer needs: messages visible in the DLQ greater than zero, and `ApproximateAgeOfOldestMessage` on the main queue above what the business tolerates (say 5 minutes). The first says something is failing; the second says workers can't keep up or have stopped.

## Hands-on lab (60 min)

1. With the Compose stack running, write `events.py`, `sqs.py` and a `handlers.py` that logs the event. Publish an `order.created` event from the API's create endpoint.
2. Run the worker and watch it log events, then `docker compose logs -f worker`.
3. Make the handler raise for one specific order ID. Create that order and watch the message get received three times, then appear in the DLQ (`aws sqs receive-message --queue-url .../orderflow-events-dlq` against the emulator).
4. Remove the bug and redrive the message (against real AWS the move-task command works; with the emulator, receive from the DLQ and re-send in a short script).
5. Write the moto test above and a test that a malformed body isn't deleted.

## Check yourself

```quiz
? A worker receives a message, then crashes before deleting it. What happens?
- The message is lost
* It becomes visible again when the visibility timeout ends, and another receive gets it
- SQS deletes it after 30 seconds
- It moves straight to the dead-letter queue
> Receiving hides a message; only `DeleteMessage` removes it. That's why delivery is at least once.

? Processing a message sometimes takes 3 minutes, and the visibility timeout is 30 seconds. What goes wrong?
- Nothing; SQS waits for the delete
* The message reappears while it's still being processed, so another worker processes it too
- The message is moved to the DLQ immediately
- SQS throttles the worker
> Set the timeout above the worst case, or extend it with `ChangeMessageVisibility` during long work.

? What does `WaitTimeSeconds=20` on `ReceiveMessage` do?
- Delays every message by 20 seconds
* Long polling: waits up to 20 seconds for messages before returning, reducing empty responses and cost
- Sets the visibility timeout to 20 seconds
- Deletes messages older than 20 seconds
> Short polling returns immediately, often empty. Long polling is almost always what you want.

? Events for one order must be processed in order, and other orders can run in parallel. Which SQS setup fits?
- A standard queue with one worker
* A FIFO queue with `MessageGroupId` set to the order ID
- A standard queue with `DelaySeconds`
- One queue per order
> FIFO keeps order within a group and runs different groups in parallel.
```

## Go deeper

- [Amazon SQS visibility timeout](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html)
- [Dead-letter queues and redrive](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html)
- [SQS message quotas](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/quotas-messages.html)
- [FIFO queues](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-fifo-queues.html)
- [boto3 SQS client](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/sqs.html)
- [moto](https://docs.getmoto.org/en/latest/)

---
lesson: 14
day: 5
title: Kafka for Python developers
summary: Topics, partitions, keys and offsets, consumer groups and rebalances, delivery semantics, a producer and consumer with confluent-kafka, Amazon MSK, and when to pick Kafka over SQS.
time: 2 h
tools: [Apache Kafka 4, confluent-kafka, consumer groups, Amazon MSK]
project: p5
---

## Why it matters

Where SQS is a queue of jobs, Kafka is a durable, ordered **log** that many independent consumers read at their own pace, and can re-read. Teams use it for event streams that several services subscribe to, for analytics pipelines and for replaying history. If the platform uses Kafka you'll be asked about partitions, keys, consumer groups and what "exactly once" really means.

## Key concepts

- **Topic** = a named log split into **partitions**. Each partition is an ordered, append-only sequence; each record has an **offset**.
- **Keys choose partitions.** Records with the same key go to the same partition, so they're ordered relative to each other. Ordering across partitions isn't guaranteed.
- **Retention**, not deletion on read: records stay for a time or size limit (or forever with log compaction, which keeps the latest value per key). Consumers can rewind.
- **Consumer groups** share work: each partition is read by exactly one consumer in a group, so a group can't usefully have more consumers than partitions. Different groups each get every record.
- **Offsets are committed per group.** Commit after processing for at-least-once; before processing for at-most-once.
- **Replication:** a production topic has replication factor 3; with `acks=all` and `min.insync.replicas=2`, a write survives one broker failing.
- **Exactly once** inside Kafka (read from Kafka, write to Kafka) is possible with idempotent producers and transactions. The moment a side effect leaves Kafka (a database write, an email), you're back to at-least-once plus an idempotent consumer.
- **Kafka 4.x runs without ZooKeeper** (KRaft mode). Kafka 4.2 also made **share groups** ("queues for Kafka") production-ready: consumers share records from the same partitions with per-record acknowledgement, giving queue-like behaviour without per-partition ordering.

## Tutorial: produce and consume

```bash
docker compose --profile kafka up -d kafka
uv add confluent-kafka
docker compose exec kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka:19092 \
  --create --topic orders.events --partitions 3 --replication-factor 1
```

```python
# src/orderflow/kafka_events.py
import logging

from confluent_kafka import KafkaError, Message, Producer

from orderflow.events import OrderEvent

log = logging.getLogger(__name__)

producer = Producer({
    "bootstrap.servers": "localhost:9092",
    "enable.idempotence": True,     # retries can't create duplicates; implies acks=all
    "linger.ms": 5,                 # wait up to 5 ms to batch records together
    "compression.type": "zstd",
})


def delivered(err: KafkaError | None, msg: Message) -> None:
    if err is not None:
        log.error("delivery failed for key %s: %s", msg.key(), err)


def publish(event: OrderEvent) -> None:
    producer.produce(
        "orders.events",
        key=str(event.order_id),               # one order -> one partition -> ordered
        value=event.model_dump_json().encode(),
        headers={"type": event.type},
        on_delivery=delivered,
    )
    producer.poll(0)                           # run any pending delivery callbacks


def close() -> None:
    producer.flush(10)                         # wait for outstanding records before exiting
```

The Python client wraps librdkafka, where idempotence is **off** by default (unlike the Java client), so set it explicitly. `produce()` is asynchronous: it queues the record and returns. Delivery is confirmed later in the callback, which only runs when you call `poll()` or `flush()`.

```python
# src/orderflow/kafka_worker.py
import signal
import threading

from confluent_kafka import Consumer, KafkaException

from orderflow.events import OrderEvent
from orderflow.handlers import handle_event

stop = threading.Event()


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    consumer = Consumer({
        "bootstrap.servers": "localhost:9092",
        "group.id": "invoice-worker",
        "auto.offset.reset": "earliest",       # where a brand-new group starts reading
        "enable.auto.commit": False,           # we commit after processing
    })
    consumer.subscribe(["orders.events"])
    try:
        while not stop.is_set():
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                raise KafkaException(msg.error())
            value = msg.value()
            if value is None:                  # a tombstone (deletion marker in compacted topics)
                continue
            handle_event(OrderEvent.model_validate_json(value))
            consumer.commit(message=msg, asynchronous=False)
    finally:
        consumer.close()                        # leave the group so partitions move at once


if __name__ == "__main__":
    main()
```

Committing synchronously after every record is the simplest correct version. At higher volume, commit every N records or every few seconds; a crash then replays at most that many, which idempotent handlers absorb.

### Watch partitions and groups at work

```bash
K="docker compose exec kafka /opt/kafka/bin"
# produce keyed records: type key:value lines, then Ctrl+D
$K/kafka-console-producer.sh --bootstrap-server kafka:19092 --topic orders.events \
  --property parse.key=true --property key.separator=:
# in two terminals, the same group: each consumer gets some partitions
$K/kafka-console-consumer.sh --bootstrap-server kafka:19092 --topic orders.events \
  --group demo --property print.key=true --property print.partition=true
# lag per partition, and rewinding a stopped group
$K/kafka-consumer-groups.sh --bootstrap-server kafka:19092 --describe --group demo
$K/kafka-consumer-groups.sh --bootstrap-server kafka:19092 --group demo \
  --reset-offsets --to-earliest --topic orders.events --execute
```

**Lag** (latest offset minus committed offset) is Kafka's equivalent of queue depth. Alarm on it.

### Schemas and compatibility

Producers and consumers deploy separately, so event shapes must evolve compatibly: add optional fields, never remove or retype a field consumers read, and bump `version` for breaking changes (or publish to a new topic). Larger teams enforce this with Avro or Protobuf and a schema registry (Confluent Schema Registry, or AWS Glue Schema Registry with MSK).

### Kafka on AWS

**Amazon MSK** runs Kafka for you, either provisioned (you size brokers) or **MSK Serverless**. Python clients authenticate with IAM using the `aws-msk-iam-sasl-signer-python` package and an OAUTHBEARER callback, so no passwords are stored. Kafka Connect connectors (MSK Connect) move data to and from S3, databases and other systems.

## SQS or Kafka?

| | SQS | Kafka (MSK) |
|---|---|---|
| Model | Queue: a message is consumed and deleted | Log: records stay; each group tracks its position |
| Many independent consumers | Fan out with SNS to several queues | Built in: one group per consumer |
| Replay history | No (only the DLQ) | Yes, reset offsets within retention |
| Ordering | FIFO per message group | Per partition, by key |
| Scaling consumers | Add workers freely | Up to the partition count per group |
| Operations | Fully managed, nothing to size | Brokers, partitions, retention and upgrades to plan (less with MSK Serverless) |
| Typical use | Background jobs, task distribution | Event streams shared by many services, analytics, change data capture |

A defensible default: SQS for "do this job", Kafka for "this happened, and several systems care, possibly later".

## On the job

> When a Kafka consumer misbehaves, check three things: is the group rebalancing over and over (processing slower than `max.poll.interval.ms`, so the broker thinks the consumer died), is lag growing on one partition only (a hot key), and are offsets committed before or after the work.

## Hands-on lab (60 min)

1. Create the topic, run the console producer with keys `o-1`, `o-2` and `o-3`, and see which partition each key lands on. Send more records with the same keys; they stay on their partitions.
2. Start two console consumers in group `demo`, then a third, then a fourth. Which one gets nothing, and why?
3. Write the Python producer and worker, and publish from the API alongside SQS (behind a setting such as `ORDERFLOW_EVENTS_BACKEND=kafka`).
4. Kill the worker with `kill -9` between processing and committing (add a `time.sleep(5)` there to make it easy), restart it, and watch the record get processed twice. That's at-least-once.
5. Describe the group, note the lag, then reset it to the earliest offset and watch every event replay.

## Check yourself

```quiz
? A topic has 6 partitions. A consumer group runs 8 consumers. What happens?
- Records are split across all 8 consumers
* 6 consumers get one partition each and 2 sit idle
- Kafka creates 2 more partitions
- Each record goes to 8 consumers
> Within a group, a partition is assigned to one consumer. More consumers than partitions leaves some idle.

? How do you keep all events for one order in order in Kafka?
- Use one partition for the whole topic
* Use the order ID as the record key, so its events land on one partition
- Set `enable.idempotence` on the consumer
- Commit offsets synchronously
> Same key, same partition, preserved order. One partition overall would also work but kills parallelism.

? A consumer commits the offset, then processes the record, then crashes mid-processing. What delivery guarantee is that?
* At most once: the record won't be read again, so it can be lost
- At least once
- Exactly once
- None of these
> Commit after processing for at-least-once; then make the handler idempotent.

? Which setting must you add explicitly for an idempotent producer with the Python client?
- `acks=0`
* `enable.idempotence=True`, because librdkafka defaults it to false
- `auto.offset.reset=earliest`
- `enable.auto.commit=False`
> The Java client enables idempotence by default since Kafka 3.0; librdkafka (used by confluent-kafka) doesn't.
```

## Go deeper

- [Apache Kafka: introduction and design](https://kafka.apache.org/documentation/#introduction)
- [confluent-kafka Python client](https://docs.confluent.io/kafka-clients/python/current/overview.html)
- [librdkafka configuration properties](https://github.com/confluentinc/librdkafka/blob/master/CONFIGURATION.md)
- [Amazon MSK developer guide](https://docs.aws.amazon.com/msk/latest/developerguide/what-is-msk.html)
- [KIP-932: Queues for Kafka](https://cwiki.apache.org/confluence/display/KAFKA/KIP-932%3A+Queues+for+Kafka)

---
lesson: 15
day: 5
title: Reliable event-driven patterns
summary: Solve the dual-write problem with a transactional outbox, make consumers idempotent, retry with backoff and jitter, handle poison messages, keep order where it matters, and test it all.
time: 2 h
tools: [transactional outbox, idempotent consumers, tenacity, DLQ alarms, claim check]
project: p5
---

## Why it matters

Two bugs appear in almost every event-driven system. First, the **dual write**: the API saves the order and then publishes an event; if the process dies between the two, the database and the event stream disagree for ever. Second, **duplicate processing**: a message arrives twice and the customer gets two invoices. The patterns here fix both and are standard interview material.

## Key concepts

- **Dual-write problem:** you can't commit a database transaction and send to SQS or Kafka atomically.
- **Transactional outbox:** write the event into an `outbox` table in the **same transaction** as the business change. A relay process reads unsent rows and publishes them, then marks them sent. If the relay crashes after publishing but before marking, the event is published again, so consumers must be idempotent. (Change data capture with Debezium reading the PostgreSQL WAL is the heavier-duty version of the same idea.)
- **Idempotent consumer:** record each processed message ID in a table with a unique key, in the same transaction as the side effect. A duplicate hits the unique constraint and is skipped.
- **External side effects** (S3 uploads, emails, payments) can't join your database transaction. Make them idempotent themselves: a deterministic S3 key that's safe to overwrite, or an idempotency key sent to the payment provider.
- **Retries:** retry only transient failures (timeouts, throttling, 5xx), with exponential backoff and **jitter** so a fleet of workers doesn't retry in lockstep. Don't retry validation errors; send them to the DLQ.
- **Claim check:** for big payloads, put the data in S3 and send only the key in the message.

## Tutorial: outbox and idempotency in orderflow

```sql
CREATE TABLE outbox (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id   uuid NOT NULL UNIQUE,
    topic      text NOT NULL,
    key        text NOT NULL,
    payload    jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at    timestamptz
);
CREATE INDEX outbox_unsent_idx ON outbox (id) WHERE sent_at IS NULL;

CREATE TABLE processed_messages (
    consumer     text NOT NULL,
    message_id   uuid NOT NULL,
    processed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (consumer, message_id)
);
```

(Create these through an Alembic migration with matching `OutboxRow` and `ProcessedMessage` models.)

**1. The business change and the event commit together:**

```python
# src/orderflow/services.py
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from orderflow.db import OrderRow, OutboxRow
from orderflow.domain import Order
from orderflow.events import OrderEvent
from orderflow.sql_repository import to_domain


class NotFound(Exception):
    pass


def pay_order(session: Session, order_id: UUID) -> Order:
    row = session.scalars(
        select(OrderRow).where(OrderRow.id == order_id)
        .options(selectinload(OrderRow.items)).with_for_update()
    ).one_or_none()
    if row is None:
        raise NotFound(order_id)
    order = to_domain(row)
    order.pay()                                     # raises InvalidTransition if not allowed
    row.status = order.status.value
    event = OrderEvent(type="order.paid", order_id=order.id,
                       data={"total": str(order.total().amount)})
    session.add(OutboxRow(event_id=event.id, topic="orders.events", key=str(order.id),
                          payload=event.model_dump(mode="json")))
    session.commit()                                # both saved, or neither
    return order
```

**2. A relay publishes what's waiting.** Run it as its own small loop (or inside the worker):

```python
# src/orderflow/outbox.py
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from orderflow.db import OutboxRow


def relay_once(session: Session, send: Callable[[OutboxRow], None], batch: int = 100) -> int:
    rows = session.scalars(
        select(OutboxRow)
        .where(OutboxRow.sent_at.is_(None))
        .order_by(OutboxRow.id)
        .limit(batch)
        .with_for_update(skip_locked=True)          # several relays can run safely
    ).all()
    for row in rows:
        send(row)                                    # SQS send_message, or Kafka produce + flush
        row.sent_at = datetime.now(UTC)
    session.commit()
    return len(rows)
```

**3. Consumers skip what they've already done:**

```python
# src/orderflow/idempotency.py
from collections.abc import Callable

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from orderflow.db import ProcessedMessage
from orderflow.events import OrderEvent


def handle_once(
    session: Session, consumer: str, event: OrderEvent,
    apply: Callable[[Session, OrderEvent], None],
) -> bool:
    claimed = session.execute(
        insert(ProcessedMessage)
        .values(consumer=consumer, message_id=event.id)
        .on_conflict_do_nothing()
        .returning(ProcessedMessage.message_id)
    ).first()
    if claimed is None:
        session.rollback()
        return False                                # a duplicate: acknowledge it and move on
    apply(session, event)                           # database side effects, same transaction
    session.commit()
    return True
```

The insert and the side effects commit together. If `apply` raises, the whole transaction rolls back, the message ID isn't recorded, and the retry can try again.

### Retries with backoff and jitter

```python
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_random_exponential


class TransientError(Exception):
    """Timeouts, throttling, 5xx from a dependency."""


@retry(
    retry=retry_if_exception_type(TransientError),
    wait=wait_random_exponential(multiplier=0.5, max=10),   # 0.5 s, 1 s, 2 s... randomised
    stop=stop_after_attempt(5),
    reraise=True,
)
def charge(order_id: str, amount: str) -> None:
    ...
```

With queues you often get retries for free: don't delete the message and it comes back after the visibility timeout. In-process retries are for short blips; queue redelivery is for longer outages; the DLQ is for things that will never succeed.

### Ordering, when it matters

- Use FIFO message groups or Kafka keys per order (lessons 13 and 14).
- Or make handlers tolerate disorder: carry a `version` or timestamp and ignore events older than what you've stored (`UPDATE ... WHERE version < $new`).
- Never rely on wall-clock order across different producers.

### Testing event code

| Level | What to test |
|---|---|
| Unit | Handlers as plain functions of `(session or fakes, event)`; event models serialise and parse (`model_validate_json(model_dump_json())`) |
| Integration | `pay_order` writes one outbox row in the same transaction; `handle_once` returns `False` the second time; relay with a fake `send` |
| Contract | A JSON Schema snapshot of `OrderEvent` (`OrderEvent.model_json_schema()`) checked in CI, so a breaking change is a visible diff |
| End to end | Compose stack: create and pay an order, and the worker writes the invoice |

## On the job

> In a design review, when someone says "and then we publish an event", ask: what happens if the process dies between the commit and the publish, and what happens if the event is delivered twice? The outbox and idempotent consumers are the standard answers. Mention CDC (Debezium) as the alternative when the outbox table gets busy.

## Hands-on lab (75 min)

1. Add the outbox and processed-messages tables with a migration, and the two models.
2. Change the pay endpoint to call `pay_order`, then confirm in psql that one outbox row appears per payment and none when payment fails with 409.
3. Run `relay_once` in a loop in the worker process, publishing to SQS. Kill the relay between `send` and `commit` and show the duplicate it creates.
4. Wrap the invoice handler in `handle_once` and show the duplicate from step 3 is skipped.
5. Write integration tests for steps 2 and 4.

## Check yourself

```quiz
? An endpoint commits an order, then calls `sqs.send_message`. The container is killed between the two. What's the result?
- SQS rolls back the database
* The order is saved but no event is ever sent, so downstream systems never hear about it
- The event is sent twice
- Nothing; the AWS SDK retries after restart
> That's the dual-write problem. An outbox row written in the same transaction fixes it.

? Why must consumers of an outbox relay be idempotent?
- Outbox rows are deleted before sending
* The relay can publish an event and crash before marking it sent, so the event is published again
- SQS reorders messages
- Kafka drops duplicate keys
> Outbox gives at-least-once publishing. Duplicates are expected and handled by the consumer.

? An idempotent consumer records processed message IDs. Where should that insert happen?
- In a separate transaction, before processing
* In the same database transaction as the side effects it guards
- After the message is deleted from the queue
- In Redis with no expiry
> If they commit separately, a crash in between either loses the work or skips it for ever.

? A payment API call failed with HTTP 400 because the card number is invalid. Should the worker retry with backoff?
- Yes, five times with jitter
* No, it's not transient; record the failure (or send it to the DLQ) instead
- Yes, forever
- Only if it's a FIFO queue
> Retry timeouts, throttling and 5xx. A 400 will fail the same way every time.
```

## Go deeper

- [Transactional outbox pattern](https://microservices.io/patterns/data/transactional-outbox.html)
- [Idempotent consumer pattern](https://microservices.io/patterns/communication-style/idempotent-consumer.html)
- [AWS Builders' Library: timeouts, retries and backoff with jitter](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/)
- [Tenacity](https://tenacity.readthedocs.io/)
- [SQLAlchemy: PostgreSQL INSERT ... ON CONFLICT](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#insert-on-conflict-upsert)
