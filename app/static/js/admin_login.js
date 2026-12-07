(() => {
  const form = document.getElementById("login-form");
  const errorRegion = document.getElementById("login-error");
  if (!form || !errorRegion) return;

  const submitButton = form.querySelector('button[type="submit"]');

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorRegion.hidden = true;
    errorRegion.textContent = "";
    if (!form.reportValidity()) return;

    const formData = new FormData(form);
    submitButton.disabled = true;
    submitButton.textContent = "Signing in…";

    try {
      const response = await fetch("/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": String(formData.get("csrf_token") || ""),
        },
        body: JSON.stringify({
          username: String(formData.get("username") || "").trim(),
          password: String(formData.get("password") || ""),
        }),
      });
      const payload = await response.json();
      if (!response.ok) {
        const retryAfter = response.headers.get("Retry-After");
        errorRegion.textContent = response.status === 429
          ? `${payload.error || "Sign-in temporarily locked."}${retryAfter ? ` Try again in ${retryAfter} seconds.` : ""}`
          : payload.error || "Unable to sign in. Check your details and try again.";
        errorRegion.hidden = false;
        return;
      }
      window.location.assign("/admin/today");
    } catch (error) {
      errorRegion.textContent = "The sign-in service could not be reached. Please try again.";
      errorRegion.hidden = false;
    } finally {
      submitButton.disabled = false;
      submitButton.textContent = "Sign in";
    }
  });
})();
