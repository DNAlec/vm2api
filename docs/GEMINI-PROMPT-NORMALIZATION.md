# Google 提示词清理

Google OAuth 节点在发送前统一处理 Anthropic Messages、OpenAI Chat、OpenAI Responses 和 Gemini 原生请求，以及转换后的 Gemini 请求。原生协议保留原消息角色和字段结构，不通过协议转换来清理文本。Gemini API Key 通道仍只做原有传输卫生处理。

在「系统设置 → Google 提示词配置」可设置：

- 清理模式：`auto`（默认）、`strict`、`off`。沿用已有内置规则；关闭时也停用自定义规则，系统字段的控制字符与计费元数据清理仍保留。
- 工具描述开关：默认开启，只处理工具描述，不改工具名、参数 schema、调用参数或工具结果。
- 自定义规则：默认空，按配置顺序做字面替换，不使用正则；可限定提示词、工具描述或两者。提示词范围包括 system/developer、instructions，以及用户消息中的已识别指令段；不会对普通用户正文作任意替换。

对应 `routing.compatibility` 配置：

```json
{
  "craggemini_prompt_normalization": "auto",
  "craggemini_sanitize_tool_descriptions": true,
  "craggemini_prompt_rewrite_rules": [
    {
      "id": "client-label",
      "pattern": "LegacyClient",
      "replacement": "ProjectClient",
      "scope": "prompt",
      "enabled": true
    }
  ]
}
```

每条规则使用唯一的 1–64 位字母、数字、下划线或连字符 ID。最多 32 条；匹配文本最多 512 字符，不能为空白；替换文本最多 2048 字符，空字符串表示删除。单次请求所有字段共享 10000 次匹配、32768 字符新增量预算，超限返回本地 400，不发送、不重试或切换账号。禁用规则不参与处理，但仍需满足配置格式。

自定义规则保护 fenced code 和行内反引号示例。助手历史、工具调用与结果、签名推理、图片及 cache_control 保留；全局提示词作为系统字段前置，不降为 user 消息。重试从原始请求重新处理，同一段文本不会因重试累积替换。规则是顺序执行的，后续规则可以匹配前一条规则产生的文本。

请求日志的 `hop_meta.prompt_normalization` 记录模式、命中的规则 ID、作用范围和字符变化，不包含匹配文本或替换文本。日志中其他已有的正文捕获选项仍由原配置控制。

未加入删除安全约束、敏感词混淆或伪装系统权威的侧载行为。现有出站预览展示提示词层级；实际命中情况以请求日志为准。Go protofront 在当前 Gemini 路由只提供诊断结果，实际发送使用 Node 清理路径，本次不扩展 Go 的影子转换器。
