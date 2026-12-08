"""Pydantic request/response models."""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Ensemble = Literal["A", "B"]


def _utc_exact_hour(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("时间戳必须带时区信息（UTC 整点，例如 2026-07-01T08:00:00Z）")
    value = value.astimezone(timezone.utc)
    if value.minute != 0 or value.second != 0 or value.microsecond != 0:
        raise ValueError("hour_utc 必须是 UTC 整点（分钟/秒/微秒均为 0）")
    return value


def _hour_text(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:00:00Z")


class ForecastHour(BaseModel):
    hour_utc: datetime
    members: list[float] = Field(min_length=1)

    @field_validator("hour_utc")
    @classmethod
    def _check_hour(cls, v: datetime) -> datetime:
        return _utc_exact_hour(v)

    @field_validator("members")
    @classmethod
    def _check_members(cls, v: list[float]) -> list[float]:
        if any(not math.isfinite(x) for x in v):
            raise ValueError("members 必须全部为有限实数")
        return v

    @property
    def hour_text(self) -> str:
        return _hour_text(self.hour_utc)  # type: ignore[arg-type]


class ForecastUpsert(BaseModel):
    hours: list[ForecastHour] = Field(min_length=1)


class ObservationItem(BaseModel):
    hour_utc: datetime
    lower: float
    upper: float

    @field_validator("hour_utc")
    @classmethod
    def _check_hour(cls, v: datetime) -> datetime:
        return _utc_exact_hour(v)

    @field_validator("lower", "upper")
    @classmethod
    def _check_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("实测区间端点必须为有限实数")
        return v

    @property
    def hour_text(self) -> str:
        return _hour_text(self.hour_utc)  # type: ignore[arg-type]


class ObservationBatchIn(BaseModel):
    note: str | None = None
    observations: list[ObservationItem] = Field(min_length=1)


class VerificationRequest(BaseModel):
    draft_lower: float
    draft_upper: float
    # Empty/omitted means every hour for which the station has forecasts.
    hours: list[datetime] | None = None

    @field_validator("draft_lower", "draft_upper")
    @classmethod
    def _check_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("草稿区间端点必须为有限实数")
        return v

    @model_validator(mode="after")
    def _check_interval(self) -> "VerificationRequest":
        if self.draft_lower > self.draft_upper:
            raise ValueError("draft_lower 不能大于 draft_upper（草稿区间倒置）")
        return self

    @field_validator("hours")
    @classmethod
    def _check_hours(cls, v: list[datetime] | None) -> list[datetime] | None:
        if v is None:
            return None
        normalized = [_utc_exact_hour(dt) for dt in v]
        return normalized


# ---------- response models ----------

class ForecastHourOut(BaseModel):
    hour_utc: str
    ensemble: Ensemble
    members: list[float]


class BatchRejectOut(BaseModel):
    status: Literal["rejected"]
    reason: str
    details: list[str]


class BatchAcceptedOut(BaseModel):
    status: Literal["accepted"]
    batch_id: int
    station_code: str
    hour_count: int
    note: str | None


class ObservationOut(BaseModel):
    hour_utc: str
    lower: float
    upper: float


class BatchOut(BaseModel):
    id: int
    station_code: str
    submitted_at: str
    note: str | None
    hour_count: int


class HourCounterexample(BaseModel):
    hour_utc: str
    observed_value: float
    observation_interval: list[float]
    crps_a: float
    crps_b: float
    diff: float


class VerificationApproved(BaseModel):
    status: Literal["approved"]
    station_code: str
    hour_count: int
    draft_interval: list[float]
    reachable_interval: list[float]


class VerificationRejected(BaseModel):
    status: Literal["counterexample"]
    station_code: str
    hour_count: int
    draft_interval: list[float]
    reachable_interval: list[float]
    counterexamples: list[HourCounterexample]
    average_diff: float


class VerificationDeferred(BaseModel):
    status: Literal["missing_observations"]
    station_code: str
    missing_hours: list[str]
    effective_batch_id: int | None


class VerificationOutOfRange(BaseModel):
    """暂缓核准：回包必须给出的数值超出 JSON 数字字段（float64）可表示范围。

    ``affected_hours`` 列出涉及时次，服务不返回任何评分结论或反例数值，
    避免把溢出后的 NaN/Infinity/空字段当作核验结果。
    """

    status: Literal["value_out_of_range"]
    station_code: str
    hour_count: int
    affected_hours: list[str]
    reason: str
    effective_batch_id: int | None
