"""Phase 4c — CDC consumer: Postgres (Debezium/Kafka/Avro) -> Snowflake RAW.retail.*.

Consumer group / offset strategy (Pipeline Engineer behavioral rule — document
this explicitly): a fixed group ID (`GROUP_ID` below), `enable.auto.commit`
disabled, and manual offset commits issued only after the corresponding row
has been durably written to Snowflake (or, for a malformed event, to the dead
letter table). This makes the pipeline at-least-once: a crash between the
Snowflake write and the offset commit reprocesses that message on restart,
which is safe because every write is a MERGE keyed on the row's primary key.
`auto.offset.reset: earliest` only matters the first time this group ID is
ever used (no committed offset yet) — it means a brand-new consumer replays
full topic history instead of silently starting from the tail and dropping
whatever was already in the topic.

This consumer writes to RAW.retail.* only — it never touches ANALYTICS.*,
that's dbt's domain (Pipeline Engineer behavioral rule).

Usage:
    python scripts/cdc_consumer_snowflake.py
    python scripts/cdc_consumer_snowflake.py --duration 120   # exit after N secs

Requires SNOWFLAKE_PASSWORD in the environment (same convention as dbt's
profiles.yml) and SNOWFLAKE_ACCOUNT/SNOWFLAKE_USER either in the environment
or in .env. Role/warehouse/database/schema default to the LOADER/LOADING_WH/
RAW/RETAIL objects setup.sql grants to the CDC pipeline.
"""

import argparse
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import snowflake.connector
from avro_utils import simplify_avro_value
from confluent_kafka import Consumer
from confluent_kafka.schema_registry import SchemaRegistryClient
from confluent_kafka.schema_registry.avro import AvroDeserializer
from confluent_kafka.serialization import MessageField, SerializationContext
from snowflake_utils import connect as connect_snowflake

BOOTSTRAP_SERVERS = "localhost:29092"
SCHEMA_REGISTRY_URL = "http://localhost:8081"
GROUP_ID = "cdc-snowflake-consumer"


@dataclass(frozen=True)
class TableConfig:
    topic: str
    pk: str
    columns: tuple[str, ...]
    timestamp_columns: frozenset[str] = frozenset()


# Column lists match RAW.retail.* exactly (snowflake_setup/setup.sql), not the
# Postgres source table. `orders.first_event_at` (simulator/db.py) has no
# counterpart in RAW.retail.orders — it was never part of the Phase 2 bulk
# load schema — so it's deliberately dropped here rather than merged.
TABLES: dict[str, TableConfig] = {
    "orders": TableConfig(
        topic="retail.public.orders",
        pk="order_id",
        columns=(
            "order_id", "customer_id", "order_state", "order_date", "updated_at",
            "subtotal", "tax", "shipping_cost", "total_amount",
            "shipping_address_id", "is_stuck", "stuck_reason",
        ),
        timestamp_columns=frozenset({"order_date", "updated_at"}),
    ),
    "order_items": TableConfig(
        topic="retail.public.order_items",
        pk="order_item_id",
        columns=(
            "order_item_id", "order_id", "product_id", "quantity",
            "unit_price", "total_price",
        ),
    ),
    "payments": TableConfig(
        topic="retail.public.payments",
        pk="payment_id",
        columns=(
            "payment_id", "order_id", "payment_state", "amount", "payment_method",
            "payment_date", "authorization_date", "capture_date", "refund_date",
            "failure_reason", "retry_count",
        ),
        timestamp_columns=frozenset(
            {"payment_date", "authorization_date", "capture_date", "refund_date"}
        ),
    ),
}
_TOPIC_TO_TABLE = {cfg.topic: name for name, cfg in TABLES.items()}


def _coerce_timestamp(value: Any) -> Any:  # noqa: ANN401
    """Debezium's ZonedTimestamp type (TIMESTAMPTZ columns) arrives as an ISO
    8601 string, not an epoch number. Parse it into a real datetime so the
    Snowflake connector binds it as TIMESTAMP_TZ instead of VARCHAR."""
    if not isinstance(value, str):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _merge_row(
    cur: snowflake.connector.cursor.SnowflakeCursor,
    table: str,
    cfg: TableConfig,
    row: dict[str, Any],
) -> None:
    source_cols = ", ".join(f"%({c})s AS {c}" for c in cfg.columns)
    update_cols = ", ".join(f"{c} = source.{c}" for c in cfg.columns if c != cfg.pk)
    insert_cols = ", ".join(cfg.columns)
    insert_vals = ", ".join(f"source.{c}" for c in cfg.columns)
    sql = f"""
        MERGE INTO {table} AS target
        USING (SELECT {source_cols}) AS source
        ON target.{cfg.pk} = source.{cfg.pk}
        WHEN MATCHED THEN UPDATE SET {update_cols}, _cdc_loaded_at = CURRENT_TIMESTAMP()
        WHEN NOT MATCHED THEN INSERT ({insert_cols}, _cdc_loaded_at)
        VALUES ({insert_vals}, CURRENT_TIMESTAMP())
    """
    params = {
        c: _coerce_timestamp(row.get(c)) if c in cfg.timestamp_columns else row.get(c)
        for c in cfg.columns
    }
    cur.execute(sql, params)


