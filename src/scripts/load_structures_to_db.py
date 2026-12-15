"""Load structures.json into the `excel_processor_schemas` DB table.

Usage:
    python -m src.scripts.load_structures_to_db [path/to/structures.json]

If no path is provided, the default `src/infrastructure/excel_handlers/structures.json` is used.
"""
import json
import sys
from pathlib import Path
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from src.config import settings


def main(argv: list[str]):
    path = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent / "infrastructure" / "excel_handlers" / "structures.json"
    if not path.exists():
        print("Structures file not found:", path)
        return 2

    with path.open("r", encoding="utf-8-sig") as f:
        raw = json.load(f)

    import os
    if os.environ.get("DISCOVERY_ENABLED") == "1":
        import discovery
        engine = create_engine("postgresql+psycopg2://", creator=lambda: __import__("psycopg2").connect(discovery.database_url()))
    else:
        url = make_url(settings.DATABASE_URL)
        if url.drivername in ("postgres", "postgresql"):
            url = url.set(drivername="postgresql+psycopg2")
        engine = create_engine(url)
    try:
        with engine.begin() as conn:
            for code, schema in raw.items():
                conn.execute(
                    text("""
                        INSERT INTO excel_processor_schemas (code, schema)
                        VALUES (:code, CAST(:schema AS jsonb))
                        ON CONFLICT (code) DO UPDATE SET schema = EXCLUDED.schema
                    """),
                    {"code": str(code), "schema": json.dumps(schema)},
                )
    except Exception as exc:
        print(f"Failed to update structure registry: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"Upserted {len(raw)} schema entries from {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
