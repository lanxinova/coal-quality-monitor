"""煤炭采样、制样、交接样品链与检定状态快照模型（PP-132）。"""
import enum
from datetime import datetime

from sqlalchemy import Column, DateTime, Enum, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from app.database import Base


class SampleStage(str, enum.Enum):
    SAMPLING = "SAMPLING"
    PREPARATION = "PREPARATION"
    HANDOVER = "HANDOVER"


class CoalSample(Base):
    __tablename__ = "coal_samples"

    id = Column(Integer, primary_key=True, index=True)
    sample_code = Column(String(60), unique=True, index=True, nullable=False, comment="样品唯一编码")
    batch_id = Column(Integer, ForeignKey("coal_batches.id"), nullable=False, index=True)
    current_stage = Column(Enum(SampleStage), nullable=False, default=SampleStage.SAMPLING)
    quality_test_id = Column(Integer, ForeignKey("quality_tests.id"), unique=True, nullable=True)
    bound_by = Column(String(50), nullable=True)
    bound_at = Column(DateTime, nullable=True)
    created_by = Column(String(50), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    events = relationship(
        "SampleCustodyEvent",
        back_populates="sample",
        cascade="all, delete-orphan",
        order_by="SampleCustodyEvent.id",
    )


class SampleCustodyEvent(Base):
    __tablename__ = "sample_custody_events"
    __table_args__ = (UniqueConstraint("sample_id", "stage", name="uq_sample_custody_stage"),)

    id = Column(Integer, primary_key=True, index=True)
    sample_id = Column(Integer, ForeignKey("coal_samples.id"), nullable=False, index=True)
    stage = Column(Enum(SampleStage), nullable=False)
    operator = Column(String(50), nullable=False)
    receiver = Column(String(50), nullable=True)
    seal_code = Column(String(80), nullable=True)
    equipment_code = Column(String(50), nullable=True)
    occurred_at_utc = Column(String(40), nullable=False, comment="规范化 UTC ISO 时间戳")
    calibration_status = Column(String(20), nullable=False, default="UNKNOWN")
    calibration_snapshot = Column(JSON, nullable=False)
    notes = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    sample = relationship("CoalSample", back_populates="events")
