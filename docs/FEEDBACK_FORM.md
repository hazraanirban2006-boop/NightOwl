# Feedback Form Answers

Prepared from the actual NightOwl repository and verified execution evidence. Adjust personal/team details only if the form requests them; do not claim six-hour completion unless the final logs prove the full elapsed duration.

## Project name
NightOwl — Autonomous Code Quality Engineer

## Short summary
NightOwl is a local-first code-quality engineer that runs deterministic scans, real Tirion inline code analysis, verified source handoff, real Omega structured review, and SonarQube Cloud quality-gate enforcement under a durable continuous monitor with crash recovery and a live dashboard.

## Problem it solves
Teams need repeatable code-quality checks plus AI review without unbounded agent actions, hidden failures, or lost work after crashes. NightOwl keeps AI review source-scoped and tool-disabled, validates every handoff/result fail-closed, enforces an independent SonarQube Cloud Quality Gate, and persists timestamped cycle/heartbeat evidence with checkpoint recovery.

## Technology stack
Python 3.12, FastAPI, Uvicorn, Pydantic, vanilla HTML/CSS/JavaScript dashboard, Pytest, Tirion CLI, Omega CLI via Node.js, Ollama local models (`qwen2.5-coder:3b` for Tirion and `qwen2.5:3b` for Omega), SonarScanner and SonarQube Cloud. All AI execution is local; no paid model APIs are used by NightOwl.

## How the agents work
- The scanner selects production source files under `src/quality/` (fallback `src/`) within an 8,192-byte inline review limit and records selected/omitted scope.
- Tirion runs in local-only Ollama mode with tools denied, no subagents, one model request, and stdin inline source manifest including file paths, SHA-256 hashes, and full source content.
- NightOwl validates Tirion's session, exit code, manifest hashes, coverage, and handoff digest, then passes the verified manifest inline to Omega.
- Omega runs through Node directly where available with approval denied, no compaction/memory, one turn, one model call, and zero tool calls; output must be valid four-field structured JSON covering exactly the requested files.
- SonarCloud preflight checks credentials, Git revision, clean analysis inputs, and scanner resolution before running SonarScanner with `sonar.qualitygate.wait=true` and explicit `QUALITY GATE STATUS: PASSED` validation.

## Key verified result
A real `ContinuousMonitor.run_cycle()` at revision `b2807415916943223d815f5e5a06d95cc41eed9b` completed cycle `f70ee446-f512-47c0-ac6c-8f9434af5caa`:
- Tirion completed (exit 0) and verified source handoff for `src/quality/rules.py` and `src/quality/prioritizer.py`.
- Omega completed with a valid structured review covering both files.
- SonarCloud analysis completed at the same revision and the Quality Gate returned `PASSED`.
- The completed event is preserved in `logs/monitor_events.jsonl`, state checkpoint in `logs/monitor_state.json`, and a result snapshot in `logs/integration_cycle_result_20261221T110514Z.json`.

## Reliability and recovery
The monitor records append-only JSONL events (`started`, `completed`, `failed`, `heartbeat`), writes a durable completed event before atomically replacing `monitor_state.json`, uses an OS file lock to prevent duplicate monitors, and replays valid completed events newer than the checkpoint on restart. Incomplete or duplicate events are handled safely, and failed cycles do not advance the success checkpoint. A separate frozen checkout at the verified revision was used for the long-running validation.

## Testing
- Full suite: `156 passed, 1 warning, 49 subtests passed` (the warning is an existing Starlette `TestClient`/`httpx` deprecation warning).
- Targeted SonarScanner suite: `15 passed, 5 subtests passed`.
- Tests cover API endpoints, scanner/rules/prioritizer/reporting, evidence validation, Tirion/Omega adapters, workflow failure handling, monitoring, process lock, checkpoints, and crash recovery.

## Zero-cost and safety measures
- Local Ollama models only; no paid AI APIs.
- SonarCloud token is never printed, committed, or placed in command history; it is supplied via environment variables or repository secrets.
- Agents are tool-disabled/denied for review.
- Sonar preflight rejects dirty analysis inputs and shell metacharacters in scanner paths/arguments.
- The Quality Gate is not weakened.
- No GitHub pushes or settings changes were performed by the agent.

## SonarCloud project
- Link: https://sonarcloud.io/dashboard?id=hazraanirban2006-boop_NightOwl
- Project key: `hazraanirban2006-boop_NightOwl`
- Organization: `hazraanirban2006-boop`
- Verified gate result: `PASSED`

## Demo and repository
- Dashboard: `/ui/` served by the FastAPI backend.
- Architecture documentation: `docs/ARCHITECTURE.md`.
- Evidence index: `docs/EVIDENCE.md`.
- Demo plan: `docs/DEMO_STORYBOARD.md`.
- Open-source license: MIT (`LICENSE`).

## What was learned
Bounded, fail-closed integration is more valuable than letting agents act freely. Verifying source manifests, enforcing tool/call budgets, preserving real runtime errors, normalizing Windows scanner paths, and making completion events durable before checkpoints turned a fragile multi-tool workflow into an auditable and recoverable system.
