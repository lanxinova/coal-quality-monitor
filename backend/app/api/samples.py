"""煤炭采样、制样、交接样品链与化验绑定 API（PP-132）。"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_current_user, get_db, require_operator
from app.models.sample import CoalSample, SampleStage
from app.models.user import User
from app.services.sample_custody import (
    BindTestInput,
    SampleCreateInput,
    SampleEventInput,
    append_stage_event,
    bind_sample_to_test,
    create_sample_with_sampling_event,
    serialize_sample,
)
from app.utils.helpers import api_response

router = APIRouter(prefix="/api/samples", tags=["采制样交接链"])


@router.get("")
def list_samples(
    batch_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    q = db.query(CoalSample).options(joinedload(CoalSample.events))
    if batch_id is not None:
        q = q.filter(CoalSample.batch_id == batch_id)
    rows = q.order_by(CoalSample.id).all()
    items = [serialize_sample(r) for r in rows]
    return api_response(data={"items": items, "total": len(items)})


@router.get("/{sample_id}")
def get_sample(
    sample_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    row = (
        db.query(CoalSample)
        .options(joinedload(CoalSample.events))
        .filter(CoalSample.id == sample_id)
        .first()
    )
    if row is None:
        raise HTTPException(404, "样品不存在")
    return api_response(data=serialize_sample(row))


@router.post("")
def post_sample(
    body: SampleCreateInput,
    db: Session = Depends(get_db),
    current: User = Depends(require_operator),
):
    data, replayed = create_sample_with_sampling_event(db, body, current.username)
    return api_response(data={**data, "replayed": replayed}, message="采样记录已保存")


@router.post("/{sample_id}/preparation")
def post_preparation(
    sample_id: int,
    body: SampleEventInput,
    db: Session = Depends(get_db),
    current: User = Depends(require_operator),
):
    data, replayed = append_stage_event(db, sample_id, SampleStage.PREPARATION, body, current.username)
    return api_response(data={**data, "replayed": replayed}, message="制样记录已保存")


@router.post("/{sample_id}/handover")
def post_handover(
    sample_id: int,
    body: SampleEventInput,
    db: Session = Depends(get_db),
    current: User = Depends(require_operator),
):
    data, replayed = append_stage_event(db, sample_id, SampleStage.HANDOVER, body, current.username)
    return api_response(data={**data, "replayed": replayed}, message="样品交接记录已保存")


@router.post("/{sample_id}/bind-test")
def post_bind_test(
    sample_id: int,
    body: BindTestInput,
    db: Session = Depends(get_db),
    current: User = Depends(require_operator),
):
    data, replayed = bind_sample_to_test(db, sample_id, body, current.username)
    return api_response(data={**data, "replayed": replayed}, message="样品与化验记录已关联")
