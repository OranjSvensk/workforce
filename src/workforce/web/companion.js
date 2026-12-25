// Copyright (c) 2026 Ryan Ven
// SPDX-License-Identifier: Apache-2.0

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
  acorn: "M8 1.2c.5 0 .8.4.8.8v1c2.6.2 4.7 1.4 4.7 3.2 0 .5-.4.8-.8.8H3.3c-.4 0-.8-.3-.8-.8C2.5 4.4 4.6 3.2 7.2 3V2c0-.4.3-.8.8-.8zM3.7 8.3h8.6c0 3.2-2.1 5.3-4.3 6.7-2.2-1.4-4.3-3.5-4.3-6.7z",
  ash: "M8 .8c1.2 1 1.6 2.3 0 4-1.6-1.7-1.2-3 0-4zM7.4 5.3h1.2v1.5c1.2-1.7 2.8-2 4.7-1.6-.6 1.9-2.3 2.9-4.7 2.7v1.7c1.2-1.7 2.8-2 4.7-1.6-.6 1.9-2.3 2.9-4.7 2.7v4.5H7.4v-4.5c-2.4.2-4.1-.8-4.7-2.7 1.9-.4 3.5-.1 4.7 1.6V7.9c-2.4.2-4.1-.8-4.7-2.7 1.9-.4 3.5-.1 4.7 1.6z",
  grove: "M5 1.5 9 9H5.7v5.5H4.3V9H1zM11.5 5l3.5 6.2h-2.8v3.3h-1.4v-3.3H9.1L10 9.6 9.3 8.7z",
  linden: "M8 4.2C8.7 2 10.3 1.3 11.8 1.6c2.2.4 3.1 2.7 2.2 4.9-1 2.4-3.2 4.3-5.3 5.5v3H7.3v-3C5.2 10.8 3 8.9 2 6.5c-.9-2.2 0-4.5 2.2-4.9C5.7 1.3 7.3 2 8 4.2z",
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
let owner = { state: "signed_out" }, deciding = null, checkedAt = 0;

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
    if (/^https:\/\/github\.com\//.test(item.url)) {
      const link = el("a", "go", "Review on GitHub");
      link.href = item.url; link.target = "_blank"; link.rel = "noreferrer";
      link.setAttribute("aria-label", `Review PR ${item.number} on GitHub`);
      line.append(link);
    }
    line.append(result(item.result));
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
  const li = el("li"), row = el("button", "row person"), doing = el("span", "doing");
  row.type = "button";
  const task = agent.tasks[0];
  const text = task ? task.title : agent.reviews.length ? `Reviewing ${agent.reviews[0]}` : "No task";
  doing.append(el("span", "title", agent.name.split(" ")[0]), el("span", "soft line", text));
  const state = agent.new_reply ? el("span", "unread", "New reply")
    : el("span", agent.active ? "good" : "soft", agent.away ? "Away" : agent.usage?.out ? outUntil(agent.usage.until) : agent.active ? "Working" : agent.last_at ? ago(agent.last_at) : "");
  row.append(symbol(agent.id), doing, state);
  row.addEventListener("click", () => openChat(agent.id));
  li.append(row);
  return li;
}

function when(stamp) {
  const date = new Date(stamp), soon = date - Date.now() < 72000000;
  return date.toLocaleString([], soon ? { hour: "numeric", minute: "2-digit" } : { weekday: "short", hour: "numeric", minute: "2-digit" });
}
const outUntil = (stamp) => stamp ? `Out until ${when(stamp)}` : "Out of usage";

function planUsage(usage) {
  const box = el("div", "plan");
  for (const limit of usage?.rows || []) {
    const line = el("div", "limit"), bar = el("progress");
    bar.max = 100; bar.value = limit.used; bar.setAttribute("aria-label", `${limit.label}, ${limit.used}% used`);
    if (limit.used >= 90) bar.className = "high";
    line.append(el("span", "", limit.label), bar, el("span", "", `${limit.used}%`));
    if (limit.resets) line.title = `Resets ${new Date(limit.resets).toLocaleString()}`;
    box.append(line);
  }
  return box;
}

