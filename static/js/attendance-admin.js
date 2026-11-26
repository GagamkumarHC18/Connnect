document.addEventListener("DOMContentLoaded", () => {
  const $ = (id) => document.getElementById(id);
  const message = $("hr-attendance-message");
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const minutesLabel = (minutes) => `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`;
  const timeLabel = (value) => value ? new Intl.DateTimeFormat(undefined, { timeZone: "Asia/Kolkata", hour: "numeric", minute: "2-digit" }).format(new Date(value)) : "—";
  const statusLabel = (status) => ({ present: "Present", late: "Late", half_day: "Half day", absent: "Absent" })[status] || status;
  const showMessage = (text, kind) => { message.textContent = text; message.className = `alert alert-${kind}`; message.classList.remove("d-none"); };
  const addCell = (row, value) => { const cell = document.createElement("td"); cell.textContent = value ?? "—"; row.append(cell); return cell; };
  const csrfFetch = (url, body, method = "POST") => fetch(url, { method, credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body) });

  async function loadSettings() {
    const response = await fetch("/api/attendance/admin/settings", { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("Attendance settings could not be loaded.");
    const settings = await response.json(); $("standard-daily-hours").value = settings.standard_daily_hours; $("manual-fallback-enabled").checked = settings.manual_fallback_enabled;
  }

  async function loadRecords() {
    const params = new URLSearchParams(); const month = $("admin-month").value;
    if (month) params.set("month", month); else { params.set("from", $("admin-from").value); params.set("to", $("admin-to").value); }
    if ($("admin-search").value.trim()) params.set("q", $("admin-search").value.trim());
    if ($("admin-person").value) params.set("user_id", $("admin-person").value);
    try {
      const response = await fetch(`/api/attendance/admin/overview?${params}`, { credentials: "same-origin", headers: { Accept: "application/json" } }); const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Attendance records could not be loaded.");
      if (!$("admin-person").dataset.ready) {
        const select = $("admin-person"); select.replaceChildren(new Option("All employees and workers", ""));
        result.people.forEach((person) => select.add(new Option(`${person.full_name} · ${person.employee_id || "No ID"} · ${person.role === "contract_worker" ? "Contract Worker" : "Company Employee"}`, person.id)));
        select.dataset.ready = "true";
      }
      $("admin-overtime").textContent = minutesLabel(result.total_contract_overtime_minutes || 0);
      const tbody = $("admin-records"); tbody.replaceChildren();
      [...result.records, ...result.absent].forEach((record) => {
        const tr = document.createElement("tr");
        addCell(tr, record.full_name); addCell(tr, record.employee_id); addCell(tr, record.role === "contract_worker" ? "Contract Worker" : "Company Employee");
        addCell(tr, record.work_date); addCell(tr, timeLabel(record.check_in_at)); addCell(tr, timeLabel(record.check_out_at));
        addCell(tr, minutesLabel(record.working_minutes || 0)); addCell(tr, `${record.check_in_method || "—"}${record.check_in_verified ? " · verified" : ""}`);
        addCell(tr, record.role === "contract_worker" ? minutesLabel(record.overtime_minutes || 0) : "—");
        const status = document.createElement("td"); const badge = document.createElement("span"); badge.className = `badge ${record.status === "late" ? "text-bg-warning" : record.status === "absent" ? "text-bg-danger" : "text-bg-light"}`; badge.textContent = statusLabel(record.status); status.append(badge); tr.append(status); tbody.append(tr);
      });
      if (!tbody.children.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 10; td.className = "text-secondary py-4"; td.textContent = "No attendance records match these filters."; tr.append(td); tbody.append(tr); }
    } catch (error) { showMessage(error.message || "Network error while loading attendance.", "danger"); }
  }

  async function loadFaceEnrollments() {
    const response = await fetch("/api/biometric/admin/enrollments", { credentials: "same-origin", headers: { Accept: "application/json" } });
    const result = await response.json(); if (!response.ok) throw new Error(result.error || "Face enrollments could not be loaded.");
    const tbody = $("face-enrollments"); tbody.replaceChildren();
    if (!result.enrollments.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 6; td.className = "text-secondary"; td.textContent = "No face enrollment requests."; tr.append(td); tbody.append(tr); return; }
    result.enrollments.forEach((entry) => {
      const tr = document.createElement("tr"); addCell(tr, entry.full_name); addCell(tr, entry.employee_id); addCell(tr, entry.role); addCell(tr, new Date(entry.created_at).toLocaleString()); addCell(tr, entry.status);
      const action = document.createElement("td");
      if (entry.status === "pending") {
        ["approved", "rejected"].forEach((decision) => { const button = document.createElement("button"); button.type = "button"; button.className = `btn btn-sm ${decision === "approved" ? "btn-primary" : "btn-outline-danger"} me-1`; button.textContent = decision === "approved" ? "Approve" : "Reject"; button.addEventListener("click", async () => {
          try { const response = await csrfFetch(`/api/biometric/admin/enrollments/${entry.id}`, { decision }, "PATCH"); const body = await response.json(); if (!response.ok) throw new Error(body.error || "Review failed."); showMessage(`Face enrollment ${decision}.`, "success"); await loadFaceEnrollments(); }
          catch (error) { showMessage(error.message || "Review failed.", "danger"); }
        }); action.append(button); });
      } else if (entry.status === "approved") {
        const button = document.createElement("button"); button.type = "button"; button.className = "btn btn-sm btn-outline-danger"; button.textContent = "Revoke"; button.addEventListener("click", async () => {
          if (!confirm("Revoke this face registration? The person must register again and receive HR approval before using face attendance.")) return;
          try { const response = await csrfFetch(`/api/biometric/admin/enrollments/${entry.id}`, { decision: "revoked" }, "PATCH"); const body = await response.json(); if (!response.ok) throw new Error(body.error || "Revocation failed."); showMessage("Face registration revoked. The person must register again for approval.", "success"); await loadFaceEnrollments(); }
          catch (error) { showMessage(error.message || "Revocation failed.", "danger"); }
        }); action.append(button);
      } else { action.textContent = "Reviewed"; }
      tr.append(action); tbody.append(tr);
    });
  }

  async function loadDevices() {
    try {
      const response = await fetch("/api/biometric/admin/devices", { credentials: "same-origin", headers: { Accept: "application/json" } }); const result = await response.json(); if (!response.ok) throw new Error("Device records could not be loaded.");
      const tbody = $("registered-devices"); tbody.replaceChildren();
      if (!result.devices.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 5; td.className = "text-secondary"; td.textContent = "No devices registered. Physical hardware is not connected."; tr.append(td); tbody.append(tr); }
      result.devices.forEach((device) => {
        const tr = document.createElement("tr"); addCell(tr, device.device_identifier); addCell(tr, device.name); addCell(tr, device.active ? "Active" : "Disabled"); addCell(tr, device.last_seen_at ? new Date(device.last_seen_at).toLocaleString() : "Never authenticated");
        const action = document.createElement("td"); const button = document.createElement("button"); button.className = `btn btn-sm ${device.active ? "btn-outline-danger" : "btn-outline-primary"}`; button.textContent = device.active ? "Disable" : "Enable"; button.addEventListener("click", async () => {
          try { const response = await csrfFetch(`/api/biometric/admin/devices/${device.id}`, { active: !device.active }, "PATCH"); const body = await response.json(); if (!response.ok) throw new Error(body.error || "Device update failed."); await loadDevices(); }
          catch (error) { showMessage(error.message || "Device update failed.", "danger"); }
        }); action.append(button); tr.append(action); tbody.append(tr);
      });
    } catch (error) { showMessage(error.message || "Could not load device records.", "danger"); }
  }

  async function loadSyncLogs() {
    try {
      const response = await fetch("/api/biometric/admin/device-sync-logs", { credentials: "same-origin", headers: { Accept: "application/json" } }); const result = await response.json(); if (!response.ok) throw new Error("Device sync log could not be loaded.");
      const tbody = $("device-sync-logs"); tbody.replaceChildren();
      if (!result.logs.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 5; td.className = "text-secondary"; td.textContent = "No device events received."; tr.append(td); tbody.append(tr); }
      result.logs.forEach((log) => { const tr = document.createElement("tr"); addCell(tr, new Date(log.received_at).toLocaleString()); addCell(tr, log.device_id); addCell(tr, log.event_id); addCell(tr, log.accepted ? "Accepted" : "Rejected"); addCell(tr, log.reason_code); tbody.append(tr); });
    } catch (error) { showMessage(error.message || "Could not load device sync history.", "danger"); }
  }

  $("admin-filter").addEventListener("click", (event) => { event.preventDefault(); loadRecords(); });
  $("admin-month").addEventListener("change", () => { if ($("admin-month").value) { $("admin-from").value = ""; $("admin-to").value = ""; } });
  $("admin-person").addEventListener("change", loadRecords);
  $("attendance-settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try { const response = await csrfFetch("/api/attendance/admin/settings", { standard_daily_hours: $("standard-daily-hours").value, manual_fallback_enabled: $("manual-fallback-enabled").checked }); const result = await response.json(); if (!response.ok) throw new Error(result.error || "Could not save the settings."); showMessage("Attendance settings saved.", "success"); }
    catch (error) { showMessage(error.message || "Could not save attendance settings.", "danger"); }
  });
  $("device-registration").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const response = await csrfFetch("/api/biometric/admin/devices", { device_identifier: $("device-identifier").value.trim(), name: $("device-name").value.trim() }); const result = await response.json(); if (!response.ok) throw new Error(result.error || "Device registration failed.");
      $("device-token-value").textContent = result.device_token; $("device-token-panel").classList.remove("d-none"); $("device-registration").reset(); showMessage("Device registered. Copy its token now; CONNECT will not display it again.", "success"); await loadDevices();
    } catch (error) { showMessage(error.message || "Device registration failed.", "danger"); }
  });

  const now = new Date(); const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  $("admin-from").value = today; $("admin-to").value = today;
  loadSettings().catch((error) => showMessage(error.message, "danger")); loadRecords(); loadFaceEnrollments().catch((error) => showMessage(error.message, "danger")); loadDevices(); loadSyncLogs();
});
