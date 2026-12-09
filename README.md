# 戏服工坊等级编码

松弦地方戏团的六人戏服修护工坊的纯后端工作流。巡演退场后逐件登记破损，四位检视员使用有序归档词。旧表把词直接作字符串排序，轻中重的间隔被误读，少见等级也没有抽查证据。向手工案台交接逐级触发向量、修补工时与加急标识，按批检查罕见等级覆盖。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            戏服工坊等级编码的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现有序累积编码
│   │   │   ├── stability.py   档位-实耗稳定性判定、倒挂识别、重定档与跨批裁决
│   │   │   ├── decision.py    交接门槛（计数门槛叠加稳定性状态）
│   │   │   └── fixture.py     生成演示用的合成观测数据（含 400 件外团旧衣倒挂批）
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18270/healthz
curl --fail http://127.0.0.1:18270/api/workflow
```

直接访问 API 使用端口 19270，通过网关使用 18270，PostgreSQL 映射至 17770。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `tour-wardrobe-mending-w17.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-costume-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/costume-repair-intakes` 定位 `tour-wardrobe-mending-w17.csv`。自有批次通过 `POST /api/costume-repair-intakes` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 有序累积编码 指标 `minimum_grade_count`。门槛为 ≥ 8，低质量输出只能拒绝。外团旧衣巡次还需查看 `report.handoff.stability`：若为 `inverted` 且存在未处置倒挂件，先经 `POST /api/runs/{id}/stability/disposition` 选择退出补查或按实耗重定档，批准接口会以 `409 stability_unresolved` 拦截未决批次（详见下文「稳定性判定与倒挂交接」）。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18270/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-costume-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/wardrobe-codes` 发布戏服工坊等级编码的交接结果，主字段为 `damage_level`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。可通过 `fields=id,damage_level` 选择交付字段。
按 `condition_grade` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。各组同时汇总 `stitch_minutes`。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 稳定性判定与倒挂交接

这一巡换用外团旧衣后，可能出现「重档实耗反而低于轻档」的**倒挂**：四个 `condition_grade` 档位和件数都正常，旧的 `minimum_grade_count ≥ 8` 计数门槛仍会整批放行。交接服务在每次计算时追加稳定性判定，把能用的档位保住，而不是让倒挂记录污染整批交接。

判定规则（`src/domain/stability.py`，纯函数、确定性）：

- 按 `ready < spot < stitch < rebuild` 比较相邻档 `stitch_minutes` 均值；高 dosage 档均值低于低档位超过「绝对 5 分钟且相对 10%」的余量时，记为一条材料性倒挂对。
- 记录级倒挂以「越过该倒挂对两档均值中点」判定；未涉及任何倒挂对的档位记录保持 `aligned`，其原编码原样进入交接。
- 重定档使用**本批实耗**的四分位带（25/50/75 分位）把 `stitch_minutes` 映射回 0–3 档，并重算三级累积向量与加急标识。
- 每次运行的判定结果随作业落库：`handoff_assessments`（判定与裁决）、`handoff_items`（逐件结果）。每件都保留原编号依据 `original_condition_grade`、`original_damage_level`、`original_code`（如 `rebuild#3`）与 `original_vector`，可随时回读。

倒挂记录有两条处置路径（分析员或审核员可操作）：

- `exclude`：退出交接、进入补查范围；发布产物中剔除，但在稳定性记录里永久可查。
- `regrade`：按本批实耗重定档；发布产物的主字段 `damage_level` 改为新档，同时保留 `original_damage_level` 等溯源列。
- 另有 `keep`（显式保留原码）与 `reset`（回到待处置）。

接口（均需登录；读接口三种角色均可，写接口需 analyst 或 reviewer）：

| 方法与路径 | 说明 |
|---|---|
| `GET /api/runs/{id}/stability` | 稳定性结论、倒挂对、计数、跨批裁决与当前处置汇总；响应同时平铺引擎摘要字段 |
| `GET /api/runs/{id}/stability/records` | 逐件回读，支持 `stability_flag=aligned\|inverted`、`disposition=pending\|exclude\|regrade\|keep`、`limit`（≤5000）、`offset` |
| `POST /api/runs/{id}/stability/disposition` | 处置：`{"items":[{"record_id":"...","action":"exclude\|regrade\|keep\|reset"}]}`，或 `{"action":"regrade","record_ids":[...]}`（省略 id 时作用于全部待处置倒挂件）。`/stability/decide`、`/stability/resolve` 为同义别名 |
| `GET /api/runs/{id}/stability/adjudication` | 交接服务结合历史批次与未发范围给出的新常态裁决 |
| `POST /api/runs/{id}/handoff/issue` | 冻结并发放稳定性感知交接，支持 `Idempotency-Key`；重试返回同一 `issue_id`，不新增交接 |
| `GET /api/runs/{id}/handoff/issue` | 回读已冻结的交接快照 |
| `POST /api/costume-repair-intakes/{dataset_id}/late-records` | 晚到记录追加：`{"rows":[...Observation...],"arrival_key":"可选"}`；`arrival_key` 或缺省内容哈希保证重试幂等 |
| `GET /api/costume-repair-intakes/{dataset_id}/late-records` | 回读晚到批次与幂等键 |

放行与冻结语义：

- 倒挂批仍有 `pending` 倒挂记录时，审核员 `PUT /api/runs/{id}/review` 批准会得到 `409 stability_unresolved`；全部倒挂件处置为终态后才可批准。稳定批不受影响，沿用原 `release_costume_repair_vectors` 动作。
- 审核批准（或显式 issue）时生成 `handoff_issues` 不可变快照；此后 `GET /release`、`/release.csv`、`/release/wardrobe-codes` 一律读冻结快照。
- 晚到记录到达后：**已发交接不动**（issue 或已 approve 的运行跳过刷新）；**未发结果更新**——对该批次下已成功且未发放的运行用合并后的行同 `run_id` 重算并 upsert 稳定性结果，不新增运行或交接；重复提交同一晚到内容只回放原结果。
- 跨批裁决：若上一批出现同方向（重档实耗偏低）倒挂，且未发范围仍覆盖至少 2 个同特征批次、不少于 70 件，服务裁决为 `new_normal`（建议按本批实耗重定档）；否则裁决为 `isolated_anomaly`（建议倒挂件退出补查）。裁决的全部证据（上一批状态、未发批次数/件数、阈值）在 `adjudication.criteria` 中回读。
- 性能：稳定性在计算时一次性预计算并落库，逐件表有 `(run_id, ordinal)` 等索引；同一批 400 件连续三次 `stability/records?limit=5000` 回读在本地栈均约 0.03 秒，远低于 2 秒预算。

`SEED_DEMO=true` 时除 `tour-wardrobe-mending-w17.csv`（180 件单调基线）外，还装载确定性的 `tour-wardrobe-external-old-w18.csv`（400 件、四档各 100 件的材料性倒挂批，id 前缀 `ext-old-`），可直接用于演练上述流程。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `condition_grade` | 类别字符串 |
| `stitch_minutes` | 0–360 |
| `tour_gap_days` | 0–90 |

调优字段为 `dispatch_level`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
