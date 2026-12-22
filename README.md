# NightOwl

**Autonomous Code Quality Engineer**

NightOwl is an open-source, local-first code-quality review system that combines a deterministic repository scanner, the Tirion coding agent, the Omega structured review agent, and SonarQube Cloud quality gates. It runs continuously, records durable timestamped audit events, validates every handoff and result, and recovers completed work from its append-only event log after a crash.

## What Works

- FastAPI backend with health, scan, monitor, and dashboard-history endpoints.
- Responsive browser dashboard served at `/ui/` with live API data.
- Read-only Git repository scanner with language counts and file limits.
- Deterministic Python rules for syntax errors, long functions, long files, TODO/FIXME markers, and an empty-collection average pattern.
- Severity and priority classification with ranked findings.
- Real Tirion review over a bounded inline source manifest (`src/quality/`, max 8,192 bytes), using local Ollama `qwen2.5-coder:3b` with tools denied and no subagents.
- Verified SHA-256 source-manifest handoff from Tirion to Omega.
- Real Omega structured review using Node direct invocation, local Ollama `qwen2.5:3b`, tools disabled, approval denied, and bounded model turns/calls.
- Real SonarScanner analysis against SonarQube Cloud with explicit Quality Gate enforcement.
- Fail-closed evidence validation for Tirion, Omega, and SonarCloud.
- Continuous monitoring with heartbeat cycles, 5-minute cycle interval support, 30-minute scheduled review support, durable JSONL event logs, atomic checkpoint state, process locking, and crash recovery.
- Local unattended monitor runner with timestamped process logs.

## Technology Stack

| Technology | Actual Purpose |
|---|---|
| Python 3.12 | Backend, workflow orchestration, monitoring, tests |
| FastAPI / Pydantic | REST API and request validation |
| Uvicorn | Local API server |
| Vanilla HTML/CSS/JS | Dashboard UI, no build step or external CDN |
| Pytest | Automated test suite |
| Tirion CLI + Ollama | Inline code analysis with local `qwen2.5-coder:3b` |
| Omega CLI + Node.js + Ollama | Bounded structured code review with local `qwen2.5:3b` |
| SonarScanner + SonarQube Cloud | Static analysis and Quality Gate enforcement |

## Project Structure

```text
NightOwl-worktree/
├── frontend/
│   ├── index.html          # Dashboard markup
│   ├── styles.css          # Responsive night-theme styling
│   └── app.js              # Live backend API integration
├── scripts/
│   └── run_monitor.py      # Unattended ContinuousMonitor runner
├── pytest.ini              # Test discovery excluding local validation logs
├── src/
│   ├── main.py             # FastAPI endpoints and static dashboard mount
│   ├── agents/
│   │   ├── evidence.py     # Fail-closed evidence and manifest validation
│   │   ├── omega_agent.py  # Omega Node-direct process adapter
│   │   ├── review_parser.py# Structured JSON review parser
│   │   └── tirion_agent.py # Tirion local-only inline source adapter
│   ├── monitoring/
│   │   ├── engine.py       # ContinuousMonitor, lock, checkpoint, recovery
│   │   └── manager.py      # Background monitor thread manager for API
│   ├── orchestration/
│   │   └── workflow.py     # Tirion → handoff → Omega → SonarCloud workflow
│   ├── quality/
│   │   ├── scanner.py      # Read-only repository scanner
│   │   ├── rules.py        # Deterministic Python quality rules
│   │   ├── prioritizer.py  # Severity-to-priority mapping and ranking
│   │   └── sonarqube.py    # Sonar preflight, scanner, Quality Gate evidence
│   └── reporting/
│       └── report.py       # Structured quality report generation
├── tests/                  # Unit, API, monitoring, recovery, and adapter tests
├── docs/
│   ├── ARCHITECTURE.md     # Actual workflow and safety model
│   ├── EVIDENCE.md         # Verification and validation evidence index
│   ├── DEMO_STORYBOARD.md  # Three-minute demo plan and recording checklist
│   └── FEEDBACK_FORM.md    # Feedback-form answers from actual project details
├── .github/workflows/      # SonarQube Cloud workflow
├── .sonarcloud.properties  # SonarCloud source/test/coverage settings
├── requirements.txt
├── LICENSE                 # MIT
└── README.md
```

## Requirements

- Python 3.12+
- Git
- Node.js and the Omega CLI (`omega` / `omega.cmd`)
- Tirion CLI with a local Ollama provider configuration
- Ollama local models:
  - `qwen2.5-coder:3b` for Tirion
  - `qwen2.5:3b` for Omega
- SonarScanner CLI (for example `C:\Tools\sonar-scanner-8.0.1.6346-windows-x64\bin\sonar-scanner.bat`)
- A SonarQube Cloud project/token for real quality-gate runs

