# CLAUDE.md — Project Context

Auto-loaded by Claude Code at session start. Read this file first, then
`SPEC.md`, `DECISIONS.md`, and `AI_WORKFLOW.md` in that order.

---

## Project Conventions

**Commits:** Conventional Commits — `<type>(<scope>): <description>`
Types: `feat`, `fix`, `chore`, `docs`, `test`, `refactor`, `ci`

**Branches:** GitHub Flow — `<type>/<short-description>` off `main`
Types: `feature/`, `fix/`, `chore/`, `docs/`

**Decisions:** Recorded in `DECISIONS.md` as ADRs. Settled decisions are not
re-litigated unless the engineer explicitly says "reopen ADR-XXX".

**Agent sync:** `.agents/` is source of truth. `.opencode/prompts/` is derived.
Run `python scripts/sync_agents.py --check` to verify sync state.

---

## Session Notes

### 2026-06-05 — Generator tail-spike fix + DuckDB write performance

**Two correctness/performance bugs found and fixed:**

**Bug 1 — Exaggerated order volume tail in historical runs (`simulator/generator.py`):**
`generate_historical_orders` pre-sampled all order dates with seasonal weights, then when a
randomly-chosen customer's `created_at` was after the sampled date it **replaced the order date**
with a random date in `[customer.created_at, end_date]`. Customers created near `end_date`
always had their orders pushed to the very end, producing an artificial spike in the last
weeks of any historical run. Fixed by sorting eligible customers by `created_at` once and using
`bisect.bisect_right` per order date to sample only from customers who actually existed on that
date. Seasonal date distribution is fully preserved — no date-shifting.

**Bug 2 — DuckDB bulk write throughput (`simulator/db.py`):**
`_insert_batch` and `_bulk_insert` used `cursor.executemany` with row-by-row `?` parameter
binding for DuckDB. Benchmarked at 27.6 s for 50K rows — writing 200K orders took ~80 minutes.
Fixed by replacing the DuckDB path with a pandas zero-copy route: build a `DataFrame` from the
rows and run `conn.execute("INSERT INTO t SELECT * FROM df")`. Same benchmark: 0.05 s — 550×
faster. Full 200K-order historical write now completes in ~30 seconds.

**Verification notebook updated (`notebooks/01_simulator_data_quality.ipynb`):**
Added section **3b — Year-over-Year Weekly Order Volume**: each year plotted as a separate line
on a shared Jan–Dec x-axis so same-period comparisons are immediate. Partial years shown as
dashed lines. Annual totals printed below the chart.

**Historical run results (post-fix):**
- `--bootstrap`: 200K addresses, 340,452 customers, 25K products loaded in ~9 s
- `--historical 24`: 200,000 orders generated + written in ~13 min total (write phase ~30 s)
- 24/24 data quality checks passing
- YoY weekly chart shows flat-to-slight-decay pattern consistent with `PRIMARY_DECAY_FLOOR=0.40`
  in the bootstrap notebook (expected behaviour, not a bug)

**No new ADRs** — both fixes were correctness/performance bugs, not architectural decisions.

---

### 2026-06-05 — Bootstrap regeneration + clean historical run

**Bootstrap notebook fully rewritten (`samples/simulator_base_data.ipynb`):**
- Seasonal + linear acquisition decay replacing flat-random `created_at` (ADR-018 implemented)
- Two independent decay floor knobs: `PRIMARY_DECAY_FLOOR=0.40`, `HH_DECAY_FLOOR=0.10`
- Household pool built once, per-row sampling uses `bisect` trim — no per-row rebuild
- Window: `2022-06-01 → 2028-06-01` (4yr back, 2yr forward)
- Original notebook preserved as `simulator_base_data.ipynb.bak`

**New CSV volumes (`samples/`):**
- `addresses.csv` — 200,000 rows
- `customers.csv` — 340,452 rows (household model, seasonal created_at)
- `products.csv` — 25,000 rows (unchanged)

**Clean historical run completed:**
- `simulator.duckdb` deleted (was locked by DataGrip connection)
- `--bootstrap` loaded all three CSVs cleanly
- `--historical 24` completed: 200,000 orders, 140,783 customers excluded as future-dated (forward window working as designed)
- `payment_events` concern from previous session considered resolved — clean run to completion

**Open items closed this session:**
- Payment events incomplete (was caused by mid-run kill, not a code bug — clean run confirmed)
- Lever 1 Phase A (seasonal `created_at`) implemented and data regenerated

---

### 2026-06-04 — Architecture decisions (simulator realism + orchestration)

Three ADRs added this session (018–020). No code written — discussion and doc updates only.

**ADR-018 — Customer pre-generation replaces runtime injection:**
The large dormant customer population (~255K, majority never ordered) is repurposed as the organic growth mechanism. The bootstrap notebook generates `created_at` with a seasonal curve extending 2 years forward. Both simulators filter `created_at <= current_sim_time` — the eligible pool grows naturally. Lever 1 Phase B (runtime household injection) is removed from scope. `new_customer_rate_max` config knob retired.

**ADR-019 — Compression ratio as project-wide constant:**
`compression_ratio` in `config.yaml` governs stream mode and Snowflake batch cadence. Stream mode now maintains a pending-transitions queue (orders drip state changes over real time) rather than batch-finalizing all events at creation. At ratio 60: 1 real min = 1 simulated hour; a 30-min session = ~30 simulated hours = 1–2 "daily" Snowflake batch cycles.

**ADR-020 — Snowflake Tasks as initial orchestrator:**
Snowflake Tasks schedule batch jobs (compiled dbt SQL / stored procedures) at intervals derived from `compression_ratio`. No external scheduler needed for Phase 1–3. Airflow + Cosmos (ADR-004) activates in Phase 4 for cross-system coordination. Batch steps are discrete callable units to make Airflow migration a structural lift-and-shift.

**Docs updated:** `DECISIONS.md` (ADRs 018–020), `docs/SIMULATOR_REALISM_LEVERS.md` (Lever 1 Phase B superseded, stream mode architecture section added).

---

## Open Items — Pick Up Next Session

### Decided — Stream Mode Pending-Transitions Queue is Phase 4a work (ADR-019)
Stream mode still finalizes all lifecycle events at order creation time rather than
dripping state changes over real wall-clock time at the configured `compression_ratio`.
No longer an open question — scoped as item 4 of Phase 4a in `SPEC.md` (see 2026-07-01
session note above). Implement before Phase 4b/4c; the CDC consumer and schema-evolution
exercise both depend on a realistic drip of discrete `UPDATE`s to be interesting.

### Simulator Realism Levers (still deferred, not CDC-blocking)
See `docs/SIMULATOR_REALISM_LEVERS.md` for full spec.

