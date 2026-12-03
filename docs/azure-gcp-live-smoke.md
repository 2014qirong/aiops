# Azure / GCP Live 只读冒烟

本机或 Cursor Cloud Agent 环境在配置密钥后，可用下列命令验证 **只读** live 路径。  
**不要**把密钥写进仓库、PR、聊天或本文件；仅使用环境变量 / Dashboard Secrets。

## 需要的环境变量（名称清单）

### Azure

| 变量 | 必需 | 说明 |
|------|------|------|
| `AZURE_TENANT_ID` | 服务主体时是 | 租户 ID |
| `AZURE_CLIENT_ID` | 服务主体时是 | 应用（客户端）ID |
| `AZURE_CLIENT_SECRET` | 服务主体时是* | 客户端密钥（*或用证书） |
| `AZURE_CLIENT_CERTIFICATE_PATH` | 可选 | 证书路径，可替代 secret |
| `AZURE_SUBSCRIPTION_ID` | **live 必需** | 订阅 ID |
| `AIOPS_AZURE_MODE` | 建议 | `live` 或 `stub` |

### GCP

| 变量 | 必需 | 说明 |
|------|------|------|
| `GOOGLE_APPLICATION_CREDENTIALS` | 常用 | 服务账号 JSON 文件路径 |
| `GCP_PROJECT` | **live 必需** | 项目 ID（也认 `GCLOUD_PROJECT` / `GOOGLE_CLOUD_PROJECT`） |
| `AIOPS_GCP_MODE` | 建议 | `live` 或 `stub` |

在 Cursor Dashboard → Cloud Agents → Secrets 中添加同名密钥；本机则 `export` 到 shell。  
**切勿**在聊天里粘贴密钥值。

## 安装

```bash
pip install -e ".[azure,gcp]"
```

## Azure smoke（无密钥则跳过）

```bash
export AIOPS_AZURE_MODE=live
# AZURE_* 已由环境注入
python - <<'PY'
from aiops_agent.adapters.azure import AzureAdapter
from aiops_agent.adapters.base import ActionRisk, CloudAction

a = AzureAdapter()
print("available", a.available(), "mode", a.resolve_mode())
if a.resolve_mode() != "live":
    print("SKIP: azure not live (missing creds or SDK)")
else:
    r = a.execute(CloudAction(name="list_alerts", risk=ActionRisk.READ, params={"max_records": 5}))
    print("ok", r.ok, "stub", r.stub, "mode", (r.data or {}).get("mode"), "error", r.error)
    print("alert_count", len((r.data or {}).get("alerts") or []))
PY
```

## GCP smoke（无密钥则跳过）

```bash
export AIOPS_GCP_MODE=live
# GOOGLE_APPLICATION_CREDENTIALS / GCP_PROJECT 已由环境注入
python - <<'PY'
from aiops_agent.adapters.gcp import GCPAdapter
from aiops_agent.adapters.base import ActionRisk, CloudAction

a = GCPAdapter()
print("available", a.available(), "mode", a.resolve_mode())
if a.resolve_mode() != "live":
    print("SKIP: gcp not live (missing creds or SDK)")
else:
    r = a.execute(CloudAction(name="list_incidents", risk=ActionRisk.READ, params={"max_records": 5}))
    print("ok", r.ok, "stub", r.stub, "mode", (r.data or {}).get("mode"), "error", r.error)
    print("incident_count", len((r.data or {}).get("incidents") or []))
PY
```

## 判定

| 条件 | 期望 |
|------|------|
| 无凭证 / 未装 SDK / `AIOPS_*_MODE=stub` | `stub=True`，`mode=stub`，**不**假装 live 成功 |
| 有凭证 + SDK + `live` | `stub=False`，`mode=live`，数据来自云 API；失败时 `ok=False` 并带错误 |
| 写动作（`restart_vm` / `resize_mig` 等） | 始终 stub，不调写 API |
