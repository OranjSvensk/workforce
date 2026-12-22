"use strict";
// Task notes, branch names and PR titles are untrusted. They are only ever set as text.
const $ = (id) => document.getElementById(id);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
// One small shape per agent, named in workforce.json. Drawn on a 16 by 16 grid.
const SYMBOLS = {
  acorn: "M8 1.2c.5 0 .8.4.8.8v1c2.6.2 4.7 1.4 4.7 3.2 0 .5-.4.8-.8.8H3.300c-.4 0-.8-.3-.8-.8C2.5 4.4 4.6 3.2 7.2 3V2c0-.4.3-.8.8-.8zM3.7 8.300h8.600c0 3.2-2.1 5.3-4.3 6.7-2.2-1.4-4.3-3.5-4.3-6.700z",
  ash: "M8 .8c1.2 1 1.6 2.3 0 4-1.6-1.7-1.2-3 0-4zM7.4 5.300h1.200v1.500c1.2-1.7 2.8-2 4.7-1.6-.6 1.9-2.3 2.9-4.7 2.700v1.700c1.2-1.7 2.8-2 4.7-1.6-.6 1.9-2.3 2.9-4.7 2.700v4.500H7.400v-4.500c-2.4.2-4.1-.8-4.7-2.7 1.9-.4 3.5-.1 4.7 1.600V7.900c-2.4.2-4.1-.8-4.7-2.7 1.9-.4 3.5-.1 4.7 1.600z",
  grove: "M5 1.5 9 9H5.700v5.500H4.300V9H1zM11.5 5l3.5 6.200h-2.800v3.300h-1.400v-3.300H9.100L10 9.6 9.3 8.700z",
  linden: "M8 4.200C8.7 2 10.3 1.3 11.8 1.600c2.2.4 3.1 2.7 2.2 4.9-1 2.4-3.2 4.3-5.3 5.500v3H7.300v-3C5.2 10.8 3 8.9 2 6.500c-.9-2.2 0-4.5 2.2-4.900C5.7 1.3 7.3 2 8 4.200z",
};
const SVG = "http://www.w3.org/2000/svg";
let people = {};
function symbol(id) {
  const agent = people[id];
  if (!agent) return el("span");
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("class", "symbol");
  svg.setAttribute("aria-hidden", "true");  // the agent's name is always written beside it
  const shape = document.createElementNS(SVG, "path");
  const known = Object.hasOwn(SYMBOLS, agent.symbol || "") ? SYMBOLS[agent.symbol] : "M8 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8z";
  shape.setAttribute("d", known);
  shape.setAttribute("fill", /^#[0-9a-f]{6}$/i.test(agent.color) ? agent.color : "#888888");
  svg.append(shape);
  return svg;
}
const RESULTS = { success: ["Checks passing", "good"], failure: ["Checks failing", "bad"], pending: ["Checks running", "soft"], none: ["No checks ran", "soft"] };
let project = null, paused = false, asleep = false, busy = false, checkedOnce = false, drawn = "";
let owner = { state: "signed_out" }, deciding = null;

function ago(stamp) {
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(stamp)) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 24 ? `${hours} hr ago` : `${Math.round(hours / 24)} d ago`;
}
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

async function call(path, body) {
  const options = body ? { method: "POST", headers: { "Content-Type": "application/json", "X-Workforce": "1" },
                           body: JSON.stringify({ project, ...body }) } : undefined;
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok || data.error) throw new Error(data.error || "The Workforce server refused that.");
  return data;
}

function result(value) {
  const [text, tone] = RESULTS[value] || ["Checks unknown", "soft"];
  return el("span", tone, text);
}

function button(text, className, action, label) {
  const node = el("button", className, text);
  node.type = "button";
  if (label) node.setAttribute("aria-label", label);
  node.addEventListener("click", action);
  return node;
}