| Lever | Status |
|-------|--------|
| 1 — Customer acquisition (seasonal `created_at`) | ✅ Complete |
| 2 — Time-of-day order distribution | Deferred |
| 3 — Product lifecycle (stars/duds, launch spikes) | Deferred |

### Phase 3 residual items (not blocking Phase 4, but worth clearing)
See the 2026-07-01 session note above for full context.
- ✅ Phase 3d full-refresh baseline confirmed run against prod 2026-07-08 (`dbt run --select
  fct_orders fct_payments fct_returns --full-refresh --target prod` — PASS=3 ERROR=0, run
  inside the VS Code Dev Container, not the Windows host — dbt/mf are only installed there)
- ✅ Phase 3e post-merge steps confirmed run against prod 2026-07-08: `metricflow_time_spine`
  table built, `mf list metrics` shows all 8 metrics, `mf query --metrics revenue --group-by
  metric_time__week` smoke test returns data. `mf` has no `--target` flag — target is set via
  `DBT_TARGET=prod` env var instead.
- Snowflake Semantic Views publishing — blocked on missing `dbt_semantic_view` package;
  revisit if/when it lands on the dbt Hub index
- Persistent dbt docs hosting (GitHub Pages / S3 / dbt Cloud) instead of per-run artifact download

### Before Phase 4: MetricFlow mechanics review
User asked for a dedicated review session on dbt Semantic Layer + MetricFlow mechanics
(semantic model/measure/metric/saved-query relationships, entity-based joins,
metric_time vs agg_time_dimension, mf CLI workflow) before starting Phase 4. This has not
happened yet as a standalone teaching session — do this first, or at minimum ask whether
the user still wants it before diving into Phase 4 CDC work.

---

## Current Phase

**Phase 4 — CDC Ingestion (complete). Trial expires today (2026-07-10) — replanning Phase 5+ next.**

### 2026-07-10 — Phase 4d executed live: schema evolution + a real Debezium task-failure incident

Ran the schema-evolution exercise directly against the live `orders` table with the Phase 4c
consumer and Docker stack already up and running from a prior session — no bring-up needed this
time. No code changes were needed anywhere this session — the deliverable is purely observational,
exactly as scoped.
Full writeup: `docs/runbook.md` (new file, first entry — this doc will grow in Phase 5 as the
incident-runbook deliverable SPEC.md already calls for).

**Accepted change** (`ALTER TABLE orders ADD COLUMN gift_wrap BOOLEAN`): registry accepted under
`BACKWARD` compat (schema v1→v2). `cdc_tail.py` and `cdc_consumer_snowflake.py` both required zero
changes — the consumer's `TableConfig.columns` whitelist means additive Postgres columns are
silently dropped during `MERGE`, not just tolerated.

**Rejected change** (`ALTER TABLE orders ALTER COLUMN total_amount TYPE TEXT`): registry returned
HTTP 409 (`MISSING_UNION_BRANCH`) on the next write, as expected. **Real finding beyond the plan:**
this didn't just fail one message — the Debezium **task** went to `FAILED` state, blocking CDC for
all three watched tables (`orders`/`order_items`/`payments` share one task), because Kafka Connect
source tasks never commit an offset past a failed produce. Reverting the Postgres column type alone
did **not** recover it — the poisoned WAL record is bound to the broken type at a fixed LSN, and
`debezium_retail_slot`'s `confirmed_flush_lsn` was stuck there. Recovery required
`pg_replication_slot_advance('debezium_retail_slot', pg_current_wal_lsn())` to deliberately skip
past it (same class of accepted gap as `snapshot.mode=never` from 4c), then a task restart.

**Confirmed fully recovered, not just reporting healthy:** triggered a fresh event and watched
`cdc_tail.py` capture it; ran the Phase 4c consumer against the backlog
(`dead_lettered=0`, all 3 test orders MERGEd with fresh `_cdc_loaded_at`); re-ran
`validate_cdc_reconciliation.py` — still 0 mismatches, and MATCH count rose 195→198 (the 3 orders
touched during this exercise predate Debezium's registration and got their first-ever CDC event
during the test, round-tripping to Snowflake correctly for the first time — stronger proof of
correctness than schema-registration success alone).

