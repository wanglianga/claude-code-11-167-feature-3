# 建设企业合同条款协商平台

面向建设工程合同的多角色条款协商与文书交换系统：采购经办起草、法务记录内部风险与修改意见（私域）、
业务批准人批准后才能把正式回稿发给对方模拟账号；对方在本地收件模拟端理解并处理
**整稿（FULL）** 与 **变更包（DELTA）** 两种规范，可提条款修改、整稿接受或拒绝。
系统以**稳定条款 id** 为条款身份、以**具名变量**和**显式条款引用标记**组织合同，
提供内容差异 + 受影响引用同屏对照、原子化多操作回包、双方同稿接受快照绑定、
历史接受完整稿还原、撤回/退出与完整事实时间线。

在协商之上，本版本增加**合同签署办理**：主体管理员核准授权签署人（可签金额/事项/起止日）、
经办按双方已接受稿**冻结完整正文及组成**后发起签署流程，授权签署人在**本地模拟签署端**
逐人确认冻结全文后签署；支持**追加签署本**与**独立同文副本**两种组织，签齐须由
**真实端内记录 + 当前有效流程 + 确切冻结文字**共同证明，并处理撤权、签后范围不足、副本混版、
取消旧页、改一字另开流程等异常。**不接真实证书、不代用户操作真实签名**。

> 边界声明：平台内全部合同条款、主体、金额、期限与交易安排均为**虚构商业约定**，
> 不推断任何真实法律效力；签署为本地模拟，不接入、不调用任何真实电子签或证书服务。
> 数据存储于本机 SQLite，内置本地模拟账号，不连接外部网络业务系统（仅安装依赖时使用配置的镜像源）。

---

## 一、一键启动

### 方式 A：Docker Compose（推荐，交付物已包含 Dockerfile / docker-compose.yml）

```bash
# 在项目根目录（含 Dockerfile 与 docker-compose.yml）执行
docker compose up --build
# 浏览器打开
http://localhost:8000
```

- 容器内多阶段构建：Node 22 构建 React+TS 前端 → Python 3.12 + FastAPI 运行；
  FastAPI 直接托管 `frontend/dist`，单端口 8000 提供页面与 `/api`。
- SQLite 数据与全部协商/签署事实持久化在宿主机 `./data/platform.db`（compose 卷挂载 `/app/data`）。
- 容器自带健康检查 `GET /api/health`。
- 停止：`docker compose down`（数据保留在 `./data`）；彻底重置：`rm -f data/platform.db*` 后重新启动。

### 方式 B：本地开发/运行（容器内已预装指定运行时）

```bash
# 一键脚本：建 venv、装依赖、类型检查+构建前端、启动 FastAPI（监听 0.0.0.0:8000）
bash scripts/start_local.sh
# 然后访问 http://localhost:8000
```

或手动分步：

```bash
# 后端（Python 3.12）
cd backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv/bin/uvicorn app.main:app --app-dir . --host 0.0.0.0 --port 8000

# 前端（另开终端；Node 22）
cd frontend
/opt/node-22/bin/npm install --registry=https://registry.npmmirror.com \
  --cache /tmp/cc-npm-cache --no-audit --no-fund
/opt/node-22/bin/npm run typecheck   # 可选：TS 严格检查
/opt/node-22/bin/npm run build       # 产出 dist，由 FastAPI 托管
# 开发热更新模式：npm run dev（Vite 5173，已把 /api 代理到 127.0.0.1:8000）
```

> 本环境 npm 默认缓存 `/home/node/.npm` 对当前用户只读时，安装请加 `--cache /tmp/cc-npm-cache`。

启动后：

- 平台首页（React）：<http://localhost:8000/>
- FastAPI 自动 OpenAPI 文档（本项目为全栈，非强制，但已附带）：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/api/health>

---

## 二、测试账号（本地模拟，密码统一 `demo1234`）

