document.addEventListener("DOMContentLoaded", () => {
  const $ = (id) => document.getElementById(id);
  const message = $("attendance-message");
  const historyBody = $("attendance-history");
  const showOvertime = window.CONNECT_SHOW_OVERTIME === true;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  let data = { today: null, active: null, history: [] };
  let biometricStatus = {};
  let stream = null;
  let busy = false;
  const minutesLabel = (minutes) => `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`;
  const timeLabel = (value) => value ? new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(new Date(value)) : "â€”";
  const statusLabel = (value) => ({ present: "Present", late: "Late", half_day: "Half day", absent: "Absent" })[value] || value || "Not checked in";
  const showMessage = (text, kind) => { message.textContent = text; message.className = `alert alert-${kind}`; message.classList.remove("d-none"); };
  const postJson = (url, body) => fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body) });

  function render() {
    const today = data.today; const active = data.active; const current = active || today;
    $("check-in-time").textContent = current ? timeLabel(current.check_in_at) : "â€”";
    $("check-out-time").textContent = current?.check_out_at ? timeLabel(current.check_out_at) : "â€”";
    $("working-time").textContent = current ? minutesLabel(current.working_minutes) : "0h 00m";
    $("break-time").textContent = current ? minutesLabel(current.break_minutes || 0) : "0h 00m";
    const badge = $("attendance-status"); badge.textContent = active?.active_break ? "On break" : active ? "Checked in" : statusLabel(today?.status);
    badge.className = `badge rounded-pill ${active ? "text-bg-success" : today?.status === "late" ? "text-bg-warning" : today ? "text-bg-primary" : "text-bg-secondary"}`;
    if (showOvertime) { $("overtime-time").textContent = minutesLabel(current?.overtime_minutes || 0); $("standard-hours").textContent = String((data.standard_daily_minutes || 480) / 60); }
    document.querySelectorAll("#manual-panel [data-action]").forEach((button) => { button.disabled = busy || (button.dataset.action === "check-in" && Boolean(today || active)) || (button.dataset.action === "check-out" && (!active || active.active_break)); });
    $("break-state").textContent = active?.active_break ? "Your break is in progress. End it before checking out." : active ? "You are checked in. Start a break when you need one." : "Check in before starting a break. End your break before checking out.";
    $("break-start").disabled = busy || !active || active.active_break;
    $("break-end").disabled = busy || !active || !active.active_break;
    renderHistory();
  }

  function renderHistory() {
    const from = $("filter-from").value; const to = $("filter-to").value;
    const rows = (data.history || []).filter((row) => (!from || row.work_date >= from) && (!to || row.work_date <= to));
    const columns = showOvertime ? 7 : 6; historyBody.replaceChildren();
    if (!rows.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = columns; td.className = "text-secondary py-4"; td.textContent = "No attendance records match these dates."; tr.append(td); historyBody.append(tr); return; }
    rows.forEach((row) => {
      const tr = document.createElement("tr");
      [row.work_date, timeLabel(row.check_in_at), timeLabel(row.check_out_at), minutesLabel(row.working_minutes), minutesLabel(row.break_minutes || 0)].forEach((value) => { const td = document.createElement("td"); td.textContent = value; tr.append(td); });
      if (showOvertime) { const td = document.createElement("td"); td.textContent = minutesLabel(row.overtime_minutes || 0); tr.append(td); }
      const status = document.createElement("td"); const pill = document.createElement("span"); pill.className = `badge ${row.status === "late" ? "text-bg-warning" : "text-bg-light"}`; pill.textContent = statusLabel(row.status); status.append(pill); tr.append(status); historyBody.append(tr);
    });
  }

  async function loadAttendance() {
    const response = await fetch("/api/attendance/me", { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("Attendance could not be loaded. Refresh and try again.");
    data = await response.json(); render();
  }

  async function loadOvertime() {
    if (!showOvertime) return;
    const month = $("overtime-month").value;
    const response = await fetch(`/api/attendance/overtime/me?month=${encodeURIComponent(month)}`, { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("Monthly overtime could not be loaded.");
    const result = await response.json(); $("monthly-overtime").textContent = minutesLabel(result.approved_overtime_minutes); $("pending-overtime").textContent = minutesLabel(result.pending_overtime_minutes); $("standard-hours").textContent = String(result.standard_daily_minutes / 60);
    const history = $("monthly-overtime-history"); history.replaceChildren();
    if (!result.records.length) { const tr = document.createElement("tr"); const td = document.createElement("td"); td.colSpan = 5; td.className = "text-secondary"; td.textContent = "No overtime records for this month."; tr.append(td); history.append(tr); }
    result.records.forEach((row) => { const tr = document.createElement("tr"); [row.work_date, minutesLabel(row.working_minutes), minutesLabel(row.regular_minutes), minutesLabel(row.overtime_minutes), (row.overtime_approval_status || "not applicable").replaceAll("_", " ")].forEach((value) => { const td = document.createElement("td"); td.textContent = value; tr.append(td); }); history.append(tr); });
  }

  async function loadBiometricStatus() {
    const response = await fetch("/api/biometric/status", { credentials: "same-origin", headers: { Accept: "application/json" } });
    if (!response.ok) throw new Error("Biometric options could not be loaded.");
    biometricStatus = await response.json();
    $("manual-panel").classList.toggle("d-none", !biometricStatus.manual_fallback_enabled);
    $("break-panel").classList.toggle("d-none", !biometricStatus.manual_fallback_enabled);
    $("manual-fallback-state").textContent = biometricStatus.manual_fallback_enabled ? "Manual fallback is enabled by HR" : "Manual fallback is disabled by HR";
    $("face-disabled-message").classList.toggle("d-none", biometricStatus.face_available);
    $("face-model-status").textContent = biometricStatus.face_available ? "Face verification is available." : `Face verification is unavailable. ${biometricStatus.face_service_error || "The server face service is not ready."}`;
    const state = biometricStatus.biometric_registration_status || "not_registered";
    const approved = biometricStatus.attendance_verification_ready;
    $("face-enrollment-chip").textContent = approved ? "Approved - Ready" : state === "pending" ? "Waiting for HR" : state === "revoked" ? "Revoked - Re-registration needed" : state === "rejected" ? "Rejected - Re-registration needed" : "Not registered";
    $("face-readiness").textContent = approved ? "Biometric Registration: Approved. Attendance Verification: Ready. Verify your face for each punch; no daily registration or repeated HR approval is needed." : state === "pending" ? "Biometric Registration: Pending HR approval. Do not register again while HR reviews it." : "Biometric Registration: Not approved. Sign out and choose “Sign in and set up face attendance” on the login page.";
    $("face-verify").classList.toggle("d-none", !approved || !biometricStatus.face_available);
    $("face-camera-start").classList.toggle("d-none", !approved || !biometricStatus.face_available);
  }
  async function startCamera() {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("Camera access requires a supported browser and a secure HTTPS or localhost connection.");
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user", width: { ideal: 960 }, height: { ideal: 720 } }, audio: false });
      const video = $("face-camera"); video.srcObject = stream; video.classList.remove("d-none"); $("face-camera-placeholder").classList.add("d-none");
      $("face-camera-stop").classList.remove("d-none"); $("face-camera-start").classList.add("d-none");
      $("face-state").textContent = "Camera is active. Position one face in the frame.";
    } catch (error) {
      const reason = error.name === "NotAllowedError" ? "Camera permission was denied. Allow camera access in your browser or use the permitted fallback." : error.name === "NotFoundError" ? "No camera was found on this device." : "Camera could not start. Check that it is not being used by another app.";
      throw new Error(reason);
    }
  }

  function stopCamera() {
    if (stream) stream.getTracks().forEach((track) => track.stop()); stream = null;
    const video = $("face-camera"); if (video) video.srcObject = null;
    video?.classList.add("d-none"); $("face-camera-placeholder")?.classList.remove("d-none");
    $("face-camera-stop")?.classList.add("d-none"); $("face-camera-start")?.classList.remove("d-none");
  }

  async function captureFrame() {
    const video = $("face-camera");
    if (!stream || !video.videoWidth) throw new Error("Start the camera and wait for the preview before continuing.");
    const canvas = document.createElement("canvas"); canvas.width = video.videoWidth; canvas.height = video.videoHeight;
    canvas.getContext("2d", { alpha: false }).drawImage(video, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.86));
    if (!blob) throw new Error("Could not capture a camera frame.");
    return blob;
  }

  async function postFace(url) {
    const image = await captureFrame(); const form = new FormData(); form.append("image", image, "camera-frame.jpg");
    const response = await fetch(url, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf, Accept: "application/json" }, body: form });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || "Face attendance failed.");
    return result;
  }

  document.querySelectorAll("[data-open-panel]").forEach((button) => button.addEventListener("click", () => { document.querySelectorAll(".method-panel").forEach((panel) => panel.classList.add("d-none")); $(button.dataset.openPanel).classList.remove("d-none"); $(button.dataset.openPanel).scrollIntoView({ behavior: "smooth", block: "start" }); }));
  document.querySelectorAll("[data-close-panel]").forEach((button) => button.addEventListener("click", () => { button.closest(".method-panel").classList.add("d-none"); stopCamera(); }));
  $("face-camera-start").addEventListener("click", async () => { try { await startCamera(); } catch (error) { showMessage(error.message, "warning"); } });
  $("face-camera-stop").addEventListener("click", stopCamera);
  $("face-verify").addEventListener("click", async () => {
    try { busy = true; const result = await postFace("/api/biometric/face/verify"); showMessage(`Face verified. ${result.action === "check_in" ? "Check-in" : "Check-out"} recorded at ${timeLabel(result.recorded_at)}.`, "success"); stopCamera(); await loadAttendance(); await loadOvertime(); }
    catch (error) { showMessage(error.message || "Face verification failed. No attendance was recorded.", "danger"); }
    finally { busy = false; }
  });

  document.querySelectorAll("#manual-panel [data-action]").forEach((button) => button.addEventListener("click", async () => {
    if (busy) return; busy = true; render();
    try { const response = await fetch(`/api/attendance/${button.dataset.action}`, { method: "POST", credentials: "same-origin", headers: { Accept: "application/json", "X-CSRFToken": csrf } }); const result = await response.json(); if (!response.ok) throw new Error(result.error || "Manual attendance failed."); showMessage(`Manual ${result.action === "check_in" ? "check-in" : "check-out"} recorded.`, "success"); await loadAttendance(); await loadOvertime(); }
    catch (error) { showMessage(error.message || "Attendance action failed.", "danger"); }
    finally { busy = false; render(); }
  }));
  async function changeBreak(action) {
    if (busy) return; busy = true; render();
    try {
      const response = await fetch(`/api/attendance/break/${action}`, { method: "POST", credentials: "same-origin", headers: { Accept: "application/json", "X-CSRFToken": csrf } });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "Break update failed.");
      showMessage(action === "start" ? "Your break has started." : "Your break has ended.", "success");
      await loadAttendance(); await loadOvertime();
    } catch (error) { showMessage(error.message || "Break update failed.", "danger"); }
    finally { busy = false; render(); }
  }
  $("break-start").addEventListener("click", () => changeBreak("start"));
  $("break-end").addEventListener("click", () => changeBreak("end"));
  [$("filter-from"), $("filter-to")].forEach((input) => input.addEventListener("change", renderHistory));
  $("clear-filters").addEventListener("click", () => { $("filter-from").value = ""; $("filter-to").value = ""; renderHistory(); });
  if (showOvertime) { const now = new Date(); $("overtime-month").value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`; $("overtime-month").addEventListener("change", () => loadOvertime().catch((error) => showMessage(error.message, "danger"))); }
  Promise.all([loadAttendance(), loadBiometricStatus(), loadOvertime()]).catch((error) => showMessage(error.message || "Attendance could not be loaded.", "danger"));
  window.addEventListener("pagehide", stopCamera);
});

