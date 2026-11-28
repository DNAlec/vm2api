# 上游 v1.4.274 合并审查

日期：2026-11-29。仓库：DNAlec/vm2api。
基线：fork main `d24117d2`，合入上游 main `5deba27f298b23b93d49621259f9854fafc0e668`。

初审发现以下两项兼容性问题；2026-11-29 已修复，并完成针对性复查。下文保留初审复现条件作为问题背景。

修复结果：

- 原生透传使用本轮原始请求的工具声明和选择约束验证响应，不使用历史工具或归一化别名扩大授权。校验覆盖声明、NONE、指定名称/允许列表，以及正常完成却缺少必需工具调用。合法 wire 数据与签名保持原样，MAX_TOKENS 仍按截断完成处理。
- 违规工具在转发对应帧前拒绝；Gemini 含文本的最终帧等待校验后再转发。已输出内容时发送协议错误且不发送正常结束标记。所有本地工具错误按 request_protocol 归因，上游伪造同名错误仍按真实上游故障处理。
- 每轮推理前使用最新 host 额度投影复核，耗尽时释放当前租约（aborted），返回 quota 错误。未派发的重试不增加 attempt_count；恢复额度后可立即再次请求。
- 10 个定向测试文件共 153 项通过，包括两协议流式/非流式、合法工具及签名、历史工具拒绝、同账号重试、真实 Rust 租约容量和额度恢复。新增核心回归在修复前代码上验证失败（4 个原生工具场景、2 个零额度重试场景）。
- 语法、Biome 格式与 git diff 检查通过。再次代码审查未发现本次修改的新增阻塞问题。本轮未重新执行前端或 Rust 全套测试，二者源码未修改；未进行生产部署验收。

## P1：原生透传绕过工具响应校验（已修复）

位置：`src/lib/gemini/scheduler.mjs` 的 `consumePassthroughStreamResponse` 及其调用处。

上游新增的 Anthropic / Gemini 原生透传不经过 `createGeminiRestoreTransform`，也未接收或检查当前声明的工具集合、指定工具和 required 约束。Anthropic `tool_use`、Gemini `functionCall` 被直接记录并转发，结束时仅检查可见输出等条件。旧转换路径中的校验仍存在，但不能覆盖原生路径。

复现使用现有 `gemini-foundation.test.mjs` 的原生 Anthropic fixture：

1. 保留唯一声明的工具 `Read`，请求添加 `tool_choice: {type: 'any'}`。
2. 上游返回纯文本并正常 `end_turn`。流式与非流式请求均成功，非流式返回 HTTP 200；应触发本地 `gemini_tool_call_required`。
3. 上游改为返回未声明的 `Delete` 工具调用。非流式仍返回 HTTP 200，响应 content 中包含 `Delete`；应在输出工具帧之前拒绝。

影响：本次升级后，支持原生 wire 的节点失去之前的强制工具调用和声明工具保护。Gemini 路径通过代码检查确认存在同类缺口；上述动态复现覆盖 Anthropic。

建议：在保持原始 wire 数据、thought signature 和历史消息的前提下，为透传增加基于本轮声明及选择约束的响应校验；沿用本地错误标记和 request_protocol 归因。补充两协议、流式与非流式回归。

## P2：保留租约重试时未复核刷新后的零额度（已修复）

位置：`src/lib/gemini/scheduler.mjs` 的重试循环及 same-account retry 分支。

额度筛选在请求开始进行，acquire / switch 的前后也会检查，但同账号短重试保留已有 Rust 租约，直接 continue。下一轮从请求初始 `itemByEnvId` 读取账号，不检查最新额度快照，因此避开了调度器准入复核。

动态复现使用 `gemini-quota-runtime-integration.test.mjs` 的真实 Rust 调度器 fixture：

1. 单账号 Gemini quota 剩余 0.5，开启 `gemini.failover.max_account_switches: 1`，重试等待设为 0。
2. 首轮返回瞬态 SSE 502 前，将 quota 刷新为 0，调用 `invalidateCatalogCache()` 和 `catalog()`；确认 `listEnvironments()` 已显示 0。
3. 请求仍对同账号发起第二次推理，provider 调用计数为 2，并在第二轮模拟成功后返回成功。

影响：账号额度归零后仍可能继续收到同一请求的重试，违背 fork 的零额度自动停止派发行为。新请求及 acquire / switch 检查不受此复现影响。

建议：每次实际推理前（包括持有租约重试）使用最新额度快照复核；耗尽时释放租约并返回 quota 错误，或按当前可用账号切换，避免制造节点级健康惩罚。

## 初始合并验证范围

- 定向 Node 回归：794 项通过、1 项跳过；包含 fork 工具校验、额度准入与真实 Rust 集成，以及本次上游相关调度、缓存、日志、协议与风控测试。
- Rust：132 项通过。
- 前端：206 个文件、1336 项测试通过；TypeScript / Vite 构建通过。
- 合并手工修改的 6 个 JS 文件 Biome 格式检查通过。
- 两项额外复现独立于上述通过的回归集；它们验证缺陷确实存在，不能视作缺陷已修复。
- 未连接真实 PostgreSQL 的集成测试（迁移 011/012、PgLogWriter、retention）被跳过；未执行生产切流、真实上游推理或性能基准。
