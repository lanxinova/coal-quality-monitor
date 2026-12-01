"""采制样交接状态机、设备检定快照拉取与化验样品绑定服务（PP-132）。"""
from datetime import datetime, timezone
from typing import Annotated

import httpx
from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.models.batch import CoalBatch
from app.models.sample import CoalSample, SampleCustodyEvent, SampleStage
from app.models.test import QualityTest

CodeStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60, pattern=r"^[A-Za-z0-9_.:-]+$")]
NameStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
NoteStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]

STAGE_PREV = {
    SampleStage.SAMPLING: None,
    SampleStage.PREPARATION: SampleStage.SAMPLING,
    SampleStage.HANDOVER: SampleStage.PREPARATION,
}


class SampleEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    occurred_at: AwareDatetime
    equipment_code: CodeStr | None = None
    seal_code: CodeStr | None = None
    receiver: NameStr | None = None
    notes: NoteStr | None = None


class SampleCreateInput(SampleEventInput):
    batch_id: int
    sample_code: CodeStr


class BindTestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quality_test_id: int


def _utc_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def resolve_calibration_snapshot(equipment_code: str | None, occurred_at: datetime) -> tuple[str, dict]:
    read_at = datetime.now(timezone.utc).isoformat()
    if not equipment_code:
        return "UNKNOWN", {
            "source_repository": "lanxinova/equipment-inspection",
            "source_instance": settings.EQUIPMENT_SOURCE_INSTANCE or None,
            "equipment_code": None,
            "calibration_stage": "UNKNOWN",
            "resolution": "no_equipment_declared",
            "read_at": read_at,
        }

    base = (settings.EQUIPMENT_INSPECTION_URL or "").rstrip("/")
    token = (settings.EQUIPMENT_READ_TOKEN or "").strip()
    instance = (settings.EQUIPMENT_SOURCE_INSTANCE or "").strip()
    if not base or not token or not instance:
        return "UNKNOWN", {
            "source_repository": "lanxinova/equipment-inspection",
            "source_instance": instance or None,
            "equipment_code": equipment_code,
            "calibration_stage": "UNKNOWN",
            "resolution": "source_unconfigured",
            "read_at": read_at,
        }

    as_of = occurred_at.astimezone(timezone.utc).date().isoformat()
    try:
        with httpx.Client(timeout=3.0, headers={"Authorization": "Bearer " + token}) as client:
            resp = client.get(
                f"{base}/api/equipments/calibration-status",
                params={"as_of": as_of},
            )
            resp.raise_for_status()
            items = resp.json()["data"]["items"]
            if not isinstance(items, list):
                raise ValueError("items list expected")
    except Exception:  # noqa: BLE001 — 上游离线或异常时保持状态未知，不猜测合格
        return "UNKNOWN", {
            "source_repository": "lanxinova/equipment-inspection",
            "source_instance": instance,
            "equipment_code": equipment_code,
            "as_of": as_of,
            "calibration_stage": "UNKNOWN",
            "resolution": "peer_offline_or_invalid",
            "read_at": read_at,
        }

    matched = [row for row in items if isinstance(row, dict) and row.get("code") == equipment_code]
    if len(matched) != 1 or matched[0].get("stage") not in ("OK", "DUE_SOON", "OVERDUE"):
        return "UNKNOWN", {
            "source_repository": "lanxinova/equipment-inspection",
            "source_instance": instance,
            "equipment_code": equipment_code,
            "as_of": as_of,
            "calibration_stage": "UNKNOWN",
            "resolution": "equipment_without_calibration_plan",
            "read_at": read_at,
        }

    item = matched[0]
    stage = item["stage"]
    return stage, {
        "source_repository": "lanxinova/equipment-inspection",
        "source_instance": instance,
        "equipment_code": equipment_code,
        "equipment_id": item.get("equipment_id"),
        "kind": item.get("kind"),
        "cycle": item.get("cycle"),
        "due_on": item.get("due_on"),
        "as_of": as_of,
        "calibration_stage": stage,
        "resolution": "verified",
        "read_at": read_at,
    }


def serialize_sample(sample: CoalSample) -> dict:
    return {
        "id": sample.id,
        "sample_code": sample.sample_code,
        "batch_id": sample.batch_id,
        "current_stage": sample.current_stage.value,
        "quality_test_id": sample.quality_test_id,
        "bound_by": sample.bound_by,
        "bound_at": sample.bound_at.isoformat() if sample.bound_at else None,
        "created_by": sample.created_by,
        "created_at": sample.created_at.isoformat() if sample.created_at else None,
        "events": [
            {
                "id": ev.id,
                "stage": ev.stage.value,
                "operator": ev.operator,
                "receiver": ev.receiver,
                "seal_code": ev.seal_code,
                "equipment_code": ev.equipment_code,
                "occurred_at": ev.occurred_at_utc,
                "calibration_status": ev.calibration_status,
                "calibration_snapshot": ev.calibration_snapshot,
                "notes": ev.notes,
            }
            for ev in sample.events
        ],
    }


def _same_event(ev: SampleCustodyEvent, actor: str, payload: SampleEventInput) -> bool:
    return (
        ev.operator == actor
        and ev.occurred_at_utc == _utc_iso(payload.occurred_at)
        and ev.equipment_code == payload.equipment_code
        and ev.seal_code == payload.seal_code
        and ev.receiver == payload.receiver
        and ev.notes == payload.notes
    )


