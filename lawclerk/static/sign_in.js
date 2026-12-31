"use strict";
const holder = document.getElementById("google-button");
if (window.google) {
  google.accounts.id.initialize({
    client_id: holder.dataset.client,
    callback: async ({ credential }) => {
      try {
        await call("POST", "/api/sign-in", { credential });
        location.href = "/";
      } catch (error) {
        showError(error.message);
      }
    },
  });
  google.accounts.id.renderButton(holder, { theme: "outline", size: "large" });
} else {
  showError("Google sign-in did not load. Check your connection or content blocker, then reload.");
}
