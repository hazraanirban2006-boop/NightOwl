# Three-Minute Demo Storyboard and Recording Checklist

Maximum length: **3:00**. Record only real behavior; do not simulate success.

## Storyboard

### 0:00–0:20 — Problem and identity
- Show the NightOwl dashboard header (`/ui/`) and README title.
- State the problem: code quality tools find issues, but teams still need bounded AI review, independent quality gates, durable execution, and crash recovery.
- State NightOwl's stack: FastAPI, deterministic scanner, Tirion + Omega on local Ollama models, SonarQube Cloud.

### 0:20–0:50 — Backend health and live dashboard
- Show `/health` returning `healthy`.
- Show the dashboard loading real data from `/api/monitor/history` and `/scan`.
- Point out API/monitor status pills, scan summary cards, severity/priority findings table, workflow stage cards, and recent execution history.
- Briefly show an error state or empty state behavior (for example, invalid path scan error) without altering production evidence.

### 0:50–1:35 — One real workflow result
- Open `docs/EVIDENCE.md` or show the saved audit event from cycle `f70ee446-f512-47c0-ac6c-8f9434af5caa`.
- Walk through stages:
  1. Deterministic repository scan found issues.
  2. Tirion completed a local no-tools inline review.
  3. SHA-256 source manifest handoff verified two requested files.
  4. Omega returned a structured review covering exactly those files.
  5. SonarScanner uploaded analysis at revision `b280741` and the Quality Gate returned `PASSED`.
- Mention the real session IDs, timings, and log file paths; do not read the SonarCloud token.

### 1:35–2:15 — Six-hour unattended run and recovery
- Show the frozen checkout `logs/frozen-validation` and its timestamped logs.
- Show `monitor_events.jsonl` containing `started`, `completed`, and repeated `heartbeat` events over time, plus `monitor_process.log` timestamps.
- Explain the durability model: append-only events, completion written before atomic checkpoint, OS process lock, and event-log replay recovery.
- Show the pull-the-plug recovery evidence: abrupt termination of the monitor process, restart, recovered checkpoint, prior completed work not repeated, and incomplete work handled safely.

### 2:15–2:45 — Safety, zero-cost local AI, and tests
- Show test result: `156 passed, 1 warning, 49 subtests passed` and targeted Sonar tests `15 passed, 5 subtests passed`.
- Highlight local Ollama models (`qwen2.5-coder:3b`, `qwen2.5:3b`), tools denied/disabled, fail-closed evidence validation, quoted scanner path normalization, and clean-input preflight.
- Mention no paid AI APIs, no GitHub pushes, and MIT license.

### 2:45–3:00 — Close and links
- Show SonarCloud project: `https://sonarcloud.io/dashboard?id=hazraanirban2006-boop_NightOwl`.
- Show README setup/run instructions and links to architecture/evidence docs.
- State next steps honestly only if something remains unverified.

## Recording Checklist

- [ ] Use the verified repository-root checkout only (the directory returned by `git rev-parse --show-toplevel`).
- [ ] Ensure no token, `.env`, DPAPI secret, or command containing a secret appears on screen or in terminal history.
- [ ] Start backend on a local port (for example 8010) and open `/ui/`.
- [ ] Verify `/health` and `/api/monitor/history` succeed before recording.
- [ ] Show real logs and evidence, not mock data.
- [ ] Show six-hour elapsed logs only if the full six hours have genuinely elapsed.
- [ ] Show recovery evidence only after the controlled abrupt-termination/restart test actually ran.
- [ ] Keep it at or under 3:00; pause/trim setup steps if needed.
- [ ] Capture at 1080p or 720p with readable terminal/dashboard text.
- [ ] Do not upload or push anything to GitHub without explicit authorization.
