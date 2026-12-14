"""Common Airflow helpers for OrderFlow Enterprise DAGs (no hardcoded credentials)."""
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger("orderflow.airflow")


def get_db_engine():
    from sqlalchemy import create_engine

    db_url = os.environ.get("ORDERFLOW_DATABASE_URL", "").strip()
    if not db_url:
        raise ValueError(
            "ORDERFLOW_DATABASE_URL environment variable is required. "
            "Do not hardcode database credentials in DAG files."
        )
    return create_engine(db_url, pool_pre_ping=True)


def get_reports_dir() -> Path:
    reports_dir = Path(os.environ.get("ORDERFLOW_REPORTS_DIR", "/opt/airflow/reports"))
    reports_dir.mkdir(parents=True, exist_ok=True)
    return reports_dir


def write_json_atomic(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def log_task_failure(context: dict[str, Any]) -> None:
    ti = context.get("task_instance")
    dag_id = getattr(ti, "dag_id", "unknown")
    task_id = getattr(ti, "task_id", "unknown")
    exc = context.get("exception")
    logger.error(
        "Airflow task failed: dag_id=%s task_id=%s timestamp=%s error=%s",
        dag_id,
        task_id,
        datetime.now(timezone.utc).isoformat(),
        exc,
    )
