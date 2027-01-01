"use strict";
const place = document.getElementById("matter");
const model = document.getElementById("model");

function showModels() {
  const blocked = "noAi" in place.selectedOptions[0].dataset;
  model.disabled = blocked; // a disabled choice is not sent, which means no AI
  document.getElementById("ai-hint").hidden = blocked;
  document.getElementById("no-ai-hint").hidden = !blocked;
}
place.addEventListener("change", showModels);
showModels();

document.getElementById("new-check").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.target.querySelector("button");
  const chosen = model.disabled ? "" : model.value;
  showError("");
  button.disabled = true;
  button.textContent = "Reading the brief…";
  try {
    const made = await call("POST", "/api/checks", new FormData(event.target));
    if (made.fill) {
      button.textContent = "Filling in the client and matter…";
      // If this fails, the matter's page says why. The check goes ahead either way.
      await call("POST", `/api/matters/${made.matter}/fill`, { document: made.document, model: chosen }).catch(() => {});
    }
    location.href = `/checks/${made.id}`;
  } catch (error) {
    showError(error.message);
    button.disabled = false;
    button.textContent = "Check this brief";
  }
});
