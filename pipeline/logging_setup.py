"""Structured logging to ``logs/`` and the console.

Records are written as JSON lines to a timestamped file so a run can be
inspected after the fact with ``jq`` or loaded into DuckDB directly. The console
gets a readable rendering of the same records.

The brief asks for each input file processed, row counts in and out of each
step, every data correction, every QC decision, and errors with enough context
to act on. :func:`event` is the single entry point for all of those, so a record
cannot be written without a step name.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOG_DIR = Path("logs")
LOGGER_NAME = "pipeline"


class JsonLinesFormatter(logging.Formatter):
    """One JSON object per line, with any extra fields merged in."""

    _RESERVED = {
        "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
        "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
        "created", "msecs", "relativeCreated", "thread", "threadName",
        "processName", "process", "taskName", "message", "asctime",
    }

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname.lower(),
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in self._RESERVED and not key.startswith("_"):
                payload[key] = _jsonable(value)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class ConsoleFormatter(logging.Formatter):
    """``LEVEL step: message  key=value`` -- readable at a glance."""

    def format(self, record: logging.LogRecord) -> str:
        step = getattr(record, "step", "")
        extras = " ".join(
            f"{k}={_jsonable(v)}"
            for k, v in record.__dict__.items()
            if k not in JsonLinesFormatter._RESERVED
            and not k.startswith("_")
            and k != "step"
        )
        prefix = f"{record.levelname:<8}"
        head = f"{prefix} {step}: " if step else f"{prefix} "
        return f"{head}{record.getMessage()}" + (f"  {extras}" if extras else "")


def _jsonable(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return str(value)


def configure(
    *, log_dir: str | Path = LOG_DIR, run_id: str, level: int = logging.INFO
) -> logging.Logger:
    """Set up the pipeline logger. Returns it, and creates ``log_dir``."""
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = False

    file_handler = logging.FileHandler(log_dir / f"pipeline_{run_id}.jsonl", encoding="utf-8")
    file_handler.setFormatter(JsonLinesFormatter())
    file_handler.setLevel(logging.DEBUG)
    logger.addHandler(file_handler)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(ConsoleFormatter())
    console.setLevel(level)
    logger.addHandler(console)

    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def event(step: str, message: str, *, level: int = logging.INFO, **fields: Any) -> None:
    """Log one structured event.

    ``step`` names the pipeline stage, so every record can be filtered by it:
    ``jq 'select(.step == "normalise")' logs/pipeline_*.jsonl``
    """
    get_logger().log(level, message, extra={"step": step, **fields})


def warn(step: str, message: str, **fields: Any) -> None:
    event(step, message, level=logging.WARNING, **fields)


def error(step: str, message: str, **fields: Any) -> None:
    event(step, message, level=logging.ERROR, **fields)