function roomItem(unread) {
  const li = el("li"), row = el("button", "row person"), doing = el("span", "doing");
  row.type = "button";
  doing.append(el("span", "title", "Everyone"), el("span", "soft line", "Ask all of them at once"));
  row.append(icon("room"), doing, el("span", unread ? "unread" : "soft", unread ? "New reply" : ""));
  row.addEventListener("click", () => openChat(ROOM));
  li.append(row);
  return li;
}

function aboutAgent(agent) {
  const parts = [];
  for (const each of agent.tasks) {
    const entry = el("div", "task"), name = el("p", "", each.title);
    name.title = each.id;
    if (each.state !== "active") name.append(` (${each.state === "review" ? "in review" : each.state})`);
    entry.append(name);
    if (each.note) entry.append(el("p", "soft", each.note));
    if (each.updated) entry.append(el("p", "soft", `Updated ${ago(each.updated)}`));
    parts.push(entry);
  }
  const where = [agent.branch || "Not on a branch"];
  if (agent.changed_files) where.push(plural(agent.changed_files, "changed file"));
  if (agent.unpushed) where.push(`${plural(agent.unpushed, "commit")} not pushed`);
  parts.push(el("p", "soft where", where.join(", ")));
  $("about-title").textContent = agent.tasks.length ? `${agent.active ? "Working on" : "Last task"}: ${agent.tasks[0].title}` : "No task right now";
  if (!asking) manage(agent);
  $("about-more").replaceChildren(...parts);
}

// Away, and freeing a branch --------------------------------------------------
let asking = false, roomUnread = false;
function manage(agent) {
  const name = agent.name.split(" ")[0], row = el("div", "choices"), line = [];
  if (agent.usage) line.push(planUsage(agent.usage));
  if (agent.usage?.out) line.push(el("p", "soft", `${name}'s plan is used up. ${agent.usage.until ? `It resets ${when(agent.usage.until)}.` : ""}`));
  const others = Object.values(people).filter((other) => other.id !== agent.id && !other.away && !other.usage?.out);
  const gone = agent.away || agent.usage?.out;
  if (!agent.away) row.append(button("Mark away", "link", () => tend("away")));
  else {
    line.push(el("p", "soft", agent.away.branch ? `${name} is away. ${agent.away.branch} is free for someone else.` : `${name} is away.`));
    row.append(button(`${name}'s back`, "link", () => tend("back")));
  }
  if (gone) {
    if (!agent.away?.branch && agent.branch) row.append(button("Free the branch…", "link", () => askFree(name)));
    if (agent.tasks.length) for (const other of others) {
      row.append(button(`Give tasks to ${other.name.split(" ")[0]}`, "link", () => tend("give", { to: other.id })));
    }
  }
  row.append(button("Back up now", "link", () => tend("backup")));
  if (agent.backup) {
    const place = el("p", "soft backup", `Backed up ${ago(agent.backup.at)}: ${agent.backup.path}`);
    row.append(button("Open backup", "link", () => tend("open-backup")));
    line.push(place);
  }
  $("manage").replaceChildren(...line, row); fit();
}
async function tend(action, extra) {
  asking = true;
  $("manage").replaceChildren(el("p", "soft", action === "backup" ? "Backing up and checking the copy. This can take a minute…" : "Working on it…")); fit();
  let text, failed = false;
  try { text = (await call(`/api/companion/agent/${action}`, { agent: talking, ...extra })).text; }
  catch (error) { text = error.message; failed = true; }
  asking = false; drawn = "";
  await refresh();
  if (failed || action !== "away") { $("manage").prepend(el("p", "soft said-back", text)); fit(); }
}
async function askFree(name) {
  asking = true;
  let text, ok = true;
  try { text = (await call("/api/companion/agent/free-preview", { agent: talking })).text.split("\n").slice(0, -1).join("\n"); }
  catch (error) { text = error.message; ok = false; }
  const row = el("div", "choices");
  if (ok) row.append(button("Free it", "main", () => tend("free")));
  row.append(button(ok ? "Cancel" : "OK", "", () => { asking = false; manage(people[talking]); }));
  $("manage").replaceChildren(el("p", "soft said-back", ok ? `${text}\nMake sure ${name}'s app is closed.` : text), row); fit();
}