| 角色 | 用户名 | 身份 | 主要权限 |
| --- | --- | --- | --- |
| 采购经办 | `officer` | 王立业 · 华晟建设采购部 | 起草/编辑条款与变量、提交审核、发送正式稿、撤回提案、采纳回稿、我方接受、定稿、**发起签署** |
| 法务 | `legal` | 李慎言 · 法务部 | 记录**内部私域**风险与修改意见、出具法务结论；不可见/不进入外部文书 |
| 业务批准人 | `approver` | 赵宏图 · 工程管理中心 | 批准/要求修改（批准绑定工作代次+内容哈希）、确认定稿 |
| 对方模拟账号 | `counterparty` | 陈慕白 · 宏基建设集团 | 查看来件、回读核验、原子应用整稿/变更包、构建回稿、接受/拒绝、清基线 |
| 授权签署人 A | `signer_a` | 林墨 · 华晟建设（A 方签署人） | 在「我的待签」逐人确认冻结全文后签署 |
| 授权签署人 B | `signer_b` | 周衡 · 宏基建设（B 方签署人） | 同上 |
| 授权签署人 C | `signer_c` | 沈律 · 宏基建设（B 方签署人） | 同上 |
| 签署代理 | `proxy` | 许代 · 华晟建设（代理） | **仅授权较低金额**（示例上限 100 万）；高额合同不能由其签 |
| 主体管理员 A | `admin_a` | 郑衡 · 华晟建设（主体管理员） | 核准 A 方授权签署人/可签金额事项/起止日 |
| 主体管理员 B | `admin_b` | 高远 · 宏基建设（主体管理员） | 核准 B 方授权签署人/可签金额事项/起止日 |

登录页提供全部账号卡片，点击即可一键登录；前端把 `account_id` 存于 localStorage 并以
`X-Account-Id` 请求头标识会话（纯本地模拟，无真实鉴权体系）。

**建议人工走查路径（协商）**：用 `officer` 打开种子合同《宏基建设产业园一期工程施工合同（协商稿）》
→ 提交审核 → 换 `legal` 记录风险并清风险 → 换 `approver` 批准 → 回 `officer` 发送整稿/变更包 →
换 `counterparty` 进入「对方收件模拟端」应用、查看差异、发起回稿或接受 →
双方接受同一哈希稿 → `approver/officer` 在「定稿预览」确认定稿并还原历史接受。

**建议人工走查路径（签署）**：用 `officer` 在「合同工作台」点「一键准备签署演示」（建一张双方已接受、但尚未签署的合同并核准示例授权）→ 进入该合同「签署办理」→ 发起签署（选组织模式、勾选必签人、设定顺序/最早可签日/可签窗口，如 C 设 `0,5`）→
用 `signer_a/signer_b/signer_c` 登录到「我的待签」逐人确认全文后按推进日历签署 → 回 `officer` 在签署办理页推进日历、签齐核验归档；再切 `admin_a/admin_b` 撤回授权或做签后核查，验证异常路径。也可直接进入顶部「演示与自检」页一键复现全部规定场景。

---

## 三、题目要求的落实方式（协商部分）

### 1. 稳定条款身份、显式引用与具名变量

- 每条条款有合同内稳定 `id`（如 `cl_breach`、`ip_c4`，新建条款可用 UUID/自定义 id）；
  页面上的“第 N 条”永远由**当前顺序**推导。中间插条、上下移、重排都不改旧 id。
- 正文只认两种显式标记，结构化解析，**不做全文同义词搜索猜测**：
  - 变量：`⟦v:key⟧`，渲染为“值+单位”。`amount`/`term` 变量在模型与校验中保证
    **只有一个明确值与单位**（数值校验、单位必填）；所有使用位置由标记解析并列出来源条款。
  - 引用：`⟦r:条款id⟧`，渲染为“第N条《标题》”，N 实时按顺序计算；重排后标签变化被显式列为受影响引用。
- 删除被引用定义不会静默清理引用：残留 `⟦r:已删id⟧` 产生 `E_DANGLING_REF`，
  提交审核/发送被 `INTEGRITY_BLOCKED` 阻断；必须改写引用或恢复定义后才能生效。

### 2. 两种文书交换规范（`app/protocol.py`）

- **整稿包 `format=full`**：自足携带规范化完整 Doc（标题/双方/全部变量/全部条款）+
  `document_hash`（规范化 JSON 的 sha256）。对方无需旧文件即可核全文；代价是每轮重复未改段落，
  对照页会逐字符给出实际差异，可发现夹带的未列变化。
