# Incident Runbook

Operational playbooks for the CDC pipeline (Postgres → Debezium → Kafka → Snowflake).
Entries are added as real incidents are found and worked through — this is not
speculative documentation.

---

## CDC Schema Evolution (Phase 4d, 2026-07-10)

Exercise run against the live `orders` table already being written to by the Phase 4c
consumer. Two changes made directly in Postgres; observed what the Schema Registry did
with each, and what recovery looked like when one broke the pipeline.

### Accepted change: additive nullable column

```sql
ALTER TABLE orders ADD COLUMN gift_wrap BOOLEAN;
```

- Registry accepted the new Avro schema under `BACKWARD` compatibility (nullable field,
  `retail.public.orders-value` went version 1 → 2, schema id 7).
- `scripts/cdc_tail.py`, unmodified since Phase 4c, deserialized `gift_wrap` correctly
  with no redeploy — a Debezium/Avro consumer only needs to know the schema at read time,
  and `AvroDeserializer` fetches whatever version produced the message.
- `scripts/cdc_consumer_snowflake.py` also required no changes. Its `TableConfig.columns`
  is an explicit whitelist matching `RAW.retail.orders`'s real columns, so the extra
  `gift_wrap` field arriving in the Debezium envelope is silently dropped during `MERGE` —
  additive Postgres schema changes are transparently absorbed, not just tolerated.

### Rejected change: incompatible type retype

```sql
ALTER TABLE orders ALTER COLUMN total_amount TYPE TEXT;
```

Postgres allows this DDL (implicit numeric→text cast). The break happens downstream, at
the next row change on that column:

```
Schema being registered is incompatible with an earlier schema for subject
"retail.public.orders-value": [{errorType:'MISSING_UNION_BRANCH', ...}]; error code: 409
```

**What a consumer without Schema Registry would have seen:** with plain JSON (or Avro
without a registry contract), this change would not have been caught anywhere. The
consumer would have silently started receiving `"158.27"` (string) instead of `158.27`
(double) for `total_amount`, and the failure would have surfaced later and further away
from the cause — e.g. `TypeError`/failed arithmetic in `_merge_row`, or (worse) a silent
type coercion inside Snowflake's `MERGE` depending on the target column's tolerance,
producing bad data with no error at all. Schema Registry moved the failure to the
earliest possible point (the write into Kafka) and gave an exact, actionable reason.

**Real consequence, worse than a single dropped message:** the Debezium connector *task*
went to `FAILED` state, not just the one write. Because Kafka Connect source tasks only
commit their offset after a successful produce, the task re-read the same poisoned WAL
record on every retry and failed identically each time — this blocks CDC for **all**
tables the task watches (`orders`, `order_items`, `payments` all share one task), not just
`orders`.

```
$ curl localhost:8083/connectors/retail-postgres-source/status
"tasks":[{"id":0,"state":"FAILED", ...}]
```

### Recovery procedure

Reverting the Postgres column type back does **not** unstick the task on its own — the
poisoned WAL record already exists at a fixed LSN with the old (broken) column type bound
to it, and the replication slot's `confirmed_flush_lsn` is stuck at that exact position
until something moves it forward.

1. Revert the breaking change:
   ```sql
   ALTER TABLE orders ALTER COLUMN total_amount TYPE NUMERIC(12,2)
     USING total_amount::numeric(12,2);
   ```
2. Advance the replication slot past the poisoned record — this is a **deliberate skip**,
   with the same kind of gap already accepted from `snapshot.mode=never` in Phase 4c:
   ```sql
   SELECT pg_replication_slot_advance('debezium_retail_slot', pg_current_wal_lsn());
   ```
3. Restart the failed task (config unchanged, just kick it):
   ```
   POST /connectors/retail-postgres-source/tasks/0/restart
   ```
4. Confirm recovery: task state `RUNNING`, then trigger and observe a fresh event to
   prove the pipeline is live again, not just that the API reports healthy.

Confirmed end-to-end after recovery: `cdc_tail.py` captured the next event correctly,
the Phase 4c consumer drained the backlog with `dead_lettered=0`, and
`validate_cdc_reconciliation.py` still reports 0 mismatches (198/900 orders now matched,
up from 195 — the 3 orders touched during this exercise got their first-ever CDC event
and round-tripped to Snowflake correctly for the first time, which is a more convincing
proof of correctness than the schema-registration success alone).

### Takeaways

- `BACKWARD` compatibility genuinely blocks the dangerous class of change (incompatible
  retypes, new required fields with no default) at write time, before it reaches Kafka.
- A single incompatible write doesn't just fail one message — it can fail the whole
  Debezium task, which is a wider blast radius than "producer retries and moves on."
  Alerting on connector/task state (not just consumer lag) is necessary, not optional.
- Recovering from a poisoned WAL record requires operator action at the Postgres
  replication-slot level (`pg_replication_slot_advance`), not just a Kafka Connect
  restart — restarting alone replays the same failure forever.
