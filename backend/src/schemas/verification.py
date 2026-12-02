"""Request contracts for physical-board label changes and blind verification."""
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import Verdict

BOARD_TOKEN = r"^[\w一-鿿][\w一-鿿.\-]{0,63}$"


class LabelChangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=64, pattern=BOARD_TOKEN)
    original_board: str = Field(min_length=1, max_length=64, pattern=BOARD_TOKEN)
    dataset_id: UUID | None = None
    changed_at: datetime | None = None
    note: str | None = Field(default=None, min_length=1, max_length=600)


class LabelChangeBatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    records: list[LabelChangeInput] = Field(min_length=1, max_length=500)


class EditionCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str | None = Field(default=None, min_length=1, max_length=64, pattern=BOARD_TOKEN)
    dataset_id: UUID
    run_id: UUID | None = None
    cluster_count: int = Field(default=3, ge=2, le=6)
    fit_boards: list[str] | None = Field(default=None, min_length=1, max_length=500)


class BoardScoreInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boards: list[str] = Field(min_length=1, max_length=200)


class GlobalBoardScoreInput(BoardScoreInput):
    model_config = ConfigDict(extra="forbid")
    edition_id: UUID


class RecheckInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    boards: list[str] | None = Field(default=None, min_length=1, max_length=200)
    max_boards: int | None = Field(default=None, ge=1, le=500)


class RecheckSignInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    verdict: Verdict
    note: str = Field(min_length=8, max_length=600)
