import importlib
import json
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.engine import Engine
from typing import List

from .base import BaseExcelStructureHandler
from .types import StructureDefinition, StructureMatch


class StructureNotMatchedError(ValueError):
    pass


class StructureConfigError(ValueError):
    pass


class StructureHandlerRegistry:
    def __init__(self, config_path: Path | str, engine: Engine | None = None):
        self.config_path = Path(config_path)
        self.engine = engine
        self._handlers = self._load_handlers(self.config_path, engine=self.engine)

    def match(self, headers: List[object]) -> StructureMatch:
        for handler in self._handlers:
            if handler.matches(headers):
                return handler.process(headers)

        supported = [handler.definition.code for handler in self._handlers]
        raise StructureNotMatchedError(
            "Excel headers do not match any supported structure. "
            f"Supported: {', '.join(supported)}"
        )

    def _load_handlers(self, config_path: Path, engine: Engine | None = None) -> List[BaseExcelStructureHandler]:
        definitions = self._load_definitions(config_path, engine=engine)
        return [self._build_handler(definition) for definition in definitions]

    @staticmethod
    def _load_definitions(config_path: Path, engine: Engine | None = None) -> List[StructureDefinition]:
        # Start with the bundled definitions so an incomplete DB registry does
        # not make unrelated, supported file types disappear. DB entries remain
        # explicit per-code overrides and preserve bundled matching priority.
        raw: dict | None = None
        if config_path.exists():
            with config_path.open("r", encoding="utf-8-sig") as file:
                raw = json.load(file)
        if raw is not None and not isinstance(raw, dict):
            raise StructureConfigError("Structure config root must be an object.")
        if engine is not None:
            try:
                with engine.connect() as conn:
                    exists = conn.execute(text("SELECT to_regclass('public.excel_processor_schemas')")).scalar()
                    if exists:
                        rows = conn.execute(text("SELECT code, schema FROM excel_processor_schemas")).mappings().all()
                        if rows:
                            raw = dict(raw or {})
                            raw.update({row['code']: row['schema'] for row in rows})
            except Exception:
                # A temporarily unavailable registry should not prevent using
                # the versioned definitions bundled with the service.
                if raw is None:
                    raise
        if raw is None:
            raise StructureConfigError(f"Structure config not found: {config_path}")

        if not isinstance(raw, dict):
            raise StructureConfigError("Structure config root must be an object.")

        definitions: List[StructureDefinition] = []
        for code, payload in raw.items():
            if not isinstance(payload, dict):
                raise StructureConfigError(
                    f"Structure '{code}' config must be an object."
                )

            short_name = payload.get("short_name")
            columns = payload.get("columns")
            match_mode = payload.get("match_mode", "exact")
            if not short_name or not isinstance(short_name, str):
                raise StructureConfigError(
                    f"Structure '{code}' requires string field 'short_name'."
                )
            if not isinstance(columns, list) or not columns:
                raise StructureConfigError(
                    f"Structure '{code}' requires non-empty list field 'columns'."
                )
            if match_mode not in ("exact", "subset"):
                raise StructureConfigError(
                    f"Structure '{code}' has invalid match_mode '{match_mode}'. Use 'exact' or 'subset'."
                )

            normalized_columns = [str(column).strip() for column in columns if str(column).strip()]
            if not normalized_columns:
                raise StructureConfigError(
                    f"Structure '{code}' has no valid non-empty column names."
                )

            definitions.append(
                StructureDefinition(
                    code=code,
                    short_name=short_name,
                    columns=normalized_columns,
                    match_mode=match_mode,
                )
            )

        return definitions

    @staticmethod
    def _build_handler(definition: StructureDefinition) -> BaseExcelStructureHandler:
        module_name = f"src.infrastructure.excel_handlers.handlers.{definition.code}"
        class_name = "".join(part.capitalize() for part in definition.code.split("_")) + "Handler"

        module = importlib.import_module(module_name)
        handler_cls = getattr(module, class_name, None)

        if handler_cls is None:
            raise StructureConfigError(
                f"Handler class '{class_name}' not found in '{module_name}'."
            )

        if not issubclass(handler_cls, BaseExcelStructureHandler):
            raise StructureConfigError(
                f"Handler '{class_name}' must inherit from BaseExcelStructureHandler."
            )

        return handler_cls(definition)
