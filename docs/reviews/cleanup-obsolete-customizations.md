# 过时定制清理与兼容修复

- 审查日期：2026-12-07。
- 基线：fork main `03246e41c17837f4be01591f5d1c5a93c107bf0b`，版本 `2.0.2-nekocloud.1`。
- 对照：上游 v2.0.9 `8da9365a8d80de2357f629db7fd86786c47f847a`。
- 本次仅采用已确认问题的局部修复，不合入 v2.0.3 起的整个统一 Rust 管线，不变更版本号或部署。

后续已将上游 v2.0.16 完整合入本清理分支，并继续保留仍有效的 fork 修复；本页记录的局部清理是该合并的前置提交。新增审查与验证见 [v2.0.16 合并记录](upstream-2.0.16.md)。

## 已清理与修复

1. **旧 StickyRouter 竞态增量**：`src/server.mjs` 的唯一生产实例以 `stateless: true` 构造，存储方法提前返回，原 fork PG 写队列、删除屏障及读取 token 均不在该路径执行。将 `src/lib/pool/sticky-router.mjs` 恢复为上游 v2.0.2（与 v2.0.9 相同），只删除五组专属竞态测试及其辅助函数。保留类本身、会话 key 提取、其余存储测试和 PostgreSQL fixture。
2. **失效的账号故障冷却设置**：采用上游 `d8bef985a`。删除 `gemini.failover.account_cooldown_ms` 默认值、界面、类型及归一化字段；旧配置和旧 PATCH 仍可接受，加载与合并时忽略该键。真实生效的 `quota_cooldown_ms` 继续保留并校验。
3. **错误的行为说明**：采用上游 `02d64546e`，另修正 `PANEL_API.md` 的同类旧段落。usage 隐藏开关开启时遮罩注入系统提示词并扣除注入 token；每日会话限制豁免续接、管理员诊断及服务端摘要压缩续接，新子代理会话与普通探测受限。未改变运行时规则。
4. **商品预览落后于后端**：采用上游 `9acefc19c`。预览协议接收并校验 `access_pass`，画布展示一次性使用权、赠送期限、月度扩展报价及老用户豁免，下载区对齐现有系统安装与离线包入口。追加复查发现固定套餐与使用权并存时，预览误用最小自定义扩展报价，现按实际选择的 SKU 区分固定套餐、自定义扩展和单独使用权，并同步续费说明。此项修复仅涉及预览。
5. **凭证刷新失败分类缺失**：采用上游 `bdd29933a` 的分类和回归断言，保留 fork `verification_required`、`location_unsupported` 及特定 `account_ineligible` 原因的可恢复分类。HTTP 400 凭证刷新失败上报 `auth_error` 和约 600 秒冷却，普通请求错误仍归为 `client4xx`。相关历史测试改用已有的隔离 PostgreSQL helper，避免使用已移除的 SQLite 运行时。
6. **Rust 路径缺少用量关联协议**：在数据面及 Shadow 分派前，将严格协商 `x-vm2api-usage-link: 1` 的 HTTP 请求流式转发给 Node。重复或其它值不视为协商，和 Node 合并重复头后的语义一致。保留 Node 的关联元数据及终止帧失败保护；不在 Rust 复制整套本地工具续接实现。

## 保留的有效定制

- Gemini 用量关联及取消、终止写入失败的结算保护。
- 请求 schema 错误归因、诊断字段脱敏与可恢复账号资格分类。
- 额度缓存负证据、同毫秒冲突及驱逐水位保护。
- 安装器原子替换与恢复、SQLite 080 到冻结上游 084 的离线追平保护，以及网络 UID/槽位兼容。

## 验证

- 后端定向回归共 **330 项通过**：StickyRouter 54、failover-runner 131、pool-scheduler 15、Gemini 路由配置 9、调度状态 27、上游错误分类 75、用量关联协商 1，以及四种协议和零 token 工具续接的用量关联集成回归 18。凭证刷新分类回归在修复前已复现 `client4xx` 错误分类，修复后通过。
- 前端定向回归共 **77 项通过**：`gemini-config-pane`、`crag-preview`、`crag-preview-channel`、`crag-preview-field`。其中新增 13 项套餐报价回归，覆盖固定套餐与使用权并存、自定义扩展开关、默认选择、售罄/下架/未定价选项及不可续费说明；修复前先运行的 12 项中有 11 项失败，修复后全部通过。`tsc -b --pretty false` 和修改文件的 Prettier 检查通过。
- Rust 网关在 CI 指定的 **Rust 1.86.0** 下通过全部 **21 项测试**（14 个 unit、5 个已有 e2e、2 个新增 integration），`cargo fmt --check` 与 `cargo clippy -p gateway-bin --all-targets --all-features --locked -- -D warnings` 通过。新增回归验证请求体首块到达 Node 后才继续上传，覆盖原生与 Shadow 模式、两种 messages 路由、元数据透传、重复协商头以及请求计数释放。
- 当前 stable 工具链的相同 21 项测试也通过；其严格 Clippy 被未改动的 `gateway-store/cache.rs:713,991`、`migrations.rs:121` 中的新增 lint 阻断，因此本次以仓库 CI 固定工具链结果为准。
- 后端首次运行时，临时测试 PostgreSQL 的 512 MB tmpfs 被默认 WAL 配置写满，导致部分 fixture 初始化失败。仅在本次隔离测试环境使用临时 compose override 增大空间、限制 WAL，随后完整重跑受影响的 failover-runner 及 pool-scheduler 并通过。未修改项目 compose 配置；测试容器和网络已移除。
- 本次未运行全仓库测试、完整构建或部署；以上结果对应本次修改涉及的定向回归。
