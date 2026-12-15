import json
import os
import atexit
from src.infrastructure.avro_decoder import decode_message
import logging
import threading
from pathlib import Path

import redis
from flask import Flask
from minio import Minio
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy import text
import time
from datetime import datetime, timedelta

from src.application.data_sync_service import UniversityDataSyncService
from src.application.file_processor import ProcessFileUseCase
from src.config import settings
from src.infrastructure.db.repository import SqlAlchemyRepository
from src.infrastructure.db.models import ExcelFileModel
from sqlalchemy import and_, or_
from src.infrastructure.excel import StructureAwareExcelParser
from src.infrastructure.storage import MinioStorage

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ExcelWorker")

if os.environ.get("DISCOVERY_ENABLED") == "1":
    import discovery
    import psycopg2
    from sqlalchemy import event
    from sqlalchemy.exc import DisconnectionError
    discovery.wait_for("postgres", "redis", "minio")
    engine = create_engine("postgresql+psycopg2://", creator=lambda: psycopg2.connect(discovery.database_url()), pool_pre_ping=True)

    @event.listens_for(engine, "connect")
    def remember_endpoint(connection, record):
        record.info["discovered_address"] = (connection.info.host, connection.info.port)

    @event.listens_for(engine, "checkout")
    def refresh_endpoint(connection, record, proxy):
        if record.info.get("discovered_address") != discovery.instances("postgres")[0]:
            raise DisconnectionError("Database endpoint changed")
else:
    # The image installs psycopg2-binary. SQLAlchemy's default PostgreSQL
    # driver can change across releases; never silently require psycopg3.
    database_url = make_url(settings.DATABASE_URL)
    if database_url.drivername in ("postgres", "postgresql"):
        database_url = database_url.set(drivername="postgresql+psycopg2")
    engine = create_engine(database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine)

clean_endpoint = (discovery.endpoint("minio") if os.environ.get("DISCOVERY_ENABLED") == "1" else settings.MINIO_ENDPOINT).replace("http://", "").replace("https://", "").rstrip("/")
_fixed_minio_client = Minio(
    clean_endpoint,
    access_key=settings.MINIO_ACCESS_KEY,
    secret_key=settings.MINIO_SECRET_KEY,
    secure=settings.MINIO_SECURE,
)

_fixed_redis_client = redis.Redis(
    host=(discovery.instances("redis")[0][0] if os.environ.get("DISCOVERY_ENABLED") == "1" else settings.REDIS_HOST),
    port=(discovery.instances("redis")[0][1] if os.environ.get("DISCOVERY_ENABLED") == "1" else settings.REDIS_PORT),
    password=settings.REDIS_PASSWORD,
    decode_responses=True,
)

class DiscoveredMinio:
    def __getattr__(self, name):
        def call(*args, **kwargs):
            client = Minio(discovery.endpoint("minio").removeprefix("http://"),
                           access_key=settings.MINIO_ACCESS_KEY, secret_key=settings.MINIO_SECRET_KEY, secure=False)
            return getattr(client, name)(*args, **kwargs)
        return call


minio_client = DiscoveredMinio() if os.environ.get("DISCOVERY_ENABLED") == "1" else _fixed_minio_client
redis_client = _fixed_redis_client
worker_heartbeat = 0.0
app = Flask(__name__)
_worker_thread = None
_discovery_stop = None
_background_lock = threading.Lock()


@app.route("/health")
def health() -> dict[str, str]:
    healthy = time.monotonic() - worker_heartbeat < 1200
    if healthy and os.environ.get("DISCOVERY_ENABLED") == "1":
        try:
            healthy = all(discovery.instances(name) for name in ("postgres", "redis", "minio"))
        except discovery.Unavailable:
            healthy = False
    return {"status": "ok" if healthy else "unavailable"}, 200 if healthy else 503


def _resolve_structure_config_path() -> Path | str | None:
    if settings.EXCEL_STRUCTURES_CONFIG_PATH:
        return settings.EXCEL_STRUCTURES_CONFIG_PATH
    return Path(__file__).resolve().parent / "src" / "infrastructure" / "excel_handlers" / "structures.json"


def _build_use_case(session: Session) -> ProcessFileUseCase:
    repository = SqlAlchemyRepository(session)
    storage = MinioStorage(minio_client, settings.MINIO_BUCKET)
    parser = StructureAwareExcelParser(_resolve_structure_config_path(), engine=engine)
    sync_service = UniversityDataSyncService(session=session, file_repo=repository, storage=storage)
    return ProcessFileUseCase(
        repo=repository,
        storage=storage,
        parser=parser,
        data_sync_service=sync_service,
    )



def _process_file_id(file_id: int) -> None:
    session = SessionLocal()
    try:
        if session.get_bind().dialect.name == "postgresql":
            # Each import reconciles shared reference tables and pending rows.
            # Serialize imports across worker replicas, including their archive
            # and file-status changes, within the same transaction.
            session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 5571877710887501900})
        _build_use_case(session).execute(file_id)
        session.commit()
    except Exception:
        logger.exception("Worker error processing file %s", file_id)
        session.rollback()
    finally:
        session.close()


