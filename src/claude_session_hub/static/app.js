"use strict";

const REFRESH_MS = 5000;
const STATE_LABEL = {
  working: "● Working",
  background: "◐ Running checks",
  waiting: "⏳ Waiting for you",
  idle: "Done",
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

// Five hues far apart on the colour wheel, readable on dark and light backgrounds.
const COLORS = ["#4c8dff", "#ff9f1c", "#2ec27e", "#f0476b", "#c58cff"];
const OTHER = "#5c6370";

function tokens(n) {
  if (!n) return "0";
  if (n >= 1e9) return (n / 1e9).toFixed(1) + " B";
  if (n >= 1e6) return (n >= 1e8 ? Math.round(n / 1e6) : (n / 1e6).toFixed(1)) + " M";
  if (n >= 1e3) return Math.round(n / 1e3) + " k";
  return String(n);
}

function sumOf(d) {
  return Object.values(d.by_session).reduce((a, b) => a + b, 0);
}

function renderUsage(usage) {
  const note = document.getElementById("usage-note");
  if (!usage || !usage.ready) {
    note.textContent = "Counting tokens… (the first count takes a few seconds)";
    return;
  }
  const days = usage.days;
  const totals = {};
  for (const d of days) for (const [sid, n] of Object.entries(d.by_session)) totals[sid] = (totals[sid] || 0) + n;
  const top = Object.entries(totals).sort((a, b) => b[1] - a[1]).slice(0, COLORS.length).map(([sid]) => sid);
  const color = (sid) => { const i = top.indexOf(sid); return i < 0 ? OTHER : COLORS[i]; };
  const max = Math.max(1, ...days.map(sumOf));
  document.getElementById("chart").replaceChildren(...days.map((d, i) => {
    const col = el("div", "col" + (i === days.length - 1 ? " today" : ""));
    const stack = el("div", "stack");
    stack.style.height = (sumOf(d) / max) * 100 + "%";
    const parts = {};
    for (const [sid, n] of Object.entries(d.by_session)) { const c = color(sid); parts[c] = (parts[c] || 0) + n; }
    for (const c of [...COLORS, OTHER]) {
      if (!parts[c]) continue;
      const seg = el("i"); seg.style.flex = String(parts[c]); seg.style.background = c;
      const who = c === OTHER ? "others" : (usage.names[top[COLORS.indexOf(c)]] || "");
      seg.title = who + ": " + tokens(parts[c]) + " tokens on " + d.day;
      stack.append(seg);
    }
    col.title = d.day + ": " + tokens(sumOf(d)) + " tokens";
    col.append(stack, el("small", "", String(Number(d.day.slice(8, 10)))));
    return col;
  }));
  const items = top.map((sid) => [usage.names[sid] || sid, color(sid)]);
  if (Object.keys(totals).length > top.length) items.push(["others", OTHER]);
  document.getElementById("legend").replaceChildren(...items.map(([name, c]) => {
    const sp = el("span"); const sw = el("i"); sw.style.background = c; sp.append(sw, document.createTextNode(name)); return sp;
  }));
  document.getElementById("days-label").textContent = "· last " + days.length + " days";
  const peak = days.reduce((a, b) => (sumOf(b) > sumOf(a) ? b : a));
  note.textContent = sumOf(peak) ? "Peak: " + peak.day.slice(8, 10) + "/" + peak.day.slice(5, 7) + ", " +
    tokens(sumOf(peak)) + " tokens." : "No tokens used in these 14 days.";

  const rows = Object.entries(days[days.length - 1].by_session).sort((a, b) => b[1] - a[1]);
  document.getElementById("today").replaceChildren(...(rows.length ? rows : [["", 0]]).map(([sid, n]) => {
    const tr = el("tr");
    tr.append(el("td", "", sid ? usage.names[sid] || sid : "Nothing yet today"), el("td", "", sid ? tokens(n) : ""));
    return tr;
  }));
}

function when(unix) {
  const d = new Date(unix * 1000);
  const today = new Date();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === today.toDateString()) return time;
  return d.toLocaleDateString([], { day: "numeric", month: "numeric" }) + " " + time;
}