// The full text is always shown, exactly as it would be posted.
function draftItem(item, li) {
  if (item.heading) li.append(el("p", "draft-title", item.heading));
  const text = el("div", "draft", item.body);
  text.tabIndex = 0; text.setAttribute("role", "region"); text.setAttribute("aria-label", "Exact text of the post");
  li.append(text);
  const row = el("div", "choices");
  if (owner.state === "signed_in") {
    row.append(button(deciding === item.digest ? "Waiting for Windows Hello…" : "Post as me", "main", async () => {
      deciding = item.digest; drawn = ""; refresh();
      await act(async () => {
        const done = await call("/api/companion/owner/post", { digest: item.digest });
        say("Posted under your name.", "posted");
        if (/^https:\/\/github\.com\//.test(done.url)) {
          const link = el("a", "", " Open it"); link.href = done.url; link.target = "_blank"; link.rel = "noreferrer";
          $("message").append(link);
        }
      });
      deciding = null; drawn = ""; refresh();
    }));
  } else if (owner.state === "signed_out") {
    row.append(button("Sign in to post", "main", () => act(() => call("/api/companion/owner/sign-in", {}))));
  }
  row.append(button("Decline", "", () => act(() => call("/api/companion/owner/decline", { digest: item.digest }))));
  if (deciding) for (const node of row.children) node.disabled = true;
  li.append(row);
  if (owner.state === "signed_in") li.append(el("p", "soft", `Windows Hello will show code ${item.code}. Decline it if the code is different.`));
}

function needItem(item) {
  const li = el("li"), top = el("div", "row");
  top.append(symbol(item.agent), el("p", "title", item.title));
  li.append(top, el("p", "soft note", item.detail));
  if (item.kind === "draft") draftItem(item, li);
  const line = el("div", "actions soft");
  if (item.kind === "pr") {
    if (item.checked_at) line.append(result(item.result), el("span", "", `checked ${ago(item.checked_at)}`));
    else line.append(el("span", "", "Not checked on GitHub yet"));
    if (/^https:\/\/github\.com\//.test(item.url)) {
      const link = el("a", "", "Open");
      link.href = item.url; link.target = "_blank"; link.rel = "noreferrer";
      link.setAttribute("aria-label", `Open PR ${item.number} on GitHub`);
      line.append(link);
    }
  } else if (item.at) line.append(el("span", "", ago(item.at)));
  if (item.kind === "draft" && item.url) {
    const link = el("a", "", "See where it goes");
    link.href = item.url; link.target = "_blank"; link.rel = "noreferrer";
    line.append(link);
  }
  if (item.can_dismiss) line.append(button("Dismiss", "link", () => act(() => call("/api/companion/dismiss", { id: item.id })), `Dismiss: ${item.title}`));
  if (line.childElementCount) li.append(line);
  return li;
}

function agentItem(agent) {
  const li = el("li"), row = el("div", "row");
  row.append(symbol(agent.id), el("span", "title", agent.name),
             el("span", agent.active ? "good" : "soft", agent.active ? "Active" : agent.last_at ? ago(agent.last_at) : "No activity yet"));
  const where = [agent.branch || "Not on a branch"];
  if (agent.changed_files) where.push(plural(agent.changed_files, "changed file"));
  if (agent.unpushed) where.push(`${plural(agent.unpushed, "commit")} not pushed`);
  li.append(row, el("p", "soft", where.join(" · ")));
  const tasks = el("ul", "tasks");
  for (const task of agent.tasks) {
    const entry = el("li");
    entry.append(el("p", "", task.state === "active" ? task.id : `${task.id} (${task.state === "review" ? "in review" : task.state})`));
    if (task.note) { const note = el("p", "soft note", task.note); note.title = task.note; entry.append(note); }
    tasks.append(entry);
  }
  for (const id of agent.reviews) tasks.append(el("li", "", `Reviewing ${id}`));
  if (tasks.childElementCount) li.append(tasks);
  return li;
}

