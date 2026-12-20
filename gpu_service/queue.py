"""Single-GPU VRAM mutex job queue with SSE progress history and clean cancel (ADR-028)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class GpuQueuedJob:
    job_id: str
    kind: str  # "generate" | "train"
    workspace_id: str
    status: str = "queued"  # queued | running | succeeded | failed | cancelled
    stage: str = "Queued"
    progress: int = 0
    outputs: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    cancel_requested: bool = False
    started_at: float | None = None
    finished_at: float | None = None
    _task: asyncio.Task[None] | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "outputs": list(self.outputs),
            "error": self.error,
        }


JobWork = Callable[
    [GpuQueuedJob, Callable[[str, int], Awaitable[None]]],
    Awaitable[list[dict[str, Any]]],
]


class VramJobQueue:
    """Serializes ComfyUI inference and LoRA trainer jobs behind one VRAM lock."""

    MAX_FINISHED_JOBS = 200

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._jobs: dict[str, GpuQueuedJob] = {}
        self._seq = 0
        self.max_concurrent_observed = 0
        self._active_now = 0

    def _evict_finished(self) -> None:
        finished = [
            (job.finished_at or 0.0, job_id)
            for job_id, job in self._jobs.items()
            if job.status in ("succeeded", "failed", "cancelled")
        ]
        overflow = len(finished) - self.MAX_FINISHED_JOBS
        if overflow <= 0:
            return
        finished.sort()
        for _, job_id in finished[:overflow]:
            self._jobs.pop(job_id, None)

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq:05d}"

    def get(self, job_id: str) -> GpuQueuedJob | None:
        return self._jobs.get(job_id)

    def submit(
        self,
        *,
        kind: str,
        workspace_id: str,
        work: JobWork,
        on_finish: Callable[[GpuQueuedJob], Awaitable[None]] | None = None,
    ) -> GpuQueuedJob:
        job_id = self._next_id("gpu_gen" if kind == "generate" else "gpu_train")
        job = GpuQueuedJob(job_id=job_id, kind=kind, workspace_id=workspace_id)
        job.events.append({"event": "progress", "stage": "Queued", "progress": 0})
        self._jobs[job_id] = job

        async def _report(stage: str, progress: int) -> None:
            job.stage = stage
            job.progress = max(0, min(100, int(progress)))
            job.events.append({"event": "progress", "stage": job.stage, "progress": job.progress})

        async def _runner() -> None:
            async with self._lock:
                if job.cancel_requested:
                    if job.status != "cancelled":
                        job.status = "cancelled"
                        job.stage = "Cancelled"
                        job.finished_at = time.monotonic()
                        job.events.append({"event": "status", "status": "cancelled"})
                    if on_finish is not None:
                        await on_finish(job)
                    self._evict_finished()
                    return
                self._active_now += 1
                self.max_concurrent_observed = max(self.max_concurrent_observed, self._active_now)
                job.status = "running"
                job.started_at = time.monotonic()
                await _report("Starting on GPU slot", 5)
                try:
                    outputs = await work(job, _report)
                    if job.cancel_requested:
                        job.status = "cancelled"
                        job.stage = "Cancelled"
                    else:
                        job.outputs = outputs
                        job.status = "succeeded"
                        await _report("Complete", 100)
                except asyncio.CancelledError:
                    job.status = "cancelled"
                    job.stage = "Cancelled"
                except Exception as exc:  # noqa: BLE001 - report clean error state
                    logger.warning("gpu job %s failed: %s", job.job_id, type(exc).__name__)
                    job.status = "failed"
                    job.stage = "Failed"
                    job.error = type(exc).__name__
                finally:
                    self._active_now -= 1
                    job.finished_at = time.monotonic()
                    job.events.append({"event": "status", "status": job.status})
                    if on_finish is not None:
                        await on_finish(job)
                    self._evict_finished()

        job._task = asyncio.create_task(_runner(), name=job_id)
        return job

    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None:
            return False
        job.cancel_requested = True
        if job.status == "queued":
            job.status = "cancelled"
            job.stage = "Cancelled"
            job.finished_at = time.monotonic()
            job.events.append({"event": "status", "status": "cancelled"})
            self._evict_finished()
        elif job.status == "running" and job._task is not None and not job._task.done():
            job._task.cancel()
        return True

    async def wait_all(self) -> None:
        tasks = [j._task for j in self._jobs.values() if j._task is not None and not j._task.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


__all__ = ["GpuQueuedJob", "VramJobQueue"]