- **变更包 `format=delta`**：只携带 `baseline{content_hash, clause_ids, variable_keys}` 与
  稳定操作 `ops`（`add/update/delete/reorder/var_set`）及 `result_hash`。
  应用时在深拷贝上执行并收集**全部**问题；基线哈希不符、目标缺失、重排集合不一致、
  结果哈希不符或校验失败 → 返回 `ATOMIC_APPLY_FAILED(422)` 并列全部问题，
  **原稿与基线不变，绝不应用半份组合**。
- 首轮发送强制整稿建立共同基线；对方清除基线后增量被 `E_BASELINE_MISSING` 拦截，
  必须补送自足完整稿并回读核验后才能继续。
- 所有包都经过“真实生成 → 序列化 → 重新解析 → 应用/重建 → 哈希比对”的回读核验。

### 3. 审核闸门与私域隔离

- 状态机：`drafting → negotiating → ready_to_finalize（双方同哈希接受齐备）→ finalized`，
  另有 `terminated`（任一方退出）。
- 发送正式稿的硬闸门：① 工作稿完整性无 error；② 存在与**当前 `work_revision` + 当前内容哈希**
  匹配的 `decision=approved` 审核轮次。批准后任何编辑使代次/哈希变化，批准自动失效。
- 法务备注/审核记录只在内部详情接口返回；对方视角接口只含交换包、公开接受/拒绝与外部事实时间线；
  文书包载荷、快照文档、下载内容在生成侧就不含备注。授权签署人视角仅见签署所需最少信息。

### 4. 接受绑定确定稿、历史可还原、改稿另开协商

- 接受必须指向一方持有的、哈希自洽且校验通过的完整快照；下载/查看包只写 `package_downloaded` 事实，
  不产生接受；没有“同意某评论即接受全约”的路径。
- 就绪判定取合同最新快照哈希 `H*`，要求 A、B 两侧都存在对 `H*` 的接受；齐备才置 `ready_to_finalize`。
- 任一方之后发送新版/回稿使哈希变化，状态回到 `negotiating`；旧接受行保留并标记 `superseded`。
- 定稿记录绑定 `a_acceptance_id`、`b_acceptance_id`、定稿文档哈希；定稿后编辑/发包被冻结。

### 5. 并发与撤回/退出

- 发包接口用 `BEGIN IMMEDIATE` + 合同 `work_revision` 乐观锁（请求带 `base_revision`）：
  两个会话同时出具正式版时恰好一个成功，另一个收到 `409 WORK_REVISION_CONFLICT`。
- 双方面未齐备接受时可撤回 outbound 提案；任一账号可退出协商，合同 `terminated` 后写操作冻结。

### 6. 规定规模与字数口径（真实计量，非估算）

规模电池用 100 条、每条 Python 码点长度恰好 100 的语料，五轮每轮改两条：

| 路径 | 初稿 | 五轮 | 条款文字合计 | 包元数据 |
| --- | --- | --- | --- | --- |
| 整稿 FULL | 10000 字 | 每轮整稿 10000 字 ×5 | **60000 字** | 每轮序列化包约 15550 字符（单独统计） |
| 增量 DELTA | 10000 字整稿 | 每轮仅 2 条改文 200 字 ×5 = **1000 字** | **11000 字** | 每轮变更包约 1730 字符（单独统计） |

另测：清除基线后增量被阻 → 补送 **10000 字**整稿回读通过 → 原增量原子应用且结果哈希一致。

---

## 四、题目要求的落实方式（合同签署办理，本版本新增）

签署任务与协商任务彻底分开：**双方经办接受了条款 ≠ 公司授权签署人已经签过；签署页上多一个名字也不证明他签的是这份正文**。

### 1. 主体管理员核准、经办不能自列有权代表（`app/signing.py`）

- 主体、授权签署人、可签**金额上限**与**事项类型**、授权**起止日**只由 `entity_admin` 写入
  （`POST /api/signing/authorizations`）；普通经办调用直接 `403 FORBIDDEN_ROLE`。
