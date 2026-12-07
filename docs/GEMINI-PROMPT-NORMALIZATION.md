# Google 提示词处理

Google OAuth 请求使用上游的统一处理流程：四种入站协议先经
`canonicalizeInboundForAntigravity` 规范化，再检查准入条件，然后发送到支持对应协议的 worker。
不再叠加 fork 的原生提示词改写入口。

## 保留的上游配置

「系统设置 → Google 提示词配置」继续提供：

- `official_full` / `zero` 提示词方案。
- 全局系统提示词 `craggemini_system_prompt`。
- `auto` / `strict` / `off` 清理模式 `craggemini_prompt_normalization`。
- 上游入站系统提示词策略 `craggemini_inbound_system_mode`（`default` / `strict_pure` / `keyword_replace`），以及关键字规则 `craggemini_system_prompt_rules`。

身份与宿主标签处理、控制字符清理、对话中段系统消息折叠、协议字段规范化和长度准入，
均采用当前上游实现。全局提示词按上游规则幂等合并；调用方系统指令不再由 fork 迁入首条用户消息。
Gemini API Key 通道保持上游行为。

## 已移除的 fork 扩展

旧 fork 自定义字面/通配符规则、AM 兼容预置、身份与工具描述的独立开关、注入区范围、规则执行顺序和上下文旁加载已移除。上游新规则使用独立配置字段，不自动导入旧 fork 规则。
对应旧配置字段不再参与请求处理：

- `craggemini_normalize_identity`
- `craggemini_sanitize_tool_descriptions`
- `craggemini_prompt_injection_scope`
- `craggemini_prompt_rewrite_order`
- `craggemini_prompt_rewrite_rules`
- `craggemini_prompt_sideload`

已有配置中的这些字段可保留，但不会生效。
既有历史消息里的旁加载文本仍是用户消息内容，不自动提升回系统角色。

工具参数别名防碰撞、按历史 schema 还原参数及生成参数兼容处理采用上游实现；fork 仅保留上游尚未提供的可选用量关联、请求 schema 错误归因与终止帧发送失败保护。
协议细节见 [PROTOCOL.md](PROTOCOL.md)。
