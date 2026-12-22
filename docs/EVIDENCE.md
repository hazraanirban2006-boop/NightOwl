# NightOwl Evidence Index

All timestamps are UTC unless noted. Local `logs/` and generated coverage/scanner files are intentionally excluded from Git.

## Completed Integration Cycle

- **Verified revision:** `b2807415916943223d815f5e5a06d95cc41eed9b`
- **Cycle ID:** `f70ee446-f512-47c0-ac6c-8f9434af5caa`
- **Started:** `2026-12-21T10:55:20.837838+00:00`
- **Completed:** `2026-12-21T11:05:14.030389+00:00`
- **Audit log:** `logs/monitor_events.jsonl`
- **Saved cycle result:** `logs/integration_cycle_result_20261221T110514Z.json`
- **State checkpoint:** `logs/monitor_state.json`

Verified fields from the completed audit event and saved result:

| Stage | Result |
|---|---|
| Repository scan / deterministic analysis | Completed; 13 deterministic findings |
| Tirion | `completed`, exit `0`, session `sess_e26e86051fedeba2`, 330,422 ms |
| Source handoff | `tirion_source_handoff_evidence=true`; manifest covered `src/quality/rules.py` and `src/quality/prioritizer.py`, no missing files |
| Omega | `completed`, exit `0`, structured `true`, session `f6166fdc-8b5a-4580-a3c2-181e128afa79`, 195,484 ms; reviewed both requested files |
| SonarCloud analysis | `completed`, exit `0`, revision `b2807415916943223d815f5e5a06d95cc41eed9b`, 65,969 ms |
| Quality Gate | `PASSED` (`QUALITY GATE STATUS: PASSED`) |
| Overall workflow | `workflow_status=completed`, no failed stage, no monitoring evidence error |

SonarCloud project: https://sonarcloud.io/dashboard?id=hazraanirban2006-boop_NightOwl

## Quality Gate Coverage Incident and Fix

The first repeat unattended cycle at revision `b2807415916943223d815f5e5a06d95cc41eed9b` failed the real SonarCloud Quality Gate at `2026-12-21T11:16:14Z`. The preserved failure event in `logs/frozen-validation/logs/monitor_events.jsonl` (cycle `2a8ddd41-64a6-463f-a5d9-195fce555df6`) records `QUALITY GATE STATUS: FAILED` and the SonarCloud condition `new_coverage=0.0 < 80` (actual local coverage report was 86.59%).

Root cause: `coverage.xml` had been generated with `<source>...\src</source>`, so its class paths were `main.py`, `agents/evidence.py`, etc. SonarScanner's project source root is the repository root with `sonar.sources=src`, so the report did not match indexed files and SonarCloud measured 0% coverage. This was a real coverage-report integration defect, not a gate change.

Fix at revision `56e74ce4bf68ae6333b023137bc52ce9329f53e7`:

- Regenerated `coverage.xml` from the repository root with `python -B -m coverage run --source=src -m pytest -q` and `python -B -m coverage xml -o coverage.xml`; paths are now `src/main.py`, `src/agents/evidence.py`, etc.
- Added `coverage` to `requirements.txt` and coverage generation steps to `.github/workflows/sonarqube-cloud.yml`.
- Preserved the previous report in `logs/coverage_before_path_fix_20261221/`.
- Real standalone SonarCloud scan at `56e74ce` returned `PASSED`, exit `0` (`logs/sonar_coverage_fix_check_20261221T112025Z.json`). SonarCloud API at that analysis reported `new_coverage=86.1` (threshold `80`) and overall `coverage=86.6`.

## Test Evidence

- Targeted SonarScanner tests: `15 passed, 5 subtests passed`
- Full suite at latest verified revision: `156 passed, 1 warning, 49 subtests passed`
- Warning is the existing Starlette `TestClient`/`httpx` deprecation warning; no test failures.

## Six-Hour Unattended Validation

### Attempt 1 (stopped after genuine gate failure)

- **Revision:** `b2807415916943223d815f5e5a06d95cc41eed9b`
- **Checkout:** `logs/frozen-validation`
- **Launched:** `2026-12-21T11:06:10Z`
- **Outcome:** preserved real failed cycle at `sonarqube_cloud_quality_gate` due to the coverage-path defect above; stopped at `2026-12-21T11:17:46Z`. Logs and launcher exit remain in place as failure evidence; no completed checkpoint was written.

### Attempt 2 (stopped after clone coverage-source mismatch)

