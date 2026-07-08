"""Shared helpers for working with Debezium Avro CDC payloads.

Used by both scripts/cdc_tail.py (Phase 4b) and scripts/cdc_consumer_snowflake.py
(Phase 4c) so the union-unwrapping logic has one implementation.
"""

from typing import Any

# Avro primitive/logical type names that show up as the wrapper key of a
# nullable-field union, e.g. {"boolean": false} for a nullable BOOLEAN column.
_AVRO_PRIMITIVE_NAMES = {
    "null", "boolean", "int", "long", "float", "double", "string", "bytes",
}


def simplify_avro_value(value: Any) -> Any:  # noqa: ANN401
    """Unwrap Avro union-of-named-type wrappers into plain values.

    The Avro deserializer represents a union field (nullable columns, or the
    before/after row itself, which is a union of null and a named Record) as a
    single-key dict: {"boolean": False} or {"retail.public.orders.Value": {...}}.
    Recursively unwrap anything that looks like one of those wrappers so
    downstream code sees plain values instead of the union encoding.
    """
    if isinstance(value, dict):
        if len(value) == 1:
            (only_key, only_val), = value.items()
            looks_like_union_wrapper = (
                "." in only_key or only_key in _AVRO_PRIMITIVE_NAMES
            )
            if looks_like_union_wrapper:
                return simplify_avro_value(only_val)
        return {k: simplify_avro_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [simplify_avro_value(v) for v in value]
    return value
