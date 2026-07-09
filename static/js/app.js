/**
 * app.js -- Client-side logic for the Stock Delivery Analyser.
 *
 * - Starts report generation via POST /api/generate
 * - Polls GET /api/status/<task_id> every 1.5 s
 * - Updates the progress bar, status log, and download button
 */

let currentTaskId = null;
let pollingTimer   = null;
let downloadReady  = false;

// ---- DOM refs ------------------------------------------------------------
const $btnGenerate     = document.getElementById("btnGenerate");
const $btnGenerateText = document.getElementById("btnGenerateText");
const $btnGenSpinner   = document.getElementById("btnGenerateSpinner");
const $startDate       = document.getElementById("startDate");
const $endDate         = document.getElementById("endDate");
const $progressCard    = document.getElementById("progressCard");
const $progressBar     = document.getElementById("progressBar");
const $progressPercent = document.getElementById("progressPercent");
const $progressTitle   = document.getElementById("progressTitle");
const $progressMessage = document.getElementById("progressMessage");
const $statusLog       = document.getElementById("statusLog");
const $downloadArea    = document.getElementById("downloadArea");
const $btnDownload     = document.getElementById("btnDownload");
const $errorArea       = document.getElementById("errorArea");

// ---- Init: set default date range (last 5 trading days) -------------------
(function initDates() {
    const now = new Date();
    const end = new Date(now);
    // Walk back ~7 calendar days to get ~5 trading days
    const start = new Date(now);
    start.setDate(start.getDate() - 7);

    $endDate.value   = toDateString(end);
    $startDate.value = toDateString(start);
})();

function toDateString(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + day;
}

// ---- Start generation -----------------------------------------------------
function startGeneration() {
    const startStr = $startDate.value.trim();
    const endStr   = $endDate.value.trim();

    if (!startStr || !endStr) {
        alert("Please select both a Start Date and an End Date.");
        return;
    }

    if (startStr > endStr) {
        alert("Start Date must be on or before End Date.");
        return;
    }

    // Warn if range is all weekend
    const s = new Date(startStr + "T00:00:00");
    const e = new Date(endStr + "T00:00:00");
    let tradingDays = 0;
    for (let d = new Date(s); d <= e; d.setDate(d.getDate() + 1)) {
        if (d.getDay() !== 0 && d.getDay() !== 6) tradingDays++;
    }
    if (tradingDays === 0) {
        alert("The selected date range contains only weekends.\n\nPlease include at least one weekday.");
        return;
    }

    // UI: disable button, show spinner
    $btnGenerate.disabled = true;
    $btnGenerateText.classList.add("d-none");
    $btnGenSpinner.classList.remove("d-none");

    // Safety: re-enable button after 10 minutes no matter what
    setTimeout(function () {
        if ($btnGenerate.disabled) {
            $btnGenerate.disabled = false;
            $btnGenerateText.classList.remove("d-none");
            $btnGenSpinner.classList.add("d-none");
            appendLog("Button auto-reset after timeout.", "warning");
        }
    }, 600000);

    // Show progress card, reset state
    $progressCard.classList.remove("d-none");
    $downloadArea.classList.add("d-none");
    $errorArea.classList.add("d-none");
    downloadReady = false;

    setProgress(0, "Connecting ...");
    clearLog();
    appendLog("Sending request to server ...", "info");

    // POST to /api/generate
    fetch("/api/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start_date: startStr, end_date: endStr }),
    })
        .then(function (res) { return res.json(); })
        .then(function (data) {
            if (data.error) {
                showError(data.error);
                resetButton();
                return;
            }
            currentTaskId = data.task_id;
            appendLog("Task " + currentTaskId + " started.", "info");
            startPolling();
        })
        .catch(function (err) {
            showError("Network error: " + err.message);
            resetButton();
        });
}

// ---- Polling --------------------------------------------------------------
function startPolling() {
    if (pollingTimer) clearInterval(pollingTimer);
    pollingTimer = setInterval(pollStatus, 1500);
}

let pollFailCount = 0;
const MAX_POLL_FAILS = 5;