function draw(data) {
  project = data.project; paused = data.paused;
  // Redraw only when something changed, so keyboard focus and scrolling stay put.
  const key = JSON.stringify(data) + Math.floor(Date.now() / 60000);
  if (key === drawn) return;
  drawn = key;
  owner = data.owner;
  people = Object.fromEntries(data.agents.map((agent) => [agent.id, agent]));
  $("project").textContent = data.project;
  $("signin").hidden = !owner.enabled || (owner.state === "signed_out" && !owner.error);
  $("signin-text").textContent = owner.state === "signed_in" ? `Signed in as ${owner.login}`
    : owner.state === "waiting" ? (owner.code ? "Type this code on GitHub:" : "Asking GitHub for a code…") : owner.error || "";
  $("signin-code").hidden = !owner.code; $("signin-code").textContent = owner.code || "";
  $("signin-open").hidden = !owner.code;
  $("signout").hidden = owner.state === "signed_out"; $("signout").textContent = owner.state === "waiting" ? "Cancel" : "Sign out";
  const picker = document.querySelector(".picker");
  picker.hidden = data.projects.length < 2;
  $("projects").replaceChildren(...data.projects.map((name) => new Option(name, name, false, name === data.project)));
  const main = data.default_branch;
  $("branch").replaceChildren(`${main.name}: `, main.checked_at ? result(main.result) : "not checked yet",
                              main.checked_at ? `, ${ago(main.checked_at)}` : "");
  $("banner").hidden = !paused && !data.queue_error;
  $("banner").textContent = paused ? "Paused. Agents can't write to GitHub through Workforce. Sessions already running keep going." : data.queue_error || "";
  // A PR counts as waiting only once GitHub has confirmed it is still open.
  const unchecked = data.needs_you.filter((item) => item.kind === "pr" && !item.checked_at).length;
  const waiting = data.needs_you.filter((item) => item.kind !== "pr" || item.checked_at);
  const items = waiting.map(needItem);
  if (unchecked) items.push(el("li", "empty", `${plural(unchecked, "PR")} marked ready. Check GitHub to see which are still open.`));
  if (!items.length) items.push(el("li", "empty", "Nothing is waiting for you."));
  $("needs-title").textContent = waiting.length ? `Needs you (${waiting.length})` : "Needs you";
  $("needs").replaceChildren(...items);
  $("agents").replaceChildren(...data.agents.map(agentItem));
  if (!busy) $("pause").textContent = paused ? "Resume with Windows Hello" : "Pause all agents";
}

async function refresh() {
  if (asleep) return;
  try {
    const wanted = project ? `?project=${encodeURIComponent(project)}` : "";
    draw(await call(`/api/companion${wanted}`));
    if ($("message").dataset.kind === "offline") say("");
    if (!checkedOnce) { checkedOnce = true; check(); }
  } catch {
    say("Can't reach the Workforce server. What you see may be out of date.", "offline");
  }
}

function say(text, kind = "") { $("message").textContent = text; $("message").dataset.kind = kind; }

async function act(work) {
  try { say(""); await work(); } catch (error) { say(error.message); }
  await refresh();
}

async function check() {
  $("check").disabled = true; $("check").textContent = "Checking…";
  await act(async () => { const done = await call("/api/companion/check", {}); if (done.failed) say(`${plural(done.failed, "check")} failed: ${done.reason}`); });
  $("check").disabled = false; $("check").textContent = "Check GitHub";
}

$("check").addEventListener("click", check);
$("signout").addEventListener("click", () => act(() => call("/api/companion/owner/sign-out", {})));
$("projects").addEventListener("change", (event) => { project = event.target.value; checkedOnce = false; refresh(); });
$("pause").addEventListener("click", async () => {
  busy = true; $("pause").disabled = true;
  $("pause").textContent = paused ? "Waiting for Windows Hello…" : "Pausing…";
  await act(() => call(`/api/companion/${paused ? "resume" : "pause"}`, {}));
  busy = false; $("pause").disabled = false; drawn = ""; refresh();
});
// The window tells the page when it is hidden in the tray, so it stops asking for updates.
window.setAsleep = (value) => { asleep = value; if (!value) refresh(); };
refresh();
setInterval(refresh, 10000);
// Follow a sign-in closely, so the code and the result show up promptly.
setInterval(() => { if (owner.state === "waiting") refresh(); }, 1500);
