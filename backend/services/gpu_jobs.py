"""Wait for standalone GPU work while keeping the Core job leased and cancellable."""

from __future__ import annotations

import asyncio
from typing import Any

from backend.domain.errors import CapabilityUnavailableError, ConflictError
from backend.domain.jobs import Job, JobCancelled
from backend.domain.visuals import GpuEndpointConfig
from backend.services.job_runner import JobContext


def check_gpu_retry(job: Job, kind: str, request: dict[str, Any]) -> None:
    """An actor's request keys are shared across all kinds of work in the project."""
    if job.kind != kind or any(job.payload.get(k) != v for k, v in request.items()):
        raise ConflictError("This request key is already in use for different work.")


async def gpu_outputs(
    ctx: JobContext,
    adapter: Any,
    endpoint: GpuEndpointConfig,
    submission: dict[str, Any],
    *,
    timeout: float,
    stage: str,
    progress: int,
) -> list[dict[str, Any]]:
    status = submission.get("status")
    if status in ("failed", "cancelled"):
        raise CapabilityUnavailableError("The GPU job did not complete.")
    if status not in ("queued", "running"):
        return list(submission.get("outputs") or [])
    job_id = str(submission.get("job_id") or "")
    if not job_id:
        raise CapabilityUnavailableError("The GPU server returned no job identifier.")

    try:
        async with ctx.holding(), asyncio.timeout(timeout):
            while True:
                await ctx.step(stage, progress)
                result = await adapter.job_status(endpoint, job_id)
                if result.job_id != job_id:
                    raise CapabilityUnavailableError("The GPU server returned a different job.")
                if result.status == "succeeded":
                    await ctx.step(stage, progress)
                    return list(result.outputs)
                if result.status not in ("queued", "running"):
                    raise CapabilityUnavailableError("The GPU job did not complete.")
                await asyncio.sleep(1)
    except JobCancelled:
        await adapter.cancel(endpoint, job_id)
        raise
    except TimeoutError:
        await adapter.cancel(endpoint, job_id)
        raise CapabilityUnavailableError("The GPU job timed out.") from None
