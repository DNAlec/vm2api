# 上游 v1.4.274 合并审查

日期：2026-11-29。仓库：DNAlec/vm2api。
基线：fork main `d24117d2`，合入上游 main `5deba27f298b23b93d49621259f9854fafc0e668`。

结论：合并冲突已解决，选定回归测试通过，但新增执行路径存在以下两项已复现的兼容性问题，尚未修复。不能据此认定可直接发布。

## P1：原生透传绕过工具响应校验

位置：`src/lib/gemini/scheduler.mjs` 的 `consumePassthroughStreamResponse` 及其调用处（约 945、1128、1247、2872 行）。

上游新增的 Anthropic / Gemini 原生透传不经过 `createGeminiRestoreTransform`，也未接收或检查当前声明的工具集合、指定工具和 required 约束。Anthropic `tool_use`、Gemini `functionCall` 被直接记录并转发，结束时仅检查可见输出等条件。旧转换路径中的校验仍存在，但不能覆盖原生路径。

复现使用现有 `gemini-foundation.test.mjs` 的原生 Anthropic fixture：

1. 保留唯一声明的工具 `Read`，请求添加 `tool_choice: {type: 'any'}`。
2. 上游返回纯文本并正常 `end_turn`。流式与非流式请求均成功，非流式返回 HTTP 200；应触发本地 `gemini_tool_call_required`。
3. 上游改为返回未声明的 `Delete` 工具调用。非流式仍返回 HTTP 200，响应 content 中包含 `Delete`；应在输出工具帧之前拒绝。

影响：本次升级后，支持原生 wire 的节点失去之前的强制工具调用和声明工具保护。Gemini 路径通过代码检查确认存在同类缺口；上述动态复现覆盖 Anthropic。

建议：在保持原始 wire 数据、thought signature 和历史消息的前提下，为透传增加基于本轮声明及选择约束的响应校验；沿用本地错误标记和 request_protocol 归因。补充两协议、流式与非流式回归。

## P2：保留租约重试时未复核刷新后的零额度

位置：`src/lib/gemini/scheduler.mjs` 的重试循环（约 2493 行）及 same-account retry 分支（约 3474 行）。

额度筛选在请求开始进行，acquire / switch 的前后也会检查，但同账号短重试保留已有 Rust 租约，直接 continue。下一轮从请求初始 `itemByEnvId` 读取账号，不检查最新额度快照，因此避开了调度器准入复核。

动态复现使用 `gemini-quota-runtime-integration.test.mjs` 的真实 Rust 调度器 fixture：

1. 单账号 Gemini quota 剩余 0.5，开启 `gemini.failover.max_account_switches: 1`，重试等待设为 0。
2. 首轮返回瞬态 SSE 502 前，将 quota 刷新为 0，调用 `invalidateCatalogCache()` 和 `catalog()`；确认 `listEnvironments()` 已显示 0。
3. 请求仍对同账号发起第二次推理，provider 调用计数为 2，并在第二轮模拟成功后返回成功。

影响：账号额度归零后仍可能继续收到同一请求的重试，违背 fork 的零额度自动停止派发行为。新请求及 acquire / switch 检查不受此复现影响。

建议：每次实际推理前（包括持有租约重试）使用最新额度快照复核；耗尽时释放租约并返回 quota 错误，或按当前可用账号切换，避免制造节点级健康惩罚。

## 验证范围

- 定向 Node 回归：794 项通过、1 项跳过；包含 fork 工具校验、额度准入与真实 Rust 集成，以及本次上游相关调度、缓存、日志、协议与风控测试。
- Rust：132 项通过。
- 前端：206 个文件、1336 项测试通过；TypeScript / Vite 构建通过。
- 合并手工修改的 6 个 JS 文件 Biome 格式检查通过。
- 两项额外复现独立于上述通过的回归集；它们验证缺陷确实存在，不能视作缺陷已修复。
- 未连接真实 PostgreSQL 的集成测试（迁移 011/012、PgLogWriter、retention）被跳过；未执行生产切流、真实上游推理或性能基准。