// Past chats and models -----------------------------------------------------
let past = false, showArchived = false;
async function showPast(on) {
  past = on;
  $("history").hidden = !on; $("log").hidden = $("compose").hidden = on;
  $("history-open").textContent = on ? "Back to chat" : "Past chats";
  if (on) await drawPast(); else { heard = ""; await listen(); }
  fit();
}
async function drawPast(problem) {
  const id = talking, found = await call(`/api/companion/chat/saved?project=${encodeURIComponent(project)}&agent=${encodeURIComponent(id)}`);
  if (id !== talking || !past) return;
  const archived = found.filter((each) => each.archived).length, rows = [];
  if (problem) rows.push(el("p", "bad", problem));
  for (const each of found.filter((one) => one.archived === showArchived)) rows.push(pastRow(each));
  if (!rows.length) rows.push(el("p", "soft", showArchived ? "Nothing archived." : "No past chats yet."));
  if (archived || showArchived) rows.push(button(showArchived ? "Show current chats" : `Show ${archived} archived`, "link", () => { showArchived = !showArchived; drawPast(); }));
  $("history").replaceChildren(...rows); fit();
}
function pastRow(each) {
  const box = el("div", "past"), acts = el("div", "choices");
  const open = button(each.title, "past-title", () => change("open", each), `Open: ${each.title}`);
  acts.append(el("span", "soft", `${each.open ? "Open now, " : ""}${each.at ? ago(each.at) : ""}`),
              button(each.archived ? "Restore" : "Archive", "link", () => change(each.archived ? "restore" : "archive", each)),
              button("Delete", "link", () => {
                acts.replaceChildren(el("span", "", "Delete for good?"), button("Delete", "", () => change("delete", each)), button("Keep", "", () => drawPast()));
                fit();
              }));
  box.append(open, acts);
  return box;
}
async function change(action, each) {
  let problem;
  try { await call(`/api/companion/chat/${action}`, { agent: talking, id: each.id }); } catch (error) { problem = error.message; }
  heard = "";
  if (action === "open" && !problem) { await showPast(false); $("text").focus(); } else await drawPast(problem);
}
const LEVELS = { minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max" };
let offered = [];
async function loadModels(id) {
  offered = []; setModel("", "");
  if (id === ROOM) return;
  let found = [];
  try { found = await call(`/api/companion/chat/models?project=${encodeURIComponent(project)}&agent=${encodeURIComponent(id)}`); } catch { /* the default still works */ }
  if (id !== talking) return;
  const model = $("model").value, effort = $("effort").value;
  offered = found;
  const more = el("optgroup");
  more.label = "More models";
  for (const each of found) (each.more ? more : $("model")).append(new Option(each.name, each.id));
  if (found.length) $("model").replaceChildren(...found.filter((each) => !each.more).map((each) => new Option(each.name, each.id)), ...(more.childElementCount ? [more] : []));
  setModel(model, effort);
}
function setModel(value, effort) {
  const pick = $("model"), level = $("effort");
  if (![...pick.options].some((each) => each.value === (value || ""))) pick.append(new Option(value, value));
  pick.value = value || "";
  const levels = offered.find((each) => each.id === pick.value)?.efforts || (effort ? [effort] : []);
  level.replaceChildren(new Option("Default reasoning", ""), ...levels.map((each) => new Option(LEVELS[each] || each, each)));
  level.value = levels.includes(effort) ? effort : "";
  if (level.parentElement.hidden === !!levels.length) { level.parentElement.hidden = !levels.length; fit(); }
}

// Chat ----------------------------------------------------------------------
const unsent = {};
const ROOM = "+room";
let talking = null, heard = "", lastSaid = "";
const chatName = (id) => id === ROOM ? "Everyone" : people[id].name;
function seats() {
  const able = Object.values(people).filter((each) => !each.away && !each.usage?.out);
  const now = new Set([...$("who").querySelectorAll("input")].filter((box) => !box.checked).map((box) => box.value));
  $("who").replaceChildren(...Object.values(people).map((each) => {
    const label = el("label"), box = el("input"), ready = able.includes(each);
    box.type = "checkbox"; box.value = each.id; box.checked = ready && !now.has(each.id); box.disabled = !ready;
    label.title = ready ? "" : "Away or out of usage";
    label.append(box, symbol(each.id), each.name.split(" ")[0]);
    return label;
  }));
}
async function startWork() {
  const text = $("text").value.trim() || lastSaid;
  if (!text) return aside("Write what you want done first.");
  try { aside((await call("/api/companion/agent/work", { agent: talking, text })).text); } catch (error) { aside(error.message); }
}
function showChat(on) {
  $("chat").hidden = $("back").hidden = !on;
  document.querySelector("main").hidden = document.querySelector("footer").hidden = on;
  drawn = ""; refresh();
}
function openChat(id) {
  talking = id; heard = ""; asking = false;
  const name = chatName(id).split(" ")[0], room = id === ROOM;
  $("about").open = false; lastSaid = ""; $("log").replaceChildren();
  $("text").value = unsent[id] || ""; $("text").placeholder = `Message ${name}`;
  $("headline").textContent = chatName(id);
  $("about").hidden = $("manage").hidden = $("model").parentElement.hidden = $("work").hidden = room;
  $("seats").hidden = !room;
  if (room) seats(); else aboutAgent(people[id]);
  setModel(""); showChat(true); showPast(false); loadModels(id); $("text").focus();
}
function closeChat() {
  if (talking) unsent[talking] = $("text").value;
  talking = null;
  showChat(false);
}
async function listen() {
  const id = talking;
  if (!id || asleep || small || past) return;
  try {
    const found = await call(`/api/companion/chat?project=${encodeURIComponent(project)}&agent=${encodeURIComponent(id)}`);
    const key = JSON.stringify(found);
    if (id !== talking || past || key === heard) return;
    heard = key;
    if (!["model", "effort"].includes(document.activeElement?.id)) setModel(found.model, found.effort);
    const room = id === ROOM, name = room ? "The room" : people[id].name.split(" ")[0], log = $("log");
    lastSaid = found.messages.filter((message) => message.who === "you").at(-1)?.text || "";
    const lines = found.messages.map((message) => {
      const line = el("div", `said ${message.who === "you" ? "you" : message.who === "note" ? "aside" : "them"}`, message.text);
      if (people[message.who]) {
        const by = el("p", "by", people[message.who].name.split(" ")[0]);
        by.prepend(symbol(message.who)); line.prepend(by);
      }
      line.title = new Date(message.at).toLocaleString();
      return line;
    });
    if (found.working) lines.push(el("div", "said aside", `${room ? people[found.speaker]?.name.split(" ")[0] || name : name} is thinking…`));
    if (found.problem) lines.push(el("div", "said aside", found.problem));
    if (!lines.length) lines.push(el("div", "said aside", room ? "Ask one question and they answer in turn, then respond to each other. Each answer uses that agent's plan. They can read files but not change them." : `Ask ${name} anything about the project. ${name} can read files here but not change them. It answers through ${found.app}, using your own plan.`));
    log.replaceChildren(...lines);
    $("send").hidden = found.working || !!found.problem; $("stop").hidden = !found.working;
    $("fresh").hidden = !found.messages.length || found.working; $("work").hidden = room || found.working;
    fit(); log.scrollTop = log.scrollHeight;
    if (found.messages.some((message) => !["you", "note"].includes(message.who))) call("/api/companion/chat/seen", { agent: id }).catch(() => {});
  } catch (error) { if (id === talking) aside(error.message); }
}
function aside(text) {
  if ($("log").lastChild?.textContent === text) return;
  $("log").append(el("div", "said aside", text)); $("log").scrollTop = $("log").scrollHeight; fit();
}
async function chatAct(action, extra) {
  try { await call(`/api/companion/chat/${action}`, { agent: talking, ...extra }); await listen(); return true; }
  catch (error) { aside(error.message); return false; }
}
async function send() {
  const text = $("text").value.trim();
  if (!text || $("send").hidden) return;
  const extra = talking === ROOM ? { agents: [...$("who").querySelectorAll("input:checked")].map((box) => box.value), rounds: Number($("rounds").value) } : {};
  $("text").value = "";
  if (!await chatAct("send", { text, ...extra })) $("text").value = text;
}

function drawPill(waiting, agents) {
  const marks = agents.map((agent) => {
    const mark = el("span", agent.new_reply ? "mark new" : agent.active && !paused ? "mark on" : "mark");
    mark.append(symbol(agent.id));
    return mark;
  });
  if (roomUnread) { const mark = el("span", "mark new"); mark.append(icon("room")); marks.push(mark); }
  if (paused) marks.push(el("span", "count", "Paused"));
  else if (waiting) marks.push(el("span", "count", String(waiting)));
  $("pill").replaceChildren(...marks);
  const label = `${headline(waiting, agents)}. Click to open, drag to move.`;
  $("pill").setAttribute("aria-label", label); $("pill").title = label;
}

function headline(waiting, agents) {
  if (paused) return "Everyone is paused";
  if (waiting) return `${plural(waiting, "thing")} need${waiting === 1 ? "s" : ""} you`;
  const replied = agents.filter((agent) => agent.new_reply).map((agent) => agent.name.split(" ")[0]);
  if (roomUnread) replied.push("The room");
  if (replied.length) return `${replied.join(" and ")} replied`;
  const working = agents.filter((agent) => agent.active).length;
  return working ? `All good, ${working} working` : "All quiet";
}

function draw(data) {
  project = data.project; paused = data.paused;
  // Redraw only when something changed, so keyboard focus and scrolling stay put.
  const key = JSON.stringify(data) + Math.floor(Date.now() / 60000);
  if (key === drawn) return;
  drawn = key;
  owner = data.owner; roomUnread = data.room_reply;
  people = Object.fromEntries(data.agents.map((agent) => [agent.id, agent]));
  $("signin").hidden = !owner.enabled || (owner.state === "signed_out" && !owner.error);
  $("signin-text").textContent = owner.state === "signed_in" ? `Signed in as ${owner.login}`
    : owner.state === "waiting" ? (owner.code ? "Type this code on GitHub:" : "Asking GitHub for a code…") : owner.error || "";
  $("signin-code").hidden = !owner.code; $("signin-code").textContent = owner.code || "";
  $("signin-open").hidden = !owner.code;
  $("signout").hidden = owner.state === "signed_out"; $("signout").textContent = owner.state === "waiting" ? "Cancel" : "Sign out";
  const picker = document.querySelector(".picker");
  picker.hidden = data.projects.length < 2;
  $("projects").replaceChildren(...data.projects.map((name) => new Option(name, name, false, name === data.project)));
  // A PR counts as waiting only once GitHub has confirmed it is still open.
  const waiting = data.needs_you.filter((item) => item.kind !== "pr" || item.checked_at);
  const main = data.default_branch;
  $("headline").textContent = talking === ROOM ? "Everyone" : talking && people[talking] ? people[talking].name : headline(waiting.length, data.agents);
  if (talking && people[talking]) aboutAgent(people[talking]);
  $("branch").replaceChildren(...(paused ? ["Nothing goes to GitHub. Open sessions keep running."]
    : data.queue_error ? [data.queue_error]
    : [`${data.project}: `, main.checked_at ? result(main.result) : "not checked yet"]));
  $("branch").title = main.checked_at ? `${main.name}, checked ${ago(main.checked_at)}` : main.name;
  $("needs").replaceChildren(...waiting.map(needItem));
  $("needs").hidden = !waiting.length;
  $("agents").replaceChildren(...data.agents.map(agentItem), ...(data.agents.length > 1 ? [roomItem(data.room_reply)] : []));
  drawPill(waiting.length, data.agents);
  if (!busy) pauseLabel(paused ? "Resume" : "Pause everyone");
  fit();
}

// Icons are drawn on a 16 by 16 grid, like the agent symbols.
const ICONS = {
  room: "M2 3h9v6H6l-2.5 2V9H2zM12 6h2v6h-1.5v2L10 12H7v-1.5h5z",
  back: "M10.2 2.8 11.2 3.8 7 8l4.2 4.2-1 1L5 8z",
  pinned: "M5.5 1.5h5v1l-.8.8v3.4l2.3 2.3v1.2H8.7V15H7.3v-4.8H4V9l2.3-2.3V3.3l-.8-.8z",
  loose: "M5.5 1.5h5v1l-.8.8v3.4l2.3 2.3v1.2H8.7V15H7.3v-4.8H4V9l2.3-2.3V3.3l-.8-.8zM2 1.2 14.8 14l-1 1L1 2.2z",
  shrink: "M3 7.3h10v1.4H3z",
  check: "M8 2.5a5.5 5.5 0 0 1 4.3 2.1V2.5h1.4v4.7H9V5.8h2.5A4.1 4.1 0 1 0 12.1 8.6h1.4A5.5 5.5 0 1 1 8 2.5z",
  pause: "M4.5 3h2.3v10H4.5zM9.2 3h2.3v10H9.2z",
  play: "M5 3l8 5-8 5z",
};
function icon(name) {
  const svg = document.createElementNS(SVG, "svg"), shape = document.createElementNS(SVG, "path");
  svg.setAttribute("viewBox", "0 0 16 16"); svg.setAttribute("class", "glyph"); svg.setAttribute("aria-hidden", "true");
  shape.setAttribute("d", ICONS[name]); shape.setAttribute("fill", "currentColor");
  svg.append(shape);
  return svg;
}
function iconButton(node, name, label) {
  node.replaceChildren(icon(name)); node.title = label; node.setAttribute("aria-label", label);
}
function pauseLabel(text) {
  $("pause").replaceChildren(icon(paused ? "play" : "pause"), text);
  $("pause").title = paused ? "Asks for Windows Hello" : "Stops new GitHub writes until you resume";
}

// The desktop window ------------------------------------------------------
// In a browser there is no pywebview, so the page is always the full panel.
let desk = null, small = false;
function fit() {
  if (!desk || !drawn) return;
  // Not requestAnimationFrame: it waits while the window is hidden, and the window waits for this.
  setTimeout(() => {
    // offset sizes are rounded down, so add one to avoid a stray scrollbar.
    const box = small ? $("pill") : $("panel");
    desk.fit(small, box.offsetWidth + (small ? 1 : 0), (small ? box.offsetHeight : natural()) + 1, devicePixelRatio);
  });
}
function natural() {
  let height = 0;
  for (const part of $("panel").children) height += ["MAIN", "SECTION"].includes(part.tagName) ? part.scrollHeight : part.offsetHeight;
  // The conversation can be squeezed by a small window, so count what it would like, up to its limit.
  if (talking && !past) height += Math.min($("log").scrollHeight, 320) - $("log").offsetHeight;
  return height;
}
function setSmall(value) {
  small = value;
  document.body.classList.toggle("small", small);
  $("pill").hidden = !small; $("panel").hidden = small;
  fit();
  if (!small) { $(talking ? "text" : "shrink").focus({ preventScroll: true }); stale(); listen(); }
}
function setPinned(value) {
  iconButton($("pin"), value ? "pinned" : "loose", value ? "Staying on top. Click to stop." : "Keep on top");
  $("pin").setAttribute("aria-pressed", value); $("pin").dataset.on = value ? "1" : "";
}
function draggable(node, click) {
  let start = null, moved = false;
  node.addEventListener("pointerdown", (event) => { if (event.button === 0) { start = [event.screenX, event.screenY]; moved = false; } });
  node.addEventListener("pointermove", (event) => {
    if (!start || Math.hypot(event.screenX - start[0], event.screenY - start[1]) < 4) return;
    start = null; moved = true; desk.drag();
  });
  node.addEventListener("pointerup", () => { start = null; });
  if (click) node.addEventListener("click", () => { if (!moved) click(); moved = false; });
}
window.addEventListener("pywebviewready", async () => {
  desk = window.pywebview.api;
  document.body.classList.add("desk");
  $("pin").hidden = $("shrink").hidden = false;
  iconButton($("shrink"), "shrink", "Shrink (Esc)");
  draggable($("pill"), () => setSmall(false));
  draggable($("handle"));
  $("pin").addEventListener("click", async () => setPinned(await desk.pin(!$("pin").dataset.on)));
  $("shrink").addEventListener("click", () => setSmall(true));
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !small && !talking) setSmall(true); });
  setPinned((await desk.state()).on_top);
  setSmall(true);
});
window.setPinned = setPinned;
window.openPanel = () => setSmall(false);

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

