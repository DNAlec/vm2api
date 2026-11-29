# Upstream v1.4.291 integration

## Scope

Merge upstream release `v1.4.291` (`9f8abc76`) and local Gemini panel commits
`23141965` / `388e18fe` into the fork's main history. The upstream release already
contains these panel changes through PR #2214, as well as the native Responses,
legacy Chat and fleet target fixes from PRs #2196–#2198.

## Resolution

- Gemini scheduler, host, quota/evidence helpers, fleet reconciliation and the
  native-tool/fleet regression files match the upstream release exactly.
- Retain fork-specific normal-log diagnostics, negotiated sub2api usage links,
  release owner/link configuration, historical release notes and review records.
- Retain the existing test-fixture corrections for maintenance imports and VM
  statistics queries.
- Use upstream `VERSION` (`1.4.291`); this integration does not create a fork
  release or tag. Preserve prior fork changelog entries below the new upstream
  release entries.

## Validation

- Backend core: 224 passed. Gemini, quota, native tools, panel evidence, request
  logs, maintenance and fork usage-link tests: 288 passed.
- AFO, fleet, Codex, third-party system messages, CRAG subscription, KVM and
  test-chat regressions: 207 passed (719 backend tests in total).
- Web core: 100 passed. Thirteen affected frontend test files: 166 passed.
  TypeScript and Vite production build passed.
- Python host shard, license alignment and maintenance import checks passed;
  additional host evidence/native/resident/import checks ran through Node tests.
- Rust scheduler built with Rust 1.86.0. Fork-specific Node formatting and Git
  whitespace/conflict checks passed.

The initial extended run exposed local test-environment requirements. The Codex
proxy-isolation test passed when run directly without npm's injected
`npm_config_proxy`. CRAG subscription fixtures require persistent storage under
non-group-writable parents and their explicit public-file modes: they passed
89/89 with a private temporary root directly under `/home/alec` and subprocess
umask 022. `/tmp` is tmpfs here, `/home/alec/workspace` is group-writable, and
umask 077 changes the fixtures' requested public modes. No source or security
checks were weakened to pass these tests; the affected modules and tests match
upstream exactly.

No production deployment, model-account probe, release or ARM verification was
performed. Upstream changes the conversation/response binding idle lifetime to
30 minutes and requires updating the Gemini host alongside the control plane.

## Post-merge review fixes

The review identified seven reproducible defects: account-import deletion failures
could remove the old tenant boundary, rejected panel updates could change ownership,
three error-envelope/retry paths could replay non-retryable requests, a successor
controller could retain an obsolete detached Codex kernel, and native streaming
could send the fork's usage-link metadata after the protocol's terminal event.

- Validate panel updates before mutation, preserve ownership on host failures,
  compensate partial changes, and leave uncertain replacements paused. An ambiguous
  delete response must not cause deletion of the only remaining account copy.
- Preserve host worker codes and retry/failover flags through JSON and SSE, including
  nested control fields; honor explicit non-retryability during conflict recovery.
- Identify detached Linux kernels by the listening UDS inode, config argument and
  UID, then signal through a verified pidfd. Unknown owners keep their process and
  socket. Defer recycling during controller overlap and active kernel use.
- Emit negotiated usage-link comments before native terminal frames in Anthropic,
  Chat Completions, Responses and Gemini streams, without duplicating metadata.

Cross-review caught two additional concurrency issues during implementation: panel
rollback could overwrite a concurrent manual pause, and background kernel startup
could mistake another request's seat for its own. Panel mutations are serialized
per environment while preserving scheduler-written quota restrictions. Kernel
recycling must account for actual inference requests rather than only legacy
JavaScript scheduler counters.

### Fix validation and independent re-review

- Core CI: 224 passed. The first run omitted `KIN_SCHEDULER_BIN`; the 48 affected
  tests passed after supplying the already-built scheduler binary.
- Twelve Gemini protocol, host, native stream, panel and request-log files:
  209 passed. Panel mutation and AFO lifecycle files: 26 passed.
- Codex kernel client, slot reload, protocol and reliability: 97 passed across
  the full run and the corrected cancellation-test rerun; handover: 15 passed.
  The cancellation fixture initially omitted the expected `AbortError`; the final
  reliability file passed all 28 tests. Total distinct Node tests: 571.
- Python host shard checks, syntax checks of the changed Python files, Biome
  formatting and Git whitespace checks passed.
- Three subagents cross-reviewed implementations they did not author. Both
  follow-up concurrency findings were fixed and independently reproduced again;
  the final reviews found no remaining P1/P2 findings. A real UDS response stayed
  alive while background startup and recycle checks ran, then the idle kernel
  upgraded successfully. No production or ARM validation was performed.

These fixes are local source changes; they do not create a release or deploy the
control plane or Gemini host.
