"use strict";
// The form for a new question, and for a follow-up on the question's own page.
const asking = document.getElementById("ask");
if (asking) {
  const field = (id) => document.getElementById(id);
  const matter = field("matter");
  const show = () => {
    field("with-cases").hidden = !field("research").checked;
    field("without-cases").hidden = field("research").checked;
    if (!matter) return;
    const blocked = "noAi" in matter.selectedOptions[0].dataset;
    field("no-ai").hidden = !blocked;
    asking.querySelector("button[type=submit]").disabled = blocked;
  };
  asking.addEventListener("change", show);
  show();
  whenSent(asking, async () => {
    const made = await call("POST", "/api/questions", {
      text: field("text").value,
      model: field("model").value,
      research: field("research").checked,
      matter: matter?.value || "",
      thread: asking.dataset.thread || "",
    });
    if (asking.dataset.thread) location.reload();
    else location.href = `/questions/${made.thread}`;
  });
}
