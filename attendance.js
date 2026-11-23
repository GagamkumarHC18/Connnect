document.addEventListener("DOMContentLoaded", () => {
  const $ = (id) => document.getElementById(id);
  const message = $("attendance-message");
  const historyBody = $("attendance-history");
  const showOvertime = window.CONNECT_SHOW_OVERTIME === true;
  let data = { today: null, active: null, history: [] };
  let busy = false;
  const minutesLabel = (minutes) => `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`;
  const timeLabel = (value) => value ? new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(new Date(value)) : "—";
  const statusLabel = (value) => ({ present: "Present", late: "Late", half_day: "Half day", absent: "Absent" })[value] || value || "Not checked in";
  const showMessage = (text, kind) => { message.textContent = text; message.className = `alert alert-${kind}`; message.classList.remove("d-none"); };

  function render() {
    const today = data.today;
    const active = data.active;
    const current = active || today;
    const checkedIn = Boolean(active);
    $("check-in-time").textContent = current ? timeLabel(current.check_in_at) : "—";
    $("check-out-time").textContent = current?.check_out_at ? timeLabel(current.check_out_at) : "—";
    $("working-time").textContent = current ? minutesLabel(current.working_minutes) : "0h 00m";
    const badge = $("attendance-status");
    badge.textContent = checkedIn ? "Checked in" : statusLabel(today?.status);
    badge.className = `badge rounded-pill ${checkedIn ? "text-bg-success" : today?.status === "late" ? "text-bg-warning" : today ? "text-bg-primary" : "text-bg-secondary"}`;
    document.querySelectorAll("#attendance-actions button").forEach((button) => {
      button.disabled = busy || (button.dataset.action === "check-in" && (Boolean(today) || checkedIn)) || (button.dataset.action === "check-out" && !checkedIn);
    });
    if (showOvertime) {
      $("regular-time").textContent = minutesLabel(current?.regular_minutes || 0);
      $("overtime-time").textContent = minutesLabel(current?.overtime_minutes || 0);
      $("standard-hours").textContent = String((data.standard_daily_minutes || 480) / 60);
    }
    renderHistory();
  }

  function renderHistory() {
    const from = $("filter-from").value;
    const to = $("filter-to").value;
    const rows = (data.history || []).filter((row) => (!from || row.work_date >= from) && (!to || row.work_date <= to));
    const columns = showOvertime ? 6 : 5;
    if (!rows.length) {
      historyBody.replaceChildren();
      const tr = document.createElement("tr"); const td = document.createElement("td");
      td.colSpan = columns; td.className = "text-secondary py-4"; td.textContent = "No attendance records match these dates."; tr.append(td); historyBody.append(tr); return;
    }
    historyBody.replaceChildren();
    rows.forEach((row) => {
      const tr = document.createElement("tr");
      [row.work_date, timeLabel(row.check_in_at), timeLabel(row.check_out_at), minutesLabel(row.working_minutes)].forEach((value) => { const td = document.createElement("td"); td.textContent = value; tr.append(td); });
      if (showOvertime) { const td = document.createElement("td"); td.textContent = minutesLabel(row.overtime_minutes || 0); tr.append(td); }
      const status = document.createElement("td"); const pill = document.createElement("span"); pill.className = `badge ${row.status === "late" ? "text-bg-warning" : "text-bg-light"}`; pill.textContent = statusLabel(row.status); status.append(pill); tr.append(status); historyBody.append(tr);
    });
  }

  async function load() {
    try {
      const response = await fetch("/api/attendance/me", { headers: { Accept: "application/json" }, credentials: "same-origin" });
      if (!response.ok) throw new Error(response.status === 401 || response.status === 403 ? "Your session cannot access this attendance page." : "Attendance could not be loaded. Please try again.");
      data = await response.json(); render();
      if (showOvertime) await loadOvertime();
    } catch (error) { showMessage(error.message || "Network error while loading attendance. Check your connection and retry.", "danger"); }
  }

  async function loadOvertime() {
    const month = $("overtime-month").value;
    try {
      const response = await fetch(`/api/attendance/overtime/me?month=${encodeURIComponent(month)}`, { headers: { Accept: "application/json" }, credentials: "same-origin" });
      if (!response.ok) throw new Error("Monthly overtime could not be loaded.");
      const result = await response.json();
      $("monthly-overtime").textContent = minutesLabel(result.total_overtime_minutes);
      $("standard-hours").textContent = String(result.standard_daily_minutes / 60);
      const history = $("monthly-overtime-history"); history.replaceChildren();
      if (!result.records.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 4; td.className = "text-secondary"; td.textContent = "No overtime records for this month."; tr.append(td); history.append(tr); }
      result.records.forEach((row) => { const tr = document.createElement("tr"); [row.work_date, minutesLabel(row.working_minutes), minutesLabel(row.regular_minutes), minutesLabel(row.overtime_minutes)].forEach((value) => { const td = document.createElement("td"); td.textContent = value; tr.append(td); }); history.append(tr); });
    } catch (error) { showMessage(error.message || "Network error while loading overtime.", "danger"); }
  }

  document.querySelectorAll("#attendance-actions button").forEach((button) => button.addEventListener("click", async () => {
    if (busy) return; busy = true; render(); message.classList.add("d-none");
    try {
      const response = await fetch(`/api/attendance/${button.dataset.action}`, { method: "POST", credentials: "same-origin", headers: { Accept: "application/json", "X-CSRFToken": document.querySelector('meta[name="csrf-token"]').content } });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || "Attendance action failed. Please try again.");
      showMessage("Attendance updated successfully.", "success"); await load();
    } catch (error) { showMessage(error.message || "Network error. Refresh to confirm whether the action reached the server.", "danger"); }
    finally { busy = false; render(); }
  }));
  [$("filter-from"), $("filter-to")].forEach((input) => input.addEventListener("change", renderHistory));
  $("clear-filters").addEventListener("click", () => { $("filter-from").value = ""; $("filter-to").value = ""; renderHistory(); });
  if (showOvertime) {
    const currentDate = new Date();
    $("overtime-month").value = `${currentDate.getFullYear()}-${String(currentDate.getMonth() + 1).padStart(2, "0")}`;
    $("overtime-month").addEventListener("change", loadOvertime);
  }
  load();
});
