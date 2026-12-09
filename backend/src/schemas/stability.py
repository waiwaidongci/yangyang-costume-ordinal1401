"""Request schemas for stability dispositions and late-arriving records."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.domain.contract import Observation


class DispositionItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    record_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    action: Literal["exclude", "regrade", "keep", "reset"]


class DispositionInput(BaseModel):
    """Batch disposition request.

    A single ``action`` applies to ``record_ids`` (or every inverted record when
    the id list is omitted); ``items`` allows per-record decisions in one call.
    Extra alias fields are accepted so callers using ``decision``/``mode`` or
    ``ids`` keep working.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    action: str | None = Field(default=None, max_length=32)
    decision: str | None = Field(default=None, max_length=32)
    disposition: str | None = Field(default=None, max_length=32)
    mode: str | None = Field(default=None, max_length=32)
    record_ids: list[str] | None = Field(default=None, max_length=5000)
    ids: list[str] | None = Field(default=None, max_length=5000)
    items: list[DispositionItem] | None = Field(default=None, max_length=5000)
    note: str | None = Field(default=None, min_length=0, max_length=600)


class LateRecordsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rows: list[Observation] = Field(min_length=1, max_length=5000)
    arrival_key: str | None = Field(default=None, min_length=1, max_length=96,
                                    pattern=r"^[A-Za-z0-9._:-]+$")
