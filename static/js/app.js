document.addEventListener("DOMContentLoaded", function () {
  const sidebar = document.getElementById("connectSidebar");
  const sidebarToggle = document.querySelector(".sidebar-toggle");
  if (sidebar && sidebarToggle) {
    const backdrop = document.createElement("div");
    backdrop.className = "sidebar-backdrop";
    backdrop.setAttribute("aria-hidden", "true");
    document.body.append(backdrop);
    const closeSidebar = () => {
      sidebar.classList.remove("is-open");
      backdrop.classList.remove("is-visible");
      sidebarToggle.setAttribute("aria-expanded", "false");
    };
    sidebarToggle.addEventListener("click", () => {
      const open = !sidebar.classList.contains("is-open");
      sidebar.classList.toggle("is-open", open);
      backdrop.classList.toggle("is-visible", open);
      sidebarToggle.setAttribute("aria-expanded", String(open));
    });
    backdrop.addEventListener("click", closeSidebar);
    document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeSidebar(); });
    sidebar.querySelectorAll("a").forEach((link) => link.addEventListener("click", closeSidebar));

  // Expandable sidebar sections (Attendance, Reports)
  sidebar.querySelectorAll(".sidebar-section-toggle").forEach(function (toggle) {
    toggle.addEventListener("click", function (event) {
      event.stopPropagation();
      const expanded = toggle.getAttribute("aria-expanded") === "true";
      toggle.setAttribute("aria-expanded", String(!expanded));
      const submenuId = toggle.getAttribute("aria-controls");
      const submenu = submenuId ? document.getElementById(submenuId) : null;
      if (submenu) {
        submenu.classList.toggle("closed", expanded);
        submenu.setAttribute("aria-hidden", String(expanded));
      }
    });
  });
  }

  document.querySelectorAll(".password-field-wrap").forEach(function (fieldWrap) {
    const input = fieldWrap.querySelector("input.password-toggle-field");
    const toggleButton = fieldWrap.querySelector(".password-toggle");

    if (!input || !toggleButton) {
      return;
    }

    toggleButton.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();

      const showPassword = input.type === "password";
      input.type = showPassword ? "text" : "password";
      toggleButton.setAttribute("aria-pressed", String(showPassword));
      toggleButton.setAttribute("aria-label", showPassword ? "Hide password" : "Show password");
      toggleButton.title = showPassword ? "Hide password" : "Show password";
      toggleButton.innerHTML = showPassword ? '<span aria-hidden="true">🙈</span>' : '<span aria-hidden="true">👁</span>';
      input.focus();
    });

    toggleButton.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        toggleButton.click();
      }
    });
  });
});