async function openNote(s) {
  const dlg = document.getElementById("note-dialog");
  document.getElementById("note-title").textContent = s.title + " — handoff note";
  document.getElementById("note-meta").textContent = s.note.name + " · updated " + when(s.note.modified);
  const pre = document.getElementById("note-text");
  pre.textContent = "Loading…";
  dlg.showModal();
  try {
    const res = await fetch("/api/note?session=" + encodeURIComponent(s.id), { cache: "no-store" });
    pre.textContent = res.ok ? await res.text() : "This note is not available any more.";
  } catch (e) {
    pre.textContent = "The server is not running.";
  }
}

function renderCommits(commits, sessions) {
  const table = document.getElementById("commits-today");
  const note = document.getElementById("commits-note");
  if (!commits || !commits.ready) {
    table.replaceChildren();
    note.textContent = "Reading git history…";
    return;
  }
  const names = Object.fromEntries(sessions.map((s) => [s.id, s.title]));
  const rows = Object.entries(commits.today).sort((a, b) => b[1] - a[1]);
  const total = rows.reduce((a, r) => a + r[1], 0) + (commits.unmatched_today || 0);
  const branch = commits.repos.length === 1 ? commits.repos[0].branch : "main";
  document.getElementById("commits-title").textContent = "On " + branch + " today · " + total + (total === 1 ? " commit" : " commits");
  table.replaceChildren(...rows.map(([sid, n]) => {
    const tr = el("tr");
    tr.append(el("td", "", names[sid] || "archived session"), el("td", "", String(n)));
    return tr;
  }));
  const bits = [];
  if (commits.unmatched_today) bits.push(commits.unmatched_today + " not made by a session (or made outside its worktree).");
  if (commits.repos.length > 1) bits.push("Repositories: " + commits.repos.map((r) => r.path.split("/").pop()).join(", ") + ".");
  if (!rows.length && !commits.unmatched_today) bits.push("No commits on " + branch + " yet today.");
  bits.push("Merge commits are not counted.");
  note.textContent = bits.join(" ");
}

function setBar(id, barId, pct) {
  const label = document.getElementById(id);
  const bar = document.getElementById(barId);
  if (pct === undefined || pct === null) {
    label.textContent = "—";
    bar.style.width = "0";
    return;
  }
  label.textContent = pct + "%";
  bar.style.width = Math.min(100, pct) + "%";
  bar.className = pct >= 100 ? "full" : pct >= 80 ? "high" : "";
}

function renderLimits(lim) {
  const box = document.getElementById("limits-box");
  box.hidden = !lim;
  if (!lim) return;
  setBar("lim-5h", "bar-5h", lim.five_hours);
  if (lim.five_hours_reset) document.getElementById("lim-5h").textContent = "reset since";
  setBar("lim-week", "bar-week", lim.week);
  if (lim.week_reset) document.getElementById("lim-week").textContent = "reset since";
  const old = lim.stale && lim.week !== null && lim.week !== undefined;
  if (old) {
    document.getElementById("lim-week").textContent = lim.week + "% · old reading";
    document.getElementById("bar-week").className = "old";
  }
  const wt = lim.week_tokens;
  const wtBox = document.getElementById("lim-week-tokens");
  wtBox.hidden = !wt;
  if (wt) {
    const parts = [el("b", "", tokens(wt.used)), document.createTextNode(" tokens used this week")];
    wtBox.replaceChildren(...parts);
    wtBox.title = "Week started " + when(wt.since) + ". Only Claude Code on this computer is counted: " +
      "chats on claude.ai and other devices use the same limit.";
  }
  const svg = document.getElementById("lim-trend");
  const pts = lim.history.filter((h) => h.week !== null && h.week !== undefined);
  const NS = "http://www.w3.org/2000/svg";
  const parts = [];
  for (const y of [0, 22, 44]) {
    const ln = document.createElementNS(NS, "line");
    ln.setAttribute("x1", "0"); ln.setAttribute("x2", "300"); ln.setAttribute("y1", y); ln.setAttribute("y2", y);
    parts.push(ln);
  }
  if (pts.length > 1) {
    const t0 = Date.now() / 1000 - 14 * 86400;
    const span = 14 * 86400;
    const line = document.createElementNS(NS, "polyline");
    line.setAttribute("points", pts.map((h) => {
      const x = ((h.t - t0) / span) * 300;
      const y = 44 - (Math.min(100, h.week) / 100) * 42 - 1;
      return x.toFixed(1) + "," + y.toFixed(1);
    }).join(" "));
    const title = document.createElementNS(NS, "title");
    title.textContent = "Weekly use, last 14 days (each point is a reading of the Claude app)";
    line.append(title);
    parts.push(line);
  }
  svg.replaceChildren(...parts);
  const bits = ["Read by the Claude app " + (Date.now() / 1000 - lim.read_at < 60 ? "just now" : ago(lim.read_at) + " ago") +
                " (" + when(lim.read_at) + "). It checks only now and then."];
  if (old) bits.push("Your use is higher by now; the hub cannot tell by how much.");
  if (lim.extra !== undefined && lim.extra !== null) bits.push("Extra usage: " + lim.extra + "%.");
  document.getElementById("lim-note").textContent = bits.join(" ");
}

