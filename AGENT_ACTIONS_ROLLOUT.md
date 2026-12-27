# Action Agent 灰度上线手册（草案确认制任务创建）

本手册描述如何分阶段启用「自然语言 → 任务草案 → 浏览器预检 → 用户确认 → 审批 → 调度执行」链路。
核心原则（代码层已强制执行，运营层也不得绕过）：

- 大模型只负责理解和生成方案，不直接执行写操作；
- 角色、账号、Profile 和权限一律由后端解析和校验（重名/缺失时返回候选让用户选择，绝不猜测）；
- 浏览器可以自动准备，但必须显示状态并记录审计（Profile 事件 + AuditLog）；
- 真实任务必须经过用户确认（plan_hash 校验）和审批（ApprovalRequest）；
- Worker 执行前会再次检查权限、审批、暂停/取消状态、浏览器与账号锁；
- 暂停 ≠ 取消；发布/上传/结果确认阶段拒绝暂停；
- 幂等：`agent-action:{run_id}`（任务）、`template:{id}:{isoformat}`（周期实例）；
- Web Scheduler 是唯一任务调度入口（模板实例化有分布式锁 + 冲突检查）；退役的 Hermes Cron 脚本不再安装或修改外部计划任务。
- `backend/app/tools/hermes_*` 仅作为历史兼容代码保留，不在 Skill 注册表、Worker 路由或调度链路中；新任务统一走 Selenium/BitBrowser/Edge CDP 适配器。

## 功能开关

| 环境变量 | 默认 | 作用 |
| --- | --- | --- |
| `AGENT_ACTIONS_ENABLED` | `false` | 总开关。关闭时 `/agent/actions/*` 全部返回 403 |
| `GLOBAL_DRY_RUN` | 见部署 | 全局 Dry Run；为 true 时任务不落真实执行且免审批 |
| `AGENT_ACTIONS_PREPARE_ENVIRONMENT` | `false` | 草案阶段默认是否自动准备浏览器环境（前端也可按次勾选） |
| `AGENT_ACTION_DRAFT_TTL_MINUTES` | `30` | 任务草案最长确认时间，过期后必须重新生成方案 |
| `REQUIRE_APPROVAL_FOR_POST / _REPLY / _LIKE` | 见部署 | 各任务类型的审批开关 |
| `ALLOW_EXISTING_TOOL_EXECUTION` | `false` | Worker 是否允许真实外发执行 |
| `EMERGENCY_STOP` | - | 一键停止外部写入 |
| `BROWSER_PREPARE_MAX_ATTEMPTS` | `3` | 浏览器预检重试次数 |
| `BROWSER_PREPARE_RETRY_BASE_SECONDS` | `1` | CDP 轮询退避基数（1/2/4 秒） |
| `BROWSER_PREPARE_OPEN_WAIT_SECONDS` | `5` | 打开 Profile 后首查等待 |

## 灰度阶段

每阶段建议观察 1–2 个工作日，验证清单全部通过后再进入下一阶段；
任一阶段出现异常可直接回退到上一阶段（回退只需改环境变量并重启 API，已创建的任务不受影响）。

### 阶段 0：只读预览（现状）

```
AGENT_ACTIONS_ENABLED=false
```

- 现有只读智能体（任务环境 / 数据内容 / 运营建议）不受任何影响。
- 前端「智能体工作台」不出现「任务创建」模式入口的可操作卡片（发送会得到 403 提示）。
- 验证：跑全量后端测试（当前 212 项）通过；`GET /health` 正常。

### 阶段 1：开启草案预览（仍不创建任何任务）

```
AGENT_ACTIONS_ENABLED=true
GLOBAL_DRY_RUN=true
```

- 前端选择「任务创建」模式，输入如「每天晚上10点让 Leah Morgan 发布一条视频」。
- 验证清单：
  - SSE 依次出现 `status`（intent/role/plan）与 `draft` 事件，前端渲染确认卡片；
  - 角色名写错时返回 `ROLE_NOT_FOUND`（附候选）；重名返回 `ROLE_AMBIGUOUS`；
  - 缺时间时 `missing_fields` 包含 `local_time`，卡片出现警告且无「确认创建」按钮；
  - 显式「北京时间」优先于角色地区；US 角色默认 `America/New_York`（跨夏令时正确）；
  - 点击「确认创建」→ 因 Dry Run 免审批直接生成 `pending` 任务（消息：任务已创建，将于 … 执行）；
  - 点击「取消」→ run 状态 `rejected`，数据库无新任务。
