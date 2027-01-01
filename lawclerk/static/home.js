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

// Chrome and Edge can reopen the folder used last time for the same id, even after a restart.
// Other browsers keep their own file window, and choose the folder themselves.
const fileInput = document.getElementById("file");
let picking = false;
let usePicker = "showOpenFilePicker" in window;
fileInput.addEventListener("click", async (event) => {
  if (!usePicker) return;
  event.preventDefault();
  if (picking) return;
  picking = true;
  try {
    const [handle] = await window.showOpenFilePicker({
      id: "briefs",
      types: [
        {
          description: "Briefs",
          accept: {
            "application/pdf": [".pdf"],
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": [".docx"],
            "text/plain": [".txt"],
          },
        },
      ],
    });
    const chosen = new DataTransfer();
    chosen.items.add(await handle.getFile());
    fileInput.files = chosen.files;
  } catch (error) {
    if (error.name !== "AbortError") {
      usePicker = false;
      fileInput.click();
    }
  } finally {
    picking = false;
  }
});
