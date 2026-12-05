# 港区水陆图补档服务

基于整格偏移试算的基准图补齐服务：FastAPI + SQLite，Docker Compose 一键启动。

## 业务规则

- 每张图最多 128×128 格，格值为 `water`（水）、`land`（陆）、`unknown`（未判），
  `cells` 按行优先（row-major）一维数组存储。
- 偏移 `(dx, dy)` 语义：待校图整体平移 `(dx, dy)` 后与基准图对齐，即
  **基准格 `(x, y)` 对应待校格 `(x-dx, y-dy)`**；待校图越界位置按未判处理。
- 试算规则：
  1. 某偏移下只要存在一个双方均已判且水陆不同的格，该偏移即被排除；
  2. 基准图已判格原样保留、绝不改写；基准图未判格仅在**剩余的每个偏移**下
     都得到**同一个已判值**时才补齐，否则保持未判；
  3. 无剩余偏移时不补齐，补齐图即基准图原样。
- 确认入仓的拒绝条件（均返回 409）：
  - 试算已无剩余偏移；
  - 基准图或待校图在试算之后被换报（版本不一致，内容相同也算换报）；
  - 同一试算重复确认。
- 入仓图只追加、不覆盖；拒绝确认不影响既有入仓图，`GET /archives/latest`
  永远取到最近一次成功入仓的成图。

## 目录结构

```
.
├── app/
│   ├── main.py        # FastAPI 路由与确认守卫
│   ├── service.py     # 纯函数试算逻辑（成组位运算引擎：偏移筛选 + 一致补齐）
│   ├── database.py    # SQLite 连接/建表/CRUD
│   └── models.py      # Pydantic 请求响应模型与输入校验
├── scripts/
│   ├── demo_requests.py     # 端到端试跑脚本（仅标准库）
│   ├── bulk_trial_demo.py   # 上万候选（含 ±10^7 远偏移）的大批试算请求
│   ├── benchmark_trial.py   # 新引擎与原逐格算法的等价性/耗时对照
│   └── seed_archive.py      # 预置一份历史入仓图（可重复执行）
├── tests/             # pytest：纯逻辑单测 + TestClient 集成 + 真实 uvicorn 回归
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

## 大批试算（上万候选偏移）

整幅补测后测绘方可能一次送来上万个候选偏移。`POST /trials` 的试算引擎
（`app/service.py`）按**成组位运算**处理，不再按每个偏移逐格扫描：

- 每张图编码为按行的水/陆两张位掩码（Python 整数，第 x 位代表第 x 列）；
- 冲突统计：待校行掩码按 `dx` 整行平移后与基准行掩码按位与，
  `int.bit_count()` 一次数出整行全部水陆冲突，被排除偏移的冲突格数与逐格
  统计完全相同；
- 一致补齐：对基准未判格聚合全部存活偏移的“任一/全部为水/陆”掩码，纯位
  运算完成一致表决，结果与逐偏移逐格表决逐格一致；
- **内存与偏移坐标跨度无关**：所有内部结构只按格数（行掩码）和偏移条数
  （一个等长计数数组）分配，从不以 `dx/dy` 为下标；对行/列完全不重叠的
  偏移只做区间判定直接跳过，不构造跨度量级的大整数或数组——因此
  `(10^7, 10^7)` 这类远偏移与 `(0, 0)` 同代价。远偏移无冲突即入选，并因
  所有对应位置越界（按未判）而阻止未判格补齐。
- 偏移仍按首次出现去重；回包字段、SQLite 表结构与数据卷均保持不变。

实测（64×64 随机图，1 万偏移，本机）：新引擎较原逐格实现提速约 **77 倍**
（近偏移）至 **195 倍**（远偏移），且两算法输出逐字段一致。复现：

```bash
python -I scripts/benchmark_trial.py        # 等价性核对 + 耗时对照
python scripts/bulk_trial_demo.py           # 对运行中的服务发上万偏移请求
```

### 并发与快照语义

- 每次试算先用一个**独立短连接**在同一事务内取齐基准/待校两张当前图，
  随即释放连接；耗时的重算阶段不持有任何 DB 连接或事务，因此大批试算
  进行中仍可换报，换报后的下一笔小批试算直接读取新版出数，无需等待
  旧批结束。
- 大批试算锁定的是读取时刻的已提交快照：旧批按其实际版号
  （`base_version/target_version`）保存，换报后确认旧批仍按原规则返回
  409；两图永远来自同一份快照，不会出现半新半旧的组合。
- 结果保存使用另一个独立短连接：插入失败时事务回滚、连接关闭，
  `trials` 表不留下任何记录，端点返回 500。

## 用 Docker Compose 启动

```bash
docker compose up --build -d
curl http://127.0.0.1:8000/health          # {"status":"ok"}
# 交互式文档：http://127.0.0.1:8000/docs
```

SQLite 数据文件位于容器内 `/data/marine.db`，由命名卷 `marine-data` 持久化，
可用 `MARINE_DB_PATH` 环境变量覆盖路径。

（可选）预置一份“上一份入仓图”：

```bash
docker compose exec marine-api python scripts/seed_archive.py
```

## 试跑请求

容器/服务起来后直接跑端到端脚本（覆盖正常试算、补齐、重复确认、
两种换报拒绝、无剩余偏移拒绝、历史入仓图可取、非法输入 422）：

```bash
python scripts/demo_requests.py            # 默认 http://127.0.0.1:8000
python scripts/demo_requests.py http://host:port
```

手工 curl 示例：

```bash
# 上报基准图 2x2
curl -s -X POST http://127.0.0.1:8000/maps -H 'Content-Type: application/json' -d '{
  "kind": "base", "width": 2, "height": 2,
  "cells": ["water", "unknown", "land", "land"]
}'
# 上报待校图 2x2
curl -s -X POST http://127.0.0.1:8000/maps -H 'Content-Type: application/json' -d '{
  "kind": "target", "width": 2, "height": 2,
  "cells": ["water", "water", "land", "unknown"]
}'
# 试算：返回剩余偏移、被排除偏移（含冲突格数）与补齐后的基准图
curl -s -X POST http://127.0.0.1:8000/trials -H 'Content-Type: application/json' -d '{
  "offsets": [{"dx": 0, "dy": 0}, {"dx": 1, "dy": 0}]
}'
# 确认入仓（trial_id 用上一步返回值）
curl -s -X POST http://127.0.0.1:8000/trials/1/confirm
# 取最新入仓图
curl -s http://127.0.0.1:8000/archives/latest
```

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/maps` | 上报/换报基准图(`base`)或待校图(`target`)，版本自动递增 |
| GET | `/maps/{kind}/current` | 取某类图当前版本 |
| GET | `/maps/{kind}/versions/{version}` | 取某类图历史版本 |
| POST | `/trials` | 用当前两图 + 偏移清单试算，结果持久化并返回 |
| GET | `/trials/{trial_id}` | 查试算记录 |
| POST | `/trials/{trial_id}/confirm` | 确认入仓（带状态守卫，失败 409） |
| GET | `/archives/latest` | 最新入仓图 |
| GET | `/archives/{archive_id}` | 按编号取入仓图 |
| GET | `/archives` | 入仓流水 |
| GET | `/health` | 健康检查 |

