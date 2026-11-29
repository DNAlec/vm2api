# Upstream integration and release review: 1.4.299-nekocloud.1

## Scope and integration

- Previous fork main: 5254a90e, 1.4.292-nekocloud.1.
- Upstream dev: 8caa5494 (v1.4.299 release preparation), including ec660a52 and the Codex kernel lease adaptation b25d4026. At initial validation, the latest published upstream release was still v1.4.298.
- New runtime retry fix: 19a0d4fe, upstream PR [#2253](https://github.com/dofastted/vm2api/pull/2253).
- Pending local Gemini independent network change: 9a8da69b, equivalent upstream PR [#2250](https://github.com/dofastted/vm2api/pull/2250).
- All inspected worktrees were clean. Older local task branches are already present in main or superseded by upstream equivalents; historical prompt/cache branches were not replayed over their current upstream implementations.

The integration retains fork usage-link/diagnostic behavior. Duplicate generic fixes use upstream implementations. The handle-codex merge conflict adopts requestLease: releaseLocalInFlight.kernelLease because the new observability wrapper is not itself the registered kernel lease. Gemini session-conflict tests retain the additional fork regressions. Existing release history is preserved.

## Confirmed finding and fix

CodexRuntimeStore.flush previously requeued failed PG writes without rescheduling a timer. Without another put(), idle account state could remain unpersisted after the database recovered. PG mode no longer writes these hot fields into vm.json.

The fix schedules another attempt at the normal flush interval after the in-flight operation settles. It uses the latest L1 record, respects stop(), and waits for an already running batch before checking whether the dirty set is empty, including during close(). Five regressions cover critical and batched writes, consecutive failures, concurrent updates, stopping, and shutdown waiting. Four fail on the original base; all five pass with the fix.

A second local review checked retry pacing, concurrent writes, timer cancellation, and shutdown. No further actionable findings remained. Upstream PR #2253 CI passed; its Codex review completed with no findings, and Devin Review reported success.

## Validation on the integrated code

- Scheduler and egress builds succeeded.
- Core Node CI: 224 passed.
- Targeted Node regressions: 350 passed, 1 skipped. The skipped root-only maintenance wrapper was covered separately below.
- Real disposable PostgreSQL 18 / Redis 8 containers: 11 passed, including repository parity, online backup/restore, SQLite migration, cross-instance runtime park propagation, OAuth locks, and concurrency/RPM observations.
- Network regression wrapper executed 14 Python cases successfully (included in the Node wrapper count, not 14 additional Node tests).
- Maintenance egress diagnostics: 6 Python tests passed in an isolated root mount namespace. Host shard checks passed.
- Actual network namespace smoke tests passed: slots 8/63/64/255, failure isolation and cleanup, transparent proxy relay with INPUT DROP at slot 255, and offline recovery with live-service refusal and foreign-resource preservation.
- Shell and Python syntax checks, changed JS formatting, and Git whitespace/conflict checks passed.

Environment corrections: the offline recovery trust checks require a root namespace; the initial unprivileged namespace attempt failed and the isolated root run passed. The PG shop parity test requires a supported persistent filesystem and non-group-writable data paths; this host uses tmpfs for /tmp and umask 002, so that test was rerun with a dedicated ext4 TMPDIR and umask 077. No application checks or assertions were weakened.

## Limits and upgrade

No production accounts or hosts were modified. The earlier broad maintenance smoke has a previously established baseline failure (egress_pin_mismatch expected, fetch_failed received); this integration did not rerun or claim to fix that unrelated fixture. Targeted maintenance and real network recovery checks above passed.

Update and restart Gemini host/maintenance together with the control plane. Codex runtime table migrations apply at startup. Pinned binary payloads were not changed by this integration. Release artifacts and amd64/ARM64 image smoke tests are verified by the release workflow.