- **Frozen revision:** `56e74ce4bf68ae6333b023137bc52ce9329f53e7`
- **Frozen checkout:** `logs/frozen-validation-v2` (clean clone plus ignored `coverage.xml` copied from the worktree)
- **Launched:** `2026-12-21T11:20:57Z`
- **Outcome:** first cycle failed at `2026-12-21T11:29:55Z`; logs are preserved in `logs/frozen-validation-v2/logs/`. Root cause: the copied `coverage.xml` contained the absolute `<source>` path of the worktree, not the scan checkout, so SonarScanner parsed the report but indexed no matching covered paths and the real gate failed (`new_coverage=0.0 < 80`). Standalone scans from the worktree passed only because that path matched the worktree.

Verification of the fix for isolated checkouts: inside `logs/recovery-validation`, regenerating `coverage.xml` in place made `<source>` equal to the clone root, and a standalone SonarCloud scan of that clone at revision `56e74ce` returned `PASSED`, exit `0` (`logs/sonar_clone_coverage_check_20261221T113412Z.json`).

### Attempt 3 (final validation run)

- **Frozen revision:** `56e74ce4bf68ae6333b023137bc52ce9329f53e7`
- **Frozen checkout:** `logs/frozen-validation-v3` (clean clone; `coverage.xml` generated inside the clone from its own tests with local `<source>` path)
- **Launched:** `2026-12-21T11:34:51Z`
- **Actual elapsed duration:** `LAUNCHER_STARTED=2026-12-21T11:34:50.9845132Z` (`17:04:50.984 IST`) to `LAUNCHER_PYTHON_EXIT=0 AT=2026-12-21T17:34:51.0853088Z` (`23:04:51.085 IST`) = **6h 00m 00.101s** (21,600.101 s).
  - Measurement note: `monitor_process.log` first line (`11:34:51.161Z`) to final exit line (`17:34:50.965Z`) spans 5h 59m 59.804s; the in-process 6.0-hour timer was armed before the first log line, and the launcher/process wall-clock window exceeds 6 hours.
- **Configured interval:** 300 seconds between cycles; 1,800 seconds between scheduled full reviews; 6.0-hour graceful duration limit (timer at 6.0h; any active cycle finishes before exit)
- **Launcher PID:** `4280`; monitor Python child PID `30568` (parent `.venv` shim PID `33384`)
- **Logs:** `logs/frozen-validation-v3/logs/monitor_events.jsonl`, `logs/frozen-validation-v3/logs/monitor_process.log`, `logs/frozen-validation-v3/logs/unattended_stdout.log`, `logs/frozen-validation-v3/logs/launcher_events.log`, `logs/frozen-validation-v3/logs/monitor_state.json`
- **Audit status:** Read-only audit verdict: **PASS**, not flawless. The detailed audit report is retained locally as ignored validation evidence (`logs/frozen-validation-v3/FINAL_SIX_HOUR_AUDIT.md`) and is not published in Git; the complete verified results are documented in this file.
- **Final status:** **COMPLETED — six-hour requirement PASSED**
- **Cycle outcomes:** 13 started cycles: **8 successful integrated cycles** and **5 failed Tirion review attempts**; **40 heartbeats**; 66 total events. All 8 completed cycles record Tirion `completed` (exit `0`), Omega `completed` and structured (exit `0`), SonarCloud `completed` (exit `0`) with Quality Gate `PASSED` at revision `56e74ce4bf68ae6333b023137bc52ce9329f53e7`, and no monitoring evidence error.
- **Tirion failures:** all 5 failed cycles stopped at `tirion_review` with Tirion exit `143` (`SIGTERM`) after ~365–371 seconds; Omega and SonarCloud were not reached. Failures ended at `11:40:59Z`, `15:42:43Z`, `15:53:49Z`, `16:05:01Z`, and `16:16:11Z`.
- **Automatic recovery:** After each failure, the same monitor process continued unattended without human intervention or process restart, starting the next cycle about 5 minutes later. It recovered with real PASSED cycles at `16:30:53Z` (22:00:53 IST) and `17:09:45Z` (22:39:45 IST). A single launcher start/exit record and a single monitor start/lock/stop record confirm no restart occurred.
- **Heartbeat continuity:** 40 heartbeats from `11:56:49.407762Z` to `17:34:46.211140Z` (last heartbeat `23:04:46.211 IST`), nominal 300-second cadence between cycles; the largest inter-heartbeat gap (3,855.987 seconds) spans the four consecutive failed cycles and the recovering successful cycle. Event timestamps are strictly increasing and every started cycle has a terminal `completed`/`failed` event.
- **Graceful shutdown:** The configured 6.0-hour duration limit requested a graceful stop. `monitor_process.log` records `NightOwl monitoring stopped.` at `17:34:50.959Z` and `Unattended monitor process exiting.` at `17:34:50.965Z`; `unattended_stderr.log` is empty; the launcher recorded exit code `0`; no unexpected termination or crash occurred.
- **Final state:** `completed_cycles=8`, `last_successful_scan` and `last_successful_review` = `2026-12-21T17:09:45.788232Z`, `last_successful_hash=f0dd00c5d54ceedd2b0daffabece386cf237d40075432cb0201781c0b6645a20`, consistent with the 8 completed events.
- **Verified vs. not independently verified:**
  - **Verified from frozen logs and state:** elapsed duration, event and heartbeat counts, 8 real PASSED integrated cycles, 5 genuine failed cycles, automatic recovery without human intervention, graceful duration-limit shutdown with launcher exit code `0`, and final state/hash consistency. SonarCloud Quality Gate `PASSED` on revision `56e74ce` is recorded in every completed cycle event.
  - **Not independently verified by the six-hour log audit:** the live remote SonarCloud dashboard was not re-queried during that read-only log audit; the gate result above is taken from recorded event evidence. In addition, the docs-only commit `e54513612938d2aee2ccae99411013b8e180e18d` and subsequent documentation-only changes are outside the frozen `56e74ce` checkout and have not themselves been six-hour validated or SonarCloud-analyzed.

