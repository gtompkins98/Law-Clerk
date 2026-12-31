"use strict";
for (const form of document.querySelectorAll(".key")) {
  const input = form.querySelector("input");
  const status = form.querySelector(".status");
  const remove = form.querySelector(".remove");
  const save = async (key) => {
    try {
      const { saved } = await call("PUT", "/api/keys", { service: form.dataset.service, key });
      input.value = "";
      input.placeholder = saved ? "Saved. Paste a new one to replace it." : "Paste it here";
      remove.hidden = !saved;
      if (saved) status.replaceChildren("Saved. ", el("a", { href: "/" }, "Check a brief"));
      else status.textContent = "Removed.";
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
