"use strict";
const turns = document.getElementById("turns");
const progress = document.getElementById("progress");
let thread = [];

const when = (source) => [source.court, source.date.slice(0, 4)].filter(Boolean).join(" ");
const title = (source) => [el("em", {}, source.name),
  `${source.cite ? `, ${source.cite}` : ""}${when(source) ? ` (${when(source)})` : ""}`];
const opinion = (source) =>
  source.url && el("a", { href: source.url, target: "_blank", rel: "noopener" }, "Read the opinion");
const unpublished = (source) => source.status === "Unpublished" && " Marked unpublished.";

function drawSupport(question, number) {
  const [which, place] = number.split(".").map(Number);
  const source = question.sources[which - 1];
  const passage = source.passages[place - 1];
  const separate = /^(Concur|Dissent)/.test(passage.kind) ? `, ${passage.kind.toLowerCase()}` : "";
  return el("details", {},
    el("summary", {}, ...title(source), `${passage.page ? `, page ${passage.page}` : ""}${separate}`),
    el("blockquote", { class: "passage" }, passage.text),
    passage.speaker === "someone_else" && el("p", { class: "meta" },
      "This passage recounts what a lower court, a party or another case said. It is not this court’s own statement."),
    el("p", { class: "meta" }, opinion(source), unpublished(source)));
}

function drawAnswer(question) {
  const { answer } = question;
  const backed = answer.points.some((point) => point.support.length);
  return [
    !question.research && el("p", { class: "notice warn" },
      "This answer comes from the AI model’s own knowledge. Nothing was looked up, so the law may be wrong or out of date, and any case it names may not exist. Confirm each one before you use it."),
    question.research && !backed && el("p", { class: "notice warn" },
      "No passage from a case supports this answer. Treat it as the AI model’s own knowledge, and confirm it before you use it."),
    answer.short_answer && el("p", { class: "short" }, answer.short_answer),
    ...answer.points.map((point) => el("div", { class: "point" },
      el("p", {}, point.text),
      ...point.support.map((number) => drawSupport(question, number)),
      backed && !point.support.length && el("p", { class: "flags" },
        el("span", { class: "look" }, "No case was found for this paragraph. It rests on the AI model’s own knowledge.")))),
    answer.caution && el("p", {}, el("strong", {}, "Caution: "), answer.caution),
    answer.unread.length > 0 && el("p", { class: "notice warn" },
      `${question.research ? "Named but not read" : "Cases named from memory"}: ${answer.unread.join("; ")}. Confirm that ${answer.unread.length === 1 ? "it exists and says" : "these exist and say"} what the answer claims.`),
  ];
}

function drawTurn(question) {
  const done = question.status === "done";
  return el("section", { class: "turn" },
    el("h2", {}, question.text),
    el("p", { class: "meta" }, `${question.model}, ${question.research ? "with" : "without"} CourtListener, ${
      new Date(question.created).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}`),
    ...(question.answer ? drawAnswer(question) : []),
    question.sources.length > 0 && el("details", {},
      el("summary", {}, `Cases read (${question.sources.length})`),
      el("ul", {}, ...question.sources.map((source) =>
        el("li", {}, ...title(source), ". ", opinion(source), unpublished(source))))),
    question.log.length > 0 && el("details", { open: !done },
      el("summary", {}, "Research steps"),
      el("ul", {}, ...question.log.map((line) => el("li", {}, line)))));
}

const draw = () => turns.replaceChildren(...thread.map(drawTurn));

function say(text, ...actions) {
  progress.hidden = !text;
  progress.replaceChildren(text || "",
    ...actions.filter(Boolean).map(([label, onclick]) => el("button", { type: "button", onclick }, label)));
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let turn = 0; // starting again, or choosing to answer now, ends the loop that is waiting

async function run(finish = false) {
  const mine = ++turn;
  let failures = 0;
  let question = thread.at(-1);
  while (question.status !== "done") {
    say(finish || !question.research ? "Writing the answer. Keep this page open."
      : "Researching. Keep this page open, or come back later to pick up where it left off.");
    try {
      question = await call("POST", `/api/questions/${question.id}/step`, { finish });
      failures = 0;
    } catch (error) {
      failures += 1;
      if (failures < 3) { await sleep(3000 * failures); continue; }
      say(error.message, ["Try again", () => run(finish)]);
      return;
    }
    if (mine !== turn) return;
    thread[thread.length - 1] = question;
    draw();
    if (question.busy) {
      say("This question is being worked on in another tab.");
      await sleep(5000);
    } else if (question.status === "paused") {
      say(question.message, ["Resume", () => run(finish)]);
      return;
    } else if (question.status === "waiting") {
      const until = new Date(question.until);
      const day = until.toDateString() === new Date().toDateString() ? "" : until.toLocaleDateString(undefined, { weekday: "long" }) + " ";
      say(`${question.message} The research continues at ${day}${until.toLocaleTimeString(undefined, { timeStyle: "short" })} if this page is open.`,
        question.sources.length > 0 && ["Answer now from the cases read so far", () => run(true)]);
      // setTimeout misfires on very long waits, so wake up at least once an hour.
      while (Date.now() < until && mine === turn) await sleep(Math.min(until - Date.now() + 500, 3600000));
      if (mine !== turn) return;
    }
  }
  say("");
  if (asking) asking.hidden = false;
}

call("GET", `/api/questions/${turns.dataset.id}`).then((data) => {
  thread = data;
  draw();
  const last = thread.at(-1);
  if (last.status === "paused") say(last.message, ["Resume", () => run()]);
  else run();
}).catch((error) => say(error.message));
