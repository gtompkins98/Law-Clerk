"use strict";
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
