"use strict";
const list = document.getElementById("authorities");
const views = document.getElementById("views");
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
const PASSAGE = {
  supports: "Best supporting passage",
  partly: "Closest supporting passage",
  does_not: "Closest passage found",
  unclear: "Closest passage found",
};
let shown = "all";
let view = "statements";
let report = null;
const open = new Set();

const worst = (levels) => levels.reduce((a, b) => (RANK[a] <= RANK[b] ? a : b));
const tag = (level) => el("span", { class: `tag ${level}` }, LABELS[level]);
const flagList = (flags) =>
  flags.length ? el("ul", { class: "flags" }, ...flags.map((flag) => el("li", { class: flag.level }, flag.text))) : null;
const pageOf = (page) => (page ? `, page ${page}` : "");

// --- One entry for each statement the brief supports with citations -----------------

function gatherStatements() {
  const groups = new Map();
  report.authorities.forEach((authority, index) => {
    authority.uses.forEach((use, number) => {
      // Checks made before statements were recorded have no group, so each use stands alone.
      const key = use.group || `9999:${String(index).padStart(5, "0")}:${number}`;
      if (!groups.has(key)) groups.set(key, { key, where: use.where, text: use.statement ?? use.proposition, sources: [] });
      const flags = authority.flags.filter((flag) => flag.use == null || flag.use === number);
      const level = worst([authority.pending ? "pending" : "clear", ...flags.map((flag) => flag.level)]);
      groups.get(key).sources.push({ authority, use, flags, level });
    });
  });
  const list = [...groups.values()].sort((a, b) => (a.key < b.key ? -1 : 1));
  for (const group of list) {
    group.sources.sort((a, b) => a.use.order - b.use.order);
    group.level = worst(group.sources.map((source) => source.level));
  }
  return list;
}

function drawSource({ authority, use, flags, level }) {
  const statute = authority.kind === "statute";
  // "Id. at 1313" means little on its own here, so say which case it is.
  const short = authority.kind === "case" && !authority.cites.some((cite) => use.cite.includes(cite));
  const name = statute ? authority.cites[0]
    : short ? `${use.cite} (${[authority.name, authority.cites[0]].filter(Boolean).join(", ")})` : use.cite;
  const url = authority.case && authority.case.url;
  // The verdict has its own line, and the summary is about the case as a whole.
  const shownFlags = flags.filter((flag) => !["support", "summary"].includes(flag.topic));
  return el("div", { class: "source" },
    el("div", { class: "top" }, el("p", { class: "name" }, name), tag(level)),
    flagList(shownFlags),
    ...(use.quote_results || []).filter((result) => result.status === "close").map(drawDifference),
    ...drawPassage(authority, use),
    url && el("p", { class: "meta" }, el("a", { href: url, target: "_blank", rel: "noopener" },
      authority.name_match === "different" ? `Open ${authority.case.name}` : "Read the opinion")),
  );
}

function drawPassage(authority, use) {
  const finding = use.finding;
  if (finding) {
    const kind = finding.kind && !/^(Opinion|Lead|Unanimous)/.test(finding.kind) ? ` (${finding.kind.toLowerCase()})` : "";
    const verdict = el("p", { class: "result" }, el("strong", {}, `${VERDICTS[finding.verdict]}. `), finding.reason);
    if (finding.passage) {
      return [el("p", { class: "label" }, `${PASSAGE[finding.verdict]}${pageOf(finding.page)}${kind}`),
        el("blockquote", { class: "passage" }, finding.passage), verdict];
    }
    if (finding.passage_failed) return [verdict];
    return [el("p", { class: "label" }, "The AI model found no passage in this opinion that supports the statement."), verdict];
  }
  if (authority.pending || authority.kind !== "case" || authority.text !== "done") return [];
  const quoted = (use.quote_results || []).filter((result) => result.sentence);
  if (quoted.length) {
    return quoted.flatMap((result) => [
      el("p", { class: "label" }, `Where the quoted words appear${pageOf(result.page)}`),
      el("blockquote", { class: "passage" }, result.sentence)]);
  }
  if (!use.proposition) return [el("p", { class: "label" }, "Cited inside another citation, so only its existence was checked.")];
  if (authority.ai === "failed") return [];
  return [el("p", { class: "label" }, "No supporting passage was looked for. Check the brief again with an AI model to get one.")];
}