## Pull-the-Plug Recovery Validation

Performed in the separate safe clone `logs/recovery-validation` at revision `56e74ce4bf68ae6333b023137bc52ce9329f53e7`; the genuine six-hour checkout was not touched. Full extracted evidence: `logs/recovery_validation_summary.json`; pre-kill snapshots: `logs/recovery_abrupt_kill_snapshot.json` and `logs/recovery_incomplete_started_snapshot.json`.

1. **Baseline completed cycle:** Phase 1 launched `2026-12-21T11:53:22Z`. Real cycle `06d0fe64-c917-4963-bac7-58edd25b26b5` completed at `12:01:01Z` (Tirion 268,703 ms, Omega 134,985 ms, Quality Gate `PASSED`), writing checkpoint `completed_cycles=1`.
2. **Abrupt kill during an active agent cycle:** Added supported file `recovery-probe.md` at `12:03:31Z`; repository-change cycle `8f7249fd-76fc-47c1-af51-0784cf33b00f` started at `12:04:02Z`. At `12:04:21Z` the live process tree was force-killed (`Stop-Process -Force`), including the monitor Python process and three live `tirion.exe` descendants. The dying process managed to write a real failed event at `12:04:24Z`; checkpoint `completed_cycles` stayed `1` and `last_successful_hash` stayed at the previous cycle's hash.
3. **Genuine incomplete `started` event and restart:** Phase 2 started at `12:05:06Z`, recorded `started` for cycle `17fb75a6-eee7-4130-a835-424191e97d57` at `12:05:06.738Z`, then the actual monitor Python process (PID `12200`) was force-killed first and its seven live descendants (Tirion/sandbox processes) after it. The event log contains exactly one event for that cycle (`started`) with no completion or failure event, while logs and checkpoint (`completed_cycles=1`) remained intact.
4. **Restart recovery and graceful completion:** Phase 3 launched `12:05:45Z`, acquired the repository OS lock with the preserved logs and ignored the incomplete `started` event. Fresh real cycle `66390117-8ac7-4c7c-a6d8-26d918fed5a7` completed at `12:15:33Z` with Tirion `completed` 367,375 ms, Omega `completed` 145,110 ms, SonarCloud `completed` 74,453 ms and Quality Gate `PASSED`. Final state: `completed_cycles=2`, `last_successful_hash=3954f85afab1eae0ba2779f0b28756a97bba16e3e41d0977f32c4149e21bcc9b`, `last_successful_scan=2026-12-21T12:15:33Z`. Launcher logged `phase=phase3 code=0`; monitor logged graceful stop and exited after the duration timer fired. Event log now has 4 `started`, 2 `completed`, 1 `failed`, 2 `heartbeat` entries; no logs were deleted or truncated.

## Dashboard Verification

- Backend `http://127.0.0.1:8010` served the worktree FastAPI app and frontend `/ui/`; `/health` returned `{"status":"healthy","service":"nightowl-api"}`.
- Live API history returned real frozen-run events; the dashboard showed 13 deterministic findings, honest stage states (pending stages shown as `NOT RUN` until evidence exists), worker status separate from latest cycle status, and a data-URI favicon.
- Error state was exercised through the real UI with a nonexistent path (`Z:/definitely-invalid`), which displayed `Scan failed: The supplied path is not a valid directory.`; the invalid path was then cleared and the valid state restored.
- Automated checks: `tests/test_api.py` passed (`10 passed, 1 warning`); full suite `156 passed, 1 warning, 49 subtests passed`; `node --check frontend/app.js` passed.
