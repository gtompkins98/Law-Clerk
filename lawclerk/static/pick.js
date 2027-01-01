"use strict";
// Chrome and Edge can reopen the folder used last time for the same id, even after a restart.
// Other browsers keep their own file window, and choose the folder themselves.
let picking = false;
let usePicker = "showOpenFilePicker" in window;
async function pick(event) {
  const fileInput = event.currentTarget;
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
    fileInput.dispatchEvent(new Event("change", { bubbles: true }));
  } catch (error) {
    if (error.name !== "AbortError") {
      usePicker = false;
      fileInput.click();
    }
  } finally {
    picking = false;
  }
}
for (const input of document.querySelectorAll("input[type=file]")) input.addEventListener("click", pick);
