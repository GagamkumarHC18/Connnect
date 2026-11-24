document.addEventListener("DOMContentLoaded", () => {
  const $ = (id) => document.getElementById(id);
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
  let stream = null;
  const registrationMode = document.querySelector(".attendance-page")?.dataset.registrationMode === "true";
  const message = (text, kind = "info") => { const box = $("setup-message"); box.className = `alert alert-${kind}`; box.textContent = text; };
  const stopCamera = () => {
    if (stream) stream.getTracks().forEach((track) => track.stop());
    stream = null;
    const video = $("setup-camera"); video.srcObject = null; video.classList.add("d-none");
    $("setup-placeholder").classList.remove("d-none"); $("setup-camera-start").classList.remove("d-none"); $("setup-camera-stop").classList.add("d-none");
  };
  const cameraError = (error) => {
    if (error.name === "NotAllowedError" || error.name === "SecurityError") return "Camera access was blocked. Allow camera access for this site in your browser and device settings. Camera access requires HTTPS or localhost.";
    if (error.name === "NotFoundError" || error.name === "DevicesNotFoundError") return "No camera was found on this device.";
    if (error.name === "NotReadableError" || error.name === "TrackStartError") return "The camera is busy or unavailable. Close other apps using it and try again.";
    return error.message || "Camera could not start. Check browser permissions and try again.";
  };
  const status = async () => {
    const response = await fetch("/api/biometric/status", { credentials: "same-origin", headers: { Accept: "application/json" } });
    const result = await response.json(); if (!response.ok) throw new Error(result.error || "Could not load face registration status.");
    const label = $("setup-status"), help = $("setup-help");
    if (result.face_enrollment_status === "approved" && result.attendance_verification_ready) {
      label.textContent = registrationMode ? "Face registration approved" : "Approved - ready for daily face verification"; label.className = "text-success fw-semibold";
      help.textContent = registrationMode ? "Your face registration is approved. HR still needs to approve your CONNECT account before attendance is available." : "Your registration is complete. Open My Attendance and verify your face for each check-in and check-out. HR approval is not repeated.";
      $("setup-form").classList.add("d-none");
      $("setup-replace").classList.remove("d-none");
    } else if (result.face_enrollment_status === "pending") {
      label.textContent = "Waiting for HR approval"; label.className = "text-warning-emphasis fw-semibold";
      help.textContent = registrationMode ? "Wait for HR. Face registration and CONNECT account approval are reviewed separately." : "You only need to wait. Do not register again. You can still open your dashboard."; $("setup-form").classList.add("d-none");
      $("setup-replace").classList.add("d-none");
    } else {
      label.textContent = result.face_enrollment_status === "rejected" || result.face_enrollment_status === "revoked" ? "New registration is needed" : "Not registered";
      label.className = "fw-semibold";
      help.textContent = result.face_available ? "Register once below. HR will review it once before you can use face attendance." : `Face setup is unavailable. ${result.face_service_error || "The server face service is not ready."} Contact your administrator to fix the server setting, or use an HR-approved attendance option.`;
      $("setup-form").classList.toggle("d-none", !result.face_available);
      $("setup-replace").classList.add("d-none");
      $("setup-consent").checked = result.face_consent_active;
      $("setup-submit").disabled = !result.face_consent_active;
    }
  };
  $("setup-replace").addEventListener("click", async () => {
    if (!confirm("Remove your saved face registration? You will need to register again and wait for HR approval.")) return;
    try {
      const response = await fetch("/api/biometric/face/withdraw", { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf, Accept: "application/json" } });
      const result = await response.json(); if (!response.ok) throw new Error(result.error || "Could not remove registration.");
      message("Face registration removed. Register again only if you want to use face attendance.", "success"); await status();
    } catch (error) { message(error.message, "danger"); }
  });
  $("setup-consent").addEventListener("change", async () => {
    const checked = $("setup-consent").checked; $("setup-submit").disabled = !checked;
    if (!checked) return;
    try {
      const response = await fetch("/api/biometric/consent", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf, Accept: "application/json" }, body: JSON.stringify({ consent: true }) });
      const result = await response.json(); if (!response.ok) throw new Error(result.error || "Consent could not be saved.");
    } catch (error) { $("setup-consent").checked = false; $("setup-submit").disabled = true; message(error.message, "danger"); }
  });
  $("setup-camera-start").addEventListener("click", async () => {
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error("Camera access needs a supported browser and HTTPS or localhost.");
      const cameraStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user" }, audio: false });
      stream = cameraStream;
      const video = $("setup-camera"); video.srcObject = stream; video.classList.remove("d-none"); $("setup-placeholder").classList.add("d-none");
      await video.play();
      $("setup-camera-start").classList.add("d-none"); $("setup-camera-stop").classList.remove("d-none"); $("setup-submit").disabled = !$("setup-consent").checked;
    } catch (error) { if (stream) stopCamera(); message(cameraError(error), "warning"); }
  });
  $("setup-camera-stop").addEventListener("click", stopCamera);
  $("setup-submit").addEventListener("click", async () => {
    try {
      if (!$("setup-consent").checked) throw new Error("Please agree before registering.");
      const video = $("setup-camera"); if (!stream || !video.videoWidth) throw new Error("Start the camera and wait for the preview.");
      const canvas = document.createElement("canvas"); canvas.width = video.videoWidth; canvas.height = video.videoHeight;
      canvas.getContext("2d", { alpha: false }).drawImage(video, 0, 0);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.86)); if (!blob) throw new Error("Could not capture a camera frame.");
      const form = new FormData(); form.append("image", blob, "camera-frame.jpg");
      const response = await fetch("/api/biometric/face/enroll", { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf, Accept: "application/json" }, body: form });
      const result = await response.json(); if (!response.ok) throw new Error(result.error || "Face registration failed.");
      message("Face registered. HR approval is needed once; daily attendance will use face verification without another registration.", "success");
      stopCamera(); await status();
    } catch (error) { message(error.message || "Face registration failed.", "danger"); }
  });
  window.addEventListener("pagehide", stopCamera);
  status().catch((error) => message(error.message, "danger"));
});
