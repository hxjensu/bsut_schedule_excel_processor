"""
Avro message decoder for the file_events Redis channel.

Wire format (matches Ruby AvroCodec):
  {"schema": "<name>:v1", "avro": "<base64 Avro binary>"}

Falls back to plain-JSON parsing when the envelope is absent so the
worker keeps processing messages published before Phase 4 was deployed.
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
from pathlib import Path
from typing import Any

import fastavro

logger = logging.getLogger(__name__)

_SCHEMA_DIR = Path(
    os.environ.get("AVRO_SCHEMA_DIR", Path(__file__).resolve().parents[3] / "schemas" / "avro")
)
_SCHEMA_CACHE: dict[str, Any] = {}


def _load_schema(name: str) -> Any:
    if name not in _SCHEMA_CACHE:
        path = _SCHEMA_DIR / f"{name}.avsc"
        if not path.exists():
            raise FileNotFoundError(f"Avro schema not found: {path}")
        with path.open() as f:
            _SCHEMA_CACHE[name] = fastavro.schema.load_schema(str(path))
    return _SCHEMA_CACHE[name]


def decode_message(message_data: str) -> dict[str, Any]:
    """
    Decode a Redis pub/sub message from the file_events channel.

    Handles both:
    - New Avro envelope: {"schema": "file_event:v1", "avro": "<b64>"}
    - Legacy plain JSON: {"file_id": 1, "semester_id": null}
    """
    try:
        envelope = json.loads(message_data)
    except json.JSONDecodeError:
        logger.warning("avro_decoder: message is not valid JSON, skipping")
        return {}

    if not isinstance(envelope, dict):
        return {}

    if "avro" in envelope and "schema" in envelope:
        schema_name = envelope["schema"].split(":")[0]
        try:
            schema = _load_schema(schema_name)
            raw = base64.b64decode(envelope["avro"])
            record = fastavro.schemaless_reader(io.BytesIO(raw), schema)
            logger.debug("avro_decoder: decoded %s record: %s", schema_name, record)
            return record
        except Exception as exc:
            logger.error("avro_decoder: failed to decode Avro message: %s", exc)
            return {}
    else:
        # Backward-compatible: legacy plain-JSON message
        logger.debug("avro_decoder: plain JSON message (pre-Phase 4): %s", envelope)
        return envelope