function shortPath(p) {
  // Worktrees made by Claude: "repo › worktree" reads better than the full path.
  const wt = (p || "").match(/([^\/\\]+)[\/\\]\.claude[\/\\]worktrees[\/\\]([^\/\\]+)/);
  if (wt) return wt[1] + " › " + wt[2];
  return (p || "").replace(/^\/(Users|home)\/[^/]+/, "~").replace(/^[A-Za-z]:\\Users\\[^\\]+/, "~");
}

// Desktop app sessions open in the app through the same claude:// link the app gives out for them
// (not a documented format). Terminal sessions cannot be opened from a page: copy the resume command.
function openLink(s) {
  if (s.source === "terminal" || !s.id) return "";
  return "claude://claude.ai/epitaxy/" + encodeURIComponent(s.id);
}

function resumeCommand(s) {
  const id = (s.cli_session_ids || [])[0] || "";
  if (!id) return "";
  const q = (p) => "'" + String(p).replace(/'/g, "'\\''") + "'";
  return (s.folder ? "cd " + q(s.folder) + " && " : "") + "claude --resume " + id;
}

function openButton(s) {
  const url = openLink(s);
  if (url) {
    const a = el("a", "open", "Open ↗");
    a.href = url;
    a.title = "Open this session in the Claude app";
    return a;
  }
  const cmd = resumeCommand(s);
  if (!cmd) return null;
  const b = el("button", "open", "Copy ↗");
  b.type = "button";
  b.title = "Copy the command that resumes it in a terminal:\n" + cmd;
  b.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(cmd);
      b.textContent = "Copied";
    } catch (e) {
      b.textContent = "Copy failed";
    }
    setTimeout(() => { b.textContent = "Copy ↗"; }, 1500);
  });
  return b;
}

// Who has waited longest goes first: that is the one to answer before the others.
const waitedSince = (s) => s.waiting_since || s.last_activity || 0;

// Unless the person pinned a session: one answer can unblock several others, and only they know which.
// Pinned sessions go first, in the waiting box and in the cards, until they are unpinned.
let pinned = new Set(JSON.parse(localStorage.getItem("hub-pinned") || "[]"));
const pinFirst = (list) => [...list.filter((s) => pinned.has(s.id)), ...list.filter((s) => !pinned.has(s.id))];

function pinButton(s) {
  const on = pinned.has(s.id);
  const b = el("button", "pin" + (on ? " on" : ""), "\u{1F4CC}");
  b.type = "button";
  b.setAttribute("aria-pressed", String(on));
  b.setAttribute("aria-label", on ? "Unpin" : "Pin to the top");
  b.title = on ? "Pinned: it stays at the top. Click to unpin." : "Pin to the top, for the answer that unblocks the most work";
  b.addEventListener("click", () => {
    if (pinned.has(s.id)) pinned.delete(s.id); else pinned.add(s.id);
    localStorage.setItem("hub-pinned", JSON.stringify([...pinned]));
    renderAlert(lastSessions);
    renderCards(lastSessions);
  });
  return b;
}

function renderBlocked(data) {
  const folders = data.blocked_folders || [];
  const box = document.getElementById("blocked");
  box.hidden = folders.length === 0;
  if (!folders.length) return;
  document.getElementById("blocked-list").textContent = folders.join(", ");
  document.getElementById("blocked-python").textContent = data.python || "python3";
}

