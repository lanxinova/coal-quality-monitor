# 煤质化验与批次追溯 · AI 交接

仓库 `lanxinova/coal-quality-monitor`，默认分支 `main`，本指南核对的源码提交 `e814f6b8e6e4c9bc2a219220281b9d4df2102896`。

## 接手顺序

读取 [AGENTS.md](AGENTS.md)、[README.md](README.md) 和主仓 [AI 导入指南](https://github.com/lanxinova/smart-power-plant/blob/main/AI-IMPORT.md)。开发前对照中央任务台账、目标分支和 Git 状态。复现时按需检出本页固定提交。

## 业务链路

批次 → 采样、制样、交接样品链（记录当时设备检定状态快照）→ 化验输入校验与样品绑定 → 评价与告警 → 按允许的口径对外提供化验来源。

## 源码入口

- [backend/app/api/batches.py](backend/app/api/batches.py)
- [backend/app/api/samples.py](backend/app/api/samples.py)
- [backend/app/services/sample_custody.py](backend/app/services/sample_custody.py)
- [backend/app/api/tests.py](backend/app/api/tests.py)
- [backend/app/services/measurements.py](backend/app/services/measurements.py)
- [backend/app/services/quality_engine.py](backend/app/services/quality_engine.py)
- [frontend/src/pages/BatchDetail.tsx](frontend/src/pages/BatchDetail.tsx)

## 改动时优先核查

- 热值单位和分析基准是不同概念，保存声明口径。检查非有限值、缺测、运输来源证据和重复评价。
- 采制样交接严格按 `SAMPLING → PREPARATION → HANDOVER` 顺序推进，上游设备服务离线或未配时检定状态保持 `UNKNOWN`，历史批次无样品链返回空数组。
- 对外交付改动查本仓能效契约、煤场配煤读取消费方和原始批次校验。

## 局部回归

按仓内 README 和 [CI 配置](.github/workflows/quality.yml) 安装依赖。建议先在新终端复跑任务相关用例，再按 CI 扩大验证范围。

```bash
cd backend
python -m pytest -q tests/test_sample_custody.py tests/test_lab_finite_values.py tests/test_measurement_contract.py tests/test_quality_transport_api.py
```

界面改动在 `frontend/` 运行 `npm ci && npm run build`。交接时保存实际 SHA、复跑结果与未覆盖边界。演示和验证使用虚构数据。