- 管理员只能核准**本方**（`entity_side`）的签署人（跨主体核准 `403 FORBIDDEN_ENTITY`）。
- 合同金额取冻结正文中金额变量最大值，与授权 `amount_limit` 比对：**示例代理仅授权较低金额**，
  在 12.8M 合同上作为必签人发起即 `403 AMOUNT_EXCEEDS_AUTHORIZATION`。

### 2. 正式发起须冻结双方已接受的完整文字及组成

- 发起前要求双方就**同一哈希**接受齐备（`NOT_BOTH_ACCEPTED` 否则拒绝）；冻结来源=双方同哈希接受的确定稿快照。
- 发起时保存：规范化冻结正文、`frozen_hash`（与协商 `doc_hash` 同口径 sha256）、可读全文、
  正文总字数、附件组成清单（名称+sha256）。每个流程有独立编号（`SIGN-<code>-…`）+ 独立冻结摘要——
  **同合同号不能证明同文**。

### 3. 逐人展示可读全文、本人签署、模拟端保存四要素

- 签署人签署前必须提交其看到的**冻结全文摘要** `seen_doc_hash`，且必须等于流程 `frozen_hash`；
  缺失/不符 → `422 TEXT_NOT_CONFIRMED`（**只输入姓名、收到提醒、下载文书都不算签署**）。
- 签署由本地模拟端保存：**签署人 + 签署时刻 + 冻结内容摘要 + 动作号**（`action_no`），并另存
  模拟签名摘要 `signature_digest`（仅本地模拟，非真实证书签名）。
- **回执未知按原动作号查询**：`GET /api/signing/actions/{action_no}` 返回真实端内记录，不创建第二次签；
  同一 `client_ref` 重复回执幂等返回原动作。

### 4. 两种同文组织与"实际可签时间由推进日历+账号动作产生"

- **追加签署本 `joint`**：固定顺序在同一文件追加，后签者须等前一份文件（`PREVIOUS_SIGNATURE_MISSING`）；
  各人看到先前签署，最终一本文书。
- **独立同文副本 `separate`**：每个必签者签发一份同文副本，可并行签署；完成时逐副本核同文与权限，
  完整完成时**保留全部副本清单**（`copies_manifest_json`）。
- 每个必签人可设**最早可签日 / 可签窗口**（如 C 设 `0,5`）；签署是否可发生由**推进日历**（`POST …/advance`）
  与**账号动作**共同决定，**不由模式写死两个完成日期**。
- 样例口径实测：三名必签者 A/B/C；追加模式 A 第0日、B 第1日、C 可第0或第5日——因须等前序，实际走第5日窗口，
  **最早第5日齐**；独立副本 C 第0日、A 第1日、B 第2日并行，**最早第2日齐**。两路`earliest_complete_day`
  都由真实动作产生，`earliest_possible_day` 仅作对照。
- 若某签署人不再可签，两路均保持**"未齐"**（`completion_status.complete=false` + 原因），
  **绝不用经办接受补齐**。

### 5. 异常路径（`signing_anomalies` 场景实测）

- **签前撤权**：撤销授权后其不能再新签（`AUTHORIZATION_REVOKED`），流程保持未齐。
- **签后范围不足**：主体管理员 `POST …/scope-flag`→流程 `blocked`，**停后续归档并保留已签事实**，
  交主体核查，**平台不自认定真假合同**。
- **独立副本混另版本**：标记某副本内容不符（`defective`）→**单列不合格并通知重签**；
  **其他人对原文的真实已签事实不删除**；重签同文副本后可齐备。
- **取消后旧页签署**：取消流程后旧流程/旧动作不能再签（`PROCESS_NOT_OPEN`），已签动作标记 `void` 但事实保留。
- **签署期间改一字/一附件**：须另建文本、重新确认、发起**新流程**（新冻结摘要、标注取代旧流程），
  原签**不迁移**。

### 6. 签齐核验与完成组成

`POST /api/signing/processes/{pid}/finalize` 仅在**真实端内记录 + 当前有效流程 + 确切冻结文字**三者同时证明
齐备时才生成完成记录：保存 `completion_digest`（冻结摘要 + 各动作号 + 副本清单组合）、
`earliest_complete_day`（真实动作产生的齐备日）与完整副本清单；任何一项不满足即 `409 SIGNING_NOT_COMPLETE` 并列出全部原因。

