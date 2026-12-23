"""Core workers retain the lease while waiting for GPU work and forward stops."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.domain.errors import CapabilityUnavailableError
from backend.domain.jobs import JobCancelled, LeaseLost
from backend.services.gpu_jobs import gpu_outputs

pytestmark = pytest.mark.unit


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [JobCancelled, TimeoutError, LeaseLost])
async def test_gpu_job_lifetime(error):
    held = False

    @asynccontextmanager
    async def holding():
        nonlocal held
        held = True
        try:
            yield
        finally:
            held = False

    async def step(stage, progress):
        assert held
        raise error()

    ctx = SimpleNamespace(step=step, holding=holding)
    adapter = AsyncMock()
    endpoint = object()
    with pytest.raises(CapabilityUnavailableError if error is TimeoutError else error):
        await gpu_outputs(
            ctx,
            adapter,
            endpoint,
            {"job_id": "job", "status": "queued"},
            timeout=10,
            stage="Waiting",
            progress=20,
        )
    assert not held
    if error is LeaseLost:
        adapter.cancel.assert_not_awaited()
    else:
        adapter.cancel.assert_awaited_once_with(endpoint, "job")