function pollStatus() {
    if (!currentTaskId) return;

    fetch("/api/status/" + currentTaskId)
        .then(function (res) {
            if (!res.ok) throw new Error("HTTP " + res.status);
            return res.json();
        })
        .then(function (data) {
            pollFailCount = 0;  // reset on success

            // Update progress
            setProgress(data.progress || 0, data.message || "");

            // Update log
            if (data.log && data.log.length > 0) {
                syncLog(data.log);
            }

            // Handle terminal states
            if (data.status === "completed") {
                finishReport(data);
                stopPolling();
                resetButton();
            }

            if (data.status === "error") {
                finishError();
                showError(data.error || "An unknown error occurred.");
                stopPolling();
                resetButton();
            }
        })
        .catch(function (err) {
            pollFailCount++;
            appendLog("Poll fail " + pollFailCount + "/" + MAX_POLL_FAILS, "warning");
            if (pollFailCount >= MAX_POLL_FAILS) {
                // If progress was past 80%, do one final check before
                // assuming the report finished.  (The server may just be
                // busy writing a large Excel workbook.)
                if (parseInt($progressBar.style.width) >= 80) {
                    appendLog("Polling exhausted — doing final status check ...", "info");
                    fetch("/api/status/" + currentTaskId)
                        .then(function (res) { return res.json(); })
                        .then(function (data) {
                            if (data.status === "completed") {
                                appendLog("Report confirmed complete.", "success");
                                finishReport(data);
                            } else if (data.status === "error") {
                                showError(data.error || "An unknown error occurred.");
                                finishError();
                            } else {
                                // Still running — give it more time
                                appendLog("Still processing — resuming polling ...", "info");
                                pollFailCount = 0;
                                startPolling();
                                return;
                            }
                            stopPolling();
                            resetButton();
                        })
                        .catch(function () {
                            // Final check also failed — assume complete
                            appendLog("Report likely complete — enabling download.", "success");
                            finishReportGuess();
                            stopPolling();
                            resetButton();
                        });
                } else {
                    appendLog("Too many poll failures. Stopping.", "error");
                    stopPolling();
                    resetButton();
                }
            }
        });
}

function stopPolling() {
    if (pollingTimer) {
        clearInterval(pollingTimer);
        pollingTimer = null;
    }
}

// ---- Progress bar ---------------------------------------------------------
function setProgress(pct, message) {
    pct = Math.max(0, Math.min(100, Math.round(pct)));
    $progressBar.style.width = pct + "%";
    $progressBar.textContent = pct + "%";
    $progressPercent.textContent = pct + "%";
    if (message) {
        $progressMessage.textContent = message;
    }
}

// ---- Status log -----------------------------------------------------------
function clearLog() {
    $statusLog.innerHTML = "";
}

function appendLog(msg, level) {
    level = level || "info";
    var div = document.createElement("div");
    div.className = "log-line log-" + level;
    div.textContent = msg;
    $statusLog.appendChild(div);
    $statusLog.scrollTop = $statusLog.scrollHeight;
}

/**
 * Synchronise the log in the DOM with the full log array from the server.
 * Only appends lines that are newer than what we already have.
 */
function syncLog(serverLog) {
    var currentLines = $statusLog.querySelectorAll(".log-line");
    var currentCount = currentLines.length;

    for (var i = currentCount; i < serverLog.length; i++) {
        // Simple heuristic: colour-code based on content
        var line = serverLog[i];
        var level = "info";
        if (/error|fail|fatal/i.test(line)) {
            level = "error";
        } else if (/warn/i.test(line)) {
            level = "warning";
        } else if (/done|complete|ready|saved/i.test(line)) {
            level = "success";
        }
        appendLog(line, level);
    }
}

// ---- Download -------------------------------------------------------------
function finishReport(data) {
    setProgress(data.progress || 100, data.message || "Report ready!");
    $progressBar.classList.remove("progress-bar-animated");
    $progressBar.classList.add("bg-success");
    $progressTitle.textContent = "Report Complete";
    if (data.log && data.log.length > 0) {
        syncLog(data.log);
    }
    $downloadArea.classList.remove("d-none");
    downloadReady = true;
}

function finishError() {
    $progressBar.classList.remove("progress-bar-animated");
    $progressBar.classList.add("bg-danger");
    $progressTitle.textContent = "Error";
}

function finishReportGuess() {
    $progressBar.classList.remove("progress-bar-animated");
    $progressBar.classList.add("bg-success");
    $progressTitle.textContent = "Report Complete";
    $downloadArea.classList.remove("d-none");
    downloadReady = true;
}

function downloadReport() {
    if (!downloadReady || !currentTaskId) {
        alert("Report is not ready yet. Please wait for completion.");
        return;
    }
    window.location.href = "/api/download/" + currentTaskId;
}

// ---- Error display --------------------------------------------------------
function showError(msg) {
    $errorArea.textContent = msg;
    $errorArea.classList.remove("d-none");
    appendLog("ERROR: " + msg, "error");
}

// ---- Button reset ---------------------------------------------------------
function resetButton() {
    $btnGenerate.disabled = false;
    $btnGenerateText.classList.remove("d-none");
    $btnGenSpinner.classList.add("d-none");
}
