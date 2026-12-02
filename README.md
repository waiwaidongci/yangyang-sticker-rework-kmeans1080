# 公益导视贴纸残胶复擦分组

栖溪周末公益活动联络站的六人撤展班，负责回收活动导视牌的纯后端工作流。拆掉可移除指示贴后，撤展员抽测微区残胶覆盖、散点和棉布拖滞。按最黏读数派工会遗漏大块薄残胶和细碎斑，整张牌反复复擦又占用交接时间。向复擦工位发布按残留画像分组的微区工单，按可用工位数先覆盖不同板面和代表性工况。

## 本机启动

```bash
cp .env.example .env
python3 -c 'import pathlib,secrets; p=pathlib.Path(".env"); s=p.read_text(); p.write_text(s.replace("replace-with-a-random-string-of-32-or-more-characters",secrets.token_hex(32))); p.chmod(0o600)'
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18310/healthz
curl --fail http://127.0.0.1:18310/api/workflow
```

直接访问 API 使用端口 19310，通过网关使用 18310，PostgreSQL 映射至 17810。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `qixi-wayfinding-rework-Q23.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-sticker-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/wayfinding-adhesive-coupons` 定位 `qixi-wayfinding-rework-Q23.csv`。自有批次通过 `POST /api/wayfinding-adhesive-coupons` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 K-means 聚类 指标 `holdout_silhouette`。门槛为 ≥ 0.46，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18310/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-sticker-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 容量约束交接

审批通过后，`GET /api/runs/{id}/release/sign-removal-rework?capacity=5` 生成本班次计划。
容量接受 0–500 的整数。容量为 0 时交接项为空，同时保留本批的需求摘要。下游可用返回的输入 SHA-256 定位源批次。

撤展班用面积网格、散点计数和棉布拖滞读数快速检查可重复使用导视板。JSON 样本名为 `qixi-wayfinding-rework-Q23.csv`，包含 9 张板各 20 个微区。分析员跑完残胶画像后由品控员审批，复擦工位按板号和位置领单。

每列用拟合样本标准差缩放，K-means 以平方欧氏距离求质心。固定种子按 ID 划出五分之一留出样本，指标为留出分配的平均轮廓系数。记录最邻近与次邻近距离比，最邻近距离超过拟合分位数门槛或距离比达到 0.80 时转人工确认。重复板位或不足指定聚类数量的不同观测值会使作业失败。

`capacity` 计一次复擦或人工确认的微区额度。候选包含边界测点和有明显残留的微区。依次排序为已分得名额的画像数、板面数、是否需人工复看、覆盖读数，尽量让多个代表工况和板面进入本次工单。复擦后仍由值班员复测板面。

验证可比较容量 0、5 及覆盖全部候选时的积压量，核对同板位输入重复时报错，以及打乱行序后留出指标可复现。

## 换号认原板与板级盲验治理

导视牌换过号之后，观测行里的 `board` 是牌面上的当前号；验残胶分组、分拟合/盲验、并发占板和追责都必须认**实物原板**，不能只认签号。新增的板级治理子系统与既有 runs/review/release 并存，迁移 `002_board_verification.sql` 自动安装，接口结构见 `/openapi.json` 与 `GET /api/workflow` 的 `board_governance`。

### 规则到接口的落点

| 交接规则 | 实现与接口 |
|---|---|
| 换号后认原板 | `POST /api/label-changes`（单条）或 `POST /api/label-changes/batch`（`records` 数组）登记换签：`label` 为当前签号（即观测行 `board`），`original_board` 为实物原板。解析时优先用最新换签映射，无记录则以签号本身为实物身份，旧批次不受影响。`GET /api/label-changes` 可回读记录。 |
| 同一版拟合与盲验按实物板分开 | `POST /api/verification-editions` 建版时用 `fit_boards` 指定参与拟合的签号或原板；省略时按实物板确定性奇偶分划。拟合只使用拟合板微区，并把**质心、缩放均值/尺度、画像顺序、分板清单**冻结到 `edition_fits`。对拟合板发起盲验返回 `409 board_used_in_fit`；`GET /api/verification-editions/{id}/eligible-boards` 把每块板标为 `fit`/`scored`/`available`。 |
| 出过分的板退出盲验 | `board_scores` 对 `physical_board` 建全局唯一索引：一块实物板只产生一条出分记录。重复评分（含同版重试与别名等价板）返回 `409 board_already_scored`，台账不新增；候选列表中该板为 `scored`。 |
| 两版并发验到同一块板 | 评分在事务内先算后插，唯一索引仲裁：**先提交出分的版得到 201**，另一版得到 `409 board_already_scored`，响应带 `winning_edition_id`/`winning_score_id`，败方换一块 `available` 板重试即可。并发可用 `POST /api/verification-editions/{id}/board-scores`（body `{"boards":[...]}`），或全局入口 `POST /api/board-scores`（body 另带 `edition_id`）。 |
| 晚到换签揭出串样/盲验重用 | 每次写入换签后自动对账（也可 `POST /api/label-changes/reconcile`）。对账用并查集合并全部换签边与历史评分身份：同一原板下出现 ≥2 条评分即 `blind_reuse`，**后出分的版**记为责任方（`primary_edition_id`），先出分版记为 `counterpart_edition_id`；一个签号对应多个原板（冲突换签）或某版拟合板与盲验板经换签实为同板，判 `sample_mixing` 归责该版。事件幂等落 `verification_incidents`，责任版置 `suspended` 并写入 `claim.suspended` 审计。 |
| 暂停领单、原评分签字留档 | 暂停期间 `GET /api/verification-editions/{id}/work-orders?capacity=N` 返回 `409 claim_suspended`（附带事件）；若验版通过 `run_id` 关联了既有运行，原 `GET /api/runs/{id}/release/sign-removal-rework?capacity=N` 同样拦截。`board_scores`、`reviews`、`verification_incidents`、审计事件一律不删除，`GET /api/runs/{id}/release` 仍可取已批准发布清单。 |
| 沿用原质心和尺度复验 | `POST /api/verification-editions/{id}/reverifications`（仅 `suspended` 版可发起）。不传 `boards` 时自动挑选**既没参与本版拟合、也没在任何评分中出分（含换签别名等价）**的板；评分全程读取该版 `edition_fits` 冻结包，不重新拟合，并计算冻结分配下的 `blind_silhouette`，仍以 `≥ 0.46` 为达标线。 |
| 达标并重签才恢复领单 | 审核员 `PUT /api/reverifications/{id}/sign`，body `{"verdict":"approve|reject","note":"8–600 字"}`。达标前批准返回 `409 gate_not_met`；达标且重签通过后验版置 `restored`、未决事件归档为 `resolved`，领单恢复；驳回则保持暂停，可再次发起复验。同一结论与说明重复提交幂等，终态后不同签字返回 `409 signature_finalized`。别名路径 `/api/rechecks/{id}/sign` 等价。 |
| 回读每次评分用的板 | `GET /api/board-scores` 支持 `edition_id`、`physical_board`、`board_label`、`round=blind|recheck` 与分页；`GET /api/board-scores/{id}` 返回该次评分的 `physical_board`、`board_label`/`board_labels`、所用 `label_change_id`、全部微区画像与距离、操作者和时间。`GET /api/incidents` 回读追责事件；审核员 `GET /api/audit` 可查 `label_change.recorded`、`edition.created`、`board.score_recorded`、`incident.opened`、`claim.suspended`、`recheck.created`、`recheck.signed`、`claim.restored`。 |

