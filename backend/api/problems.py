from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.api.middleware import get_correlation_id
from backend.domain.archive import ArchiveImportError
from backend.domain.errors import DomainError
from backend.domain.identity import IdentityError, IdentityProviderUnavailable
from backend.domain.journal import HeadConflict, MutationNotFound, RevisionConflict
from backend.domain.operations import OperationValidationError
from backend.domain.review import IllegalTransition
from backend.domain.schemas import SchemaCompatibilityError, SchemaGovernanceError
from backend.domain.tenancy import InvitationNotFound, TenancyError
from backend.domain.validation import CanonValidationError
from backend.ports import AIDeviceUnavailableError, AIError
from backend.services.mutation_service import ReviewRequiredError

PROBLEM_MEDIA_TYPE = "application/problem+json"


def _correlation_id(request: Request) -> str:
    return getattr(request.state, "correlation_id", "") or get_correlation_id()


def problem_body(
    *,
    status: int,
    title: str,
    code: str,
    detail: str,
    field_errors: dict[str, str] | None = None,
    correlation_id: str = "",
) -> dict[str, Any]:
    return {
        "type": "about:blank",
        "title": title,
        "status": status,
        "code": code,
        "detail": detail,
        "field_errors": field_errors or {},
        "correlation_id": correlation_id,
    }


def _problem_response(status: int, body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(status_code=status, content=body, media_type=PROBLEM_MEDIA_TYPE)


_STATIC_HANDLERS: tuple[tuple[type[Exception], int, str, str, str | None], ...] = (
    # Subclasses registered before base classes; detail=None echoes str(exc).
    (AIDeviceUnavailableError, 503, "Your computer did not answer", "device_unavailable", None),
    # Never echo upstream AI provider text; it may contain account, request, or prompt details.
    (AIError, 502, "AI provider failure", "provider_failure", "The AI provider request failed."),
    (
        IdentityProviderUnavailable,
        503,
        "Identity provider unavailable",
        "capability_unavailable",
        "The identity provider is not configured or unreachable.",
    ),
    # Never echo token/claim details back to the client.
    (
        IdentityError,
        401,
        "Authentication failed",
        "unauthorized",
        "The authentication request could not be completed.",
    ),
    (InvitationNotFound, 404, "Not found", "not_found", None),
    (SchemaCompatibilityError, 409, "Schema change rejected", "schema_incompatible", None),
    (SchemaGovernanceError, 422, "Invalid schema definition", "invalid_schema", None),
    (TenancyError, 409, "Conflict", "conflict", None),
    (IllegalTransition, 409, "Invalid mutation state", "invalid_state", None),
    (ArchiveImportError, 409, "Import cannot be changed", "invalid_state", None),
    (MutationNotFound, 404, "Not found", "not_found", "Mutation or operation not found."),
    (
        HeadConflict,
        409,
        "Revision conflict",
        "revision_conflict",
        "The branch head or commit revision changed; reload and retry.",
    ),
    (
        RevisionConflict,
        409,
        "Revision conflict",
        "revision_conflict",
        "The branch head or commit revision changed; reload and retry.",
    ),
    (Exception, 500, "Internal error", "internal_error", "An unexpected error occurred."),
)


def _make_static_handler(status: int, title: str, code: str, fixed_detail: str | None) -> Any:
    async def _handler(request: Request, exc: Exception) -> JSONResponse:
        return _problem_response(
            status,
            problem_body(
                status=status,
                title=title,
                code=code,
                detail=fixed_detail if fixed_detail is not None else str(exc),
                correlation_id=_correlation_id(request),
            ),
        )

    return _handler


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
        body = problem_body(
            status=exc.status_code,
            title=exc.title,
            code=exc.code,
            detail=exc.detail,
            field_errors=exc.field_errors,
            correlation_id=_correlation_id(request),
        )
        # Extension members never replace the standard ones.
        extensions = getattr(exc, "extensions", None) or {}
        body.update({key: value for key, value in extensions.items() if key not in body})
        return _problem_response(exc.status_code, body)

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        field_errors: dict[str, str] = {}
        for error in exc.errors():
            location = ".".join(
                str(part) for part in error.get("loc", []) if part not in ("body", "query", "path")
            )
            field_errors[location or "body"] = str(error.get("msg", "invalid"))
        return _problem_response(
            422,
            problem_body(
                status=422,
                title="Request validation failed",
                code="validation_error",
                detail="Request body or parameters are invalid.",
                field_errors=field_errors,
                correlation_id=_correlation_id(request),
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _problem_response(
            exc.status_code,
            problem_body(
                status=exc.status_code,
                title="HTTP error",
                code=f"http_{exc.status_code}",
                detail=str(exc.detail),
                correlation_id=_correlation_id(request),
            ),
        )

    @app.exception_handler(OperationValidationError)
    @app.exception_handler(CanonValidationError)
    async def _handle_operation_validation(request: Request, exc: Exception) -> JSONResponse:
        detail = str(exc)
        # A story rule the author set to block says so in its own words (CON-015).
        if isinstance(exc, CanonValidationError):
            blocking = exc.report.blocking
            if blocking and all(item.code.startswith("rule:") for item in blocking):
                detail = " ".join(dict.fromkeys(item.message for item in blocking))
        return _problem_response(
            422,
            problem_body(
                status=422,
                title="Mutation validation failed",
                code="validation_error",
                detail=detail,
                correlation_id=_correlation_id(request),
            ),
        )

    @app.exception_handler(ReviewRequiredError)
    async def _handle_review_required(request: Request, exc: ReviewRequiredError) -> JSONResponse:
        return _problem_response(
            409,
            problem_body(
                status=409,
                title="Review required",
                code="review_required",
                detail=str(exc),
                field_errors={
                    "mutation_id": exc.mutation_id,
                    "reasons": ",".join(exc.reasons),
                },
                correlation_id=_correlation_id(request),
            ),
        )

    for exc_type, status, title, code, fixed_detail in _STATIC_HANDLERS:
        app.add_exception_handler(exc_type, _make_static_handler(status, title, code, fixed_detail))