### 7. 规定规模（100KB 冻结正文 vs 300KB 重复副本）

`signing_scale` 场景用 1000 条×100 字＝**100,000 字**冻结正文：追加签署本最终一本文书 100,000 字；
独立副本三份各 100,000 字，正文**重复 300,000 字**，签署记录另计；100KB 正文上的签署动作仍绑定同一确切摘要。

### 8. 签署相关页面

- `Authorizations`（主体管理员）：核准/撤回授权、可签金额事项、起止日、代理上限与口径说明。
- `MySigning`（授权签署人）：跨合同「我的待签」，显示可签窗口/顺序/是否现在可签，进入签署办理。
- `SigningProcess`（双路由）：
  - `/contract/:cid/signing`：该合同签署总览 + 正式发起（选组织模式、勾必签人、设顺序/最早可签日/可签窗口）。
  - `/signing/:pid`：单流程办理——冻结全文（逐人可读渲染）、必签人/授权依据、签署动作（回执按动作号查询）、
    副本清单（标记不合格/重签）、完成组成与核验；签署人「阅读全文并签署」弹窗强制勾选确认；
    经办/管理员可推进日历、停归档交核查、取消流程、签齐归档。

---

## 五、验证方式与**实际执行结果**

本仓库交付前已在当前容器内实际执行以下验证（结论只描述实际跑过的结果）：

1. **后端进程内协议/场景电池**
   ```bash
   cd backend && .venv/bin/python -m app.verifier
   # 结果：overall_ok=True，100/100 checks 通过，11 个场景全部 PASS，退出码 0
   ```
   覆盖：规模双路字数与回读/基线补全（20）、偷换交付日定义+原子反例（8）、删定义悬空拦截与解决（6）、
   插条旧位置稳定合并（7）、并发出具乐观锁（3）、泄露扫描与越权（5）、接受后再改/还原/再定稿（10）、
   撤回与退出（5）、**签署①主体授权/冻结/双组织/代理金额/回执/未知查询（21）**、
   **签署②撤权/范围不足/副混版/取消/改字另开（9）**、**签署③100KB 与 300KB 副本计量（5）**。
   原始报告可在 `POST /api/demo/verify` 的 JSON 中查看（页面「演示与自检」按钮同一入口）。

2. **HTTP 端到端（对运行中的 uvicorn，含真实外部视角）**
   ```bash
   # 先启动后端（见上），再：
   /opt/python-3.12/bin/python3 scripts/verify_http.py http://127.0.0.1:8000
   # 结果：43/43 PASS，HTTP_VERIFY_ALL_PASS，退出码 0
   ```
   含：健康检查、无账号 401、全部账号登录与错误密码 401、`/api/demo/verify` 100/100、
   以 `counterparty` 账号扫描泄露演示合同的详情/列表/全部包/下载原文均无 `LEAK-MARKER`、
   对方写法务备注/改条款 403、SPA 与构建资源托管 200；
   **签署办理 HTTP 全链路**：主体管理员核准 A/B/C → 经办擅自授权 403 → 发起冻结 → 未确认全文 422 →
   A 签署（动作号）→ 重复回执幂等 → 按动作号查询 → C 抢先于 B 409 → 推进日历 B/C 依次签署 →
   签齐核验归档（完成日 D+4=2026-12-11）→ 签署人「我的待签」可见本人流程。

3. **前端工程**
   ```bash
   cd frontend && npm run typecheck   # tsc --noEmit，退出码 0
   cd frontend && npm run build       # vite build 成功：index.js ~306 kB(gzip 99 kB)，CSS ~22.6 kB
   ```
   构建产物由 FastAPI 托管并经 curl 验证 `/`、`/authorizations`、`/my-signing`、`/demo`、
   深链 `/signing/:pid` 与 `/contract/:cid/signing`（SPA 回退 200）、`/assets/index-*.js` 可访问。