function renderAlert(sessions) {
  const waiting = sessions
    .filter((s) => s.state === "waiting")
    .sort((a, b) => waitedSince(a) - waitedSince(b));
  const box = document.getElementById("alert");
  const ordered = pinFirst(waiting);
  box.hidden = waiting.length === 0;
  if (!waiting.length) return;
  document.getElementById("alert-title").textContent =
    waiting.length === 1 ? "1 session is waiting for you" : `${waiting.length} sessions are waiting for you`;
  const ul = document.getElementById("alert-list");
  ul.replaceChildren(
    ...ordered.map((s) => {
      const li = el("li");
      if (pinned.has(s.id)) li.append(el("span", "pinmark", "\u{1F4CC} "));
      const url = openLink(s);
      const what = el(url ? "a" : "span", url ? "alert-link" : "", `${s.title} — «${s.needs}»`);
      if (url) { what.href = url; what.title = "Open this session in the Claude app"; }
      li.append(what, document.createTextNode(" "));
      if (s.points_to) li.append(el("span", "goto", "→ answer in " + s.points_to + " "));
      li.append(el("span", "when", `· ${ago(waitedSince(s))}`));
      return li;
    })
  );
}

// Idle sessions not used for this long go into the closed "Older sessions" box.
const OLDER_DAYS = 14;

// Cards go in columns, each one under the shortest column, so a short card never
// leaves a hole next to a tall one. The order stays: first cards at the top, left to right.
const CARD_MIN = 380, CARD_GAP = 14;
function stack(grid, cards) {
  if (cards) grid.cards = cards;
  const n = Math.max(1, Math.floor((grid.clientWidth + CARD_GAP) / (CARD_MIN + CARD_GAP)));
  const cols = Array.from({ length: n }, () => el("div", "card-col"));
  grid.style.gridTemplateColumns = `repeat(${n}, minmax(0, 1fr))`;
  grid.replaceChildren(...cols);
  // Heights are added up card by card: a column's own height can be stretched by the grid.
  const heights = cols.map(() => 0);
  for (const c of grid.cards || []) {
    const i = heights.indexOf(Math.min(...heights));
    cols[i].append(c);
    heights[i] += c.offsetHeight + CARD_GAP;
  }
}
let restackTimer = 0;
window.addEventListener("resize", () => {
  clearTimeout(restackTimer);
  restackTimer = setTimeout(() => document.querySelectorAll(".cards").forEach((g) => stack(g)), 150);
});

// What the person chose above the cards: kept while the page refreshes itself every few seconds.
const view = {
  filter: "",
  group: localStorage.getItem("hub-group") === "1",
  mode: localStorage.getItem("hub-view") === "list" ? "list" : "cards",
};
let lastSessions = [];

// Sessions in Claude's worktrees of the same repository belong to one project: the repository folder.
function projectOf(folder) {
  const root = (folder || "").replace(/[\/\\]\.claude[\/\\]worktrees[\/\\].*$/, "").replace(/[\/\\]+$/, "");
  return { key: root, name: root.split(/[\/\\]/).filter(Boolean).pop() || "No folder" };
}

// Every word typed must appear in the title, the folder or the branch, in any order.
function matches(s, q) {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = [s.title, s.folder, shortPath(s.folder), s.branch].join(" ").toLowerCase();
  return words.every((w) => hay.includes(w));
}

// Groups keep the order of their first session, so the project that needs you most comes first.
function groupsOf(sessions) {
  if (!view.group) return [{ name: "", list: sessions }];
  const byKey = new Map();
  for (const s of sessions) {
    const p = projectOf(s.folder);
    if (!byKey.has(p.key)) byKey.set(p.key, { name: p.name, path: p.key, list: [] });
    byKey.get(p.key).list.push(s);
  }
  return [...byKey.values()];
}

function fill(container, sessions) {
  const blocks = groupsOf(sessions).map((g) => {
    const grid = el("div", view.mode === "list" ? "srows" : "cards");
    return { g, grid };
  });
  container.replaceChildren(...blocks.flatMap(({ g, grid }) => {
    if (!g.name) return [grid];
    const h = el("h2", "group", g.name);
    h.append(el("span", "muted", " · " + g.list.length));
    h.title = shortPath(g.path);
    return [h, grid];
  }));
  // Cards are stacked once the grid is on the page: the number of columns depends on its width.
  for (const { g, grid } of blocks) {
    if (view.mode === "list") grid.replaceChildren(...g.list.map(srow));
    else stack(grid, g.list.map(card));
  }
}

