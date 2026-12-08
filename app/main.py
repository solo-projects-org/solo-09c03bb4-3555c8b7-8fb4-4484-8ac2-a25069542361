"""FastAPI verification service for ensemble CRPS score-difference ranges."""
from __future__ import annotations

import json
import math
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import crps as crps_mod
from . import database as db
from .config import ABS_TOL, REL_TOL
from .schemas import (
    BatchAcceptedOut,
    BatchOut,
    BatchRejectOut,
    ForecastHourOut,
    ForecastUpsert,
    HourCounterexample,
    ObservationBatchIn,
    ObservationOut,
    VerificationApproved,
    VerificationDeferred,
    VerificationRejected,
    VerificationRequest,
)


def _strict_json_loads(raw: bytes | str) -> object:
    """JSON parser that rejects non-standard NaN / Infinity tokens."""
    def _reject_const(value: str) -> None:
        raise ValueError(f"非法 JSON 字面量: {value}")

    return json.loads(raw, parse_constant=_reject_const)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="CRPS 预报评分差核验接口",
    version="1.0.0",
    description=(
        "保存同一站、同一组 UTC 整点的 A/B 两套集合预报与可整批改报的实测闭区间；"
        "核验 A 减 B 的平均 CRPS 分差闭区间草稿是否覆盖全部可达分差。"
    ),
    lifespan=lifespan,
)


@app.middleware("http")
async def _strict_json_body(request: Request, call_next):
    """Reject NaN/Infinity request bodies with 422 before model parsing."""
    content_type = request.headers.get("content-type", "")
    if request.method in ("POST", "PUT", "PATCH") and "application/json" in content_type:
        raw = await request.body()
        if raw:
            try:
                parsed = _strict_json_loads(raw)
            except (json.JSONDecodeError, ValueError) as exc:
                return JSONResponse(
                    status_code=422,
                    content={"detail": f"请求体不是合法 JSON（不允许 NaN/Infinity）: {exc}"},
                )

            async def _receive() -> dict:
                return {"type": "http.request", "body": json.dumps(parsed).encode()}

            request = Request(request.scope, _receive)
    return await call_next(request)


def _station_or_404(station_code: str) -> str:
    if not station_code or not station_code.strip():
        raise HTTPException(status_code=404, detail="station_code 不能为空")
    return station_code.strip()


# ---------------- health ----------------

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# ---------------- forecasts ----------------

@app.put("/stations/{station_code}/forecasts/{ensemble}", response_model=list[ForecastHourOut])
def upsert_forecasts(
    station_code: str, ensemble: str, payload: ForecastUpsert
) -> list[ForecastHourOut]:
    station = _station_or_404(station_code)
    if ensemble not in ("A", "B"):
        raise HTTPException(status_code=422, detail="ensemble 只允许 A 或 B")

    seen: set[str] = set()
    duplicates: list[str] = []
    for item in payload.hours:
        text = item.hour_text
        if text in seen:
            duplicates.append(text)
        seen.add(text)
    if duplicates:
        raise HTTPException(
            status_code=422,
            detail=f"预报载荷内存在重复小时: {sorted(duplicates)}",
        )

    with db.transaction() as conn:
        for item in payload.hours:
            db.upsert_forecast(conn, station, item.hour_text, ensemble, item.members)

    return [
        ForecastHourOut(
            hour_utc=item.hour_text, ensemble=ensemble, members=item.members  # type: ignore[arg-type]
        )
        for item in payload.hours
    ]


@app.get("/stations/{station_code}/forecasts", response_model=list[ForecastHourOut])
def list_forecasts(station_code: str) -> list[ForecastHourOut]:
    station = _station_or_404(station_code)
    conn = db.get_connection()
    try:
        rows = conn.execute(
            """
            SELECT hour_utc, ensemble, members FROM forecasts
            WHERE station_code = ? ORDER BY hour_utc, ensemble
            """,
            (station,),
        ).fetchall()
    finally:
        conn.close()
    return [
        ForecastHourOut(
            hour_utc=r["hour_utc"],
            ensemble=r["ensemble"],  # type: ignore[arg-type]
            members=json.loads(r["members"]),
        )
        for r in rows
    ]


# ---------------- observation batches ----------------

@app.post(
    "/stations/{station_code}/observations/batches",
    response_model=BatchAcceptedOut | BatchRejectOut,
)
def submit_observation_batch(
    station_code: str, payload: ObservationBatchIn
) -> BatchAcceptedOut | BatchRejectOut:
    """整批改报：倒置区间或重复小时则整批退回，不改动任何已生效数据。"""
    station = _station_or_404(station_code)
    details: list[str] = []

    seen: set[str] = set()
    duplicates: list[str] = []
    inverted: list[str] = []
    for item in payload.observations:
        text = item.hour_text
        if text in seen:
            duplicates.append(text)
        seen.add(text)
        if item.lower > item.upper:
            inverted.append(text)

    if duplicates:
        details.append(f"重复小时: {sorted(set(duplicates))}")
    if inverted:
        details.append(f"倒置区间（lower > upper）: {sorted(inverted)}")
    if details:
        # 整批退回：事务尚未开始，原表保持不变。
        return BatchRejectOut(status="rejected", reason="INVALID_BATCH", details=details)

    with db.transaction() as conn:
        batch_id = db.create_batch(conn, station, payload.note)
        for item in payload.observations:
            db.insert_observation(
                conn, batch_id, station, item.hour_text, item.lower, item.upper
            )

    return BatchAcceptedOut(
        status="accepted",
        batch_id=batch_id,
        station_code=station,
        hour_count=len(payload.observations),
        note=payload.note,
    )


