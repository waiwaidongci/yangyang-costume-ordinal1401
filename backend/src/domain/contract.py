"""Input contract for 戏服工坊等级编码."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-costume-ordinal'
TITLE = '戏服工坊等级编码'
METHOD = '有序累积编码'
TEAM = '松弦地方戏团的六人戏服修护工坊'
WORKFLOW = '巡演退场后逐件登记破损，四位检视员使用有序归档词。旧表把词直接作字符串排序，轻中重的间隔被误读，少见等级也没有抽查证据。'
DOWNSTREAM = '向手工案台交接逐级触发向量、修补工时与加急标识，按批检查罕见等级覆盖。'
RESOURCE = 'costume-repair-intakes'
SAMPLE_FILE = 'tour-wardrobe-mending-w17.csv'
EXTERNAL_SAMPLE_FILE = 'tour-wardrobe-external-old-w18.csv'
MIN_ROWS = 35


PRIMARY_OUTPUT = 'damage_level'


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    condition_grade: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    stitch_minutes: int = Field(ge=0, le=360)
    tour_gap_days: int = Field(ge=0, le=90)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    dispatch_level: int = Field(2, ge=1, le=3)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