function renderCards(sessions) {
  lastSessions = sessions;
  sessions = pinFirst(sessions);
  const cutoff = Date.now() / 1000 - OLDER_DAYS * 86400;
  const isOld = (s) => s.state === "idle" && s.last_activity < cutoff;
  const shown = sessions.filter((s) => matches(s, view.filter));
  const recent = shown.filter((s) => !isOld(s));
  const older = shown.filter(isOld);
  fill(document.getElementById("groups"), recent);
  fill(document.getElementById("older-groups"), older);
  const box = document.getElementById("older");
  box.hidden = older.length === 0;
  document.getElementById("older-title").textContent =
    "Older sessions (" + older.length + ") · idle for more than " + OLDER_DAYS + " days";
  const nomatch = document.getElementById("nomatch");
  nomatch.hidden = !view.filter.trim() || !sessions.length;
  nomatch.textContent = shown.length
    ? "Showing " + shown.length + " of " + sessions.length + " sessions."
    : "No session matches \u00ab" + view.filter.trim() + "\u00bb. Sessions waiting for you stay in the box above.";
  document.getElementById("empty").hidden = sessions.length > 0;
}

// The compact view: one line per session, with what matters most in the same place on every line.
function srow(s) {
  const r = el("div", `srow ${s.state}`);
  const label = s.state === "idle" ? `Done · ${ago(s.last_activity)}` : STATE_LABEL[s.state];
  r.append(el("span", `pill p-${s.state}`, label));
  const name = el("span", "name", s.title);
  name.title = s.title + (s.model ? " · " + MODEL_LABEL(s.model) : "") + (s.source === "terminal" ? " · Terminal" : "");
  r.append(name);
  const own = s.state !== "working" && s.said_first;
  const waiting = s.state === "waiting" && s.needs;
  const text = waiting ? "Needs you: " + s.needs : (own ? s.said_first : s.doing) || "";
  const line = el("span", waiting ? "line needs" : "line", text);
  line.title = text;
  r.append(line);
  const path = el("span", "path", shortPath(s.folder));
  path.title = (s.folder || "") + (s.branch && s.branch !== "HEAD" ? " · " + s.branch : "");
  r.append(path);
  r.append(pinButton(s));
  r.append(openButton(s) || el("span"));
  if (pinned.has(s.id)) r.classList.add("pinned");
  return r;
}