def _dead_letter(
    cur: snowflake.connector.cursor.SnowflakeCursor,
    topic: str,
    partition: int,
    offset: int,
    error: str,
    raw_key: object,
    raw_value: object,
) -> None:
    cur.execute(
        """
        INSERT INTO _cdc_dead_letter
            (topic, kafka_partition, kafka_offset, error_message, raw_key, raw_value)
        SELECT
            %(topic)s, %(partition)s, %(offset)s,
            %(error)s, %(raw_key)s, %(raw_value)s
        """,
        {
            "topic": topic,
            "partition": partition,
            "offset": offset,
            "error": error[:2000],
            "raw_key": repr(raw_key)[:8000],
            "raw_value": repr(raw_value)[:8000],
        },
    )


def run(duration_secs: float | None = None) -> None:
    sys.stdout.reconfigure(line_buffering=True)

    conn = connect_snowflake()
    cur = conn.cursor()
    print(f"Connected to Snowflake {conn.database}.{conn.schema} as role {conn.role}")

    registry = SchemaRegistryClient({"url": SCHEMA_REGISTRY_URL})
    key_deserializer = AvroDeserializer(registry)
    value_deserializer = AvroDeserializer(registry)

    consumer = Consumer({
        "bootstrap.servers": BOOTSTRAP_SERVERS,
        "group.id": GROUP_ID,
        "enable.auto.commit": False,
        "auto.offset.reset": "earliest",
    })
    consumer.subscribe(list(_TOPIC_TO_TABLE))

    topics = ", ".join(_TOPIC_TO_TABLE)
    print(f"Consuming {topics} as group '{GROUP_ID}' -> Ctrl-C to stop\n")

    deadline = time.monotonic() + duration_secs if duration_secs else None
    stats = {"merged": 0, "no_op_deletes": 0, "dead_lettered": 0}

    try:
        while deadline is None or time.monotonic() < deadline:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                print(f"! consumer error: {msg.error()}", file=sys.stderr)
                continue

            topic = msg.topic()
            table = _TOPIC_TO_TABLE[topic]
            cfg = TABLES[table]
            key_ctx = SerializationContext(topic, MessageField.KEY)
            value_ctx = SerializationContext(topic, MessageField.VALUE)

            raw_key = msg.key()
            raw_value = msg.value()
            try:
                key = simplify_avro_value(key_deserializer(raw_key, key_ctx))
                value = value_deserializer(raw_value, value_ctx)
            except Exception as exc:  # noqa: BLE001 - any bad bytes land in the DLQ
                err = f"deserialize failed: {exc}"
                _dead_letter(
                    cur, topic, msg.partition(), msg.offset(), err, raw_key, raw_value
                )
                consumer.commit(msg, asynchronous=False)
                stats["dead_lettered"] += 1
                continue

            if value is None:
                # Debezium tombstone. tombstones.on.delete is false and this
                # schema has no hard deletes (Phase 4a/4b), so this shouldn't
                # occur in practice — logged rather than silently skipped.
                print(f"! tombstone for {table} key={key} (unexpected: no deletes)")
                consumer.commit(msg, asynchronous=False)
                continue

            op = value.get("op")
            try:
                if op in ("c", "r", "u"):
                    after = simplify_avro_value(value.get("after"))
                    if after is None:
                        raise ValueError(f"op={op!r} has no 'after' payload")
                    _merge_row(cur, table, cfg, after)
                    stats["merged"] += 1
                elif op == "d":
                    # No hard deletes exist in this schema today (4a/4b
                    # erratum) — explicit no-op, not a silently swallowed path.
                    print(f"  [{table}] op=d key={key} — no-op (no hard deletes)")
                    stats["no_op_deletes"] += 1
                else:
                    raise ValueError(f"unrecognized Debezium op code: {op!r}")
            except Exception as exc:  # noqa: BLE001 - any row-level failure lands in the DLQ
                _dead_letter(
                    cur, topic, msg.partition(), msg.offset(), str(exc), key, value
                )
                stats["dead_lettered"] += 1

            consumer.commit(msg, asynchronous=False)
    except KeyboardInterrupt:
        pass
    finally:
        consumer.close()
        cur.close()
        conn.close()
        print(
            f"\nStopped. merged={stats['merged']} "
            f"no_op_deletes={stats['no_op_deletes']} "
            f"dead_lettered={stats['dead_lettered']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="CDC consumer: Kafka/Avro -> Snowflake RAW.retail.* via MERGE"
    )
    parser.add_argument(
        "--duration", type=float, default=None,
        help="Exit after N seconds (for testing); default runs forever",
    )
    args = parser.parse_args()
    run(duration_secs=args.duration)


if __name__ == "__main__":
    main()