## Setup

```powershell
git clone https://github.com/hazraanirban2006-boop/NightOwl.git
cd NightOwl
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Configure Tirion's user settings so its effective route is local Ollama `qwen2.5-coder:3b`. Configure Omega's user config for local Ollama `qwen2.5:3b`.

Set the SonarCloud environment for the current process without committing secrets. Never print the token or place it in command history:

```powershell
$secureToken = Read-Host "SonarCloud token" -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
try {
    $env:SONAR_TOKEN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
} finally {
    if ($ptr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}
$env:SONAR_ORGANIZATION = "your-organization-key"
$env:SONAR_PROJECT_KEY = "your-project-key"
$env:SONAR_SCANNER = "C:\path\to\sonar-scanner.bat"
```

The repository's GitHub Actions workflow expects `SONAR_TOKEN` as a repository secret and `SONAR_ORGANIZATION` / `SONAR_PROJECT_KEY` as repository variables.

## Run the Backend and Dashboard

```powershell
python -m uvicorn src.main:app --host 127.0.0.1 --port 8010
```

Open:

- Dashboard: `http://127.0.0.1:8010/ui/`
- API docs: `http://127.0.0.1:8010/docs`
- Health: `http://127.0.0.1:8010/health`

The dashboard calls the real backend for health, monitor status, scan findings, workflow stage status, and timestamped execution history. It shows loading/error states and never invents success data.

### API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| GET | `/` | Project information |
| GET | `/health` | API health check |
| POST | `/scan` | Run the deterministic scanner and return findings |
| GET | `/api/monitor/history?limit=100` | Monitor state and recent timestamped event summaries |
| POST | `/monitor/start` | Start the background monitor worker for a repository |
| GET | `/monitor/status` | Current background monitor worker status |
| POST | `/monitor/stop` | Request graceful monitor shutdown |

### Run One Real Monitor Cycle

```powershell
python -B -c "from src.monitoring.engine import ContinuousMonitor; print(ContinuousMonitor(r'C:\path\to\repo').run_cycle())"
```

### Unattended Validation

```powershell
python scripts/run_monitor.py --repository C:\path\to\frozen-repo --interval-seconds 300 --review-interval-seconds 1800 --duration-hours 6
```

The runner writes timestamped logs to `<repository>/logs/monitor_process.log`, audit events to `<repository>/logs/monitor_events.jsonl`, and checkpoints to `<repository>/logs/monitor_state.json`.

## Monitoring, Persistence, and Recovery

- `monitor_events.jsonl` is append-only and records `started`, `completed`, `failed`, and `heartbeat` events with UTC timestamps.
- A completed cycle is written to the event log **before** the atomic checkpoint replace.
- `monitor_state.json` stores the last successful hash/review timestamp and completed cycle count.
- `recover_state_from_events()` replays valid completed events newer than the checkpoint and ignores malformed, legacy, duplicate, or incomplete events.
- An OS file lock (`logs/monitor.lock`) prevents two monitors from running against the same repository.
- The monitor continues after non-terminal cycle failures in unattended mode; failed cycles are logged without advancing the success checkpoint.

## Tests

```powershell
python -B -m pytest -q
```

Targeted SonarScanner tests:

```powershell
python -B -m pytest -q tests/test_sonarqube.py
```

The default pytest temporary directory can hit a Windows permission issue in stale `pytest-current` symlinks outside the repository. If that occurs, use a fresh temporary base directory:

```powershell
python -B -m pytest -q --basetemp="$env:TEMP\nightowl-pytest-$(Get-Random)"
```

Generate the coverage report consumed by SonarCloud from the checkout root so XML filenames and `<source>` match the scanned checkout (`src/...`):

```powershell
python -B -m coverage run --source=src -m pytest -q
python -B -m coverage xml -o coverage.xml
```

Validation checkouts under `logs/` are excluded from pytest discovery by `pytest.ini`.

## SonarQube Cloud

- Project key: `hazraanirban2006-boop_NightOwl`
- Organization: `hazraanirban2006-boop`
- Project dashboard: https://sonarcloud.io/dashboard?id=hazraanirban2006-boop_NightOwl

The repository is configured with `sonar.sources=src`, `sonar.tests=tests`, coverage report path `coverage.xml`, and `sonar.qualitygate.wait=true`.

## Security

- Never commit tokens, passwords, or API keys.
- Never print the SonarCloud token in commands, logs, or source.
- Agent prompts are bounded and source-scoped; Tirion and Omega run with tools disabled/denied for review.
- Sonar preflight verifies credentials, Git revision, and clean analysis inputs before launching the scanner.
- The API and dashboard are intended for local use unless deployed behind appropriate authentication and access controls.

## License

MIT License. See [LICENSE](LICENSE).