function card(s) {
      const c = el("article", `card ${s.state}`);
      const top = el("div", "top");
      top.append(el("span", "name", s.title));
      if (s.model) top.append(el("span", "model", MODEL_LABEL(s.model)));
      if (s.source === "terminal") {
        const b = el("span", "model term", "Terminal");
        b.title = "Started with `claude` in a terminal";
        top.append(b);
      }
      const label = s.state === "idle" ? `Done · ${ago(s.last_activity)}` : STATE_LABEL[s.state];
      top.append(el("span", `pill p-${s.state}`, label));
      top.append(pinButton(s));
      const open = openButton(s);
      if (open) top.append(open);
      c.append(top);
      if (pinned.has(s.id)) c.classList.add("pinned");
      // In its own words when the turn is over; the app's short summary stays as a tooltip.
      const own = s.state !== "working" && s.said_first;
      const doing = el("div", "doing", own ? s.said_first : s.doing);
      if (own && s.doing) doing.title = "Claude app summary: " + s.doing;
      if (own || s.doing) c.append(doing);
      if (s.next_step) c.append(el("div", "left", "Next step is yours: " + s.next_step));
      if (s.left_question) {
        c.append(el("div", "left", "Closed before you answered: «" + s.left_question + "»"));
      }
      if (s.state === "waiting" && s.needs && s.needs !== doing.textContent) {
        c.append(el("div", "needs", "Needs you: " + s.needs));
      } else if (own && s.said_last && s.said_last !== s.left_question) {
        c.append(el("div", "said", s.said_last));
      }
      if (s.points_to) c.append(el("div", "goto", "→ Answer in the " + s.points_to + " window, not here"));
      if (s.note) {
        const n = el("button", "note");
        n.type = "button";
        n.title = "Read the whole note";
        n.append(el("span", "lbl", "Handoff note · updated " + when(s.note.modified)),
                 el("span", "txt", s.note.preview || s.note.title));
        n.addEventListener("click", () => openNote(s));
        c.append(n);
      }
      if (s.commits && (s.commits.week || s.commits.today)) {
        const box = el("div", "commits");
        const head = el("span", "head");
        head.append(el("b", "", String(s.commits.today)), document.createTextNode(" on " + (((s.commits.recent || [])[0] || {}).branch || "main") + " today · "),
                    el("b", "", String(s.commits.week)), document.createTextNode(" last 7 days"));
        box.append(head);
        for (const cm of (s.commits.recent || []).slice(0, 2)) {
          const row = el("div", "commit");
          row.title = cm.subject + " (" + when(cm.time) + ")";
          row.append(el("code", "", cm.hash), el("span", "", cm.subject));
          box.append(row);
        }
        c.append(box);
      }
      for (const job of s.background || []) {
        c.append(el("div", "job", `Still running: ${job.what} · ${ago(job.since)} — not finished yet`));
      }
      const foot = el("div", "foot");
      if (s.tokens && s.tokens.all) {
        const stats = el("div", "stats");
        const t = el("span"); t.append(el("b", "", tokens(s.tokens.today)), document.createTextNode(" tokens today"));
        const w = el("span"); w.append(el("b", "", tokens(s.tokens.week)), document.createTextNode(" last 7 days"));
        stats.append(t, w);
        const share = s.tokens.plan_week_share;
        if (share !== undefined && share !== null) {
          const v = el("span", "share");
          v.append(el("b", "", (share < 1 ? "<1" : String(Math.round(share))) + "%"), document.createTextNode(" of this week\u2019s work"));
          v.title = "This session's part of all the work done since your plan's week began, with every token weighed by its API price: " +
            "cache re-reads count little, Opus counts more than Sonnet. It is not a percent of your plan.";
          stats.append(v);
        }
        foot.append(stats);
      }
      foot.append(el("span", "path", shortPath(s.folder)));
      // Claude Code writes "HEAD" as the branch of a folder with no git branch: not worth showing.
      if (s.branch && s.branch !== "HEAD") foot.append(el("span", "", s.branch));
      c.append(foot);
      return c;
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
    const ids = new Set(sessions.map((s) => s.id));
    if ([...pinned].some((id) => !ids.has(id))) {
      pinned = new Set([...pinned].filter((id) => ids.has(id)));
      localStorage.setItem("hub-pinned", JSON.stringify([...pinned]));
    }
    const active = sessions.filter((s) => s.state === "working" || s.state === "background").length;
    document.getElementById("sub").textContent =
      `${sessions.length} sessions · ${active} active · read-only, local, free`;
    renderAlert(sessions);
    renderBlocked(data);
    renderCards(sessions);
    renderLimits(data.limits);
    renderUsage(data.usage);
    renderCommits(data.commits, sessions);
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

const olderBox = document.getElementById("older");
olderBox.open = localStorage.getItem("hub-older-open") === "1";
olderBox.addEventListener("toggle", () => {
  localStorage.setItem("hub-older-open", olderBox.open ? "1" : "0");
  if (olderBox.open) olderBox.querySelectorAll(".cards").forEach((g) => stack(g));  // they had no width while closed
});

const filterBox = document.getElementById("filter");
filterBox.addEventListener("input", () => { view.filter = filterBox.value; renderCards(lastSessions); });
filterBox.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { filterBox.value = ""; view.filter = ""; renderCards(lastSessions); filterBox.blur(); }
});
// "/" jumps to the filter, as on many sites, unless the person is already typing somewhere.
document.addEventListener("keydown", (e) => {
  const typing = e.target.closest && e.target.closest("input, textarea, select, [contenteditable]");
  if (e.key === "/" && !typing && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); filterBox.focus(); }
});

const groupBox = document.getElementById("group");
groupBox.checked = view.group;
groupBox.addEventListener("change", () => {
  view.group = groupBox.checked;
  localStorage.setItem("hub-group", view.group ? "1" : "0");
  renderCards(lastSessions);
});

const viewButtons = document.querySelectorAll(".seg button");
function showView() {
  viewButtons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === view.mode)));
}
viewButtons.forEach((b) => b.addEventListener("click", () => {
  view.mode = b.dataset.view;
  localStorage.setItem("hub-view", view.mode);
  showView();
  renderCards(lastSessions);
}));
showView();

document.getElementById("note-close").addEventListener("click", () => document.getElementById("note-dialog").close());

refresh();
setInterval(refresh, REFRESH_MS);