@app.get(
    "/stations/{station_code}/observations/batches",
    response_model=list[BatchOut],
)
def list_batches(station_code: str) -> list[BatchOut]:
    station = _station_or_404(station_code)
    conn = db.get_connection()
    try:
        rows = db.fetch_batch_list(conn, station)
    finally:
        conn.close()
    return [BatchOut(**row) for row in rows]


@app.get(
    "/stations/{station_code}/observations",
    response_model=list[ObservationOut],
)
def list_effective_observations(station_code: str) -> list[ObservationOut]:
    station = _station_or_404(station_code)
    conn = db.get_connection()
    try:
        current = db.fetch_effective_observations(conn, station)
    finally:
        conn.close()
    return [
        ObservationOut(hour_utc=hour, lower=lo, upper=hi)
        for hour, (lo, hi) in sorted(current.items())
    ]


# ---------------- verification ----------------

def _covers(inner_lo: float, inner_hi: float, outer_lo: float, outer_hi: float) -> bool:
    """Whether closed interval [inner_lo, inner_hi] is covered by the draft."""
    lower_ok = inner_lo >= outer_lo or math.isclose(
        inner_lo, outer_lo, abs_tol=ABS_TOL, rel_tol=REL_TOL
    )
    upper_ok = inner_hi <= outer_hi or math.isclose(
        inner_hi, outer_hi, abs_tol=ABS_TOL, rel_tol=REL_TOL
    )
    return lower_ok and upper_ok


@app.post(
    "/stations/{station_code}/verifications",
    response_model=VerificationApproved | VerificationRejected | VerificationDeferred,
)
def verify(
    station_code: str, payload: VerificationRequest
) -> VerificationApproved | VerificationRejected | VerificationDeferred:
    station = _station_or_404(station_code)

    conn = db.get_connection()
    try:
        if payload.hours:
            hours = sorted({dt.strftime("%Y-%m-%dT%H:00:00Z") for dt in payload.hours})
        else:
            hours = db.fetch_station_forecast_hours(conn, station)

        if not hours:
            raise HTTPException(
                status_code=422,
                detail="该站没有可核验的预报小时（请先写入 A/B 两套集合预报）",
            )

        forecasts = db.fetch_forecasts(conn, station, hours)
        effective = db.fetch_effective_observations(conn, station)
        batch_id = db.latest_batch_id(conn, station)
    finally:
        conn.close()

    # Both ensembles and one effective observation must exist for every hour.
    missing: list[str] = []
    for hour in hours:
        per_ensemble = forecasts.get(hour, {})
        problems = []
        if "A" not in per_ensemble:
            problems.append("缺 A 套预报")
        if "B" not in per_ensemble:
            problems.append("缺 B 套预报")
        if hour not in effective:
            problems.append("缺实测")
        if problems:
            missing.append(f"{hour}（{'、'.join(problems)}）")

    if missing:
        return VerificationDeferred(
            status="missing_observations",
            station_code=station,
            missing_hours=missing,
            effective_batch_id=batch_id,
        )

    # One verification run only ever reads the same effective batch snapshot.
    reachable = [
        crps_mod.reachable_hour(
            hour,
            effective[hour][0],
            effective[hour][1],
            forecasts[hour]["A"],
            forecasts[hour]["B"],
        )
        for hour in hours
    ]
    n = len(reachable)
    d_min = sum(r.min_diff for r in reachable) / n
    d_max = sum(r.max_diff for r in reachable) / n

    draft_lo, draft_hi = payload.draft_lower, payload.draft_upper
    if _covers(d_min, d_max, draft_lo, draft_hi):
        return VerificationApproved(
            status="approved",
            station_code=station,
            hour_count=n,
            draft_interval=[draft_lo, draft_hi],
            reachable_interval=[d_min, d_max],
        )

    # Build counterexamples: hourly flow picks whose average diff escapes the
    # draft. Each side below is a full, internally consistent assignment.
    counterexamples: list[HourCounterexample] = []
    average_diff: float
    low_escapes = not (d_min >= draft_lo or math.isclose(
        d_min, draft_lo, abs_tol=ABS_TOL, rel_tol=REL_TOL
    ))
    if low_escapes:
        average_diff = d_min
        for r in reachable:
            counterexamples.append(
                HourCounterexample(
                    hour_utc=r.hour_utc,
                    observed_value=r.y_at_min,
                    observation_interval=[r.lower, r.upper],
                    crps_a=r.crps_a_at_min,
                    crps_b=r.crps_b_at_min,
                    diff=r.min_diff,
                )
            )
    else:
        average_diff = d_max
        for r in reachable:
            counterexamples.append(
                HourCounterexample(
                    hour_utc=r.hour_utc,
                    observed_value=r.y_at_max,
                    observation_interval=[r.lower, r.upper],
                    crps_a=r.crps_a_at_max,
                    crps_b=r.crps_b_at_max,
                    diff=r.max_diff,
                )
            )

    return VerificationRejected(
        status="counterexample",
        station_code=station,
        hour_count=n,
        draft_interval=[draft_lo, draft_hi],
        reachable_interval=[d_min, d_max],
        counterexamples=counterexamples,
        average_diff=average_diff,
    )
