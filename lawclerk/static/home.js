"use strict";
document.getElementById("new-check").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.target.querySelector("button");
  showError("");
  button.disabled = true;
  button.textContent = "Reading the brief…";
  try {
    const { id } = await call("POST", "/api/checks", new FormData(event.target));
    location.href = `/checks/${id}`;
  } catch (error) {
    showError(error.message);
    button.disabled = false;
    button.textContent = "Check this brief";
  }
});

for (const time of document.querySelectorAll("time")) {
  time.textContent = new Date(time.dateTime).toLocaleDateString(undefined, { dateStyle: "medium" });
}

// The first click asks and the second deletes.
for (const button of document.querySelectorAll("[data-delete]")) {
  button.addEventListener("click", async () => {
    if (!button.dataset.armed) {
      button.dataset.armed = "1";
      button.textContent = "Delete for good?";
      setTimeout(() => {
        delete button.dataset.armed;
        button.textContent = "Delete";
      }, 4000);
      return;
    }
    try {
      await call("DELETE", `/api/checks/${button.dataset.delete}`);
      button.closest("li").remove();
    } catch (error) {
      showError(error.message);
    }
  });
}
