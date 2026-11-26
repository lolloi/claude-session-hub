"use strict";

const REFRESH_MS = 5000;
const STATE_LABEL = {
  working: "● Working",
  background: "◐ Running checks",
  waiting: "⏳ Waiting for you",
  review: "✓ Ready for review",
  idle: "Idle",
};
const MODEL_LABEL = (m) =>
  (m || "")
    .replace(/^claude-/, "")
    .replace(/\[1m\]$/, "")
    .replace(/-(\d+)-(\d+)$/, " $1.$2")
    .replace(/^./, (c) => c.toUpperCase());

let notified = new Set(JSON.parse(localStorage.getItem("hub-notified") || "[]"));
let firstLoad = true;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function ago(unix) {
  if (!unix) return "";
  const s = Math.max(0, Date.now() / 1000 - unix);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min`;
  if (s < 86400) return `${Math.round(s / 3600)} h`;
  const d = Math.round(s / 86400);
  return d === 1 ? "1 day" : `${d} days`;
}

function shortPath(p) {
  return (p || "").replace(/^\/(Users|home)\/[^/]+/, "~");
}

function renderAlert(sessions) {
  const waiting = sessions.filter((s) => s.state === "waiting");
  const box = document.getElementById("alert");
  box.hidden = waiting.length === 0;
  if (!waiting.length) return;
  document.getElementById("alert-title").textContent =
    waiting.length === 1 ? "1 session is waiting for you" : `${waiting.length} sessions are waiting for you`;
  const ul = document.getElementById("alert-list");
  ul.replaceChildren(
    ...waiting.map((s) => {
      const li = el("li");
      li.append(el("span", "", `${s.title} — «${s.needs}» `), el("span", "when", `· ${ago(s.waiting_since || s.last_activity)}`));
      return li;
    })
  );
}

function renderCards(sessions) {
  const cards = document.getElementById("cards");
  const weekAgo = Date.now() / 1000 - 7 * 86400;
  cards.replaceChildren(
    ...sessions.map((s) => {
      const c = el("article", `card ${s.state}${s.state === "idle" && s.last_activity < weekAgo ? " old" : ""}`);
      const top = el("div", "top");
      top.append(el("span", "name", s.title));
      if (s.model) top.append(el("span", "model", MODEL_LABEL(s.model)));
      const label = s.state === "idle" ? `Idle · ${ago(s.last_activity)}` : STATE_LABEL[s.state];
      top.append(el("span", `pill p-${s.state}`, label));
      c.append(top);
      if (s.doing) c.append(el("div", "doing", s.doing));
      if (s.needs && s.state === "waiting" && s.needs !== s.doing) c.append(el("div", "needs", `Needs you: ${s.needs}`));
      for (const job of s.background || []) {
        c.append(el("div", "job", `Still running: ${job.what} · ${ago(job.since)} — not finished yet`));
      }
      const foot = el("div", "foot");
      foot.append(el("span", "path", shortPath(s.folder)));
      if (s.branch) foot.append(el("span", "", s.branch));
      c.append(foot);
      return c;
    })
  );
  document.getElementById("empty").hidden = sessions.length > 0;
}

function notifyNew(sessions) {
  const want = document.getElementById("notify").checked && "Notification" in window && Notification.permission === "granted";
  for (const s of sessions) {
    if (s.state !== "waiting") continue;
    const key = `${s.id}@${Math.round(s.waiting_since)}`;
    if (notified.has(key)) continue;
    notified.add(key);
    if (want && !firstLoad) new Notification(`${s.title} is waiting for you`, { body: s.needs || s.doing });
  }
  localStorage.setItem("hub-notified", JSON.stringify([...notified].slice(-200)));
}

async function refresh() {
  const updated = document.getElementById("updated");
  try {
    const res = await fetch("/api/snapshot", { cache: "no-store" });
    const data = await res.json();
    const sessions = data.sessions;
    const active = sessions.filter((s) => s.state === "working" || s.state === "background").length;
    document.getElementById("sub").textContent =
      `${sessions.length} sessions · ${active} active · read-only, local, free`;
    renderAlert(sessions);
    renderCards(sessions);
    notifyNew(sessions);
    const waiting = sessions.filter((s) => s.state === "waiting").length;
    document.title = waiting ? `(${waiting}) Claude Session Hub` : "Claude Session Hub";
    const t = new Date(data.generated_at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    updated.replaceChildren(el("span", "dot"), document.createTextNode(`updated ${t}`));
    firstLoad = false;
  } catch (e) {
    updated.replaceChildren(el("span", "dot off"), document.createTextNode("server stopped"));
  }
}

const notifyBox = document.getElementById("notify");
notifyBox.checked = localStorage.getItem("hub-notify") === "1";
notifyBox.addEventListener("change", async () => {
  if (notifyBox.checked && "Notification" in window && Notification.permission !== "granted") {
    const p = await Notification.requestPermission();
    if (p !== "granted") notifyBox.checked = false;
  }
  localStorage.setItem("hub-notify", notifyBox.checked ? "1" : "0");
});

refresh();
setInterval(refresh, REFRESH_MS);
