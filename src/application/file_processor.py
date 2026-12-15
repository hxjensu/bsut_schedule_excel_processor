import logging
import os
import json
import tempfile
import subprocess
import sys
from typing import Optional

from src.application.data_sync_service import ACCUMULATING_STRUCTURES
from src.infrastructure.source_archive import archive_excel_source
from src.domain.ports import IDataSyncService, IExcelParser, IFileRepository, IStorageService
from src.domain.models import FileStatus

logger = logging.getLogger(__name__)


class ProcessFileUseCase:
    def __init__(
        self,
        repo: IFileRepository,
        storage: IStorageService,
        parser: IExcelParser,
        data_sync_service: Optional[IDataSyncService] = None,
    ):
        self.repo = repo
        self.storage = storage
        self.parser = parser
        self.data_sync_service = data_sync_service

    @staticmethod
    def _extract_short_title(analysis_result: dict) -> str:
        structure = analysis_result.get("structure") if isinstance(analysis_result, dict) else None
        if not isinstance(structure, dict):
            raise ValueError("Invalid parser response: 'structure' object is required.")

        short_name = structure.get("short_name")
        if not isinstance(short_name, str) or not short_name.strip():
            raise ValueError("Invalid parser response: non-empty 'structure.short_name' is required.")

        return short_name.strip()

    def execute(self, file_id: int) -> None:
        logger.info(f"Starting processing for File ID: {file_id}")

        file_entity = self.repo.get_by_id(file_id)
        if not file_entity:
            logger.info("File %s is missing or being processed by another worker.", file_id)
            return
        # Outbox delivery is at least once. A delayed duplicate must not turn an
        # older, superseded snapshot into the newest data again.
        if file_entity.status in (FileStatus.PROCESSED, FileStatus.COMPLETED, FileStatus.INVALID):
            logger.info("Ignoring already handled file %s (status=%s).", file_id, file_entity.status.value)
            return

        try:
            file_entity.mark_processing()
            self.repo.save(file_entity)

            content = self.storage.download_file(file_entity.storage_id)

            # Detect geojson files by title/storage name and handle them specially
            filename = (file_entity.title or file_entity.storage_id or "").lower()
            if filename.endswith(".geojson"):
                try:
                    # Basic analysis result for geojson files
                    try:
                        parsed = json.loads(content.decode('utf-8')) if isinstance(content, (bytes, bytearray)) else json.loads(content)
                    except Exception:
                        parsed = {"type": "FeatureCollection", "features": []}

                    # derive short title from basename (e.g. edges.geojson -> edges)
                    short_title = os.path.splitext(os.path.basename(filename))[0]
                    analysis_result = {"structure": {"short_name": short_title, "type": "geojson"}, "geojson_preview": {"features": len(parsed.get("features", []))}}

                    # persist processed file metadata
                    file_entity.mark_processed(short_title=short_title, analysis_result=analysis_result)
                    self.repo.save(file_entity)

                    # Special handling for edges: run routing script to generate virtual layers
                    generated_virtual = None
                    if short_title == "edges" and self.data_sync_service is not None:
                        # prepare temp dir and files
                        with tempfile.TemporaryDirectory() as td:
                            edges_path = os.path.join(td, "edges.geojson")
                            with open(edges_path, "wb") as f:
                                f.write(content)

                            # attempt to fetch stairs and rooms from latest processed files; if missing create empty
                            for name in ("stairs", "rooms"):
                                latest = self.repo.get_latest_processed_by_title(name)
                                target = os.path.join(td, f"{name}.geojson")
                                if latest:
                                    try:
                                        blob = self.storage.download_file(latest.storage_id)
                                        with open(target, "wb") as tf:
                                            tf.write(blob)
                                    except Exception:
                                        with open(target, "w", encoding="utf-8") as tf:
                                            json.dump({"type": "FeatureCollection", "features": []}, tf)
                                else:
                                    with open(target, "w", encoding="utf-8") as tf:
                                        json.dump({"type": "FeatureCollection", "features": []}, tf)

                            # run bundled routing script if available
                            script_path = os.path.join(os.path.dirname(__file__), "..", "presentation", "build_routing_network.py")
                            script_path = os.path.normpath(script_path)
                            virtual_out = os.path.join(td, "virtual_layers.geojson")
                            try:
                                subprocess.run(
                                    [sys.executable, script_path, "--edges", edges_path, "--stairs", os.path.join(td, "stairs.geojson"), "--rooms", os.path.join(td, "rooms.geojson"), "--output", virtual_out],
                                    check=True,
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE,
                                )
                                try:
                                    with open(virtual_out, "rb") as vf:
                                        generated_virtual = vf.read()
                                except FileNotFoundError:
                                    generated_virtual = None
                            except Exception:
                                logger.exception("Failed to run routing script for edges.geojson")

                    # call data sync for geojson if available
                    if self.data_sync_service is not None:
                        try:
                            sync_result = self.data_sync_service.process_geojson_file(file_entity=file_entity, content=content, generated_virtual=generated_virtual)
                            file_entity.metadata["sync"] = sync_result
                            self.repo.save(file_entity)
                        except Exception:
                            logger.exception("Error during geojson sync")
                            # propagate to outer handler so it can rollback and mark file as failed
                            raise

                    logger.info(f"GeoJSON file {file_id} processed as '{short_title}'.")
                    return
                except Exception:
                    logger.exception("Error processing geojson file %s", file_id)
                    file_entity.fail("geojson-processing-error")
                    self.repo.save(file_entity)
                    return

            # default: use excel parser for spreadsheets
            analysis_result = self.parser.parse_and_analyze(content)
            short_title = self._extract_short_title(analysis_result)
            session = getattr(self.repo, "session", None)
            if session is not None:
                analysis_result["source_archive"] = archive_excel_source(
                    session, file_id=file_entity.id, structure_code=short_title, content=content
                )
            file_entity.mark_processed(short_title=short_title, analysis_result=analysis_result)
            self.repo.save(file_entity)

            replaced = 0
            if short_title not in ACCUMULATING_STRUCTURES:
                # Processing/notification order can differ from upload order.
                # The latest upload wins even when an older one completes later.
                candidates = self.repo.find_processed_by_title(short_title, exclude_id=file_entity.id)
                winner = max([file_entity, *candidates], key=lambda item: (item.created_at, item.id))
                for old_file in [file_entity, *candidates]:
                    if old_file.id == winner.id:
                        continue
                    old_file.invalidate(reason="Superseded by newer upload", replaced_by_file_id=winner.id)
                    self.repo.save(old_file)
                    replaced += 1

            if replaced:
                logger.info(
                    "Superseded %s older file(s) for structure '%s'.",
                    replaced,
                    short_title,
                )

            if self.data_sync_service is not None:
                sync_result = self.data_sync_service.sync_from_latest_files(
                    target_semester_id=file_entity.semester_id
                )
                file_entity.metadata["sync"] = sync_result
                self.repo.save(file_entity)

            logger.info(f"File {file_id} processed successfully.")

        except Exception as exc:  # noqa: BLE001
            logger.exception("Error processing file %s", file_id)
            file_entity.fail(str(exc))
            session = getattr(self.repo, "session", None)
            if session is not None:
                try:
                    session.rollback()
                except Exception:
                    logger.exception(
                        "Failed to rollback DB session while handling error for file %s",
                        file_id,
                    )
            try:
                self.repo.save(file_entity)
            except Exception:
                logger.exception(
                    "Failed to persist failure status for file %s",
                    file_id,
                )
