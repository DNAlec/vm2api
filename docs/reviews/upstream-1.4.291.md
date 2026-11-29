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