4. **后端编译**：`python -m compileall backend/app` 通过；Docker Compose 配置为标准 v3 兼容语法
   （本评测容器内无 docker 二进制，未在本机执行 `docker compose build`；Dockerfile 按
   Node 22 Alpine + Python 3.12 Slim 多阶段编写，依赖源已按环境约束配置镜像）。

> 说明：当前工作区 `data/platform.db` 保留了一次完整自检后的数据库；在「演示与自检」页运行全部自检会重置并重建带
> `demo_tag` 的场景合同与签署数据，不影响种子合同与手工创建的合同。删除 `data/platform.db*` 重启即恢复仅种子状态。


---

## 六、目录结构

```
/workspace/167-feature-3
├── Dockerfile                 # 多阶段构建（前端 build + FastAPI 运行）
├── docker-compose.yml         # 一键启动 + 数据卷 + 健康检查
├── .dockerignore / .gitignore
├── README.md
├── scripts/
│   ├── start_local.sh         # 本地一键启动（venv+npm+build+uvicorn）
│   └── verify_http.py         # HTTP 端到端验证（stdlib，零额外依赖）
├── data/                      # SQLite 事实库（运行时生成，compose 卷挂载）
├── backend/
│   ├── requirements.txt       # fastapi / uvicorn[standard] / pydantic
│   └── app/
│       ├── main.py            # FastAPI 路由、异常处理、SPA 托管、/docs
│       ├── db.py              # SQLite schema（含签署表）、连接、账号与种子
│       ├── protocol.py        # 协议引擎：标记/校验/渲染/diff/包生成/原子应用/三方合并/规模语料
│       ├── services.py        # 业务状态机、权限闸门、事务、角色塑形、接受/定稿
│       ├── signing.py         # 合同签署办理：主体授权/冻结/模拟签署/双组织/完成组成/异常
│       └── verifier.py        # 100 项自检电池（11 场景：协商 8 + 签署 3 + 双路计量）
└── frontend/
    ├── package.json / vite.config.ts / tsconfig.json / index.html
    └── src/
        ├── main.tsx / App.tsx / auth.tsx / api.ts / protocol.ts / download.ts / types.ts / styles.css
        ├── components/        # ui、DiffView、Toast
        └── pages/             # Login Contracts Editor Review Inbox Compare Final Demo
                               # Authorizations MySigning SigningProcess（签署办理）
```

---

## 七、主要 API（完整契约见 `/docs` OpenAPI）

- 认证：`GET /api/accounts`（含 10 个本地账号与 entity_side）、`POST /api/auth/login`、`GET /api/me`（请求头 `X-Account-Id`）
- 合同：`GET/POST /api/contracts`、`GET /api/contracts/{id}`（按角色塑形，含 signer 视角）、
  `POST /api/contracts/{id}/exit`、`GET .../timeline`、`GET .../readiness`、`GET .../acceptances`
- 编辑：`POST /api/contracts/{id}/clauses`、`PATCH/DELETE /api/contracts/{id}/clauses/{clid}`、
  `POST .../clauses/{clid}/move`、`POST .../clauses/reorder`、
  `POST/PATCH/DELETE /api/.../variables[...]`、`GET .../validation`、`GET .../working-diff`
- 审核私域：`POST .../review/submit`、`POST .../notes`、`PATCH /api/notes/{nid}`、
  `POST /api/reviews/{rid}/legal-decide`、`POST /api/reviews/{rid}/approve`
- 交换：`POST .../packages`（body `{format:"full|delta", base_revision, note}`）、
  `GET /api/packages/{pid}`、`GET /api/packages/{pid}/download`、`POST /api/packages/{pid}/apply`、
  `POST .../inbox/clear-baseline`、`POST .../baseline-request`、
  `POST .../counter-reply`、`POST .../full-reply`、`POST /api/packages/{pid}/reject`、
  `POST /api/packages/{pid}/adopt`、`POST .../withdraw/{pid}`
- 接受/定稿：`POST .../accept`（body 可带 `snapshot_id`）、`POST .../finalize`
- 版本：`GET .../snapshots`、`GET /api/snapshots/{sid}`、`GET .../compare/{left}/{right}`
- 自检：`POST /api/demo/reset`、`POST /api/demo/verify`、`POST /api/demo/scenario/{name}`
- 签署授权（主体管理员）：`GET /api/signing/authorizations[?entity_id=A|B]`、
  `POST /api/signing/authorizations`（body `{entity_id, signer_account_id, scope_kinds, amount_limit?, valid_from, valid_to, note?}`）、
  `POST /api/signing/authorizations/{aid}/revoke`
