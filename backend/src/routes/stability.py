"""Stability judgement and stability-aware handoff operations."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.enums import Role
from src.principal import current_user, require_roles
from src.schemas.stability import DispositionInput
from src.services import stability as stability_service

router = APIRouter(prefix="/runs/{run_id}", tags=["Stability handoff"])

WriteUser = Depends(require_roles(Role.ANALYST, Role.REVIEWER))


@router.get("/stability")
def read_stability(run_id: UUID, _user=Depends(current_user)):
    """Read the stability verdict, cross-batch adjudication and resolution."""
    return stability_service.read(run_id)


@router.get("/stability/records")
def read_stability_records(
    run_id: UUID,
    stability_flag: Annotated[str | None, Query(pattern="^(aligned|inverted)$")] = None,
    disposition: Annotated[str | None, Query(pattern="^(pending|exclude|regrade|keep)$")] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    """Page through per-record outcomes with the original numbering basis."""
    return stability_service.list_records(
        run_id, flag=stability_flag, disposition=disposition, limit=limit, offset=offset)


@router.get("/stability/adjudication")
def read_adjudication(run_id: UUID, _user=Depends(current_user)):
    """Re-run the service's new-normal adjudication against current history."""
    return stability_service.read(run_id)["adjudication"]


@router.post("/stability/disposition")
def submit_disposition(run_id: UUID, data: DispositionInput, user=WriteUser):
    """Disposition inversion records: exclude for recheck or regrade by consumption."""
    return stability_service.apply_disposition(run_id, user["id"], data)


# Compatibility aliases for the same disposition operation.
@router.post("/stability/decide", include_in_schema=False)
def decide_disposition(run_id: UUID, data: DispositionInput, user=WriteUser):
    return stability_service.apply_disposition(run_id, user["id"], data)


@router.post("/stability/resolve", include_in_schema=False)
def resolve_stability(run_id: UUID, data: DispositionInput, user=WriteUser):
    return stability_service.apply_disposition(run_id, user["id"], data)


@router.post("/handoff/issue", status_code=201)
def issue_handoff(
    run_id: UUID,
    user=WriteUser,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
):
    """Freeze and issue the stability-aware handoff. Retries return the same issue."""
    return stability_service.issue_handoff(run_id, user["id"], idempotency_key)


@router.get("/handoff/issue")
def read_issue(run_id: UUID, _user=Depends(current_user)):
    """Read the frozen issued handoff snapshot (immutable after issuance)."""
    return stability_service.read_issue(run_id)
