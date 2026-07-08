"""Phase 4c — CDC reconciliation: validate the pipeline against data that
never passed through it.

`order_events` is deliberately excluded from `dbz_publication` (Phase 4a) — it
never flows through Debezium/Kafka/the CDC consumer, which makes it an
independent oracle for the order's last known state rather than a check that
could pass even if the pipeline silently dropped the same events every time.

Two checks, both needing a Postgres + Snowflake connection in the same
process:
  - Correctness: does Snowflake RAW.retail.orders.order_state match the last
    state recorded in Postgres order_events, per order?
  - Lag: how long between the Postgres event firing and the row landing in
    Snowflake (_cdc_loaded_at), for orders where the states do match?

Two caveats worth knowing before reading the numbers:
  - MISSING_IN_SNOWFLAKE is expected, not a pipeline bug, for any order
    created before the Debezium connector was registered (Phase 4b uses
    snapshot.mode=never — it streams changes going forward only, it never
    backfills rows that existed before the replication slot was created).
    Only orders touched by the pipeline after connector registration should
    ever reach Snowflake.
  - lag_seconds is only real end-to-end pipeline latency for orders created
    via `--stream` mode, where order_events.event_timestamp tracks close to
    real wall-clock time. For orders created via `--historical` (or any
    bootstrap/backfill), event_timestamp is simulated business time that can
    be years away from wall-clock "now" — subtracting it from the very real
    _cdc_loaded_at mostly measures simulated-vs-real clock skew, not pipeline
    latency. Don't trust the aggregate lag stats on a mixed historical +
    stream dataset; they're only meaningful isolated to stream-created orders.

notebooks/04_cdc_reconciliation.ipynb (numbered 04, not 02 as SPEC.md's Phase 4c
planning text says — notebooks 02 and 03 were claimed by the Schema Registry
and Avro producer walkthroughs shipped the day after that plan was written)
imports fetch_postgres_oracle(),
fetch_snowflake_state(), and reconcile() from this module directly, so the
query logic has one source of truth with two ways to run it.

Usage:
    python scripts/validate_cdc_reconciliation.py

Requires DATABASE_URL (Postgres) and the Snowflake env vars documented in
snowflake_utils.py.
"""

import os
import statistics
import sys
from dataclasses import dataclass
from datetime import datetime

import psycopg2
from env_utils import load_env
from snowflake_utils import connect as connect_snowflake

_ORACLE_QUERY = """
    SELECT DISTINCT ON (order_id) order_id, new_state, event_timestamp
    FROM order_events
    ORDER BY order_id, event_timestamp DESC
"""

_SNOWFLAKE_QUERY = "SELECT order_id, order_state, _cdc_loaded_at FROM orders"


@dataclass(frozen=True)
class Reconciled:
    order_id: str
    pg_state: str
    pg_event_at: datetime
    sf_state: str | None
    sf_loaded_at: datetime | None

    @property
    def status(self) -> str:
        if self.sf_state is None:
            return "MISSING_IN_SNOWFLAKE"
        return "MATCH" if self.sf_state == self.pg_state else "MISMATCH"

    @property
    def lag_seconds(self) -> float | None:
        if self.sf_loaded_at is None:
            return None
        return (self.sf_loaded_at - self.pg_event_at).total_seconds()


def postgres_url() -> str:
    merged = {**load_env(), **os.environ}
    url = merged.get("DATABASE_URL")
    if not url:
        sys.exit("Missing required env var: DATABASE_URL")
    return url


def fetch_postgres_oracle(
    pg_conn: psycopg2.extensions.connection,
) -> dict[str, tuple[str, datetime]]:
    """Last known order state per order_id, from the CDC-independent event log."""
    with pg_conn.cursor() as cur:
        cur.execute(_ORACLE_QUERY)
        return {row[0]: (row[1], row[2]) for row in cur.fetchall()}


def fetch_snowflake_state(sf_conn) -> dict[str, tuple[str, datetime | None]]:  # noqa: ANN001
    with sf_conn.cursor() as cur:
        cur.execute(_SNOWFLAKE_QUERY)
        return {row[0]: (row[1], row[2]) for row in cur.fetchall()}


def reconcile(
    oracle: dict[str, tuple[str, datetime]],
    snowflake_state: dict[str, tuple[str, datetime | None]],
) -> list[Reconciled]:
    results = []
    for order_id, (pg_state, pg_event_at) in oracle.items():
        sf_state, sf_loaded_at = snowflake_state.get(order_id, (None, None))
        results.append(
            Reconciled(order_id, pg_state, pg_event_at, sf_state, sf_loaded_at)
        )
    return results


def _print_report(results: list[Reconciled]) -> None:
    by_status: dict[str, list[Reconciled]] = {}
    for r in results:
        by_status.setdefault(r.status, []).append(r)

    print(f"Compared {len(results)} orders against the Postgres order_events oracle.\n")
    for status in ("MATCH", "MISMATCH", "MISSING_IN_SNOWFLAKE"):
        rows = by_status.get(status, [])
        print(f"  {status}: {len(rows)}")
    if by_status.get("MISSING_IN_SNOWFLAKE"):
        print(
            "  (expected for orders that predate Debezium connector "
            "registration — see module docstring)"
        )
    mismatches = by_status.get("MISMATCH", [])
    if mismatches:
        print("\nSample mismatches (pg_state vs sf_state):")
        for r in mismatches[:10]:
            print(f"  {r.order_id}: pg={r.pg_state!r} sf={r.sf_state!r}")

    matched = by_status.get("MATCH", [])
    lags = [r.lag_seconds for r in matched if r.lag_seconds is not None]
    if lags:
        print(
            "\nEnd-to-end lag (seconds) — only trustworthy for --stream-created "
            "orders, see module docstring:"
        )
        print(f"n={len(lags)}:")
        print(f"  min={min(lags):.1f}  median={statistics.median(lags):.1f}  "
              f"mean={statistics.mean(lags):.1f}  max={max(lags):.1f}")
        if len(lags) >= 20:
            p95 = statistics.quantiles(lags, n=20)[18]
            print(f"  p95={p95:.1f}")


def main() -> None:
    pg_conn = psycopg2.connect(postgres_url())
    sf_conn = connect_snowflake()
    try:
        oracle = fetch_postgres_oracle(pg_conn)
        snowflake_state = fetch_snowflake_state(sf_conn)
    finally:
        pg_conn.close()
        sf_conn.close()

    results = reconcile(oracle, snowflake_state)
    _print_report(results)


if __name__ == "__main__":
    main()
