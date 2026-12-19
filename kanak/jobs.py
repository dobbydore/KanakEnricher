from __future__ import annotations
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kanak-job")
_jobs: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()

def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def submit(name: str, fn: Callable, *args, **kwargs) -> str:
    job_id = uuid.uuid4().hex[:10]
    with _lock:
        _jobs[job_id] = {"id": job_id, "name": name, "status": "queued", "started_at": "", "finished_at": "", "result": None, "error": ""}
    def work():
        with _lock:
            _jobs[job_id]["status"] = "running"
            _jobs[job_id]["started_at"] = _now()
        try:
            result = fn(*args, **kwargs)
            with _lock:
                _jobs[job_id]["result"] = result
                _jobs[job_id]["status"] = "finished"
        except Exception as exc:
            with _lock:
                _jobs[job_id]["error"] = f"{type(exc).__name__}: {exc}"
                _jobs[job_id]["status"] = "failed"
        finally:
            with _lock:
                _jobs[job_id]["finished_at"] = _now()
    _executor.submit(work)
    return job_id

def get_job(job_id: str) -> dict[str, Any] | None:
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None
