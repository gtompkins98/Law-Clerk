"use strict";
const menuError = document.getElementById("menu-error");

function showMenuError(message) {
  menuError.textContent = message;
  menuError.hidden = !message;
}

for (const button of document.querySelectorAll("[data-new]")) {
  const form = document.getElementById(button.dataset.new);
  button.addEventListener("click", () => {
    form.hidden = !form.hidden;
    button.setAttribute("aria-expanded", String(!form.hidden));
    if (!form.hidden) form.elements.name.focus();
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const send = form.querySelector("button");
    send.disabled = true;
    showMenuError("");
    try {
      const made = await call("POST", form.dataset.path, { name: form.elements.name.value });
      // A new matter opens on its details, where a first document can fill them in.
      location.href = made.task ? `/tasks/${made.task}` : `/matters/${made.matter}`;
    } catch (error) {
      showMenuError(error.message);
      send.disabled = false;
    }
  });
}

const dropdowns = [...document.querySelectorAll(".dropdown")];
document.addEventListener("click", (event) => {
  for (const dropdown of dropdowns) if (!dropdown.contains(event.target)) dropdown.open = false;
});
document.addEventListener("keydown", (event) => {
  const open = event.key === "Escape" && dropdowns.find((dropdown) => dropdown.open);
  if (!open) return;
  open.open = false;
  open.querySelector("summary").focus();
});

const place = document.querySelector(".files")?.dataset.place;
const openDocument = (id) => (location.href = `/documents/${id}${place ? `?in=${place}` : ""}`);

const addOpen = document.getElementById("add-open");
const addList = document.getElementById("add-list");
addOpen?.addEventListener("click", () => {
  addList.hidden = !addList.hidden;
  addOpen.setAttribute("aria-expanded", String(!addList.hidden));
  if (!addList.hidden) addList.scrollIntoView({ block: "nearest" });
});
for (const button of document.querySelectorAll("[data-reuse]")) {
  button.addEventListener("click", async () => {
    button.disabled = true;
    showMenuError("");
    try {
      await call("POST", `/api/documents/${button.dataset.reuse}/places`, { matter: place });
      openDocument(button.dataset.reuse);
    } catch (error) {
      showMenuError(error.message);
      button.disabled = false;
    }
  });
}

const menuFile = document.getElementById("menu-file");
menuFile?.addEventListener("change", async () => {
  if (!menuFile.files.length) return;
  const label = document.getElementById("menu-adding");
  const wording = label.textContent;
  const body = new FormData();
  body.append("file", menuFile.files[0]);
  body.append("place", place);
  showMenuError("");
  menuFile.disabled = true;
  label.textContent = "Adding…";
  try {
    openDocument((await call("POST", "/api/documents", body)).id);
  } catch (error) {
    showMenuError(error.message);
    menuFile.disabled = false;
    menuFile.value = "";
    label.textContent = wording;
  }
});

// With many documents the menu scrolls by itself, so bring the open one into view.
const menuBox = document.querySelector(".menu");
const active = document.querySelector(".pages [aria-current]");
if (active) {
  const below = active.getBoundingClientRect().bottom - menuBox.getBoundingClientRect().bottom;
  if (below > 0) menuBox.scrollTop += below + 16;
}