## 本地非容器运行

```bash
pip install -r requirements.txt
export MARINE_DB_PATH=$(pwd)/data/marine.db
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 测试

```bash
pip install -r requirements.txt pytest httpx
pytest -q
```

- `tests/test_service.py`：试算纯逻辑（冲突排除、一致补齐、越界按未判、
  基准已判格不改写、偏移去重等）；
- `tests/test_bulk_trial.py`：成组引擎与原逐格算法的随机等价核对、远偏移
  入选并阻止补齐、跨度无关内存、巨型移位防护；
- `tests/test_bulk_api.py`：上万远偏移 API 请求、保存失败回滚不留记录、
  两图同一快照读取；
- `tests/test_bulk_live.py`：真实 uvicorn 下大批试算与换报并发（旧批锁旧版、
  小批立即用新版、旧批确认被拒）；
- `tests/test_api.py`：基于 TestClient 的接口与确认守卫；
- `tests/test_live_http.py`：拉起真实 uvicorn 子进程，回归提交时序/线程问题；
- `tests/test_seed_script.py`：种子脚本幂等性。

## 设计要点

- 写端点在**返回响应前显式 `commit`**：FastAPI 同步依赖的卸载发生在响应发送
  之后，若把提交放在依赖退出阶段，紧接到达的请求可能读不到本次写入（真实
  竞态，已由 `test_live_http.py` 回归覆盖）。
- SQLite 连接 `check_same_thread=False`：同一请求的依赖阶段由线程池调度到
  不同线程但严格串行，不会并发使用同一连接；配合 WAL 与 `busy_timeout`。
- 换报判定基于版本号而非内容：即使新图与旧图完全相同，版本递增即视为换报，
  旧试算一律拒绝确认，避免语义歧义。
- `POST /trials` 的快照读与结果写各用独立短连接：重算不占连接，大批试算
  不阻塞并发换报；保存失败随事务回滚，不留下试算记录（详见“并发与快照
  语义”）。
- 试算引擎为纯函数、零第三方依赖：位图仅用 Python 整数位运算，内存只与
  格数和偏移条数有关，与偏移坐标跨度无关。