- 数据库抽查：
  ```sql
  SELECT id, status, prompt_version FROM agent_runs WHERE prompt_version = 'action-v3';
  SELECT action, resource_type, created_at FROM audit_logs WHERE action LIKE 'agent.action.%' ORDER BY created_at DESC;
  SELECT count(*) FROM tasks WHERE idempotency_key LIKE 'agent-action:%';
  ```

### 阶段 2：开启浏览器自动预检

```
AGENT_ACTIONS_ENABLED=true
GLOBAL_DRY_RUN=true
AGENT_ACTIONS_PREPARE_ENVIRONMENT=true
```

- 前端可按次勾选「自动准备浏览器」；开启后草案阶段出现 `environment` 事件与提示
  「已自动打开浏览器环境，尚未执行任何发布操作。」
- 验证清单：
  - Profile 已打开 → 复用 CDP（`attempts=1`，不重复打开）；
  - BitBrowser 关闭 → `BITBROWSER_UNREACHABLE`；Profile 不存在 → `PROFILE_NOT_FOUND`；
  - 连续 3 次 CDP 未就绪 → `CDP_NOT_READY`，并写入失败审计；
  - `browser_profile_events` 每次预检都有记录；`browser_profiles.last_health_at` 更新；
  - 卡片「重新检测浏览器」按钮可独立触发 `POST /roles/{role_id}/environment/prepare`。
- 回退：`AGENT_ACTIONS_PREPARE_ENVIRONMENT=false`。

### 阶段 3：真实任务 + 审批（Dry Run 关闭）

```
AGENT_ACTIONS_ENABLED=true
GLOBAL_DRY_RUN=false
REQUIRE_APPROVAL_FOR_POST=true   # 回复/点赞按需
ALLOW_EXISTING_TOOL_EXECUTION=true
```

- 确认卡片「确认创建」后任务进入 `pending_approval`，消息为「任务已创建，等待审批」。
- 验证清单：
  - 审批人在「审批中心」批准后任务转 `approved`，调度器（`TASK_DISPATCHABLE_STATUSES = pending|approved`）
    在到期后将其置为 `queued` 并投递 Worker；
  - 未审批的任务到期**不会**被调度（阶段 1 的历史 bug 已修复并有回归测试覆盖）；
  - 篡改校验：确认时携带错误 `plan_hash` → 409「任务方案已变更，请重新生成后再确认」；
  - Worker 侧再次校验审批；`EMERGENCY_STOP` 打开时任务被跳过。
- 观察期：先 1 个角色 × 1 个一次性任务，成功后再放开周期模板（daily/weekly/interval）。

### 阶段 4：真实发布

- 仍保持单角色、单任务小流量；`x.post.publish` 进入 publishing/uploading 阶段后：
  - 前端暂停按钮置灰，接口返回 409「任务已进入发布或结果确认阶段，暂不能暂停…」；
  - 不确定结果转 `needs_review`，人工在 X 核验后走确认发布。
- 验证暂停/恢复语义：
  - `pending/queued` 任务可暂停（queued 会尽力 revoke Celery 消息），恢复后回原状态；
  - 周期模板暂停保留 `next_run_at/last_run_at`，恢复时过期时间自动推进到下一档；
  - Worker 对 `paused` 任务返回 `TASK_PAUSED` 跳过结果，不会“复活”任务。

### 阶段 5：多账号并发

- 逐步加入更多角色（建议每次 +1）。
- 验证清单：
  - 同一 Profile 并发预检被 `browser_prepare:{profile_id}` 锁串行化或返回 `PROFILE_BUSY`；
  - 同一账号已有浏览器任务时，模板实例化因 `account_active` 冲突被跳过并写审计
    `task_template.dispatch_skipped`；
  - 重启 API/Worker 后无重复实例化（幂等键 `template:{id}:{isoformat}`）。

