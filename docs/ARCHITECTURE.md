# NightOwl Architecture and Agent Workflow

## Overview

NightOwl is a local-first quality engineering pipeline with four layers:

1. **FastAPI + dashboard** (`src/main.py`, `frontend/`) provides live health, scan, monitor, stage, and history views from real backend state.
2. **Deterministic scanner** (`src/quality/scanner.py`, `rules.py`, `prioritizer.py`, `reporting/report.py`) inspects supported repository files and produces ranked issues with severity and priority.
3. **Agent review workflow** (`src/orchestration/workflow.py`, `src/agents/`) executes Tirion, validates inline source handoff, executes Omega, validates structured review evidence, then executes SonarCloud analysis and validates the Quality Gate.
4. **Continuous monitor** (`src/monitoring/engine.py`, `manager.py`) schedules cycles, writes durable events, checkpoints state atomically, holds a repository process lock, and recovers from crashes.

## Real Workflow Stages

`run_quality_workflow(repository_path)` executes:

1. **Repository scan and deterministic analysis**
   - `scan_repository()` validates the Git repository root with `git rev-parse --show-toplevel`.
   - Supported files are enumerated with excluded directories and 2,000-file/1 MB limits.
   - Python files outside `tests/` run deterministic rules and are ranked by priority.
2. **SonarCloud preflight**
   - Requires `SONAR_TOKEN`, `SONAR_ORGANIZATION`, and `SONAR_PROJECT_KEY`.
   - Verifies repository, `.sonarcloud.properties`, Git HEAD, clean analysis inputs (`src`, `tests`, `.sonarcloud.properties`, `.gitignore`), valid organization/project identifiers, and a resolvable SonarScanner CLI.
   - Normalizes surrounding quotes around `SONAR_SCANNER` without weakening shell-metacharacter rejection.
3. **Bounded source selection**
   - Chooses production source files under `src/quality/` (falling back to `src/`), largest-first within the 8,192-byte inline source limit.
   - Records selected/omitted files in `agent_review_scope`.
4. **Tirion inline review**
   - `run_structured_tirion_review()` builds an inline manifest containing path, SHA-256, and complete source content.
   - `run_tirion_task()` verifies local Ollama routing, denies all tools (`--deny-tool *`), disables subagents, limits model requests to 1 and output tokens to 768, and supplies the prompt on stdin (`--prompt -`).
   - Validates session ID, exit code, review evidence, source manifest hashes, requested/verified coverage, and handoff digest.
5. **Verified source handoff**
   - The validated Tirion manifest, `source_handoff_evidence`, and `evidence_kind=inline_source_manifest` are passed directly into Omega's task prompt.
   - No unverified model claims about workspace reads are accepted as evidence.
6. **Omega structured review**
   - `run_structured_omega_review()` constructs a no-tools, no-compaction, no-memory prompt with the inline source manifest.
   - On Windows, Omega launches Node directly (`node omega-launch.cjs`) when available to avoid `cmd.exe` command-line length limits; otherwise it uses a bounded `cmd.exe /d /c` fallback.
   - Runs with `--approval deny`, `--max-turns 1`, `--max-model-calls 1`, `--max-tool-calls 0`, timeout, and local `ollama:qwen2.5:3b`.
   - Failed runs skip JSON parsing and preserve the real runtime diagnostic instead of masking it as a parse error.
   - Successful output is parsed into four structured fields: `summary`, `files_reviewed`, `findings`, `recommendations`.
7. **Combined agent evidence validation**
   - `validate_agent_evidence()` requires Tirion manifest/evidence and Omega coverage of the exact requested files.
8. **SonarCloud analysis and Quality Gate**
   - Rechecks Git HEAD and analysis-input cleanliness before launch.
   - Runs SonarScanner against `.sonarcloud.properties` with organization, project key, waited Quality Gate, timeout, and a temporary working directory.
   - Validates zero exit code, unchanged HEAD/clean inputs during analysis, explicit `QUALITY GATE STATUS: PASSED`, and redacts the token from captured output.

## Continuous Monitor and Recovery Model

- `ContinuousMonitor.run_cycle()` hashes supported repository files (excluding `.git`, `.venv`, `logs`, `.omega`, caches).
- If the repository is unchanged and no scheduled review is due, it records a timestamped `heartbeat` event.
- If changed or due, it records `started`, runs the full workflow, validates all evidence, writes a durable `completed` event, then atomically replaces `monitor_state.json`.
- Failed cycles write `failed` events with stage diagnostics without advancing the successful checkpoint.
- On startup, `recover_state_from_events()` scans the append-only JSONL log and repairs a missing/behind checkpoint from valid completed events newer than the checkpoint, deduplicated by cycle ID.
- Incomplete `started` events or failed cycles are never treated as successful completed work.
- The file lock in `logs/monitor.lock` uses Windows `msvcrt.locking` or POSIX `fcntl.flock` and prevents concurrent monitors for the same repository.

## Dashboard and Backend API

- `frontend/index.html`, `styles.css`, and `app.js` form a dependency-free responsive dashboard served by FastAPI at `/ui/`.
- JavaScript calls `/health`, `/api/monitor/history`, `/scan`, `/monitor/start`, and `/monitor/stop`.
- The history endpoint reads real `logs/monitor_events.jsonl` and `monitor_state.json`, returning summarized dashboard-safe fields without raw prompts or full source bodies.
- Loading, empty, failure, and unavailable states are explicit; there is no mocked success data.

## Safety and Cost Model

- Zero paid services are required by the project itself.
- Tirion and Omega are configured for local Ollama models; no paid model APIs are called.
- Tirion's adapter fails closed if its effective route is not local Ollama `qwen2.5-coder:3b`.
- SonarCloud credentials are supplied through environment variables or repository secrets and are never printed by the app.
- Analysis is read-only: NightOwl does not modify repository source files, does not push to GitHub, and does not weaken the SonarQube quality gate.