def _recover_pending_files() -> None:
    """Revisit work whose Redis notification was lost during an outage."""
    global worker_heartbeat
    try:
        with SessionLocal() as session:
            cutoff = datetime.utcnow() - timedelta(minutes=30)
            pending = session.query(ExcelFileModel.id).filter(or_(
                ExcelFileModel.status == "uploaded",
                and_(ExcelFileModel.status == "processing", ExcelFileModel.updated_at < cutoff),
            )).order_by(ExcelFileModel.id).all()
        if pending:
            logger.info("Recovering %s pending spreadsheet file(s).", len(pending))
        for (file_id,) in pending:
            worker_heartbeat = time.monotonic()
            _process_file_id(file_id)
            worker_heartbeat = time.monotonic()
    except Exception:
        logger.exception("Failed to recover pending spreadsheet files")


def run_worker() -> None:
    global worker_heartbeat, redis_client
    # Wait for DB tables if configured (useful when migrations run in another service)
    wait_tables = []
    if settings.DB_WAIT_TABLES:
        wait_tables = [t.strip() for t in settings.DB_WAIT_TABLES.split(",") if t.strip()]
    if wait_tables:
        timeout = int(settings.DB_WAIT_TIMEOUT or 300)
        interval = int(settings.DB_WAIT_INTERVAL or 2)
        deadline = datetime.utcnow() + timedelta(seconds=timeout)
        logger.info("Waiting for DB tables: %s (timeout %ss)", ",".join(wait_tables), timeout)
        with engine.connect() as conn:
            while True:
                missing = []
                for tbl in wait_tables:
                    try:
                        r = conn.execute(text("SELECT to_regclass(:tbl)").bindparams(tbl=f"public.{tbl}")).scalar()
                        if not r:
                            missing.append(tbl)
                    except Exception:
                        missing.append(tbl)
                if not missing:
                    logger.info("All waited-for DB tables are present: %s", ",".join(wait_tables))
                    break
                if datetime.utcnow() > deadline:
                    logger.error("Timed out waiting for DB tables: %s", ",".join(missing))
                    raise RuntimeError(f"Timed out waiting for DB tables: {','.join(missing)}")
                time.sleep(interval)
    pubsub = redis_client.pubsub()
    pubsub.subscribe(settings.REDIS_CHANNEL)
    logger.info("Listening on channel: %s", settings.REDIS_CHANNEL)
    worker_heartbeat = time.monotonic()
    _recover_pending_files()
    last_recovery = time.monotonic()

    last_address = discovery.instances("redis")[0] if os.environ.get("DISCOVERY_ENABLED") == "1" else None
    while not _worker_stop.is_set():
        try:
            if os.environ.get("DISCOVERY_ENABLED") == "1":
                address = discovery.instances("redis")[0]
                if address != last_address:
                    pubsub.close()
                    redis_client.close()
                    redis_client = redis.Redis(host=address[0], port=address[1], password=settings.REDIS_PASSWORD, decode_responses=True)
                    pubsub = redis_client.pubsub()
                    pubsub.subscribe(settings.REDIS_CHANNEL)
                    last_address = address
            message = pubsub.get_message(timeout=1)
            worker_heartbeat = time.monotonic()
        except Exception:
            if time.monotonic() - last_recovery >= 60:
                _recover_pending_files()
                last_recovery = time.monotonic()
            _worker_stop.wait(2)
            continue
        if time.monotonic() - last_recovery >= 60:
            _recover_pending_files()
            last_recovery = time.monotonic()
        if message is None or message.get("type") != "message":
            continue
        try:
            payload = decode_message(message["data"])
            file_id = payload.get("file_id")
            if not file_id:
                logger.warning("Skipping event without 'file_id'.")
                continue
            _process_file_id(int(file_id))
        except Exception:
            logger.exception("Worker error decoding file notification")


_worker_stop = threading.Event()


def start_background_tasks() -> None:
    """Start the single Redis consumer and optional discovery registration."""
    global _worker_thread, _discovery_stop
    with _background_lock:
        if _worker_thread is None or not _worker_thread.is_alive():
            _worker_stop.clear()
            _worker_thread = threading.Thread(
                target=run_worker,
                name="excel-redis-worker",
                daemon=True,
            )
            _worker_thread.start()
        if os.environ.get("DISCOVERY_ENABLED") == "1" and _discovery_stop is None:
            import discovery

            _discovery_stop = discovery.start_registration(lambda: health()[1] == 200)


def stop_background_tasks() -> None:
    """Stop process-owned background work during graceful server shutdown."""
    global _discovery_stop
    _worker_stop.set()
    if _discovery_stop is not None:
        _discovery_stop.set()
        _discovery_stop = None
    if _worker_thread is not None and _worker_thread is not threading.current_thread():
        _worker_thread.join(timeout=5)


atexit.register(stop_background_tasks)


if __name__ == "__main__":
    start_background_tasks()
    try:
        app.run(host="127.0.0.1", port=5000, use_reloader=False)
    finally:
        stop_background_tasks()
