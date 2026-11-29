# v1.4.292-nekocloud.1 release integration

## Scope and resolution

The release merges upstream stable `v1.4.292` (`15ed27ce`) with the reviewed local
Gemini account/error/usage-link fixes. It includes the fork's previously merged
v1.4.287–v1.4.291 changes. Upstream dev's unreleased PG/Redis Phase B (`292743b1`)
is used only as the base for contribution PRs and is not part of this release.

Codex conflicts use upstream #2223's request counter, configuration cache and
health cache. The additional orphan-kernel fix reuses that counter and authenticates
the caller's existing release handle instead of adding a second activity module.
It retains verified pidfd migration, overlap protection, per-VM serialized ensure,
and protection against background startup killing another request's only seat.
The two manual integration points in `handle-codex.mjs` and `server.mjs` are a
request handle and a project path respectively; no Phase B runtime code is copied.

The Gemini panel implementations remain identical to the earlier reviewed fix.
The fork-specific usage-link remains local and precedes terminal frames for all
four native streaming protocols. Existing fork release configuration and normal
request-log diagnostics are retained.

## Upstream contributions

All six independent PRs target upstream `dev`, start from `292743b1`, and contain
only their associated fix and regression coverage:

- [#2229](https://github.com/dofastted/vm2api/pull/2229): preserve host error controls and original worker identity.
- [#2230](https://github.com/dofastted/vm2api/pull/2230): honor non-retryable session conflicts.
- [#2231](https://github.com/dofastted/vm2api/pull/2231): preserve nested SSE retry controls.
- [#2232](https://github.com/dofastted/vm2api/pull/2232): preserve tenant isolation after import/delete failure.
- [#2233](https://github.com/dofastted/vm2api/pull/2233): validate and serialize panel account mutations.
- [#2234](https://github.com/dofastted/vm2api/pull/2234): safely recycle detached Codex kernels after handover.

Each PR passed its own core and targeted tests, including a failing regression on
the unmodified upstream base. The final Codex adaptation received an independent
review and a real UDS long-stream reproduction: background ensure preserved both
the stream and its owning process. No new P1/P2 findings remained in that review.

Upstream automated review then identified a stale OAuth license snapshot in the
import compensation path. Seat restoration now reads current host state instead
of the pre-release snapshot. A regression verifies actual rebinding after release
and confirms that an already-deleted environment is not recreated or rebound.

## Local release validation

- Backend core: 224 passed on the final combined code.
- Seventeen Gemini, panel, VM, quota and scheduler regression files: 266 passed.
- Seven Codex/transport/handover files: 116 passed, one real-binary loopback test
  skipped because this checkout lacks its pinned `bin/` executables. UDS fake
  process lifecycle and continuous-response tests executed and passed.
- Total distinct Node tests: 606 passed and one skipped.
- Frontend core: 100 passed; four affected frontend files: 33 passed.
- TypeScript and Vite production build passed.
- Python host shard and license-alignment checks passed. Modified JavaScript
  formatting and Git whitespace/conflict checks passed.

Backend checks point `KIN_SCHEDULER_BIN` at the existing Rust 1.86.0 build; the
upstream stable update does not modify scheduler Rust sources. Codex tests run
without the local npm proxy environment. No test or security check was weakened.

Full-suite, local ARM and production/model-account validation were not performed.
Release artifacts and architecture smoke tests are handled by the tag-triggered
release workflow. This release does not deploy or change production account state.
The Gemini host must be updated and restarted alongside the control-plane image.
