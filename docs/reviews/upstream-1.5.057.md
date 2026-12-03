# 合并上游 1.5.057

- 上游：`e84811c4`（`upstream/main`）。
- fork 合并前：`b1f45479`（本地 `main`）。
- 按要求优先采用上游实现，`VERSION` 使用 `1.5.057`，保留双方发布历史；不另行发布 fork 版本。

## 合并取舍

- 采用上游集中式 Gemini 错误策略、Rust 调度状态、默认思考强度、会话净化、ACP 准入及协议字段规范化。
- 采用上游流终态、累积用量、Responses 完成帧补全和本地输出上限处理；保留 fork 在终止帧之前输出用量关联信息的能力。
- 保留 fork 提示词配置、规则及上下文旁加载、原生采样参数、工具参数别名防碰撞和按历史定义还原参数的能力。与上游新增的协议规范化、传输字符清理及思考强度注入对接；测试跟随上游的驼峰字段及本地 400 错误分类。
- 保留 fork 独立环境网络及升级恢复逻辑。兼容上游新增的 agy 最低版本与状态能力检查。
- 将解析确认的参数 schema 错误归因接入上游集中式错误策略，避免把请求错误误计为账号故障。

## 验证

- 后端核心 `test:ci` 通过。
- 55 个相关后端测试文件中，54 个通过（包括使用新编译调度器重跑的 quota 集成测试）；剩余安装探测文件的两项失败已在独立导出的原始上游源码中复现。
- 合并后再次运行 Gemini 原生协议契约、调度状态和跨协议转换测试，均通过；原生协议契约 191/191。
- quota 集成测试使用 `KIN_SCHEDULER_BIN=scheduler/target/debug/kin-scheduler`：19/19。本地 `bin/kin-scheduler` 是旧版本，不适用于新版集成测试。
- Go：worker/protofront 的 race 测试，以及 api-kernel/redact 全部测试通过。
- Rust：`cargo test --workspace --locked` 通过。
- Python：环境网络 14 项测试及宿主原生 smoke 通过；维护 smoke 要求 root 隔离环境，本次未执行。
- 前端使用与 CI 一致的 pnpm 10，锁文件安装成功；全量测试 1493/1494，类型检查和生产构建通过。
- 修改过的 JavaScript 语法检查及 `git diff --check` 通过。

## 上游基线失败

- `gemini-maintenance-install-contract.test.mjs` 的 `trusted` / `internal-symlink` 探测测试，在当前非 root 环境下同样失败。
- `web/src/features/logs/live-logs.test.tsx` 中空缓存写入值的 HTML 断言失败；在原始上游源码下为同一断言失败。

未部署，未推送远程仓库。
