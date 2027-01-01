"use strict";
for (const form of document.querySelectorAll(".key")) {
  const input = form.querySelector("input");
  const status = form.querySelector(".status");
  const remove = form.querySelector(".remove");
  const save = async (key) => {
    status.textContent = key ? "Saving and testing…" : "Removing…";
    try {
      const { saved, test, message } = await call("PUT", "/api/keys", { service: form.dataset.service, key });
      input.value = "";
      input.placeholder = saved ? "Saved. Paste a new one to replace it." : "Paste it here";
      remove.hidden = !saved;
      if (!saved) status.textContent = "Removed.";
      else if (test === "refused") status.textContent = `Saved, but it does not work yet. ${message}`;
      else if (test === "unknown") status.textContent = `Saved, but it could not be tested. ${message}`;
      else status.replaceChildren("Saved, and the key was accepted. ", el("a", { href: "/check" }, "Check a brief"));
    } catch (error) {
      status.textContent = error.message;
    }
  };
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (input.value.trim()) save(input.value);
  });
  remove.addEventListener("click", () => save(""));
}
