document.addEventListener("DOMContentLoaded", function () {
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
