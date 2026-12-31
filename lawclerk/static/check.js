"use strict";
const list = document.getElementById("authorities");
const filters = document.getElementById("filters");
const progress = document.getElementById("progress");
const extras = document.getElementById("extras");
const path = `/api/checks/${list.dataset.id}`;

const LEVELS = [
  ["problem", "Fix or confirm"],
  ["look", "Take a look"],
  ["unchecked", "Not checked"],
  ["clear", "No issues"],
  ["pending", "Still checking"],
];
const LABELS = Object.fromEntries(LEVELS);
const RANK = Object.fromEntries(LEVELS.map(([level], index) => [level, index]));
const QUOTES = {
  exact: "The quotation matches",
  altered: "The quotation matches, allowing for its marked changes",
  close: "The quotation is close but not word for word",
  missing: "The quotation was not found in the opinion",
};
const VERDICTS = {
  supports: "Supports the point",
  partly: "Supports part of the point",
  does_not: "May not support the point",
  unclear: "Unclear",
};
let shown = "all";
let report = null;
const open = new Set();

function drawFilters() {
  const counts = {};
  for (const authority of report.authorities) counts[authority.level] = (counts[authority.level] || 0) + 1;
  if (shown !== "all" && !counts[shown]) shown = "all";
  const button = (key, label, count) =>
    el("button", {
      type: "button",
      "aria-pressed": String(shown === key),
      onclick: () => { shown = key; draw(); },
    }, `${label} (${count})`);
  filters.replaceChildren(
    button("all", "All", report.authorities.length),
    ...LEVELS.filter(([level]) => counts[level]).map(([level, label]) => button(level, label, counts[level])),
  );
}

function drawQuote(result) {
  const page = result.page ? `, page ${result.page}` : "";
  const box = el("div", { class: "result" }, el("p", {}, `${QUOTES[result.status]}${result.passage ? page : ""}: “${result.quote}”`));
  if (result.status === "close") {
    const passage = el("p", { class: "passage" });
    for (const { side, text } of result.diff) {
      const tag = { same: "span", quote: "del", source: "ins" }[side];
      passage.append(el(tag, {}, text), " ");
    }
    box.append(passage, el("p", { class: "meta" }, "Struck words are in the brief only. Underlined words are in the opinion only."));
  } else if (result.status === "altered") {
    box.append(el("p", { class: "passage" }, result.passage));
  }
  return box;
}

function drawUse(use) {
  const finding = use.finding;
  return el("div", { class: "use" },
    el("p", { class: "meta" }, `${use.where}: ${use.cite}`),
    use.proposition && el("p", { class: "said" }, use.proposition),
    ...(use.quote_results || []).map(drawQuote),
    finding && el("p", { class: "result" }, el("strong", {}, `${VERDICTS[finding.verdict]}. `), finding.reason),
    finding && finding.passage && el("p", { class: "passage" }, `“${finding.passage}”${finding.page ? ` (page ${finding.page})` : ""}`),
  );
}

function drawAuthority(authority, index) {
  const found = authority.case && authority.name_match !== "different" ? authority.case : null;
  const cite = authority.cites.join(", ");
  const title = authority.name && authority.kind === "case"
    ? [el("em", {}, authority.name), el("span", { class: "cite" }, `, ${cite}${authority.year ? ` (${[authority.court, authority.year].filter(Boolean).join(" ")})` : ""}`)]
    : [cite];
  const details = el("details", { open: open.has(index) },
    el("summary", {}, authority.uses.length === 1 ? "Cited once" : `Cited ${authority.uses.length} times`),
    ...authority.uses.map(drawUse));
  details.addEventListener("toggle", () => (details.open ? open.add(index) : open.delete(index)));
  const link = authority.case && authority.case.url;
  return el("article", { class: "authority" },
    el("div", { class: "top" }, el("h3", {}, ...title), el("span", { class: `tag ${authority.level}` }, LABELS[authority.level])),
    el("ul", { class: "flags" }, ...authority.flags.map((flag) => el("li", { class: flag.level }, flag.text))),
    link && el("p", { class: "meta" }, el("a", { href: link, target: "_blank", rel: "noopener" }, found ? "Read the opinion" : `Open ${authority.case.name}`)),
    authority.uses.length ? details : el("p", { class: "meta" }, "Listed in the table of authorities but not cited in the text."),
  );
}

function draw() {
  drawFilters();
  const rows = report.authorities.map((authority, index) => ({ authority, index }))
    .filter(({ authority }) => shown === "all" || authority.level === shown)
    .sort((a, b) => RANK[a.authority.level] - RANK[b.authority.level] || a.index - b.index);
  list.replaceChildren(...rows.map(({ authority, index }) => drawAuthority(authority, index)));

  const section = (title, about, items, line) => items && items.length
    ? [el("h2", {}, title), el("p", {}, about), el("ul", {}, ...items.map((item) => el("li", {}, line(item))))]
    : [];
  extras.replaceChildren(
    ...section("Short citations to sort out", "These could not be matched to a full citation.", report.unresolved,
      (item) => `${item.where}: “${item.text}” ${item.reason}`),
    ...section("Quotations not tied to a case", "These were not checked. They may come from the record, or their citation may be missing.",
      report.loose_quotes, (item) => `${item.where}: “${item.text}”`),
  );
}

function say(text, action) {
  progress.hidden = !text;
  progress.replaceChildren(text || "", action ? el("button", { type: "button", onclick: action[1] }, action[0]) : "");
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function run() {
  let failures = 0;
  while (report.status !== "done") {
    const left = report.authorities.filter((authority) => authority.pending).length;
    say(`Checking. ${report.authorities.length - left} of ${report.authorities.length} done. Keep this page open, or come back later to pick up where it left off.`);
    try {
      report = await call("POST", `${path}/step`);
      failures = 0;
    } catch (error) {
      failures += 1;
      if (failures < 3) { await sleep(3000 * failures); continue; }
      say(error.message, ["Try again", run]);
      return;
    }
    draw();
    if (report.busy) {
      say("This check is running in another tab.");
      await sleep(5000);
    } else if (report.status === "paused") {
      say(report.message, ["Resume", run]);
      return;
    } else if (report.status === "waiting") {
      const until = new Date(report.until);
      const day = until.toDateString() === new Date().toDateString() ? "" : until.toLocaleDateString(undefined, { weekday: "long" }) + " ";
      say(`${report.message} The check continues at ${day}${until.toLocaleTimeString(undefined, { timeStyle: "short" })} if this page is open.`);
      // setTimeout misfires on very long waits, so wake up at least once an hour.
      while (Date.now() < until) await sleep(Math.min(until - Date.now() + 500, 3600000));
    }
  }
  say("");
}

call("GET", path).then((data) => {
  report = data;
  draw();
  if (report.status === "paused") say(report.message, ["Resume", run]);
  else run();
}).catch((error) => say(error.message));