### 阶段 6：多智能体与任务可观测性验收

- Supervisor 只输出受注册表约束的路由、依赖和置信度；只读建议链路按「状态 → 数据 → 内容/分析并行 → 建议汇总」协作，所有分支通过结构化 handoff 传递证据，不共享并发数据库会话。
- 自然语言任务方案由 `action-graph-v1` 的解析、角色/地区解析、计划构建、浏览器预检、校验节点串联完成；浏览器预检独立运行在 `browser-graph-v1` 子图中，便于复用、观测和回滚；只有用户确认且 `plan_hash`、草案 TTL 校验通过后才会创建任务。
- 只读请求记录 `readonly-graph-v2`，每次 AgentRun 记录 Graph 版本；结构化 handoff 持久化到 `agent_handoffs`，可通过 `GET /agent/runs/{run_id}/handoffs` 复盘跨 Agent 证据链。
- Skill 注册表维护风险等级、所需权限、是否依赖浏览器、最大重试次数和幂等范围；Harness 负责工具白名单、外部执行开关、审批和账号级隔离，Worker 仍执行最终权限与资源锁校验。
- 任务生命周期追加写入 `task_execution_events`，可通过 `GET /tasks/{task_id}/execution-events` 查询；SSE `/tasks/{task_id}/events` 同时推送最新事件，便于刷新页面后恢复进度。
- Agent 工作台展示运行 Graph 版本、路由置信度和 Supervisor 选择的 Agent；用户可按运行实例展开 `agent_handoffs`，查看跨 Agent 的证据传递顺序。
- Prometheus 指标至少包含路由决策、Agent handoff、节点耗时、工具结果和浏览器会话重试五类指标。

## 回滚

| 现象 | 动作 |
| --- | --- |
| 草案生成异常/模型故障 | `AGENT_ACTIONS_ENABLED=false`（规则解析器仍可用，但入口关闭最稳妥） |
| 浏览器预检不稳定 | `AGENT_ACTIONS_PREPARE_ENVIRONMENT=false` |
| 误创建任务 | 草案未确认 → 前端「取消」或 `POST /agent/actions/{run_id}/reject`；已创建 → 审批拒绝或 `POST /tasks/{id}/cancel` |
| 执行异常 | `EMERGENCY_STOP=true` 停止全部外发；个别任务用暂停/取消 |
| 全量回退 | 回到阶段 0 配置；数据库无需回滚（0017–0019 均为追加式元数据/事件迁移，向后兼容） |

## 上线前检查

- [ ] Alembic 升级到当前版本 `0025_user_token_versions`（包含 Agent 图元数据、任务/分析派发租约、记忆语义槽位和可撤销令牌版本）；
- [ ] 后端全量测试通过（`conda run -n yunyinxing-ops python -m pytest tests/ -q`，以实际收集数量为准）；
- [ ] 前端 `npm run build` 通过；
- [ ] BitBrowser 本地 API 可达且角色 Profile 均已绑定；
- [ ] Redis 可达，Worker 和 Web Scheduler 已启动；
- [ ] 运维知晓 `agent.action.*`、`task.paused`、`task.resumed`、`task_template.paused/resumed`、
      `browser_environment.prepare_*` 审计事件，以及 `task_execution_events` 生命周期事件的含义。

## 本次改造执行状态

- 代码阶段 0–6 已完成：Supervisor、只读协作、Action Graph、Browser Graph、Skill/Harness、handoff 持久化和 Graph 版本均已落地；本轮又补齐密钥隔离、Worker 心跳续租、分析派发租约、记忆冲突治理、能力开关和令牌撤销。
- 前端工作台已展示 Graph 版本、路由置信度和跨 Agent handoff；生产构建已通过。
- 数据库迁移已在临时 SQLite 空库从基线升级到 `0025_user_token_versions`；交付环境仍需执行 `alembic upgrade head`。
- 当前仍处于阶段 0/1 的安全状态：BitBrowser API 尚未监听 `127.0.0.1:54345`。启动 BitBrowser 并绑定角色 Profile 后，按照阶段 1 → 2 → 3 的顺序继续灰度。