角色沿用既有权限：analyst 登记换签、建版、评分、发起复验；reviewer 重签复验、读事件与审计；reader 只读台账、验版与事件。除主路径外，注册了 `/api/editions`、`/api/blind-scores`、`/api/label-records`、`/api/board-mappings`、`/api/rechecks` 等语义别名指向同一处理器。

### 一条完整交接演练

```bash
# 1. 分析员登录，导入一批用新号命名的观测（每行仍满足 README 的字段契约，至少 35 行）
TOKEN=$(curl -s http://127.0.0.1:18310/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-sticker-2026!"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -s http://127.0.0.1:18310/api/wayfinding-adhesive-coupons -H "Authorization: Bearer $TOKEN"

# 2. 晚到/先到的换签记录：当前号 NB-02 对应原板 PB-02
curl -s -X POST http://127.0.0.1:18310/api/label-changes/batch \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"records":[{"label":"NB-02","original_board":"PB-02"}]}'

# 3. 建版：指定拟合板（按原板身份分隔），随后对未拟合、未出分的板盲验
curl -s -X POST http://127.0.0.1:18310/api/verification-editions \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"dataset_id":"<dataset-uuid>","code":"V-Q23-A","cluster_count":3,"fit_boards":["NB-01","NB-03"]}'
curl -s -X POST http://127.0.0.1:18310/api/verification-editions/<edition-uuid>/board-scores \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"boards":["NB-02"]}'

# 4. 晚到换签揭出两块签号实为同一原板 -> 对账自动开事件、责任版暂停领单
curl -s -X POST http://127.0.0.1:18310/api/label-changes/batch \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"records":[{"label":"NB-02","original_board":"PB-X"},{"label":"NB-09","original_board":"PB-X"}]}'
curl -s http://127.0.0.1:18310/api/incidents?status=open -H "Authorization: Bearer $TOKEN"
curl -s "http://127.0.0.1:18310/api/verification-editions/<edition-uuid>/work-orders?capacity=5" \
  -H "Authorization: Bearer $TOKEN"   # 409 claim_suspended

# 5. 沿用原质心/尺度在全新板上复验，审核员重签后恢复
curl -s -X POST http://127.0.0.1:18310/api/verification-editions/<edition-uuid>/reverifications \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}'
REVIEW=$(curl -s http://127.0.0.1:18310/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"reviewer","password":"Local-sticker-2026!"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -s -X PUT http://127.0.0.1:18310/api/reverifications/<recheck-uuid>/sign \
  -H "Authorization: Bearer $REVIEW" -H 'Content-Type: application/json' \
  -d '{"verdict":"approve","note":"换新板复验达标，原质心尺度沿用，重签恢复领单。"}'
curl -s "http://127.0.0.1:18310/api/board-scores?edition_id=<edition-uuid>" -H "Authorization: Bearer $TOKEN"
```

容量为 0 时工单为空但版状态与门槛摘要仍返回；所有写接口沿用既有的 Redis 固定窗口配额与 5 MB 请求体限制。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `board` | 类别字符串 |
| `position` | 1–200 |
| `residue_area_pct` | 0–100 |
| `speck_count` | 0–100 |
| `cloth_drag_n` | 0.01–15 |

调优字段为 `cluster_count`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本；`boards.py` 负责实物板身份解析、按板分划、冻结质心/尺度评分与换签对账。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；板级治理对应 `routes/verification.py`、`schemas/verification.py`、`services/verification.py`、`models/verification.py`。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束（`001_schema.sql` 为基础工作流，`002_board_verification.sql` 为换签、验版、板级评分台账、事件与复验）。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发使用 Python 3.11.2，容器构建时验证补丁版本。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
