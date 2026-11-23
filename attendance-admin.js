document.addEventListener("DOMContentLoaded", () => {
  const $ = (id) => document.getElementById(id);
  const message = $("hr-attendance-message");
  const tbody = $("admin-records");
  const minutesLabel = (minutes) => `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`;
  const timeLabel = (value) => value ? new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(new Date(value)) : "—";
  const statusLabel = (status) => ({ present: "Present", late: "Late", half_day: "Half day", absent: "Absent" })[status] || status;
  const showMessage = (text, kind) => { message.textContent = text; message.className = `alert alert-${kind}`; message.classList.remove("d-none"); };
  const addCell = (row, value) => { const cell = document.createElement("td"); cell.textContent = value ?? "—"; row.append(cell); };

  async function loadSettings() {
    const response = await fetch("/api/attendance/admin/settings", { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("Attendance settings could not be loaded.");
    const settings = await response.json(); $("standard-daily-hours").value = settings.standard_daily_hours;
  }

  async function loadRecords() {
    const params = new URLSearchParams();
    const month = $("admin-month").value;
    if (month) params.set("month", month);
    else { params.set("from", $("admin-from").value); params.set("to", $("admin-to").value); }
    if ($("admin-search").value.trim()) params.set("q", $("admin-search").value.trim());
    if ($("admin-person").value) params.set("user_id", $("admin-person").value);
    try {
      const response = await fetch(`/api/attendance/admin/overview?${params}`, { credentials: "same-origin", headers: { Accept: "application/json" } });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Attendance records could not be loaded.");
      const selected = $("admin-person").value;
      if (!selected) {
        const current = $("admin-person").value;
        $("admin-person").replaceChildren(new Option("All employees and workers", ""));
        result.people.forEach((person) => $("admin-person").add(new Option(`${person.full_name} · ${person.employee_id || "No ID"} · ${person.role === "contract_worker" ? "Contract Worker" : "Company Employee"}`, person.id)));
        $("admin-person").value = current;
      }
      $("admin-overtime").textContent = minutesLabel(result.total_contract_overtime_minutes || 0);
      tbody.replaceChildren();
      [...result.records, ...result.absent].forEach((record) => {
        const tr = document.createElement("tr");
        addCell(tr, record.full_name); addCell(tr, record.employee_id); addCell(tr, record.role === "contract_worker" ? "Contract Worker" : "Company Employee");
        addCell(tr, record.work_date); addCell(tr, timeLabel(record.check_in_at)); addCell(tr, timeLabel(record.check_out_at));
        addCell(tr, minutesLabel(record.working_minutes || 0)); addCell(tr, record.role === "contract_worker" ? minutesLabel(record.overtime_minutes || 0) : "—");
        const status = document.createElement("td"); const badge = document.createElement("span"); badge.className = `badge ${record.status === "late" ? "text-bg-warning" : record.status === "absent" ? "text-bg-danger" : "text-bg-light"}`; badge.textContent = statusLabel(record.status); status.append(badge); tr.append(status); tbody.append(tr);
      });
      if (!tbody.children.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 9; td.className = "text-secondary py-4"; td.textContent = "No attendance records match these filters."; tr.append(td); tbody.append(tr); }
    } catch (error) { showMessage(error.message || "Network error while loading records.", "danger"); }
  }

  $("admin-filter").addEventListener("click", (event) => { event.preventDefault(); loadRecords(); });
  $("admin-month").addEventListener("change", () => { if ($("admin-month").value) { $("admin-from").value = ""; $("admin-to").value = ""; } });
  $("admin-person").addEventListener("change", loadRecords);
  $("overtime-settings").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const response = await fetch("/api/attendance/admin/settings", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": document.querySelector('meta[name="csrf-token"]').content }, body: JSON.stringify({ standard_daily_hours: $("standard-daily-hours").value }) });
      const result = await response.json(); if (!response.ok) throw new Error(result.error || "Could not save the standard hours.");
      showMessage(`Standard daily hours updated to ${result.standard_daily_hours}.`, "success"); await loadRecords();
    } catch (error) { showMessage(error.message || "Network error while saving the standard hours.", "danger"); }
  });

  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  $("admin-from").value = today; $("admin-to").value = today;
  loadSettings().catch((error) => showMessage(error.message, "danger")); loadRecords();
});
