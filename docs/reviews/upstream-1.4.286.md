# 上游 v1.4.286 合并与子代理审查

基线：fork main `b184a2b5`；合入上游 main `dfd9cf47`（最新正式版 v1.4.286）。
日期：2026-11-29。v1.4.287 当时仅在 dev / 发布 PR 中，本次未纳入。

## 合并范围

此前 9 个上游 PR（#2105–#2112、#2148）均已合并。Gemini scheduler、converter、Node scheduler-runtime、quota helper 与上游完全一致。去除已并入上游的重复工具/额度测试，保留 fork 的 usage-link、正常日志诊断、发布地址配置和历史版本记录。

三位子代理分别审查 Gemini 协议、Rust/Node 调度与 KVM/fleet、合并差异。未发现冲突解决引入的新问题；以下 3 项来自上游新增路径，初审由隔离模拟请求复现；后续已修复，复审结果见下节。

## 修复与独立复审

三项均已修复：Responses 使用 namespace/name 元组校验声明和选择约束，裸名或带点名称不能作为命名空间别名；Chat 收集并验证 legacy function_call，聚合参数并保留非流式 function_call 格式；fleet reconcile 在跳过/重建前核对请求标签与实际缓存，返回真实缓存标识并单列 requested_tag。

两位独立复审子代理分别审查协议与 fleet 修改，未发现新的阻塞问题。协议新增 4 个矩阵回归在修复前确认失败，覆盖两个工具类型、选择模式、命名空间、流式/非流式和非法调用；fleet 回归同样在修复前确认失败，覆盖两类标签、dry-run、镜像过期、无效/有效拉取及正常跳过。

修复后定向集 254 项通过，核心集 224 项通过，格式/语法/diff 检查通过。此前合并阶段前端/Rust 构建和测试结果仍适用，本次未修改相关源码。未进行生产环境验收。

以下保留初审问题及复现条件，供追溯。

## P2：Responses 原生透传未严格区分工具 namespace（已修复）

位置：`src/lib/gemini/scheduler.mjs` 的 `nativeToolContract`（约 968–974 行）与 `recordResponsesToolItem`（约 1419–1435 行）。

同时声明 safe.run 和 unsafe.run，指定 `tool_choice={type:'function',namespace:'safe',name:'run'}`。原生上游返回 `{type:'function_call',name:'run',namespace:'unsafe'}` 后，公共 `/v1/responses` 仍返回 HTTP 200 和 unsafe 调用。

原因是允许集合同时加入裸名 run，响应校验又只检查 item.name，没有将 namespace 纳入身份。应按完整 namespace/name 校验，并为无 namespace 工具保留单独的合法匹配。

## P2：Chat 原生透传忽略旧式 function_call 响应（已修复）

位置：`src/lib/gemini/scheduler.mjs` 原生 Chat 分支（约 1686–1725 行）。

请求使用受支持的 legacy `functions` / `function_call`，上游返回 `delta.function_call`，consumer 仅收集 `delta.tool_calls`，没有记录旧式函数名/参数。最终把有效工具调用判为无可见输出，公共 `/v1/chat/completions` 返回 HTTP 502 `upstream_empty_stream`。

请求契约仍明确支持 legacy functions，因此应补齐对应响应处理，或在原生选择阶段将其路由到支持该响应的路径。已有转换路径不应因此退化。

## P2：fleet reconcile 可将旧缓存误报为请求版本已更新（已修复）

位置：`src/lib/vm/fleet-reconcile.mjs` 的 `isSlotCragUpToDate`（39–41 行）。

缓存 release_tag 为 v1.4.274，槽已安装该缓存 payload；请求 `cragTag:'v1.4.286', pullCrag:false`。返回 `ok:true`、`skip/up_to_date`，结果 crag_target.release_tag 却是 v1.4.286，实际安装次数为 0。

expected_tag 分支只比较安装记录与缓存 payload/version，未确认缓存 release_tag 与目标版本一致。应先验证缓存目标，不一致时明确报告需要拉取或版本已变化。

## 验证及限制

- Gemini、工具契约、额度集成、正常日志诊断与 usage-link：最终 210 项通过。
- 核心 `test:ci`：224 项通过。
- 其他 18 个上游相关测试文件：306 通过、1 失败、11 取消、2 跳过。CRAG shop 的 SQLite reservation 用例在 `saved` 为空时解构失败，后续 11 项取消；在干净的 dfd9cf47 工作树中重跑同一文件，失败、取消名称和数量完全相同。未将其归因为本次合并，也未将这些项计为通过。
- Rust：133 项通过；前端：206 个文件、1337 项通过，TypeScript/Vite 构建通过；安装脚本：9 项通过。
- 三项 review 复现通过模拟 provider/缓存触发，不代表生产环境验收。原生 usage-link 终止帧顺序曾被检查，但尚未证明导致实际丢链，因此不列入确定缺陷。
- 上述为合并阶段验证结果；修复后复审已完成。发布另由 Release 工作流验证，不代表生产部署或验收。

## 商店测试环境复核

初始 shop 失败已确认是测试环境：本机 `/tmp` 为 tmpfs，订单私钥存储拒绝非持久文件系统；默认 umask 002 又令部分临时子目录成为 775，触发订阅私有存储保护。使用 `/home/alec` 下 ext4 的 700 临时目录作为 TMPDIR，并仅在测试子 shell 设置 umask 077 后，`crag-shop.test.mjs` 17/17 全部通过（无失败、取消、跳过）。未修改业务源码或放宽存储保护。日志 `/tmp/vm2api-286-shop-ext4-private.log`。该环境问题不阻塞本次发布。
