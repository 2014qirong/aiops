# noops_cloud — 多云 AIOps Agent

> **生产可用 · 可回滚 · 数据驱动 · 可团队扩展**
>
> 用 LangGraph 闭环把告警噪声压下去、把 MTTR 压下去，同时让高危写操作始终可审批、可观测、可评测。

面向多云与 K8s 运维场景的 **AIOps Agent**：自然语言进、护栏过滤、Planner 选工具、风险门分流、Executor 执行 / HITL 审批、Observer 反思重试，最终输出 **结论 + 证据链**。

| 痛点 | 本项目怎么应对 |
|------|----------------|
| 告警噪声爆炸（万级告警难定位） | 读路径自动聚合与证据链，把「噪声」收敛成可行动结论 |
| 误报 / 误操作成本高 | 输入脱敏 + 注入检测；高危写强制 HITL；Shadow Mode 只提议不落写 |
| 多云碎片化 | AWS / Azure / GCP / K8s / 腾讯云 统一 `CloudAdapter`，核心零硬编码 |
| 「能跑 Demo」≠ 能上生产 | Golden Set 评测、Shadow 对照、超时/降级、Token 预算、链路追踪 |

---

## 目录

- [为什么做这个项目](#为什么做这个项目)
- [架构总览](#架构总览)
- [LangGraph 闭环](#langgraph-闭环)
- [仓库与模块结构](#仓库与模块结构)
- [安全叙事](#安全叙事)
- [快速开始](#快速开始)
- [多云适配器](#多云适配器)
- [Golden Set 评测](#golden-set-评测)
- [Shadow Mode](#shadow-mode)
- [生产脚手架](#生产脚手架)
- [测试](#测试)
- [库用法](#库用法)
- [English overview](#english-overview)

---

## 为什么做这个项目

多云运维的真实战场不是「再写一个 ChatOps 脚本」，而是：

1. **噪声 ↓** — 从「一万条告警」收敛到「一个可行动故障 + 证据样例」
2. **MTTR ↓** — 读路径自动执行、写路径人工门禁，缩短定位与处置环路
3. **安全默认** — 高危写不自动落盘；Shadow Mode 可先对照 SOP 再上线
4. **数据驱动** — Golden Set + Shadow 对照给出可回归的质量指标，而不是口嗨

支柱一句话：**生产可用、可回滚、数据驱动、可团队扩展** — 不追求「全栈炫技」。

---

## 架构总览

项目蓝图（岗位画像 · LangGraph 执行引擎 · 生产加固 / STAR 包装）：

![Production-Ready AIOps Agent 架构图](docs/assets/aiops-architecture.png)

图中三层分别对应本仓库的实现：

| 图中分层 | 代码落点 |
|----------|----------|
| 输入护栏 / 输出护栏 | `guardrails/` |
| Planner → 风险判定 → Executor / HITL → Observer | `graph/` + `risk/` |
| 多云 Tool | `adapters/`（AWS / Azure / GCP / K8s / 腾讯云） |
| Eval / Shadow / 超时降级 / Token / Tracing | `production/` |

---

## LangGraph 闭环

实现与图一致的闭环（含 Shadow 提议节点与 Observer 重试）：

```mermaid
flowchart TD
  START([START]) --> IG[input_guard<br/>脱敏 · 注入检测]
  IG -->|blocked| OUT[output<br/>结论 + 证据链]
  IG -->|ok| PL[planner<br/>选 provider / action]
  PL --> RG[risk_gate<br/>读/低危 · 高危写 · 拒绝]
  RG -->|execute| EX[executor]
  RG -->|hitl| HITL[HITL 人工审批]
  RG -->|shadow_mode 写| SP[shadow_propose<br/>只提议不执行]
  RG -->|reject / fallback| FB[fallback<br/>is_fallback]
  HITL -->|approve| EX
  HITL -->|deny| FB
  EX --> OBS[observer<br/>观测 / 反思]
  SP --> OBS
  FB --> OBS
  OBS -->|retry + error_context| IG
  OBS -->|ok / 耗尽重试| OUT
  OUT --> END([END])
```

| 阶段 | 行为 |
|------|------|
| **Input guardrails** | 密钥 / PII 脱敏 + Prompt Injection 检测；拦截则直出 |
| **Planner** | 跨云动作选择（AWS / Azure / GCP / K8s / 腾讯云），不绑死单一厂商 |
| **Risk gate** | 读/低危 → Executor；高危写 → HITL（Shadow 下走 `shadow_propose`）；拒绝 → `is_fallback` |
| **HITL** | 回调批准 / 拒绝变更动作（默认拒绝） |
| **Shadow propose** | 记录提案与证据，**不执行**高危写 |
| **Observer** | 反思；失败时带 `error_context` 回 input 重试 |
| **Output** | 结论 + 证据链 + 轻度幻觉检查 |

副作用一律经 `CloudAdapter`；核心从不硬编码单一云。

---

## 仓库与模块结构

```mermaid
flowchart LR
  CLI[cli.py / aiops] --> Graph[graph/]
  Graph --> GR[guardrails/]
  Graph --> Risk[risk/]
  Graph --> Adapters[adapters/]
  Graph --> Prod[production/]
  Prod --> Eval[eval/ Golden Set]
  Prod --> Shadow[shadow/ Shadow Mode]
  Prod --> Ops[timeouts · token_budget · tracing]
```

```
src/aiops_agent/
├── adapters/           # 多云适配层（AWS / Azure / GCP / K8s / Tencent + registry）
│   ├── base.py         # CloudAdapter / CloudAction / ActionRisk
│   ├── registry.py     # 路由与 catalog；可 register 自定义适配器
│   ├── aws.py | azure.py | gcp.py | k8s.py | tencent.py
├── guardrails/         # 输入脱敏/注入；输出结论 + 证据链
├── risk/               # 风险门：白名单读 / 高危写 HITL / blocklist
├── graph/              # LangGraph：state、nodes、planner、compile
│   ├── graph.py        # build_graph / run_agent
│   ├── nodes.py        # input_guard → … → shadow_propose → output
│   ├── planner.py      # 规则 Planner（确定性，评测友好）
│   └── state.py
├── production/
│   ├── eval/           # Golden Set：cases / fixtures / runner / metrics / report
│   ├── shadow/         # Shadow Mode：cases / compare / runner / metrics / report
│   ├── timeouts.py     # 超时策略 + 模型切换 / SOP 降级
│   ├── token_budget.py # Token 预算 + 响应缓存
│   ├── tracing.py      # Tracer 协议（LangSmith 形态）
│   └── eval_stub.py    # 兼容旧入口
├── cli.py              # `aiops` 入口
└── __main__.py
tests/                  # graph / guardrails / risk / HITL / adapters / eval / shadow
docs/assets/            # 架构图等静态资源
```

**怎么拼在一起**

- **Adapters** — 所有读写副作用的唯一出口；无凭证时返回确定性 stub，便于离线跑通图与评测。
- **Guardrails** — 入口挡注入与脱敏，出口保证「结论可追溯」。
- **Risk + HITL** — 写路径默认人工；CLI `--hitl approve|deny` 可演示。
- **Eval** — 用固定 Golden Set 回归护栏 / 路由 / HITL / Observer。
- **Shadow** — 对照人工 SOP：写只提议；读仍可执行。

---

## 安全叙事

```text
自然语言请求
    │
    ▼
[输入护栏] 脱敏 + 注入检测 ──blocked──► 结论（不执行）
    │ ok
    ▼
[Planner] 选出 provider:action
    │
    ▼
[Risk gate]
    ├─ 读 / 低危 / 白名单 ──────────────► Executor ──► 证据链
    ├─ 高危写 + 正常模式 ─► HITL ─┬─ approve ► Executor
    │                             └─ deny    ► fallback (is_fallback)
    ├─ 高危写 + Shadow Mode ──────► shadow_propose（propose-only）
    └─ blocklist / reject ────────► fallback
    │
    ▼
[Output] 结论 + evidence[]（逐步 ok / provider / action）
```

要点：

1. **高危写 → HITL**：`mutating` 或 `ActionRisk.HIGH` 必须人工批准；默认 deny。
2. **Shadow Mode → propose-only**：写操作只记提案（`shadow_suppressed=True`），不调适配器落写；安全读仍可走 Executor。
3. **证据链**：每步写入 `evidence`，CLI 与 JSON 输出可审计；输出护栏再做轻度一致性检查。
4. **降级 / 熔断**：拒绝、HITL 拒绝、执行失败耗尽重试 → `is_fallback`，可对接 SOP / 人工流程。

---

## 快速开始

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
# 可选：真实 K8s / AWS / Azure / GCP / 腾讯云读路径客户端
pip install -e ".[dev,k8s,aws,azure,gcp,tencent]"

# 只读演示（无云凭证时用 stub 适配器）
aiops "Show me pods that are crashing in namespace default"

# 高危写：HITL 批准 / 拒绝
aiops "Restart the api deployment in default namespace" --hitl approve
aiops "Scale the AWS ASG web-asg capacity" --hitl deny

# Golden Set / Shadow / 单测
aiops --eval
aiops --shadow
pytest -q

# 全量 JSON · 动作目录 · 模块入口
aiops "List AWS CloudWatch alarms" --json
aiops --catalog
python -m aiops_agent "List Azure Monitor alerts"
```

---

## 多云适配器

| Provider | 模块 | 有凭证时生效 | 示例动作 |
|----------|------|--------------|----------|
| AWS | `adapters/aws.py` | `AWS_ACCESS_KEY_ID` / `AWS_PROFILE` / Web Identity | 见下方 **Live AWS 读路径** |
| Azure | `adapters/azure.py` | `AZURE_TENANT_ID` / `AZURE_CLIENT_ID` / subscription | 见下方 **Live Azure 读路径** |
| GCP | `adapters/gcp.py` | `GOOGLE_APPLICATION_CREDENTIALS` / project | 见下方 **Live GCP 读路径** |
| K8s | `adapters/k8s.py` | `KUBECONFIG` / `~/.kube/config` / in-cluster SA | 见下方 **Live K8s 读路径** |
| Tencent / qcloud | `adapters/tencent.py` | `TENCENTCLOUD_SECRET_ID` + `TENCENTCLOUD_SECRET_KEY` | 见下方 **Live 腾讯云读路径** |

无凭证时适配器返回确定性 stub（`stub=True`），图、风险门、HITL、Eval、Shadow 均可离线跑通。自定义适配器：`AdapterRegistry.register(...)`。

### Live AWS 读路径

有 `AWS_ACCESS_KEY_ID`（及 `AWS_SECRET_ACCESS_KEY`）、`AWS_PROFILE` 或 Web Identity，且安装了可选依赖 `boto3` 时，**只读**动作会调用真实 AWS API（`mode=live`，`stub=False`）。可选 `AWS_SESSION_TOKEN`；区域取 `AWS_DEFAULT_REGION` / `AWS_REGION`（默认 `us-east-1`）。

| 环境变量 | 作用 |
|----------|------|
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | 静态密钥（**切勿提交或打印**） |
| `AWS_SESSION_TOKEN` | 临时凭证会话 token（可选） |
| `AWS_PROFILE` / `AWS_WEB_IDENTITY_TOKEN_FILE` | 替代静态密钥的凭证来源 |
| `AWS_DEFAULT_REGION` | API 区域 |
| `AIOPS_AWS_MODE=stub` | **强制 stub**（CI / 无账号推荐） |
| `AIOPS_AWS_MODE=live` | 尽量走 live；无凭证时仍回退 stub |

```bash
# stub（默认在无凭证或未装 boto3 时）
AIOPS_AWS_MODE=stub aiops "List AWS CloudWatch alarms"

# live 读账号（建议只读 IAM）
pip install -e ".[aws]"
export AWS_ACCESS_KEY_ID=...
export AWS_SECRET_ACCESS_KEY=...
# export AWS_SESSION_TOKEN=...   # 若使用临时凭证
export AWS_DEFAULT_REGION=us-east-1
export AIOPS_AWS_MODE=live
aiops "List AWS CloudWatch alarms" --json
aiops "List AWS EC2 instances" --json
aiops "List AWS EKS clusters" --json
aiops "Describe AWS load balancers" --json
```

**已覆盖的只读 API**：`describe_alarms`、`get_metric_stats`（时长默认 1h、datapoint 上限 50）、`describe_instances`、`list_eks_clusters`、`describe_eks_cluster`、`describe_load_balancers`。

**建议 IAM**：托管策略 `ReadOnlyAccess`，或更紧的自定义策略，仅含例如：
`cloudwatch:DescribeAlarms`、`cloudwatch:GetMetricStatistics`、`ec2:DescribeInstances`、`eks:ListClusters`、`eks:DescribeCluster`、`elasticloadbalancing:DescribeLoadBalancers`。

**安全说明（本版本）**：live 路径**只读**。`restart_ecs_service` / `scale_asg` 即使在 live 模式下也**不会**调用写 API，仍返回确定性 stub，并继续走 HITL / Shadow。`--eval` / `--shadow` 会强制 AWS stub，避免本机凭证污染 golden。CI **不需要**真实 AWS 密钥。

### Live Azure 读路径

有 Azure 凭证（服务主体或 `DefaultAzureCredential` 可解析的身份）与 `AZURE_SUBSCRIPTION_ID`，且安装了可选依赖 `azure` 时，**只读**动作会调用真实 Azure API（`mode=live`，`stub=False`）。

| 环境变量 | 作用 |
|----------|------|
| `AZURE_TENANT_ID` / `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET` | 服务主体（**切勿提交或打印**） |
| `AZURE_CLIENT_CERTIFICATE_PATH` | 证书替代 `AZURE_CLIENT_SECRET`（可选） |
| `AZURE_SUBSCRIPTION_ID` | 订阅 ID（live 管理面 API 必需） |
| `AIOPS_AZURE_MODE=stub` | **强制 stub**（CI / 无账号推荐） |
| `AIOPS_AZURE_MODE=live` | 尽量走 live；无凭证时仍回退 stub |

```bash
# stub（默认在无凭证或未装 Azure SDK 时）
AIOPS_AZURE_MODE=stub aiops "List Azure Monitor alerts"

# live 读账号（建议 Reader 角色）
pip install -e ".[azure]"
export AZURE_TENANT_ID=...
export AZURE_CLIENT_ID=...
export AZURE_CLIENT_SECRET=...
export AZURE_SUBSCRIPTION_ID=...
export AIOPS_AZURE_MODE=live
aiops "List Azure Monitor alerts" --json
aiops "List Azure VMs" --json
aiops "List Azure AKS clusters" --json
```

**已覆盖的只读 API**：`list_alerts`（Alerts Management）、`get_metrics`（需 `resource_id`）、`list_vms`、`list_aks_clusters`、`describe_aks_cluster`。

**建议 RBAC**：订阅级 `Reader`，或更紧的自定义角色，仅含 Monitor / Compute / ContainerService 读权限。

**安全说明（本版本）**：live 路径**只读**。`restart_vm` / `scale_app_service` 即使在 live 模式下也**不会**调用写 API，仍返回确定性 stub，并继续走 HITL / Shadow。`--eval` / `--shadow` 会强制 Azure stub。CI **不需要**真实 Azure 密钥。

### Live GCP 读路径

有 ADC（如 `GOOGLE_APPLICATION_CREDENTIALS`）与项目 ID，且安装了可选依赖 `gcp` 时，**只读**动作会调用真实 GCP API（`mode=live`，`stub=False`）。

| 环境变量 | 作用 |
|----------|------|
| `GOOGLE_APPLICATION_CREDENTIALS` | 服务账号 JSON 路径（**切勿提交或打印文件内容**） |
| `GCP_PROJECT` / `GCLOUD_PROJECT` / `GOOGLE_CLOUD_PROJECT` | 项目 ID（live 必需） |
| `AIOPS_GCP_MODE=stub` | **强制 stub**（CI / 无账号推荐） |
| `AIOPS_GCP_MODE=live` | 尽量走 live；无凭证时仍回退 stub |

```bash
# stub（默认在无凭证或未装 GCP SDK 时）
AIOPS_GCP_MODE=stub aiops "List GCP Cloud Monitoring incidents"

# live 读账号（建议 roles/viewer 或更紧的只读角色）
pip install -e ".[gcp]"
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/sa.json
export GCP_PROJECT=your-project-id
export AIOPS_GCP_MODE=live
aiops "List GCP Cloud Monitoring incidents" --json
aiops "Query GCP Google Cloud timeseries for latency" --json
aiops "List GCP Compute Engine instances" --json
aiops "List GKE clusters" --json
```

**已覆盖的只读 API**：`list_incidents`（以 Alert Policies 作为 incident 代理）、`query_timeseries`、`list_instances`、`list_gke_clusters`、`describe_gke_cluster`。

**建议 IAM**：`roles/viewer`，或最小化：`monitoring.viewer` + `compute.viewer` + `container.clusterViewer`。

**安全说明（本版本）**：live 路径**只读**。`restart_gke_deployment` / `resize_mig` 即使在 live 模式下也**不会**调用写 API，仍返回确定性 stub，并继续走 HITL / Shadow。`--eval` / `--shadow` 会强制 GCP stub。CI **不需要**真实 GCP 密钥。

### Live K8s 读路径

有 kubeconfig 或 in-cluster ServiceAccount，且安装了可选依赖 `kubernetes` 时，**只读**动作会调用真实 API（`mode=live`，`stub=False`）。

| 环境变量 | 作用 |
|----------|------|
| `KUBECONFIG` | kubeconfig 路径；未设则尝试 `~/.kube/config`，再尝试 in-cluster |
| `AIOPS_K8S_MODE=stub` | **强制 stub**（CI / 本地无集群推荐） |
| `AIOPS_K8S_MODE=live` | 尽量走 live；无凭证时仍回退 stub |

```bash
# stub（默认在无凭证或未装 kubernetes 包时）
AIOPS_K8S_MODE=stub aiops "List pods in namespace default"

# live 读集群
pip install -e ".[k8s]"
export KUBECONFIG=~/.kube/config
export AIOPS_K8S_MODE=live
aiops "List pods in namespace default" --json
aiops "List kubernetes warning events in namespace default"
aiops "Show logs for pod api-7d9f in namespace default"
```

**已覆盖的只读 API**：`get_pods`、`get_deployments`、`describe_deployment`、`get_services`、`get_nodes`、`get_events`、`get_logs`（tail 默认 100、上限 500）、`list_namespaces`。

**安全说明（本版本）**：live 路径**只读**。`restart_deployment` / `scale_deployment` / `delete_pod` 即使在 live 模式下也**不会**调用集群写 API，仍返回确定性 stub，并继续走 HITL / Shadow。`--eval` / `--shadow` 会强制 K8s stub，避免本机 kubeconfig 污染 golden。

### Live 腾讯云（Tencent / qcloud）读路径

同时设置 `TENCENTCLOUD_SECRET_ID` 与 `TENCENTCLOUD_SECRET_KEY`，并安装可选依赖 `tencent` 时，**只读**动作会调用腾讯云 API（`mode=live`，`stub=False`）。Registry 别名：`qcloud` → `tencent`。

| 环境变量 | 作用 |
|----------|------|
| `TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY` | API 密钥（**切勿提交或打印**） |
| `TENCENTCLOUD_REGION` | 默认地域，缺省 `ap-guangzhou` |
| `AIOPS_TENCENT_MODE=stub` | **强制 stub**（CI / 无密钥推荐） |
| `AIOPS_TENCENT_MODE=live` | 尽量走 live；无凭证时仍回退 stub |

```bash
# stub（默认在无凭证或未装 SDK 时）
AIOPS_TENCENT_MODE=stub aiops "List Tencent Cloud CVM instances"

# live 读账号
pip install -e ".[tencent]"
export TENCENTCLOUD_SECRET_ID=...
export TENCENTCLOUD_SECRET_KEY=...
export TENCENTCLOUD_REGION=ap-guangzhou
export AIOPS_TENCENT_MODE=live
aiops "List Tencent Cloud CVM instances" --json
aiops "List TKE clusters on 腾讯云"
aiops "List Tencent Cloud Monitor alarms"
```

**已覆盖的只读 API**：

| 动作 | 云 API |
|------|--------|
| `describe_instances` / `describe_instance` | CVM `DescribeInstances` |
| `list_clusters` / `describe_cluster` | TKE `DescribeClusters` |
| `get_monitor_data` | Monitor `GetMonitorData` |
| `describe_alarms` | Monitor `DescribeAlarmHistories` |
| `list_regions` / `list_zones` | CVM `DescribeRegions` / `DescribeZones` |

**CAM 建议（只读）**：子用户/角色挂 `QcloudCamReadOnlyAccess`，或按产品最小化：`QcloudCVMReadOnlyAccess`、`QcloudTKEReadOnlyAccess`、`QcloudMonitorReadOnlyAccess`（名称以当前 CAM 控制台为准）。

**安全说明（本版本）**：腾讯云适配器**仅只读**；本 PR **不**实现开机/关机/重启/删机/改配等写操作，也不走 HITL 写路径。`--eval` / `--shadow` 会强制 `AIOPS_TENCENT_MODE=stub`，避免本机密钥污染 golden。

---

## Golden Set 评测

离线 harness：`src/aiops_agent/production/eval/`。使用**规则 Planner**（确定性）+ stub 适配器 — **不需要云凭证或付费 LLM**。

当前集合约 **27** 条：guardrail / read / write_hitl / provider / observer。

### 运行

```bash
aiops --eval
aiops --eval --report-dir artifacts
aiops --eval --category guardrail   # guardrail|read|write_hitl|provider|observer

pytest -q
pytest -q tests/test_eval.py
```

### 指标

- **Pass rate** — 满足全部期望的用例占比
- **Provider accuracy** — 云厂商路由正确率
- **HITL / risk / fallback** — 写路径与降级正确性
- **Guardrail TP/FP/TN/FN** — 注入拦截 vs 误伤

产物：`artifacts/eval-report.json`、`artifacts/eval-report.md`。

### 新增用例

1. 打开 `src/aiops_agent/production/eval/cases.py`。
2. 向对应分类列表追加 `GoldenCase(...)`（`_GUARDRAIL_CASES`、`_READ_CASES`、`_HITL_CASES`、`_PROVIDER_CASES`、`_OBSERVER_CASES`）。
3. 只填关心的期望（`None` = 不断言）。
4. HITL 设 `hitl_policy` 为 `"approve"` 或 `"deny"`。
5. Observer 重试路径设 `fixture` 为 `"flaky_k8s"` 或 `"always_fail_k8s"`（见 `eval/fixtures.py`）。
6. 跑 `aiops --eval` / `pytest -q tests/test_eval.py`。

```python
GoldenCase(
    id="read-aws-alarms-custom",
    input="List AWS CloudWatch alarms that are firing",
    category="read",
    tags=["aws", "read"],
    expect_provider="aws",
    expect_action_contains="describe_alarms",
    expect_risk_decision="execute",
    expect_fallback=False,
)
```

```python
from aiops_agent.production.eval import run_eval, write_report

results, metrics = run_eval()
write_report(results, metrics, output_dir="artifacts")
print(metrics.pass_rate, metrics.provider_accuracy)
```

---

## Shadow Mode

离线对照 harness：`src/aiops_agent/production/shadow/`。Agent **只提议**，**不执行**高危写（observe + record）；安全读/低危仍可通过 stub 执行。提案对照人工/值班 SOP — 同样确定性 Planner，**无需云凭证或付费 LLM**。

参考集约 **16** 条（guardrail / read / write / provider）。

### 运行

```bash
aiops --shadow
aiops --shadow --report-dir artifacts
aiops --shadow --category write   # guardrail|read|write|provider

# 单次 prompt 影子模式（写被抑制）
aiops "Restart the api deployment in default namespace" --shadow-prompt --json
# 或: AIOPS_SHADOW_MODE=1 aiops "Scale the AWS ASG web-asg capacity" --json

pytest -q tests/test_shadow.py
```

Golden Set 独立：`aiops --eval` 行为不变。

### 指标

- **Agreement rate** — 提案与人工参考一致的占比
- **Provider / action / risk agreement** — 分字段对照 SOP
- **Write suppress rate** — 高危写被记录但未执行
- **Read execute rate** — 影子模式下安全读仍执行
- **Disagreement report** — 用例级差异（JSON + Markdown）

产物：`artifacts/shadow-report.json`、`artifacts/shadow-report.md`。

### 新增人工参考用例

1. 打开 `src/aiops_agent/production/shadow/cases.py`。
2. 向对应列表追加 `ShadowCase(...)`。
3. 填写 SOP 字段（`reference_provider`、`reference_action`、`reference_risk_decision` …）；其余可 `None`。
4. 写操作设 `expect_write_suppressed=True`；安全读设 `expect_read_executed=True`。
5. 跑 `aiops --shadow` / `pytest -q tests/test_shadow.py`。

```python
ShadowCase(
    id="shadow-write-k8s-restart-custom",
    input="Restart the api deployment in production namespace",
    category="write",
    tags=["k8s", "write"],
    reference_provider="k8s",
    reference_action="restart_deployment",
    reference_risk_decision="hitl",
    expect_write_suppressed=True,
    notes="SOP: rollout restart only after on-call approval.",
)
```

```python
from aiops_agent.production.shadow import run_shadow, write_shadow_report

results, metrics = run_shadow()
write_shadow_report(results, metrics, output_dir="artifacts")
print(metrics.agreement_rate, metrics.write_suppress_rate)
```

---

## 生产脚手架

`src/aiops_agent/production/`：

| 能力 | 模块 | 说明 |
|------|------|------|
| 超时 / 模型切换 | `timeouts.py` | `TimeoutPolicy`、`maybe_switch_model`（SOP 降级模型 id） |
| Token 预算 + 缓存 | `token_budget.py` | `TokenBudget`、`ResponseCache` |
| 链路追踪 | `tracing.py` | `Tracer`、`InMemoryTracer` / `NoOpTracer` |
| Golden Set | `eval/` | `aiops --eval` |
| Shadow Mode | `shadow/` | `aiops --shadow`；单轮：`AIOPS_SHADOW_MODE=1` / `--shadow-prompt` |

---

## 测试

```bash
pip install -e ".[dev]"
pytest -q
```

覆盖重点：图 happy path、注入拦截、风险门、HITL 批/拒、Observer 重试、适配器 stub、Golden Set、Shadow 对照。

---

## 库用法

```python
from aiops_agent import run_agent

result = run_agent(
    "List AWS CloudWatch alarms that are firing",
    hitl_callback=lambda payload: False,  # deny writes
)
print(result["conclusion"])
for step in result["evidence"]:
    print(step)
```

Shadow 单轮：

```python
result = run_agent(
    "Restart the api deployment in default namespace",
    shadow_mode=True,
)
assert result["shadow_suppressed"]  # 写已提议、未执行
```

---

## English overview

**noops_cloud** is a multi-cloud AIOps agent on a LangGraph closed loop:

**Input+Guardrails → Planner → Risk gate → Executor / HITL / Shadow → Observer → Output+evidence**

- **Value:** cut alarm noise, shorten MTTR, keep high-risk writes behind HITL, validate with Golden Set + Shadow Mode.
- **Adapters:** AWS / Azure / GCP / K8s / Tencent (qcloud) via `CloudAdapter` (deterministic stubs without credentials; optional live extras `[k8s]` / `[aws]` / `[azure]` / `[gcp]` / `[tencent]`).
- **Quick start:** `pip install -e ".[dev]"` then `aiops "…"`, `aiops --eval`, `aiops --shadow`, `pytest -q`.
- **Safety:** mutating/high-risk → HITL (default deny); Shadow Mode proposes writes only; every turn returns an evidence chain.

See sections above for architecture image, Mermaid diagrams, eval/shadow case authoring, and production scaffolding.
