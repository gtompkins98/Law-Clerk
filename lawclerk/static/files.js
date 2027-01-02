"use strict";

// Run a form's work once, with its button showing that it is under way.
function whenSent(form, work) {
  form?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    const label = button.textContent;
    showError("");
    button.disabled = true;
    try {
      await work(button);
    } catch (error) {
      showError(error.message);
      document.getElementById("error").scrollIntoView({ block: "center" });
      button.disabled = false;
      button.textContent = label;
    }
  });
}

for (const form of document.querySelectorAll("[data-send]")) {
  whenSent(form, async () => {
    const body = Object.fromEntries(new FormData(form));
    if ("ai" in body) body.ai = body.ai === "yes";
    const made = await call(form.dataset.method, form.dataset.send, body);
    if (form.dataset.go === "check") location.href = `/checks/${made.id}${location.search}`;
    else if (form.dataset.go === "matter" || body.matter === "new") location.href = `/matters/${made.matter}`;
    else if (form.dataset.go === "move") location.href = `${location.pathname}?in=${made.place}`;
    else location.reload();
  });
}

const fill = (matter, document, model) => call("POST", `/api/matters/${matter}/fill`, { document, model });

const adding = document.getElementById("add-document");
whenSent(adding, async (button) => {
  button.textContent = "Adding…";
  const added = await call("POST", `/api/matters/${adding.dataset.matter}/documents`, new FormData(adding));
  const model = document.getElementById("fill")?.value;
  if (model) {
    button.textContent = "Filling in the details…";
    // The document is saved by now. If this fails, the page says why when it reloads.
    await fill(adding.dataset.matter, added.id, model).catch(() => {});
  }
  location.reload();
});

const filling = document.getElementById("fill-from");
whenSent(filling, async (button) => {
  button.textContent = "Filling in the details…";
  const value = (id) => document.getElementById(id).value;
  await fill(filling.dataset.matter, value("from"), value("from-model"));
  location.reload();
});

// The first click asks and the second deletes.
for (const button of document.querySelectorAll("[data-delete]")) {
  const label = button.textContent;
  button.addEventListener("click", async () => {
    if (!button.dataset.armed) {
      button.dataset.armed = "1";
      button.textContent = button.dataset.sure || "Delete for good?";
      setTimeout(() => {
        delete button.dataset.armed;
        button.textContent = label;
      }, 5000);
      return;
    }
    try {
      await call("DELETE", button.dataset.delete);
      if (button.dataset.after) location.href = button.dataset.after;
      else button.closest("li").remove();
    } catch (error) {
      showError(error.message);
    }
  });
}
