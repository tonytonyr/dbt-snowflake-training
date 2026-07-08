"""Shared Snowflake connection config for scripts/ tooling.

Used by the Phase 4c CDC consumer and the CDC reconciliation script/notebook.
Defaults (role LOADER, warehouse LOADING_WH, database RAW, schema RETAIL)
match the CDC pipeline's grants in snowflake_setup/setup.sql.
"""

import os
import sys

import snowflake.connector
from env_utils import load_env


def snowflake_config() -> dict[str, str]:
    merged = {**load_env(), **os.environ}
    required = ["SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD"]
    missing = [k for k in required if not merged.get(k)]
    if missing:
        sys.exit(f"Missing required env var(s): {', '.join(missing)}")
    return {
        "account": merged["SNOWFLAKE_ACCOUNT"],
        "user": merged["SNOWFLAKE_USER"],
        "password": merged["SNOWFLAKE_PASSWORD"],
        "role": merged.get("SNOWFLAKE_ROLE", "LOADER"),
        "warehouse": merged.get("SNOWFLAKE_WAREHOUSE", "LOADING_WH"),
        "database": merged.get("SNOWFLAKE_DATABASE", "RAW"),
        "schema": merged.get("SNOWFLAKE_SCHEMA", "RETAIL"),
    }


def connect() -> snowflake.connector.SnowflakeConnection:
    return snowflake.connector.connect(**snowflake_config())
