"""Internal signed HTTP transfer endpoints for local filesystem <-> GPU microservice (ADR-026).

Used only when ``OBJECT_STORE_BACKEND=filesystem``. When R2 is enabled, ``gpu_service/``
transfers chunked AES-256-GCM ciphertext directly to/from presigned R2 URLs.
Excluded from the public OpenAPI document.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse

from backend.api.dependencies import get_container
from backend.container import Container
from backend.domain.objects import ObjectNotFound, ObjectStoreError

router = APIRouter(tags=["internal"], include_in_schema=False)


@router.get("/internal/transfers/{token}")
def download_encrypted_object(
    token: str, container: Container = Depends(get_container)
) -> Response:
    transfers = container.object_transfers
    if transfers is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    try:
        ciphertext = transfers.fulfill_download(token)
    except ObjectNotFound:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return Response(content=ciphertext, media_type="application/octet-stream")


@router.put("/internal/transfers/{token}")
async def upload_encrypted_object(
    token: str, request: Request, container: Container = Depends(get_container)
) -> Response:
    transfers = container.object_transfers
    if transfers is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    ciphertext = await request.body()
    try:
        stat = await asyncio.to_thread(transfers.fulfill_upload, token, ciphertext)
    except ObjectNotFound:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    except ObjectStoreError:
        return Response(status_code=status.HTTP_400_BAD_REQUEST)
    return JSONResponse(
        content={
            "object_key": stat.key,
            "checksum": stat.checksum,
            "byte_length": stat.byte_length,
        },
        status_code=status.HTTP_201_CREATED,
    )
