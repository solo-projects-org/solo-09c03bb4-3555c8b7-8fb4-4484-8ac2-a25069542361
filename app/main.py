"""FastAPI verification service for ensemble CRPS score-difference ranges."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import crps as crps_mod
from . import database as db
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
    VerificationOutOfRange,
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

@app.post(
    "/stations/{station_code}/verifications",
    response_model=VerificationApproved
    | VerificationRejected
    | VerificationDeferred
    | VerificationOutOfRange,
)
def verify(
    station_code: str, payload: VerificationRequest
) -> VerificationApproved | VerificationRejected | VerificationDeferred | VerificationOutOfRange:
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
    # All bounds are computed in exact rational arithmetic and are invariant
    # to member ordering; aggregation is a plain mean of the independent
    # hourly extrema.
    analyses = [
        crps_mod.analyze_hour(
            hour,
            effective[hour][0],
            effective[hour][1],
            forecasts[hour]["A"],
            forecasts[hour]["B"],
        )
        for hour in hours
    ]
    n = len(analyses)
    d_min = crps_mod.average_exact([a.min_ext.diff for a in analyses])
    d_max = crps_mod.average_exact([a.max_ext.diff for a in analyses])
    draft_lo_d = crps_mod.to_exact(payload.draft_lower)
    draft_hi_d = crps_mod.to_exact(payload.draft_upper)

    covered, low_escapes, high_escapes = crps_mod.coverage_verdict(
        d_min, d_max, draft_lo_d, draft_hi_d
    )

    def _finite_json(value: object) -> float | None:
        """Exact rational -> finite JSON float64, or None when the field cannot hold it."""
        return crps_mod.json_float(value)  # type: ignore[arg-type]

    def _out_of_range_hours(ext_values: list[tuple[str, object]]) -> list[str]:
        return [h for h, v in ext_values if _finite_json(v) is None]

    d_min_out = _finite_json(d_min)
    d_max_out = _finite_json(d_max)

    def _bound_overflow_hours() -> list[str]:
        """Hours whose own min/max diff cannot be held by a JSON float."""
        return sorted({
            a.hour_utc
            for a in analyses
            if _finite_json(a.min_ext.diff) is None
            or _finite_json(a.max_ext.diff) is None
        })

    if covered:
        if d_min_out is None or d_max_out is None:
            return VerificationOutOfRange(
                status="value_out_of_range",
                station_code=station,
                hour_count=n,
                affected_hours=_bound_overflow_hours() or list(hours),
                reason=(
                    "可达平均区间的回包数值超出 JSON 数字字段可表示范围"
                    "（float64），按规则暂缓核准；请核对涉及时次的流量量级。"
                ),
                effective_batch_id=batch_id,
            )

        return VerificationApproved(
            status="approved",
            station_code=station,
            hour_count=n,
            draft_interval=[payload.draft_lower, payload.draft_upper],
            reachable_interval=[d_min_out, d_max_out],  # type: ignore[list-item]
        )

    # Not covered: emit a full internally consistent assignment on one
    # escaping side. The lower side wins when both sides escape; the verdict
    # flags are produced by the same tolerance predicate as the cover test,
    # so the reported average is guaranteed to escape the draft beyond tol.
    assert low_escapes or high_escapes
    use_min_side = low_escapes
    side_aggregate = d_min if use_min_side else d_max
    side = [(a, a.min_ext if use_min_side else a.max_ext) for a in analyses]

    # Every counterexample reply carries reachable_interval (both aggregates)
    # plus one crps_a/crps_b/diff triple per hour, so all of those values must
    # be finite JSON floats before we can produce the verdict.
    affected: list[str] = []
    if d_min_out is None or d_max_out is None:
        affected.extend(_bound_overflow_hours())
    if _finite_json(side_aggregate) is None:
        affected.extend(a.hour_utc for a, _ in side)
    for a, ext in side:
        if any(_finite_json(v) is None for v in (ext.crps_a, ext.crps_b, ext.diff)):
            affected.append(a.hour_utc)

    if affected:
        return VerificationOutOfRange(
            status="value_out_of_range",
            station_code=station,
            hour_count=n,
            affected_hours=sorted(set(affected)),
            reason=(
                "反例回包必须提供的 CRPS、分差或可达区间数值超出 JSON 数字字段"
                "可表示范围（float64）；按规则指出涉及时次并暂缓核准，未输出评分结论。"
            ),
            effective_batch_id=batch_id,
        )

    counterexamples: list[HourCounterexample] = []
    for a, ext in side:
        crps_a_out = _finite_json(ext.crps_a)
        crps_b_out = _finite_json(ext.crps_b)
        diff_out = _finite_json(ext.diff)
        assert crps_a_out is not None and crps_b_out is not None and diff_out is not None
        counterexamples.append(
            HourCounterexample(
                hour_utc=a.hour_utc,
                observed_value=ext.y,
                observation_interval=[a.lower, a.upper],
                crps_a=crps_a_out,
                crps_b=crps_b_out,
                diff=diff_out,
            )
        )

    average_diff = _finite_json(side_aggregate)
    assert average_diff is not None and d_min_out is not None and d_max_out is not None

    return VerificationRejected(
        status="counterexample",
        station_code=station,
        hour_count=n,
        draft_interval=[payload.draft_lower, payload.draft_upper],
        reachable_interval=[d_min_out, d_max_out],
        counterexamples=counterexamples,
        average_diff=average_diff,
    )
