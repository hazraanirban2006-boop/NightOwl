"use strict";

const $ = (id) => document.getElementById(id);

let currentRepository = "";
let loading = false;
let lastHistory = null;

function setText(id, value) {
  $(id).textContent = value == null || value === "" ? "—" : String(value);
}

function showError(message) {
  const banner = $("error-banner");
  if (!message) {
    banner.classList.add("hidden");
    banner.textContent = "";
    return;
  }
  banner.textContent = message;
  banner.classList.remove("hidden");
}

function setLoading(value) {
  loading = value;
  $("loading-bar").classList.toggle("hidden", !value);
  for (const id of ["refresh-button", "scan-button", "start-button", "stop-button"]) {
    $(id).disabled = value;
  }
}

function statusClass(value) {
  const normalized = String(value || "").toLowerCase();
  if (["healthy", "running", "completed", "passed", "pass", "ok", "heartbeat"].includes(normalized)) return "good";
  if (["failed", "error", "blocked", "unavailable", "unhealthy"].includes(normalized)) return "bad";
  if (["stopping", "stopped", "started", "dirty_inputs", "timed_out", "invalid_output", "revision_mismatch"].includes(normalized)) return "warn";
  return "pending";
}

async function apiFetch(url, options = {}) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    throw new Error(`Backend unreachable (${error.message})`);
  }
  let body = null;
  const text = await response.text();
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = { detail: text };
    }
  }
  if (!response.ok) {
    const detail = body && body.detail ? body.detail : `HTTP ${response.status}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return body;
}

function renderHealth(health) {
  const pill = $("health-pill");
  pill.textContent = `API: ${health && health.status ? health.status : "unknown"}`;
  pill.className = `pill ${statusClass(health && health.status)}`;
}

function renderMonitor(monitor) {
  const pill = $("monitor-pill");
  const status = monitor && monitor.status ? monitor.status : "unknown";
  pill.textContent = `API worker: ${status}`;
  pill.className = `pill ${statusClass(status)}`;
  const parts = [];
  if (monitor && monitor.repository) parts.push(`Repository: ${monitor.repository}`);
  if (monitor && monitor.started_at) parts.push(`Started: ${formatTime(monitor.started_at)}`);
  if (monitor && monitor.finished_at) parts.push(`Finished: ${formatTime(monitor.finished_at)}`);
  if (monitor && monitor.last_error) parts.push(`Last error: ${monitor.last_error}`);
  $("monitor-meta").textContent = parts.join(" • ");
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
}

function renderSummary(scan) {
  const summary = (scan && scan.scan_summary) || {};
  const severity = summary.severity_counts || {};
  const priority = summary.priority_counts || {};
  setText("summary-files", summary.total_files);
  setText("summary-issues", summary.total_issues);
  setText("summary-high", severity.high);
  setText("summary-medium", severity.medium);
  setText("summary-low", severity.low);
  setText("summary-critical", priority.critical);
  renderFindings(scan ? scan.issues : []);
}

function addTextCell(row, text, className = "") {
  const cell = document.createElement("td");
  if (className) cell.className = className;
  cell.textContent = text == null || text === "" ? "—" : String(text);
  row.appendChild(cell);
  return cell;
}

function renderFindings(issues) {
  const body = $("findings-body");
  body.replaceChildren();
  const list = Array.isArray(issues) ? issues : [];
  const empty = $("findings-empty");
  empty.classList.toggle("hidden", list.length > 0);
  $("findings-count").textContent = list.length ? `${list.length} finding${list.length === 1 ? "" : "s"}` : "";
  for (const issue of list) {
    const row = document.createElement("tr");
    const severity = String(issue.severity || "low").toLowerCase();
    const priority = String(issue.priority || "low").toLowerCase();
    addTextCell(row, severity.toUpperCase(), `sev-${severity}`);
    addTextCell(row, priority.toUpperCase(), `prio-${priority}`);
    addTextCell(row, issue.rule_id || "—");
    addTextCell(row, issue.file || "—", "mono");
    addTextCell(row, issue.line || "—");
    addTextCell(row, issue.message || "—");
    body.appendChild(row);
  }
}

function latestEvent(events) {
  if (!Array.isArray(events) || events.length === 0) return null;
  return events[events.length - 1];
}

function renderCycleStatus(event) {
  const pill = $("cycle-pill");
  if (!event) {
    pill.textContent = "Latest cycle: none";
    pill.className = "pill pending";
    return;
  }
  const status = event.status || "unknown";
  const label = status === "started" ? "running" : status;
  pill.textContent = `Latest cycle: ${label}`;
  pill.className = `pill ${statusClass(status)}`;
}

function latestFullCycle(events) {
  if (!Array.isArray(events)) return null;
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const event = events[i];
    if (event.status === "completed" || event.status === "failed" || event.status === "started") return event;
  }
  return null;
}

function stage(name, status, detail, label = "") {
  return { name, status, detail, label };
}

function describeCycle(event) {
  if (!event) {
    return {
      label: "No workflow cycle evidence yet",
      stages: [
        stage("Tirion", "pending", "Not run"),
        stage("Source handoff", "pending", "Not run"),
        stage("Omega structured review", "pending", "Not run"),
        stage("SonarCloud analysis", "pending", "Not run"),
        stage("Quality Gate", "pending", "Not run"),
        stage("Workflow", "pending", "Not run"),
      ],
    };
  }
  if (event.status === "started") {
    return {
      label: `Cycle started ${formatTime(event.timestamp || event.cycle_started_at)}`,
      stages: [
        stage("Tirion", "pending", "Cycle started; awaiting completion evidence"),
        stage("Source handoff", "pending", "Awaiting completion evidence"),
        stage("Omega structured review", "pending", "Awaiting completion evidence"),
        stage("SonarCloud analysis", "pending", "Awaiting completion evidence"),
        stage("Quality Gate", "pending", "Awaiting completion evidence"),
        stage("Workflow", "warn", "In progress", "RUNNING"),
      ],
    };
  }

  const failedStage = event.workflow_failed_stage || "";
  const failed = event.status === "failed" || Boolean(failedStage);
  const completed = event.status === "completed" && event.workflow_status === "completed";
  const failureDetail = event.error
    || (event.workflow_failure_details ? JSON.stringify(event.workflow_failure_details) : "")
    || (failedStage ? `Failed at ${failedStage}` : "");

  let tirionStatus = "pending";
  let tirionDetail = "Not run";
  if (event.tirion_status === "completed" && event.tirion_exit_code === 0) {
    tirionStatus = "good";
    tirionDetail = `Completed, exit ${event.tirion_exit_code}`;
  } else if (event.tirion_status) {
    tirionStatus = "bad";
    tirionDetail = `${event.tirion_status}${event.tirion_error ? `: ${event.tirion_error}` : ""}`;
  } else if (failedStage === "tirion_review") {
    tirionStatus = "bad";
    tirionDetail = failureDetail;
  } else if (failed) {
    tirionStatus = "pending";
    tirionDetail = "Not reached";
  }

  let handoffStatus = "pending";
  let handoffDetail = "Not run";
  if (event.tirion_source_handoff_evidence === true) {
    handoffStatus = "good";
    handoffDetail = "Verified inline source manifest handed to Omega";
  } else if (event.tirion_status === "completed") {
    handoffStatus = "bad";
    handoffDetail = "Source handoff not verified";
  } else if (failed && event.tirion_status) {
    handoffStatus = "bad";
    handoffDetail = "No verified handoff";
  } else if (failed) {
    handoffDetail = "Not reached";
  }

  let omegaStatus = "pending";
  let omegaDetail = "Not run";
  if (event.omega_status === "completed" && event.omega_structured === true) {
    omegaStatus = "good";
    omegaDetail = `Structured review completed${event.omega_exit_code === 0 ? ", exit 0" : ""}`;
  } else if (event.omega_status && event.omega_status !== "completed") {
    omegaStatus = "bad";
    omegaDetail = `${event.omega_status}${event.omega_error ? `: ${event.omega_error}` : ""}`;
  } else if (event.omega_status === "completed" && event.omega_structured !== true) {
    omegaStatus = "bad";
    omegaDetail = "Omega did not produce a structured review";
  } else if (failedStage === "omega_code_review" || failedStage === "agent_evidence_validation") {
    omegaStatus = "bad";
    omegaDetail = failureDetail;
  } else if (failed) {
    omegaDetail = "Not reached";
  }

  let sonarStatus = "pending";
  let sonarDetail = "Not run";
  if (event.sonarqube_status === "completed" && event.sonarqube_exit_code === 0) {
    sonarStatus = "good";
    sonarDetail = `Analysis uploaded${event.sonarqube_revision ? `, revision ${event.sonarqube_revision.slice(0, 10)}` : ""}`;
  } else if (event.sonarqube_status) {
    sonarStatus = "bad";
    sonarDetail = event.sonarqube_status;
  } else if (failedStage === "sonarqube_preflight") {
    sonarStatus = "bad";
    sonarDetail = failureDetail || "Preflight failed";
  } else if (failedStage === "sonarqube_cloud_quality_gate") {
    sonarStatus = "bad";
    sonarDetail = failureDetail || "Analysis or Quality Gate failed";
  } else if (failed) {
    sonarDetail = "Not reached";
  }

  let gateStatus = "pending";
  let gateDetail = "Not run";
  if (event.sonarqube_quality_gate === "PASSED") {
    gateStatus = "good";
    gateDetail = "PASSED";
  } else if (event.sonarqube_quality_gate) {
    gateStatus = "bad";
    gateDetail = event.sonarqube_quality_gate;
  } else if (failedStage === "sonarqube_cloud_quality_gate") {
    gateStatus = "bad";
    gateDetail = failureDetail || "Quality Gate not passed";
  } else if (failed) {
    gateDetail = "Not reached";
  }

  const workflowStatus = completed ? "good" : failed ? "bad" : "pending";
  const workflowDetail = completed
    ? "Completed all stages"
    : failureDetail || "Unknown state";

  return {
    label: `Cycle ${event.cycle_id || "—"} • ${formatTime(event.timestamp || event.cycle_finished_at)}`,
    stages: [
      stage("Tirion", tirionStatus, tirionDetail),
      stage("Source handoff", handoffStatus, handoffDetail),
      stage("Omega structured review", omegaStatus, omegaDetail),
      stage("SonarCloud analysis", sonarStatus, sonarDetail),
      stage("Quality Gate", gateStatus, gateDetail),
      stage("Workflow", workflowStatus, workflowDetail),
    ],
  };
}

function renderStages(event) {
  const description = describeCycle(event);
  $("cycle-label").textContent = description.label;
  const container = $("stages-list");
  container.replaceChildren();
  for (const item of description.stages) {
    const box = document.createElement("div");
    box.className = "stage";
    const top = document.createElement("div");
    top.className = "stage-top";
    const name = document.createElement("span");
    name.className = "stage-name";
    name.textContent = item.name;
    const badge = document.createElement("span");
    badge.className = `badge ${item.status}`;
    badge.textContent = item.label || (item.status === "good" ? "PASS"
      : item.status === "bad" ? "FAIL"
      : item.status === "warn" ? "RUNNING" : "NOT RUN");
    top.append(name, badge);
    const detail = document.createElement("div");
    detail.className = "stage-detail";
    detail.textContent = item.detail;
    box.append(top, detail);
    container.appendChild(box);
  }

  const review = event && event.omega_review_summary
    ? `Omega review summary: ${event.omega_review_summary}`
    : "";
  const reviewContainer = $("review-summary");
  reviewContainer.replaceChildren();
  if (review) {
    const strong = document.createElement("strong");
    strong.textContent = "Omega review summary: ";
    reviewContainer.append(strong, document.createTextNode(event.omega_review_summary));
  }
}

function renderHistory(events) {
  const body = $("history-body");
  body.replaceChildren();
  const list = Array.isArray(events) ? events : [];
  $("history-empty").classList.toggle("hidden", list.length > 0);
  $("history-count").textContent = list.length ? `${list.length} event${list.length === 1 ? "" : "s"}` : "";
  for (const event of [...list].reverse()) {
    const row = document.createElement("tr");
    addTextCell(row, formatTime(event.timestamp));
    const statusCell = document.createElement("td");
    const statusText = event.status || "unknown";
    const badge = document.createElement("span");
    badge.className = `badge ${statusClass(statusText)}`;
    badge.textContent = statusText.toUpperCase();
    statusCell.appendChild(badge);
    row.appendChild(statusCell);
    addTextCell(row, event.cycle_id || "—", "mono");
    addTextCell(row, event.workflow_failed_stage || "—");
    const detail = event.error
      || (event.workflow_failure_details ? JSON.stringify(event.workflow_failure_details) : "")
      || event.review_reason
      || "—";
    addTextCell(row, detail, event.error ? "error-text" : "");
    body.appendChild(row);
  }
}

async function refreshDashboard(showLoading = true) {
  if (loading) return;
  if (showLoading) setLoading(true);
  showError("");
  try {
    const [health, history] = await Promise.all([
      apiFetch("/health"),
      apiFetch("/api/monitor/history?limit=100"),
    ]);
    lastHistory = history;
    renderHealth(health);
    renderMonitor(history.monitor);
    renderCycleStatus(latestEvent(history.events));
    currentRepository = history.repository || "";
    if (currentRepository && !$("repository-input").value) {
      $("repository-input").value = currentRepository;
    }
    renderStages(latestFullCycle(history.events));
    renderHistory(history.events);

    const scanRepository = $("repository-input").value.trim() || currentRepository;
    if (scanRepository) {
      const scan = await apiFetch("/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ repository_path: scanRepository }),
      });
      renderSummary(scan);
    } else {
      renderSummary(null);
    }
    $("last-updated").textContent = `Last refreshed: ${new Date().toLocaleString()}`;
  } catch (error) {
    showError(error.message || String(error));
  } finally {
    if (showLoading) setLoading(false);
  }
}

async function runScan() {
  const repository = $("repository-input").value.trim();
  if (!repository) {
    showError("Enter a repository path before scanning.");
    return;
  }
  setLoading(true);
  showError("");
  try {
    const scan = await apiFetch("/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repository_path: repository }),
    });
    renderSummary(scan);
    $("last-updated").textContent = `Scan completed: ${new Date().toLocaleString()}`;
  } catch (error) {
    showError(`Scan failed: ${error.message || error}`);
  } finally {
    setLoading(false);
  }
}

async function startMonitor() {
  const repository = $("repository-input").value.trim();
  if (!repository) {
    showError("Enter a repository path before starting monitoring.");
    return;
  }
  const interval = Number($("interval-input").value);
  const reviewInterval = Number($("review-interval-input").value);
  if (!Number.isInteger(interval) || interval < 1 || !Number.isInteger(reviewInterval) || reviewInterval < 1) {
    showError("Intervals must be positive whole numbers of seconds.");
    return;
  }
  setLoading(true);
  showError("");
  try {
    const result = await apiFetch("/monitor/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        repository_path: repository,
        interval_seconds: interval,
        review_interval_seconds: reviewInterval,
      }),
    });
    renderMonitor(result);
    setLoading(false);
    await refreshDashboard(true);
  } catch (error) {
    showError(`Monitor start failed: ${error.message || error}`);
  } finally {
    setLoading(false);
  }
}

async function stopMonitor() {
  setLoading(true);
  showError("");
  try {
    const result = await apiFetch("/monitor/stop", { method: "POST" });
    renderMonitor(result);
    setLoading(false);
    await refreshDashboard(true);
  } catch (error) {
    showError(`Monitor stop failed: ${error.message || error}`);
  } finally {
    setLoading(false);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("refresh-button").addEventListener("click", () => refreshDashboard());
  $("scan-button").addEventListener("click", runScan);
  $("start-button").addEventListener("click", startMonitor);
  $("stop-button").addEventListener("click", stopMonitor);
  refreshDashboard();
  window.setInterval(() => {
    if (!loading && !document.hidden) refreshDashboard(false);
  }, 30000);
});