- 签署发起/推进：`POST/GET /api/contracts/{cid}/signing/processes`（body `{org_mode:"joint|separate", required:[{entity_id,signer_account_id,sign_order,available_day?,available_windows?,authorization_id?}]}`）、
  `GET /api/signing/processes/{pid}`、`GET /api/signing/processes/{pid}/frozen-text`、
  `POST /api/signing/processes/{pid}/advance`（body `{days}`）
- 签署动作：`POST /api/signing/processes/{pid}/sign`（body `{seen_doc_hash, client_ref?, scope_kind?, receipt_unknown?}`）、
  `GET /api/signing/actions/{action_no}`（未知回执按原动作号查询）、`GET /api/signing/my-queue`（签署人待签）
- 副本/异常/归档：`POST /api/signing/processes/{pid}/copies/defective`、`.../copies/reissue`、
  `.../scope-flag`（签后范围不足停归档交核查）、`.../cancel`、`.../finalize`（签齐核验归档）
- 演示：`POST /api/signing/demo-setup`（一键准备可交互的签署演示：已接受合同 + 示例授权）

错误响应统一为 `{ok:false,error:{code,message,details}}`，典型状态码：401 未登录、403 角色越权/
批准缺失/授权不足（`FORBIDDEN_ROLE`/`FORBIDDEN_ENTITY`/`NO_ACTIVE_AUTHORIZATION`/`AMOUNT_EXCEEDS_AUTHORIZATION`/`AUTHORIZATION_REVOKED`）、
404 不存在、409 并发冲突/基线缺失/状态冲突/双方已接受/签署顺序或日历未到（`PREVIOUS_SIGNATURE_MISSING`/`SIGNER_NOT_AVAILABLE_YET`/
`PROCESS_NOT_OPEN`/`SIGNING_NOT_COMPLETE`）、422 完整性阻断、原子应用失败、未确认全文（`TEXT_NOT_CONFIRMED`）
（`details.problems` / `details.reasons` 列出全部问题）。

---

## 八、故障排查

- **8000 端口被占**：`fuser -k 8000/tcp`（或 `pkill -f "uvicorn app.main:app"`）或换端口 `bash scripts/start_local.sh 8010`。
- **npm EACCES（/home/node/.npm 属主 root）**：所有 npm 命令加 `--cache /tmp/cc-npm-cache`。
- **pip 慢**：已按环境配置使用清华源；Dockerfile 内通过 `PIP_INDEX_URL` 指定。
- **想重置全部演示数据**：页面「演示与自检」→ 运行全部自检（只清 `demo_tag` 合同与签署数据）；
  或停止服务后删除 `data/platform.db*`，重启自动建表并播种全部本地账号与种子故事合同。
- **签署人登录后看不到内部工作台**：这是预期——授权签署人请用「我的待签」；经办/管理员在合同工作台「签署办理」。
- **签署人暂不可签**：检查「最早可签日 / 可签窗口」与当前推进日历（`D+`）；经办在签署办理页点「推进日历 +1 天」。
- **前端开发模式跨域**：`npm run dev` 的 Vite 已配置 `/api → http://127.0.0.1:8000` 代理；
  生产模式由 FastAPI 同源托管，无跨域问题。

---

## 九、说明与边界

- 本平台为课程/评测用本地模拟系统：全部合同条款、主体、金额、期限与交易安排均为**虚构商业约定**，
  不推断真实法定效力。
- 合同签署由**本地模拟签署端**完成：只保存签署人、时刻、冻结内容摘要与动作号，并另存模拟签名摘要；
  **不接入真实证书、不代用户操作真实签名、不推断真实电子签的法律有效性**。
- 签署流程在协商之上独立建模：协商的"接受"、签署页上的姓名/提醒/下载均**不构成签署**；
  一份合同号也**不能证明同文**——每个签署流程有独立编号与冻结摘要。
