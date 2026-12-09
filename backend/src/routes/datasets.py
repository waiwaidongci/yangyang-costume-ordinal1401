from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.domain.contract import RESOURCE
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.datasets import DatasetDetail, DatasetInput, DatasetItem
from src.schemas.stability import LateRecordsInput
from src.services import datasets


router = APIRouter(prefix=f"/{RESOURCE}", tags=["Observation batches"])


@router.get("", response_model=list[DatasetItem])
def list_batches(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return datasets.list_batches(limit, offset)


@router.post("", response_model=DatasetItem, status_code=201)
def ingest(data: DatasetInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"ingest:{user['id']}", 12):
        raise Problem(429, "ingest_limited", "Ingestion quota reached.")
    return datasets.ingest(data, user["id"])


@router.get("/{dataset_id}", response_model=DatasetDetail)
def inspect(dataset_id: UUID, _user=Depends(current_user)):
    return datasets.detail(dataset_id)


@router.get("/{dataset_id}/late-records")
def list_late_records(dataset_id: UUID, _user=Depends(current_user)):
    """Read back late-arrival batches and their idempotency keys."""
    return datasets.list_late_arrivals(dataset_id)


@router.post("/{dataset_id}/late-records", status_code=201)
def append_late_records(
    dataset_id: UUID,
    data: LateRecordsInput,
    user=Depends(require(Role.ANALYST)),
):
    """Append late records; issued handoffs stay frozen, unissued results refresh."""
    if not write_allowed(f"late:{user['id']}", 30):
        raise Problem(429, "late_records_limited", "Late-record quota reached.")
    return datasets.append_late_records(dataset_id, data, user["id"])
