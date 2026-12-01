"""煤炭采制样交接事件链、设备检定快照与化验绑定回归测试（PP-132）。"""
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import batches, samples, tests as lab_tests
from app.api.deps import get_db
from app.config import settings
from tests.test_lab_finite_values import NORMAL, api, data  # noqa: F401


def _sample_client(api):
    app = FastAPI()
    for router in (lab_tests.router, batches.router, samples.router):
        app.include_router(router)

    def isolated_db():
        with api.factory() as db:
            yield db

    app.dependency_overrides[get_db] = isolated_db
    return TestClient(app, headers=dict(api.client.headers), raise_server_exceptions=False)


def test_historical_batch_without_sample_chain_remains_compatible(api):
    client = _sample_client(api)
    detail = data(client.get(f"/api/batches/{api.batch_id}"))
    assert detail["sample_chains"] == []
    listing = data(client.get("/api/samples", params={"batch_id": api.batch_id}))
    assert listing == {"items": [], "total": 0}


def test_sample_custody_calibration_snapshot_offline_unknown_replay_and_role_guard(api, monkeypatch):
    client = _sample_client(api)

    # 1) 只读角色越权写入被 403 拒绝
    assert client.post(
        "/api/samples",
        headers=api.viewer_headers,
        json={
            "batch_id": api.batch_id,
            "sample_code": "SMP-20261201-01",
            "occurred_at": "2026-12-01T08:00:00+08:00",
        },
    ).status_code == 403

    # 2) 未配置上游设备服务时，设备检定状态保持 UNKNOWN（绝不默认合格）
    created = data(
        client.post(
            "/api/samples",
            json={
                "batch_id": api.batch_id,
                "sample_code": "SMP-20261201-01",
                "occurred_at": "2026-12-01T08:00:00+08:00",
                "equipment_code": "EQ-CH-0001",
                "seal_code": "SEAL-A1",
                "notes": "模拟皮带中部机械采样",
            },
        )
    )
    sid = created["id"]
    assert created["replayed"] is False
    assert created["current_stage"] == "SAMPLING"
    assert created["events"][0]["calibration_status"] == "UNKNOWN"
    assert created["events"][0]["calibration_snapshot"]["resolution"] == "source_unconfigured"

    # 相同采样请求幂等重放；同编码异内容返回 409
    replay_create = data(
        client.post(
            "/api/samples",
            json={
                "batch_id": api.batch_id,
                "sample_code": "SMP-20261201-01",
                "occurred_at": "2026-12-01T00:00:00+00:00",
                "equipment_code": "EQ-CH-0001",
                "seal_code": "SEAL-A1",
                "notes": "模拟皮带中部机械采样",
            },
        )
    )
    assert replay_create["replayed"] is True
    assert client.post(
        "/api/samples",
        json={
            "batch_id": api.batch_id,
            "sample_code": "SMP-20261201-01",
            "occurred_at": "2026-12-01T09:00:00+08:00",
        },
    ).status_code == 409

    # 跳过制样直接交接 -> 409；完成交接前提前绑定化验 -> 409
    assert client.post(
        f"/api/samples/{sid}/handover",
        json={"occurred_at": "2026-12-01T10:00:00+08:00", "receiver": "lab_user"},
    ).status_code == 409
    factory_test = data(client.post("/api/tests", json={"batch_id": api.batch_id, "test_type": "FACTORY", **NORMAL}))
    assert client.post(f"/api/samples/{sid}/bind-test", json={"quality_test_id": factory_test["id"]}).status_code == 409

    # 3) 配置设备点检系统并模拟返回 DUE_SOON 检定状态快照
    monkeypatch.setattr(settings, "EQUIPMENT_INSPECTION_URL", "https://equip.example")
    monkeypatch.setattr(settings, "EQUIPMENT_READ_TOKEN", "equip-read-token")
    monkeypatch.setattr(settings, "EQUIPMENT_SOURCE_INSTANCE", "equip-sim-01")

    peer_state = {"online": True}
    orig_get = httpx.Client.get

    def fake_get(http_client, url, params=None, **kwargs):
        if not str(url).startswith("https://equip.example"):
            return orig_get(http_client, url, params=params, **kwargs)
        if not peer_state["online"]:
            raise httpx.ConnectError("simulated peer offline")
        assert http_client.headers.get("Authorization") == "Bearer equip-read-token"
        assert params == {"as_of": "2026-12-01"}
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "data": {
                    "items": [
                        {
                            "equipment_id": 7,
                            "code": "EQ-CH-0002",
                            "kind": "CALIBRATION",
                            "cycle": 2,
                            "due_on": "2026-12-05",
                            "stage": "DUE_SOON",
                        }
                    ],
                    "total": 1,
                }
            },
        )

    monkeypatch.setattr(httpx.Client, "get", fake_get)

    # 制样时间早于采样时间 -> 409
    assert client.post(
        f"/api/samples/{sid}/preparation",
        json={"occurred_at": "2026-12-01T07:30:00+08:00", "equipment_code": "EQ-CH-0002"},
    ).status_code == 409

    prepared = data(
        client.post(
            f"/api/samples/{sid}/preparation",
            json={
                "occurred_at": "2026-12-01T09:15:00+08:00",
                "equipment_code": "EQ-CH-0002",
                "seal_code": "SEAL-PREP-1",
                "notes": "模拟联合制样缩分",
            },
        )
    )
    assert prepared["current_stage"] == "PREPARATION"
    prep_ev = prepared["events"][1]
    assert prep_ev["calibration_status"] == "DUE_SOON"
    assert prep_ev["calibration_snapshot"]["source_instance"] == "equip-sim-01"
    assert prep_ev["calibration_snapshot"]["cycle"] == 2

    # 4) 上游离线时交接仍可记录且设备检定状态标记为 UNKNOWN；此前已存快照保持不变
    peer_state["online"] = False
    handed = data(
        client.post(
            f"/api/samples/{sid}/handover",
            json={
                "occurred_at": "2026-12-01T10:00:00+08:00",
                "equipment_code": "EQ-CH-0002",
                "receiver": "analyst_li",
                "seal_code": "SEAL-HAND-1",
                "notes": "模拟化验室双人签收",
            },
        )
    )
    assert handed["current_stage"] == "HANDOVER"
    assert handed["events"][2]["calibration_status"] == "UNKNOWN"
    assert handed["events"][2]["calibration_snapshot"]["resolution"] == "peer_offline_or_invalid"
    assert handed["events"][1]["calibration_status"] == "DUE_SOON"

    # 重复交接：相同内容幂等返回 replayed=True；篡改接样人返回 409
    dup_ok = data(
        client.post(
            f"/api/samples/{sid}/handover",
            json={
                "occurred_at": "2026-12-01T02:00:00+00:00",
                "equipment_code": "EQ-CH-0002",
                "receiver": "analyst_li",
                "seal_code": "SEAL-HAND-1",
                "notes": "模拟化验室双人签收",
            },
        )
    )
    assert dup_ok["replayed"] is True
    assert client.post(
        f"/api/samples/{sid}/handover",
        json={
            "occurred_at": "2026-12-01T10:00:00+08:00",
            "equipment_code": "EQ-CH-0002",
            "receiver": "tampered_receiver",
            "seal_code": "SEAL-HAND-1",
            "notes": "模拟化验室双人签收",
        },
    ).status_code == 409

    # 5) 绑定入厂化验记录，跨批次绑定拒绝，绑定后可在批次详情完整追溯
    other_test = data(client.post("/api/tests", json={"batch_id": api.batch_id + 1, "test_type": "FACTORY", **NORMAL}))
    assert client.post(f"/api/samples/{sid}/bind-test", json={"quality_test_id": other_test["id"]}).status_code == 409

    bound = data(client.post(f"/api/samples/{sid}/bind-test", json={"quality_test_id": factory_test["id"]}))
    assert bound["quality_test_id"] == factory_test["id"]
    assert data(client.post(f"/api/samples/{sid}/bind-test", json={"quality_test_id": factory_test["id"]}))["replayed"] is True

    batch_detail = data(client.get(f"/api/batches/{api.batch_id}"))
    assert len(batch_detail["sample_chains"]) == 1
    assert batch_detail["sample_chains"][0]["quality_test_id"] == factory_test["id"]
