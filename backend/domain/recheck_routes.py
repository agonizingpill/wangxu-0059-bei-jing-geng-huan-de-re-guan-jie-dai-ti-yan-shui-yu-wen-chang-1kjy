"""Expose standard-meter recheck assignment and late result filing."""
from datetime import date

from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.assets import today
from domain.rechecks import (
    LateRecheckResult, RecheckRequest, RecheckResult, allocate, rank_candidates,
    record_late, record_result, resolve_standard, shift_orders,
)

router = APIRouter(tags=["Probe rechecks"])


@router.get("/rechecks/{shift_date}")
def roster(shift_date: date, _actor=Depends(allow())):
    with transaction() as conn:
        return {"shift_date": shift_date, "orders": shift_orders(conn, shift_date)}


@router.post("/rechecks/candidates")
def candidates(body: RecheckRequest, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        moment = body.shift_date or today(conn)
        orders = shift_orders(conn, moment)
        standard = resolve_standard(conn, body.standard_serial, moment, orders)
        return {"shift_date": moment, "standard_serial": standard["serial"],
                "candidates": rank_candidates(conn, moment, standard["serial"], orders)}


@router.post("/rechecks", status_code=201)
def request_recheck(body: RecheckRequest, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return allocate(conn, body, actor["username"])


@router.post("/rechecks/{order_id}/result")
def result(order_id: int, body: RecheckResult, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return record_result(conn, order_id, body, actor["username"], is_admin=actor["role"] == "admin")


@router.post("/rechecks/late", status_code=201)
def late(body: LateRecheckResult, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return record_late(conn, body, actor["username"])