function say(text, kind = "") { $("message").textContent = text; $("message").dataset.kind = kind; fit(); }

async function act(work) {
  try { say(""); await work(); } catch (error) { say(error.message); }
  await refresh();
}

async function check(quiet = false) {
  if ($("check").disabled) return;
  checkedAt = Date.now();
  $("check").disabled = true; $("check").classList.add("busy");
  await act(async () => {
    const done = await call("/api/companion/check", {});
    if (done.failed && !quiet) say(`${plural(done.failed, "check")} failed: ${done.reason}`);
  });
  $("check").disabled = false; $("check").classList.remove("busy");
}
// Looks at GitHub by itself, but no more than once every 15 minutes.
function stale() { if (checkedOnce && !asleep && Date.now() - checkedAt > 900000) check(true); }

iconButton($("back"), "back", "Back (Esc)");
$("back").addEventListener("click", closeChat);
document.addEventListener("keyup", (event) => { if (event.key === "Escape" && talking && !small) closeChat(); });
$("compose").addEventListener("submit", (event) => { event.preventDefault(); send(); });
$("text").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); }
});
$("stop").addEventListener("click", () => chatAct("stop"));
$("fresh").addEventListener("click", async () => { await chatAct("fresh"); await showPast(false); $("text").focus(); });
$("history-open").addEventListener("click", () => showPast(!past));
for (const id of ["model", "effort"]) $(id).addEventListener("change", async () => {
  setModel($("model").value, $("effort").value);
  await chatAct("model", { model: $("model").value || null, effort: $("effort").value || null });
});
$("work").addEventListener("click", startWork);
$("about").addEventListener("toggle", fit);
setInterval(listen, 1500);

iconButton($("check"), "check", "Check GitHub now");
$("check").addEventListener("click", () => check());
$("signout").addEventListener("click", () => act(() => call("/api/companion/owner/sign-out", {})));
$("projects").addEventListener("change", (event) => { closeChat(); project = event.target.value; checkedOnce = false; refresh(); });
$("pause").addEventListener("click", async () => {
  busy = true; $("pause").disabled = true;
  pauseLabel(paused ? "Waiting for Windows Hello…" : "Pausing…");
  await act(() => call(`/api/companion/${paused ? "resume" : "pause"}`, {}));
  busy = false; $("pause").disabled = false; drawn = ""; refresh();
});
// The window tells the page when it is hidden in the tray, so it stops asking for updates.
window.setAsleep = (value) => { asleep = value; if (!value) { refresh(); stale(); } };
refresh();
setInterval(() => { refresh(); stale(); }, 10000);
// Follow a sign-in closely, so the code and the result show up promptly.
setInterval(() => { if (owner.state === "waiting") refresh(); }, 1500);