function drawStatement(group) {
  return el("article", { class: "statement" },
    el("p", { class: "meta" }, `Brief, ${group.where}`),
    group.text ? el("blockquote", { class: "said" }, group.text)
      : el("p", { class: "label" }, "No statement was found for this citation."),
    ...group.sources.map(drawSource));
}

// --- One entry for each authority ---------------------------------------------------

function drawDifference(result) {
  const passage = el("p", { class: "passage" });
  for (const { side, text } of result.diff) {
    passage.append(el({ same: "span", quote: "del", source: "ins" }[side], {}, text), " ");
  }
  return el("div", {}, passage,
    el("p", { class: "meta" }, "Struck words are in the brief only. Underlined words are in the opinion only."));
}

function drawQuote(result) {
  return el("div", { class: "result" },
    el("p", {}, `${QUOTES[result.status]}${result.passage ? pageOf(result.page) : ""}: “${result.quote}”`),
    result.status === "close" && drawDifference(result));
}

function drawAuthority(authority, index) {
  const cite = authority.cites.join(", ");
  const title = authority.name && authority.kind === "case"
    ? [el("em", {}, authority.name), el("span", { class: "cite" }, `, ${cite}${authority.year ? ` (${[authority.court, authority.year].filter(Boolean).join(" ")})` : ""}`)]
    : [cite];
  const details = el("details", { open: open.has(index) },
    el("summary", {}, authority.uses.length === 1 ? "Cited once" : `Cited ${authority.uses.length} times`),
    ...authority.uses.map((use) => el("div", { class: "use" },
      el("p", { class: "meta" }, `${use.where}: ${use.cite}`),
      use.proposition && el("p", { class: "said" }, use.statement ?? use.proposition),
      ...(use.quote_results || []).map(drawQuote))));
  details.addEventListener("toggle", () => (details.open ? open.add(index) : open.delete(index)));
  const url = authority.case && authority.case.url;
  const flags = authority.flags.map((flag) =>
    flag.use == null ? flag : { ...flag, text: `${authority.uses[flag.use].where}: ${flag.text}` });
  return el("article", { class: "authority" },
    el("div", { class: "top" }, el("h3", {}, ...title), tag(authority.level)),
    flagList(flags),
    url && el("p", { class: "meta" }, el("a", { href: url, target: "_blank", rel: "noopener" },
      authority.name_match === "different" ? `Open ${authority.case.name}` : "Read the opinion")),
    authority.uses.length ? details : el("p", { class: "meta" }, "Listed in the table of authorities but not cited in the text."),
  );
}

// --- The page -----------------------------------------------------------------------

function choice(label, pressed, onclick) {
  return el("button", { type: "button", "aria-pressed": String(pressed), onclick }, label);
}

function draw() {
  views.replaceChildren(
    choice("By statement", view === "statements", () => { view = "statements"; draw(); }),
    choice("By authority", view === "authorities", () => { view = "authorities"; draw(); }));

  const entries = view === "statements"
    ? gatherStatements().map((group) => ({ level: group.level, node: () => drawStatement(group) }))
    : report.authorities.map((authority, index) => ({ level: authority.level, node: () => drawAuthority(authority, index) }))
      .sort((a, b) => RANK[a.level] - RANK[b.level]);
  const counts = {};
  for (const { level } of entries) counts[level] = (counts[level] || 0) + 1;
  if (shown !== "all" && !counts[shown]) shown = "all";
  filters.replaceChildren(
    choice(`All (${entries.length})`, shown === "all", () => { shown = "all"; draw(); }),
    ...LEVELS.filter(([level]) => counts[level]).map(([level, label]) =>
      choice(`${label} (${counts[level]})`, shown === level, () => { shown = level; draw(); })));
  list.replaceChildren(...entries.filter(({ level }) => shown === "all" || level === shown).map(({ node }) => node()));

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