def create_sample_with_sampling_event(db: Session, payload: SampleCreateInput, actor: str) -> tuple[dict, bool]:
    batch = db.query(CoalBatch).filter(CoalBatch.id == payload.batch_id).first()
    if batch is None:
        raise HTTPException(404, "批次不存在")

    existing = (
        db.query(CoalSample)
        .options(joinedload(CoalSample.events))
        .filter(CoalSample.sample_code == payload.sample_code)
        .first()
    )
    if existing is not None:
        first_ev = next((e for e in existing.events if e.stage == SampleStage.SAMPLING), None)
        if existing.batch_id == payload.batch_id and first_ev and _same_event(first_ev, actor, payload):
            return serialize_sample(existing), True
        raise HTTPException(409, "样品编码已存在且内容不一致")

    cal_status, cal_snap = resolve_calibration_snapshot(payload.equipment_code, payload.occurred_at)
    sample = CoalSample(
        sample_code=payload.sample_code,
        batch_id=payload.batch_id,
        current_stage=SampleStage.SAMPLING,
        created_by=actor,
    )
    db.add(sample)
    db.flush()
    event = SampleCustodyEvent(
        sample_id=sample.id,
        stage=SampleStage.SAMPLING,
        operator=actor,
        receiver=payload.receiver,
        seal_code=payload.seal_code,
        equipment_code=payload.equipment_code,
        occurred_at_utc=_utc_iso(payload.occurred_at),
        calibration_status=cal_status,
        calibration_snapshot=cal_snap,
        notes=payload.notes,
    )
    db.add(event)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "样品编码或采样记录冲突") from exc
    db.refresh(sample)
    return serialize_sample(sample), False


def append_stage_event(
    db: Session,
    sample_id: int,
    stage: SampleStage,
    payload: SampleEventInput,
    actor: str,
) -> tuple[dict, bool]:
    if stage == SampleStage.HANDOVER and not payload.receiver:
        raise HTTPException(422, "样品交接阶段必须填写接样人 receiver")

    sample = (
        db.query(CoalSample)
        .options(joinedload(CoalSample.events))
        .filter(CoalSample.id == sample_id)
        .first()
    )
    if sample is None:
        raise HTTPException(404, "样品不存在")

    by_stage = {ev.stage: ev for ev in sample.events}
    if stage in by_stage:
        if _same_event(by_stage[stage], actor, payload):
            return serialize_sample(sample), True
        raise HTTPException(409, "该阶段事件已存在且内容冲突，禁止重复覆盖")

    required_prev = STAGE_PREV[stage]
    if required_prev is not None and required_prev not in by_stage:
        raise HTTPException(409, f"必须先完成前置阶段 {required_prev.value}")

    if required_prev is not None:
        prev_time = datetime.fromisoformat(by_stage[required_prev].occurred_at_utc)
        if payload.occurred_at.astimezone(timezone.utc) < prev_time:
            raise HTTPException(409, "后置环节时间不能早于前置环节时间")

    cal_status, cal_snap = resolve_calibration_snapshot(payload.equipment_code, payload.occurred_at)
    ev = SampleCustodyEvent(
        sample_id=sample.id,
        stage=stage,
        operator=actor,
        receiver=payload.receiver,
        seal_code=payload.seal_code,
        equipment_code=payload.equipment_code,
        occurred_at_utc=_utc_iso(payload.occurred_at),
        calibration_status=cal_status,
        calibration_snapshot=cal_snap,
        notes=payload.notes,
    )
    db.add(ev)
    sample.current_stage = stage
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "阶段事件并发冲突") from exc
    db.refresh(sample)
    return serialize_sample(sample), False


def bind_sample_to_test(db: Session, sample_id: int, payload: BindTestInput, actor: str) -> tuple[dict, bool]:
    sample = (
        db.query(CoalSample)
        .options(joinedload(CoalSample.events))
        .filter(CoalSample.id == sample_id)
        .first()
    )
    if sample is None:
        raise HTTPException(404, "样品不存在")
    if sample.current_stage != SampleStage.HANDOVER:
        raise HTTPException(409, "样品完成交接（HANDOVER）后方可绑定化验记录")

    if sample.quality_test_id is not None:
        if sample.quality_test_id == payload.quality_test_id:
            return serialize_sample(sample), True
        raise HTTPException(409, "样品已绑定其他化验记录")

    test_row = db.query(QualityTest).filter(QualityTest.id == payload.quality_test_id).first()
    if test_row is None:
        raise HTTPException(404, "化验记录不存在")
    if test_row.batch_id != sample.batch_id:
        raise HTTPException(409, "化验记录所属批次与样品批次不一致")

    already_bound = (
        db.query(CoalSample)
        .filter(CoalSample.quality_test_id == payload.quality_test_id)
        .first()
    )
    if already_bound is not None:
        raise HTTPException(409, "该化验记录已被其他样品绑定")

    sample.quality_test_id = payload.quality_test_id
    sample.bound_by = actor
    sample.bound_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    db.refresh(sample)
    return serialize_sample(sample), False