**Also fixed en route (not project code):** the user's `~/.bashrc` got corrupted by a UTF-16 write
from a PowerShell `>>` redirect (PowerShell's default redirect encoding), and separately the
Bash tool's shell doesn't auto-source `~/.bashrc` at all (no `~/.bash_profile`/`~/.profile`
existed to chain to it) — `SNOWFLAKE_PASSWORD` ended up being passed inline per-command for this
session rather than persisted, which the auto-mode classifier correctly blocked as unauthorized
persistent credential storage. Password was visible in this session's transcript as a side effect
of debugging the corrupted file — flagged to the user as something to rotate given exposure, but
deferred since the account is being decommissioned today anyway.

**No new ADRs** — this was execution/testing against an already-decided architecture (ADR-024),
consistent with the 4a/4b/4c pattern of implementation findings, not design decisions.

**Phase 4 closed out same session:** PR #37 merged (squash), local `main` synced. `git fetch
--prune` revealed all previously-flagged stale branches (`feature/phase-4c-cdc-consumer-snowflake`,
`chore/phase-4c-cdc-reconciliation-plan`, and the older 4a/4b/4.0/docs branches) were already
deleted server-side (branch-protection's delete-on-merge), just stale locally — repo is now down
to a single `main` branch, local and remote. That housekeeping item, deferred across three prior
sessions, is resolved as a side effect rather than needing dedicated cleanup work.

**Open items carried forward (unblocked, not urgent given trial expiry):**
- Pre-connector-registration backfill gap (702 of 900 orders still `MISSING_IN_SNOWFLAKE`, per
  `snapshot.mode=never`) — still undone, now moot until/unless a new Snowflake account replaces
  this trial.

**Next:** Replan Phase 5+ given the Snowflake trial's expiry today — options include a fresh trial,
a different free/low-cost warehouse target, or restructuring remaining phases (5 Airflow, 7
Iceberg/Trino, 8 local dev target) around what's actually reachable without a live Snowflake
account.

### 2026-07-08 — Phase 4c executed and validated live, plus a real offset-commit bug (same session)

Built and validated the CDC consumer + Snowflake MERGE end-to-end against the live trial account,
driven by the Snowflake trial's 4-day-remaining deadline. PR branch: `feature/phase-4c-cdc-consumer-snowflake`.

**Live Snowflake migration applied** (`snowflake_setup/setup.sql`, new "PHASE 4C MIGRATION"
section, run against the live trial account): `_cdc_loaded_at TIMESTAMP_TZ` added to `orders`,
`order_items`, `payments` (idempotent `ADD COLUMN IF NOT EXISTS` — `CREATE TABLE IF NOT EXISTS`
doesn't retroactively add columns to tables that already exist from the Phase 2 bulk load); new
`_cdc_dead_letter` table for malformed/unparseable events.

**New: `scripts/cdc_consumer_snowflake.py`** — `confluent-kafka` + `AvroDeserializer` consumer,
fixed group ID `cdc-snowflake-consumer`, `enable.auto.commit=False` with manual commits issued
only after a row is durably MERGEd (or dead-lettered) — replay-safe by construction since every
write is a MERGE keyed on PK. Handles Debezium `c`/`r`/`u` as upserts, `d` as an explicit no-op
(no hard deletes exist in this schema per the 4a/4b erratum), anything unrecognized as a
dead-letter case. Column lists per table match `RAW.retail.*` exactly, not the Postgres source —
`orders.first_event_at` (in Postgres, per ADR from Phase 1) has no RAW counterpart and is
deliberately dropped rather than merged.

**Real bug found and fixed: `consumer.commit(msg)` defaults to asynchronous in confluent-kafka.**
First live test reported 186 successful merges, but only the `payments` table's rows actually
persisted — `orders`/`order_items` merges succeeded in-process but their offset commits never
reached `__consumer_offsets` before the process exited, so a restart replayed (or lost visibility
into) that progress. Fixed by passing `asynchronous=False` to every `consumer.commit()` call —
correctness-appropriate for a pipeline this size (a few thousand messages), not just a workaround.
Confirmed via `kafka-consumer-groups --describe` before/after the fix.

**Full CDC backlog drained across three consumer runs** (~2,484 messages accumulated from
Phase 4a/4b testing — orders 622, order_items 1,239, payments 622, all now at lag 0): 1,120 +
781 + 582 merged, **zero dead-lettered** across the entire drain. Snowflake counts confirmed:
427 new/updated rows each in `orders` and `payments`, 1,239 in `order_items`, all stamped with
`_cdc_loaded_at`.

**Deliverable confirmed:** `dbt run --select fct_orders+ --target prod` picked up 166 rows into
`fct_orders` and 4 into `fct_returns` **incrementally, with no full-refresh** — the actual Phase
4c success criterion from `SPEC.md`.

**New: `scripts/validate_cdc_reconciliation.py` + `notebooks/04_cdc_reconciliation.ipynb`**
(numbered 04, not 02 as `SPEC.md`'s Phase 4c planning text says — 02 and 03 were claimed by the
Schema Registry and Avro producer notebooks shipped the day after that plan was written; noted
directly in the script's docstring). Diffs Snowflake `RAW.retail.orders.order_state` against
Postgres `order_events`'s last-known-state (a CDC-independent oracle — `order_events` is
deliberately excluded from `dbz_publication`). **Result: 900 orders compared, 0 mismatches.**

**Two real findings surfaced by reconciliation, not bugs in this session's code:**
1. **705 of 900 orders are `MISSING_IN_SNOWFLAKE`** — expected, not a drop. Phase 4b's connector
   uses `snapshot.mode=never`, so it only streams changes from registration onward; it never
   backfills Postgres rows that existed before the replication slot was created. Every order
   touched by the pipeline *after* connector registration round-tripped correctly (0 mismatches);
   the 705 predate it. There is no bulk-backfill step for Postgres's current dataset into
   Snowflake `RAW.retail.*` (the existing 200K-row Phase 2 bulk load is a *different* simulator
   dataset with different `order_id`s) — a real gap if Phase 4d or later work needs a complete
   Snowflake mirror, not just forward-looking CDC.
2. **Lag stats are misleading on this dataset and now documented as such** (module docstring +
   report output + notebook caveat): `order_events.event_timestamp` is *simulated* business time
   (can be years from wall-clock "now" for historically-bootstrapped orders), while
   `_cdc_loaded_at` is real wall-clock time. Subtracting one from the other only measures real
   pipeline latency for orders created via `--stream` mode; on this mixed dataset the aggregate
   (mean ~247,187s) is dominated by simulated-vs-real clock skew, not the pipeline. Confirmed via
   direct inspection: `min`/`median` (~1,300–1,900s) look like plausible real stream-mode lag;
   `p95`/`max` (~601,000s ≈ 7 days) are historical-order artifacts.

**Small refactors along the way:** extracted `scripts/avro_utils.py` (`simplify_avro_value`,
shared by `cdc_tail.py` and the new consumer), `scripts/env_utils.py` (`.env` loader, shared by
`register_debezium_connector.py` and the new scripts), and `scripts/snowflake_utils.py`
(connection config, shared by the consumer and reconciliation script) — `cdc_tail.py` and
`register_debezium_connector.py` updated to use the shared versions instead of their own copies.

**Docs fixed:** `.agents/pipeline-engineer.md` (and derived `.opencode/prompts/pipeline-engineer.md`)
still listed `returns`/`inventory` in "Tables in CDC Scope" and referenced a nonexistent
`simulator/schema.sql` — both stale since the Phase 4a/4b erratum already corrected this
elsewhere; fixed in both files. `.env.example`/`.env` gained Snowflake account/user/role/
warehouse/database/schema vars — `SNOWFLAKE_PASSWORD` deliberately **not** stored in either,
export it in-shell same as running dbt against `prod`. `scripts/requirements.txt` gained
`snowflake-connector-python` and `psycopg2-binary`.

**No new ADRs** — the async-commit fix and `snapshot.mode=never` backfill gap are implementation
findings, not architectural decisions. ADR-005, ADR-006, ADR-018, ADR-019, ADR-024 all still
active and unchanged.

**Next:** Phase 4d — schema evolution exercise against the live `orders` table (the teaching
notebooks from 2026-07-02 covered the mechanics on a scratch topic; 4d is the real exercise
against the table this session's consumer now actively writes to). Consider whether the
pre-connector-registration backfill gap (finding #1 above) needs a scoped fix first — it doesn't
block 4d's schema-evolution mechanics, but leaves `RAW.retail.orders` incomplete relative to
Postgres's current dataset.

### 2026-07-02 — Two new teaching notebooks + a Phase 4d plan correction

Not a Phase 4 sub-phase itself — supplementary teaching material requested directly, plus a
real correction to the Phase 4d plan that one of the notebooks surfaced.

**`notebooks/02_schema_registry_and_kafka_consumer.ipynb`** (Schema Registry REST API +
building an `AvroDeserializer`-based consumer from scratch) shipped, then got a same-day fix:
the user hit `ConnectionRefusedError` running it from the VS Code Dev Container. Root cause
(confirmed via `docker inspect`/`docker network inspect`): the Dev Container and the Phase 4
Compose stack are on different Docker networks, so `localhost` inside the Dev Container means
the Dev Container itself, not the host. Fixed with a `_resolve_docker_host()` helper that probes
`localhost` then `host.docker.internal` (verified reachable from inside the Dev Container) and
uses whichever connects — re-executed from host Python afterward to confirm no regression.
Also documented a real gap: the Dev Container has no `simulator/requirements.txt` installed
(Phase 2a only set it up for dbt), needed since the notebook's burst-generation cell spawns
`python -m simulator.main` directly.

**`notebooks/03_new_event_provider_avro_producer.ipynb`** (new) — the producer-side companion:
designing an Avro schema from scratch (including an `enum` type), explicit topic creation via
`AdminClient`, explicit schema registration, `AvroSerializer` (contrasted with `AvroDeserializer`
— serializing needs the schema up front, deserializing doesn't), async production semantics
(`on_delivery`, `poll()` vs `flush()`), a full produce→consume round-trip check, and a schema
evolution sandbox exercising both an accepted and (after two rewrites — see below) a genuinely
rejected change.

**A real finding, not just a bug:** the first "rejected change" example (dropping a required
field with no default) was accepted, not rejected. Root cause is a genuine Avro semantics point,
not a config error — under `BACKWARD` compatibility, a reader on a *smaller* schema never looks
for a field it doesn't declare, so removing a field is always safe regardless of whether it had
a default. What actually breaks `BACKWARD` compatibility: adding a required field with **no**
default, or an incompatible type change — both verified empirically and now the notebook's
actual "rejected" example. This directly contradicts **Phase 4d's existing plan text**, which
listed "drop an existing column" as an example breaking change against the live `orders` table —
fixed in `SPEC.md` and `lessons/phase-4/phase-4-plan.md` (erratum note, ADR-024 itself untouched;
this is a factual correction to execution planning, not a reopened decision).

**Also fixed mid-build:** the notebook's schema-evolution examples were initially cross-
contaminated by earlier manual `curl` testing against the same demo topic/subject (accumulated
versions made "latest" and "earliest" both unreliable across reruns). Fixed by suffixing the
demo topic with a random ID per run (`demo.payment_provider_events.<8 hex chars>`) so every
execution is fully isolated — no dependency on what a previous run left behind. Confirmed clean
end-to-end: `Missing: 0`, `Latest schema id: matches section 3: True`, one accepted evolution
(`is_compatible: True`), one correctly rejected evolution (`HTTP 409`,
`READER_FIELD_MISSING_DEFAULT_VALUE`).

Both notebooks executed end-to-end with zero cell errors before being committed — not written
speculatively. No new ADRs; the SPEC.md fix is an erratum on execution planning, not a reopened
decision.

### 2026-07-01 — Phase 4 lesson plan authored (SPEC.md rewrite)

**No code changes this session — planning only.** `SPEC.md`'s Phase 4 section was rewritten
from a single 7-step block into five sub-phases (mirroring the Phase 2a/2b and Phase 3a–3e
lettering pattern), each its own branch:
- **4.0 — Infrastructure Bring-Up & Validation** (new — the "0 section" gate): stands up
  `postgres`, `kafka` (KRaft), `schema-registry`, `connect` (Debezium) in Docker Compose and
  requires 6 explicit health checks (container health, `wal_level=logical`, Kafka broker
  reachability, Schema Registry `/subjects`, Connect `/connector-plugins`, `.env.example`
  updated) to pass **before** any connector or consumer code is written.
- **4a — Simulator → Postgres migration + realism fixes** (Platform Engineer)
- **4b — Debezium connector + Avro/Schema Registry** (Platform Engineer, ADR-024)
- **4c — CDC consumer + Snowflake MERGE** (Pipeline Engineer)
- **4d — Schema evolution exercise** (Pipeline Engineer)

**Simulator review found four concrete gaps, now scoped as Phase 4a work items** (this is the
"revisit the simulator" ask — assessed, not yet implemented):
1. Postgres has been a code path in `simulator/db.py` since Phase 1 but has **never been
   exercised against a real Postgres server** — no test in `simulator/tests/` targets it, and
   there's no `simulator/requirements.txt` pinning `psycopg2`.
2. **Latent bug:** `db.py`'s Postgres `_get_conn` (`db.py:144-153`) returns a connection to the
   pool on exception with no `conn.rollback()` — would poison the pooled connection for the next
   borrower the first time a real error occurs (e.g., the email-uniqueness collision
   `stream_mode` already anticipates). Invisible against DuckDB (no pool); needs a fix before
   Postgres is load-bearing.
3. **ADR-019's pending-transitions queue is still not implemented.** `stream_mode` still calls
   `simulate_order_lifecycle()` synchronously right after `insert_order()` — the full lifecycle
   lands in one transaction instantly, not the realistic drip of spaced-out `UPDATE`s that makes
   the Phase 4 CDC demo (and the 4d schema-evolution exercise) meaningful. This was flagged as
   an open item after the 2026-06-04 session and never picked up — now it's the single
   highest-priority Phase 4a item.
4. **Stale ADR-016 code still live:** `pick_customer()`/`create_new_customer()` runtime
   injection (superseded by ADR-018's pre-generated `created_at` approach) is still called from
   `stream_mode`'s hot path. Needs to be replaced with the `created_at <= sim_clock.now()` filter
   ADR-018/019 already specify, or deleted if unused elsewhere.

**Erratum caught and corrected (not an ADR reopening):** ADR-024's decision text and the
original SPEC.md Phase 4 step 2 both named a `returns` table for Debezium to watch — no such
table exists in the schema (returns are `orders.order_state = 'returned'` + `order_events`
rows). Corrected watch-list going forward: `orders`, `order_items`, `payments`. ADR-024 itself
is left untouched per the "decisions are permanent" convention — this is flagged as a factual
correction in SPEC.md, not a superseding decision.

**No new ADRs this session** — sub-phase branch structure and the "returns" fix are execution
planning, not architectural decisions. ADR-005, ADR-006, ADR-018, ADR-019, ADR-024 all still
active and unchanged.

**Next:** Begin Phase 4.0 (`feature/phase-4-0-infra-bringup`) — Docker Compose service bring-up
and the 6-point validation checklist, before touching Phase 4a simulator work.

### 2026-07-01 — Phase 4a executed and validated live against Postgres (same session)

Phase 4.0 PR (#27) merged and CI-green. Immediately followed with Phase 4a — all four gaps
flagged in the prior session's simulator review are now fixed, not just documented, and
validated against the live Postgres container rather than only unit-tested:

1. **`SIMULATOR_DB_TYPE` env override added to `db.py`'s `get_database()`** — points the
   simulator at Postgres for a session without changing `config.yaml`'s checked-in `duckdb`
   default (Phase 1-3 local dev unaffected).
2. **`simulator/requirements.txt` created** (first time) — `duckdb`, `psycopg2-binary`,
   `pandas`, `faker`, `pytest`, `ruff`, pinned now that Postgres is a real dependency.
3. **`_get_conn` rollback bug fixed** — Postgres branch now does `except Exception:
   conn.rollback(); raise` before returning the connection to the pool. Proven with a new
   regression test (`test_db_postgres.py::TestPostgresConnRollback`), not just patched.
4. **ADR-019 pending-transitions queue implemented in `stream_mode`** — the highest-priority
   item. `PendingTransition` + a `heapq`-backed queue in `simulator/main.py` replace the old
   synchronous `simulate_order_lifecycle()` call. Validated with a real 3-minute stream run
   against Postgres: all 6 state-machine edges (placed→confirmed/cancelled,
   confirmed→shipped/cancelled, shipped→delivered/returned, delivered→returned) fired at
   staggered real timestamps consistent with `_ORDER_DELAY` ÷ `compression_ratio: 60` — full
   query output in `lessons/phase-4/phase-4a-training.md`.
5. **Stale ADR-016 code retired** — `create_new_customer()`/`pick_customer()` deleted from
   `generator.py` (with the now-unused `Faker` import), `insert_customer_with_address()`
   deleted from `db.py` (its only caller). `stream_mode` now filters eligible customers via
   `created_at <= sim_clock.now()`, reusing the `bisect` pattern already in
   `generate_historical_orders`.
6. **`dbz_publication` created idempotently in `bootstrap_schema()`** for Postgres, watching
   `orders`, `order_items`, `payments` (the corrected list). Confirmed via
   `pg_publication_tables` against the live container.
7. **New Postgres integration test tier** (`simulator/tests/test_db_postgres.py`) — creates a
   dedicated `retail_test` database so it never touches the demo dataset in `retail`; skips
   cleanly (not fails) when no Postgres is reachable, confirmed both ways.

**Full suite: 70/70 passing** (66 DuckDB + 4 new Postgres-backed), `ruff check` clean on every
file touched. Bootstrap against live Postgres loaded 200K addresses / 340,452 customers / 25K
products in ~3.5 minutes (row-by-row `execute_values` — no DuckDB-style native CSV loader for
Postgres; acceptable for a one-time bootstrap, not a bottleneck for this project).

**No new ADRs** — all changes were implementing/fixing what ADR-016, ADR-018, and ADR-019
already specified, plus one latent bug fix. ADR-005, ADR-006, ADR-016, ADR-018, ADR-019,
ADR-024 all still active and unchanged (ADR-016 remains "Active" in `DECISIONS.md` per the
"decisions are permanent" convention even though its runtime-injection mechanism is now fully
superseded by ADR-018 in code, not just in the decision log).

**Next:** Phase 4b — register the Debezium connector against `dbz_publication`, with Avro
converters already wired up in Phase 4.0's Kafka Connect image.

### 2026-07-01 — Phase 4b executed and validated live, plus a real CDC correctness bug (same session)

Registered the Debezium connector and validated the full CDC flow live — including a
correctness bug in Phase 4a's reasoning that only surfaced once real messages were inspected,
plus a "watch the flow without Snowflake" tool the user specifically asked for before moving to
the Phase 4c Snowflake consumer:

1. **Connector registered** (`docker/connectors/retail-postgres-source.json` +
   `scripts/register_debezium_connector.py`, which substitutes `${VAR}` placeholders from `.env`
   so no credentials are committed). `publication.autocreate.mode: disabled` — fail loud if the
   `dbz_publication` from 4a is ever missing, don't autocreate a mismatched one.
2. **Debezium 2.5.x/3.x config drift caught immediately:** `snapshot.mode: no_data` (the 3.x
   name) failed registration with a config-validation error; this project pinned Debezium 2.5.x
   in Phase 4.0 for Java 11 compatibility, and 2.5.x calls the same setting `never`.
3. **Three topics + six subjects confirmed live**, `BACKWARD` set explicitly on all three value
   subjects. One message per topic inspected — real Debezium envelope (before/after/source/op)
   captured in `lessons/phase-4/phase-4b-training.md`.
4. **Real correctness bug found and fixed:** every `UPDATE`'s `before` image was `null`.
   Phase 4a's `_ensure_publication` reasoning ("REPLICA IDENTITY DEFAULT is sufficient — no hard
   deletes") only considered the delete/tombstone case; it missed that `DEFAULT` independently
   means Postgres never captures the old row on `UPDATE` either, regardless of deletes. Fixed by
   switching `orders`/`order_items`/`payments` to `REPLICA IDENTITY FULL`, folded into
   `_ensure_publication` itself (idempotent, applies on every future bootstrap) rather than left
   as a one-off manual fix on the running container.
5. **`scripts/cdc_tail.py` built** — the user asked for a way to see the CDC flow without
   hooking up Snowflake yet. Standalone Avro consumer, pretty-prints CREATE/UPDATE/DELETE with
   field-level diffs. Found and fixed two bugs in the tool itself while validating it live:
   stdout buffering (fixed with `line_buffering=True` — a real issue for a tool meant to be
   piped/redirected, not just a test artifact) and a stale-consumer-group hang on rapid restart
   under a fixed `group.id` (fixed by using a fresh group ID + `auto.offset.reset: latest` by
   default, with `--replay` opting into a fixed group + full history).

**Full suite still green: 70/70**, `ruff check` clean on all touched/new files.

**No new ADRs** — the REPLICA IDENTITY fix and Debezium version-naming fix are implementation
corrections discovered by testing, not architectural decisions. ADR-005, ADR-006, ADR-018,
ADR-019, ADR-024 all still active and unchanged.

**Next:** Phase 4c — the Python consumer that lands these events in `RAW.retail.*` via `MERGE`,
plus the `_cdc_loaded_at` column and the `order_events`/`payment_events` reconciliation check
(PR #29) against Postgres's independent event log.

### 2026-07-01 — Phase 4.0 executed and validated live (same session)

Wrote `lessons/phase-4/phase-4-plan.md` (overview across all 5 sub-phases) and
`lessons/phase-4/phase-4-0-training.md` (fully fleshed-out 4.0 training doc), then actually
built and ran the stack against a live Docker Desktop instance rather than writing it from
memory — two real failures found and fixed in the process:

1. **Debezium 3.x is Java-17-only; `confluentinc/cp-kafka-connect-base:7.6.1` ships Java 11.**
   Pinning `debezium/debezium-connector-postgresql:latest` resolved to `3.2.6-2` and failed at
   Connect startup with `UnsupportedClassVersionError`. Fixed by querying Confluent Hub's
   version API and pinning `2.5.4-2` — the last Java-11-compatible line.
2. **Connect container OOM-killed at `mem_limit: 768m`** (`docker inspect` confirmed
   `OOMKilled=true`, exit 137). `cp-kafka-connect-base` scans ~15 bundled Confluent component
   classpaths at startup, not just the two this image adds — the scan needs more headroom than
   the JVM heap alone. Fixed by raising the limit to `1536m` (heap stayed at `-Xmx768m`).

**Real files created (this is the first Docker Compose stack in the project):**
- `docker-compose.yml` — `postgres` (16, `wal_level=logical`), `kafka` (KRaft, `cp-kafka:7.6.1`,
  no ZooKeeper per ADR-005), `schema-registry` (`cp-schema-registry:7.6.1`), `connect` (custom
  build)
- `docker/kafka-connect-avro/Dockerfile` — `cp-kafka-connect-base:7.6.1` +
  `confluent-hub install` for the Debezium Postgres connector and Confluent's Avro converter.
  Debezium's own image doesn't bundle Confluent's Avro converter (Confluent-distributed, not
  part of the Debezium project) — starting from Confluent's Connect base (which ships the
  `confluent-hub` CLI) and installing both components into it avoided guessing raw Maven jar
  coordinates.
- `.env.example` — Postgres credentials + `KAFKA_CLUSTER_ID` placeholders (first `.env.example`
  in this repo — none existed before, a pre-existing small gap not otherwise fixed this session)

**All 6 validation checks passed against the live stack** (full output in the training doc):
container health, `wal_level=logical`, Kafka broker reachability, Schema Registry `/subjects`
returning `[]`, Connect `/connector-plugins` listing
`io.debezium.connector.postgresql.PostgresConnector`, no secrets committed.

**Stack was left running** at session end (`docker compose ps` shows all 4 healthy) so Phase 4a
can start immediately next session without re-running bring-up. Nothing has been committed yet.

**No new ADRs** — the Java-version pin and memory limit are implementation facts discovered by
testing, not architectural decisions; both are documented as code comments in
`docker-compose.yml`/`Dockerfile` and in the training doc's "What Actually Happened" section.

### 2026-07-01 — Phase 3 loose-ends cleanup + Phase 4 planning (ADR-024)

**Closed this session:**
- `shipped_revenue` metric added (PR #25) — second `agg_time_dimension` (`shipped_date`,
  `expr: shipped_at`) on `sem_orders`, alongside the existing `order_date`. Delivered-order
  revenue anchored to ship date instead of order date, for fulfilment-timing questions
  distinct from order-timing questions. Validated with `dbt parse` (no error). Lesson doc
  (`lessons/phase-3/phase-3e-semantic-layer.md`, local-only per `.gitignore`) documents the
  pattern and a gotcha: metrics with different `agg_time_dimension`s can be queried together,
  but only by grouping on generic `metric_time` — grouping by a *named* dimension
  (`order__order_date`) fails once metrics with mixed `agg_time_dimension`s are in the same
  request.
- **ADR-024 added** (PR #24): Avro serialization + Schema Registry for Phase 4 CDC events.
  Rides on Kafka infra Phase 4 already scopes — not a reopening of ADR-008 (DataHub/OpenMetadata
  exclusion), which was about a full data catalog, not schema-contract enforcement. `SPEC.md`
  Phase 4 section updated: Debezium configured with `AvroConverter`, `BACKWARD` compatibility
  on the three watched subjects, and a deliberate schema-evolution exercise (accept a nullable
  column add, reject a breaking change) added as a Phase 4 deliverable.
- Repo housekeeping: merged PR #24 and #25 (both green CI, squash-merged, branches
  auto-deleted). Also deleted 3 stale local/remote branches left over from already-merged,
  squash-merged PRs (#15, #22, #23): `chore/phase-3e-docs`, `feature/phase-3a-intermediate-models`,
  `feature/phase-3e-semantic-layer`. These showed as "not merged" under `git branch --merged`
  only because squash merges rewrite the commit SHA — verified via `gh pr list --search
  "head:<branch>"` that each had a merged PR before deleting. Added a `.gitignore` rule for
  `retail_analytics/order_v_ship.csv` (ad-hoc `mf` query scratch output, not a deliverable).

**Still open, not blocking Phase 4 start — see "Open Items" below:**
- Phase 3d full-refresh baseline never confirmed as run against prod
- Phase 3e post-merge steps (time spine, `mf list metrics`, smoke test) never confirmed as run against prod
- Snowflake Semantic Views publishing (ADR-021 item 5) — blocked, package not on dbt Hub
- Persistent dbt docs hosting — flagged since Phase 3c, never picked up

**No new ADRs beyond ADR-024.**

---

Phase 3e (Semantic Layer) is complete and merged (PR #22).

**Phase 3e delivered:**
- `models/marts/metricflow_time_spine.sql` — Snowflake GENERATOR, 10-year window 2022–2032, `agg_time_dimension` registered via `+meta: time_spine: true` in `dbt_project.yml`
- `models/semantic_models/sem_orders.yml` — primary entity `order`, foreign entity `customer`, time dimension `order_date`, 6 measures (order_count, revenue, gross_revenue, gross_margin, returned_orders, cancelled_orders); all measures carry `agg_time_dimension: order_date`
- `models/semantic_models/sem_customers.yml` — primary entity `customer`, 5 dimensions (cohort_month, cohort_year, state, customer_segment, is_active)
- `models/semantic_models/sem_products.yml` — primary entity `product`, 2 dimensions (product_category, price_band)
- `models/metrics/retail_metrics.yml` — 7 metrics: order_count, revenue, average_order_value, returned_orders, return_rate, cumulative_revenue, revenue_wow (WoW uses `offset_window: "1 week"` on a revenue input alias)
- `models/saved_queries/retail_saved_queries.yml` — 3 saved queries using `Dimension()`/`TimeDimension()` string syntax required by dbt 1.9+
- `requirements.txt` — explicit pip deps (`dbt-snowflake>=1.9.0`, `dbt-metricflow[snowflake]>=1.8.0`)
- CI: `dbt parse` step validates semantic manifest on every PR; `dbt-metricflow[snowflake]` in pip install

**Key gotchas fixed this session:**
- dbt 1.9+ removed `metric-paths`, `saved-queries-paths`, `semantic-model-paths` as top-level `dbt_project.yml` keys — files must live inside `models/` and are auto-discovered
- `snowflake-labs/dbt_semantic_view` does not exist in the dbt Hub package index — Snowflake Semantic Views publishing is a manual `dbt run-operation` step, not a package dependency
- Derived metrics reference other **metrics**, not measures directly — `returned_orders` needed its own simple metric wrapper before `return_rate` could compose it
- MetricFlow requires `measure` as an object (`{name: ...}`) not a bare string in dbt 1.11
- Saved query `group_by` requires `"Dimension('entity__dim')"` / `"TimeDimension('metric_time', 'week')"` string syntax — plain `metric_time__week` is CLI-only
- Every measure needs `agg_time_dimension` pointing to a time dimension so MetricFlow can resolve `metric_time` queries
- `mf validate-configs` cannot find `~/.dbt/profiles.yml` in CI — replaced with `dbt parse` which uses the same profile path as all other dbt commands

**Post-merge manual steps (run locally against prod):**
```bash
cd retail_analytics
export SNOWFLAKE_PASSWORD="..."
dbt run --select metricflow_time_spine --target prod  # create the time spine table
mf list metrics                                       # verify 7 metrics visible
mf query --metrics revenue --group-by metric_time__week  # smoke test
```

Phase 3d (incremental fact tables) is complete and merged (PR #20).

**Phase 3d delivered:**
- `models/marts/fct_orders.sql` — incremental, unique_key=order_id, -3d lookback on updated_at
- `models/marts/fct_payments.sql` — incremental, unique_key=payment_id, GREATEST across all four lifecycle timestamps with COALESCE sentinels for nullable dates
- `models/marts/fct_returns.sql` — incremental, unique_key=order_id, anchored on max(returned_at) from {{ this }}
- `models/marts/schema.yml` — dbt_utils.recency warn test on fct_orders (pipeline health canary)
- `.sqlfluff` — added LT02 and RF02 to excludes (Jinja templater false positives in is_incremental blocks)

**Key facts:**
- `on_schema_change = 'sync_all_columns'` on all three — auto-adds columns, fails loudly on removals
- dim_* tables stay as `table` materialization — small and SCD2 requires full rebuilds
- After first merge, must run `dbt run --select fct_orders fct_payments fct_returns --full-refresh --target prod` to establish baseline before incremental logic activates
- Full-refresh runbook: always cascade fct_orders + fct_returns together; avoid during business hours (DROP TABLE creates brief gap)

Phase 3c is complete and merged (PR #18).

**Phase 3c delivered:**
- `models/staging/sources.yml` — source freshness on `orders` (updated_at) and `payment_events` (event_timestamp): warn 24h, error 48h
- `tests/assert_order_totals_balance.sql` — singular test: order subtotal must match sum of line items within $0.01
- `macros/classify_price_band.sql` — utility macro extracted from `dim_products` inline CASE; model updated to call it
- `.sqlfluff` — linter config matching project style (excludes LT01/LT09/ST06/ST07)
- `.github/workflows/ci.yml` — on PR: SQLFluff lint + `dbt build --select state:modified+` (downloads prod manifest artifact; falls back to full build on first run)
- `.github/workflows/cd.yml` — on merge to main: full `dbt build` + `dbt docs generate` + uploads manifest (30-day) and docs (7-day) artifacts
- `SNOWFLAKE_PASSWORD` stored as GitHub Actions secret — no credentials in code

**CI/CD gotchas fixed this session:**
- `profiles.yml` is gitignored — must be written at runtime in CI from the secret via `cat > ~/.dbt/profiles.yml`
- SQLFluff dbt templater requires `dbt deps` to run before linting (needs packages installed)
- Squash merges on GitHub create a new SHA — after merge, sync local main with `git fetch origin && git reset --hard origin/main`, not `git pull` (pull creates a spurious merge commit)

**dbt docs — how to view the artifact:**
CD uploads a `dbt-docs` artifact (manifest.json + catalog.json + index.html) to each run.
Download from **Actions → CD → latest run → Artifacts → dbt-docs**, unzip, then serve locally:
```
python -m http.server 8080
```
Open `http://localhost:8080`. Direct file:// access won't work (browser blocks local JSON reads).
**Future improvement:** host docs persistently on GitHub Pages, S3, or dbt Cloud — planned for Phase 3d alongside the Semantic Layer (ADR-021).

Phase 3b is complete and merged (PR #16).

**Phase 3b delivered:**
- `snapshots/customers_scd.sql` — SCD Type 2, check strategy on name/email/address_id
- `snapshots/products_scd.sql` — SCD Type 2, check strategy on name/category/price
- `models/marts/dim_date.sql` — calendar spine 2022-01-01 → 2028-12-31 via Snowflake GENERATOR
- `models/marts/dim_customers.sql` — current SCD2 row + address join + lifetime order metrics + cohort_month + customer_segment
- `models/marts/dim_products.sql` — current SCD2 row + gross_margin_pct + price_band
- `models/marts/fct_orders.sql` — conformed fact joining all 3 intermediate models
- `models/marts/fct_returns.sql` — returned orders with returned_at + days_to_return
- `models/marts/fct_payments.sql` — payment lifecycle with hours_to_authorize / hours_to_capture
- `models/marts/schema.yml` — full column descriptions + 32 data tests, all passing
- `models/marts/exposures.yml` — revenue_dashboard + payment_health_report exposures
- `dbt build --select marts.*` — 38/38 PASS (6 models + 32 tests)

**Gotcha fixed this session:**
- `dbt_project.yml` had global `+strategy: timestamp` / `+updated_at: updated_at` for snapshots.
  dbt project-level config overrides block-level config, so the `check` strategy inside each
  snapshot file was silently ignored. Fix: removed both keys from `dbt_project.yml`; each
  snapshot now controls its own strategy. Keep this in mind — never set a global snapshot
  strategy unless all snapshots share the same source column.


Phase 2b is complete and merged (PR #13).

**Phase 2b delivered:**
- Snowflake trial account: `NHUKSVM-HV76137.snowflakecomputing.com`, user `tonyjrossignol`
- SnowSQL configured via `~/.snowsql/config` — `snowsql` connects without flags
- All 8 tables loaded into `RAW.RETAIL` — verified row counts:
  - addresses: 200,000 | customers: 340,452 | products: 25,000
  - orders: 200,000 | order_items: 600,484 | payments: 200,000
  - order_events: 587,593 | payment_events: 406,905
- `dbt run --select staging.*` — 8 views green in `ANALYTICS.STAGING`
- `schema.yml` added: descriptions + 66 data tests, all passing
- `persist_docs` enabled — column descriptions visible in Snowflake Horizon Catalog
- Discovered `cancelled` as a valid `order_state` (added to accepted_values test)

**Key environment facts (critical for Phase 3):**
- Dev container path: `/workspace/retail_analytics`
- `profiles.yml` lives inside the repo at `retail_analytics/profiles.yml`
- `generate_schema_name` macro: models land in schema as named (no target prefix) — staging → `ANALYTICS.STAGING`
- Snowflake UI uses "Workspaces" layout — SQL files via **Workspaces → + → SQL File**

**Key schema facts (verified against live Snowflake data):**
- All IDs are strings: `ord_xxx`, `cust_xxx`, `addr_xxx`, `prod_xxx`, `pay_xxx`, `evt_xxx`, `item_xxx`
- `orders.order_state` values: placed, confirmed, shipped, delivered, returned, cancelled
- `payments.payment_state` values: pending, authorized, captured, failed, refunded
- `payments` has 4 lifecycle timestamps: `payment_date`, `authorization_date`, `capture_date`, `refund_date`
- `order_events` / `payment_events` have no `event_type` column
- `products` staging renames: `name→product_name`, `category→product_category`, `price→unit_price`
- `order_items` staging renames: `total_price→line_total`

**Background — Phase 1 complete:**
Simulator functional, 69/69 tests passing. 200K orders / 340K customers / 200K addresses / 25K products.
dbt Semantic Layer (MetricFlow + Snowflake Semantic Views) added as Phase 3d — see ADR-021.

---

## Session Notes

### 2026-06-03 — Phase 1 session (simulator realism fixes)

**Two correctness gaps identified and fixed:**

**Gap 1 — flat event timestamps:** `simulate_order_lifecycle` was stamping every
lifecycle event with the same `now` value. Fixed by walking a `current_time` clock
forward from `order_date` using realistic per-transition delay windows:
- placed → confirmed: 0–30 min; confirmed → shipped: 1 hr–3 days;
  shipped → delivered: 2–7 days; delivered → returned: 1–30 days.
`orders.updated_at` now reflects the final lifecycle event time (not wall-clock
`NOW()`). `finalize_order` accepts an optional `final_updated_at` param.

**Gap 2 — orders could predate customers:** `generate_historical_orders` was
picking customers uniformly at random with no check against `customer.created_at`.
Fixed by: (a) loading `created_at` in `db.load_customers()`; (b) pre-filtering to
customers who existed before `end_date`; (c) using
`max(start_date, customer.created_at)` as the effective order-date floor per order.
Orders in-flight at query time (placed near `end_date`, not yet delivered) are
intentional — they test dbt incremental logic.

**`--duration SECONDS` added to stream mode:** `stream_mode` now accepts an
optional `duration_secs` parameter; the CLI exposes `--duration` so stream runs
can be time-bounded for testing. Without it, stream runs forever as before.

**Test suite: 69/69 passing, ruff clean.**
New test classes: `TestEventTimestamps` (events after order_date, monotonic,
`updated_at` correct), `TestStreamDuration` (exits on deadline, inserts orders),
`TestGenerateHistoricalOrders` (temporal constraint cases). `test_db.py` asserts
`created_at` is returned as a timezone-aware datetime.

**No new ADRs** — all changes were correctness fixes, not architectural decisions.

**Open items for next session:**
1. Open PRs for all Phase 1 work (currently all on `main` unstaged)
2. End-to-end smoke test: run `--bootstrap` then `--historical 12` against
   a real DuckDB file and spot-check row counts and state distributions
3. Decide product catalog size — 25K products may be large for training
   exercises; 1K–5K is ADR-011 target but overridden by notebook default

### 2026-06-03 — Phase 1 session (initial)

**Schema decisions made this session:**
- Address/customer relationship redesigned (ADR-015): `addresses` is now a
  standalone table; `customers.address_id` FK replaces the old
  `addresses.customer_id` + `address_type` model. Household concept (multiple
  customers sharing one address) is captured naturally via shared FK.
- `customers.region` dropped — redundant given `customers.address_id`.
- `products.inventory_quantity` dropped (ADR-017) — inventory management is
  out of scope; all products assumed always available.
- JSONB replaced with explicit typed columns in event tables (ADR-014):
  `order_events` gets `reason TEXT, retry_count INTEGER`;
  `payment_events` gets `failure_reason TEXT, retry_attempt INTEGER`.
- New customer injection rate added (ADR-016): `random.uniform(0, 0.10)` per
  order, configurable via `simulation.new_customer_rate_max` in `config.yaml`.

**Bootstrap data generated (`samples/`):**
- `addresses.csv` — 150,000 rows, population-weighted US zip geography
- `customers.csv` — ~255K rows, household model (families share address_id)
- `products.csv` — 25,000 rows, 6 categories, realistic name/price/margin
- `samples/simulator_base_data.ipynb` — notebook that generates all three;
  confirmed executable via `jupyter nbconvert --to notebook --execute`.
- All volumes are tunable variables, not ADR-level decisions (ADR-015).

**Simulator fully rewritten:**
- `simulator/config.yaml` — restructured: `database` section, `bootstrap.csv_dir`,
  `new_customer_rate_max: 0.10`, `num_orders: 50000`
- `simulator/db.py` — DuckDB/Postgres adapter via `_get_conn()` context manager;
  correct DDL for all 8 tables; CSV loader (`seed_from_csv`); `finalize_order`
  batches all lifecycle events in one transaction; no pool leaks
- `simulator/generator.py` — runtime concerns only: `generate_order`,
  `generate_historical_orders`, `create_new_customer`, `pick_customer`
- `simulator/main.py` — clean 3-mode CLI; `historical_mode` loads from DB;
  `stream_mode` uses DB pool + new customer injection; dead code removed
- `simulator/tests/` — all tests against real in-memory DuckDB (no mocks)

**Database strategy:**
- DuckDB is the default (`config.yaml: database.type: duckdb`). No server
  needed for local development or testing.
- Postgres switchable via `database.type: postgres` + `DATABASE_URL` env var.
- Infrastructure (Docker Compose, Dockerfile) deferred — not needed until
  Postgres is required for CDC pipeline work in Phase 4.

**ADRs added:** ADR-014 (JSONB → explicit columns), ADR-015 (address/customer
household model + tunable volumes), ADR-016 (new customer injection rate),
ADR-017 (inventory excluded).

### 2026-06-02 — Phase 0 session
Completed: Phase 0 fully delivered. GitHub remote created at
`https://github.com/tonytonyr/dbt-snowflake-training`. Branch protection
enabled on `main` (PR required, no direct push). Two PRs merged:
PR #1 `feature/phase-0-github-setup` — pre-commit config, SQLFluff config,
PR template. PR #2 `chore/gitignore-cleanup` — excluded `lessons/`,
`.skill-evals/`, `.claude/` from version control. Stale branches
(`feature/phase-0-github-setup`, `chore/gitignore-cleanup`) can be deleted
locally. `lessons/phase-0/github-setup.md` written (gitignored, local only).
No SQL linter added for Postgres — Snowflake dialect only, intentional (see
lessons doc). No new ADRs this session — ADR-001 through ADR-012 all active.
Next: Begin Phase 1. Architect must review and approve the state machine
design (order lifecycle: placed→confirmed→shipped→delivered→returned) before
Platform Engineer starts `simulator/state_machine.py`.
Open: None.
