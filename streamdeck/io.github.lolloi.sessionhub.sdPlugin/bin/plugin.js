// Claude Session Hub for Stream Deck.
//
// Reads the local claude-session-hub page (http://127.0.0.1:4777/api/sessions, a light list)
// and shows your Claude Code sessions on the keys. Read-only: pressing a key
// only opens a session in the Claude app; it never sends anything to a session.
//
// No dependencies: Stream Deck runs this file with its own Node.js, so the
// small WebSocket client below replaces the usual SDK package.

"use strict";

const crypto = require("crypto");
const http = require("http");
const net = require("net");
const { execFile } = require("child_process");

const HUB_PORT = Number(process.env.SESSIONHUB_PORT) || 4777;
const POLL_MS = 5000;
const DRY_RUN = process.env.SESSIONHUB_DRYRUN === "1"; // tests: log instead of opening
const ACTION_SESSION = "io.github.lolloi.sessionhub.session";
const ACTION_WAITING = "io.github.lolloi.sessionhub.waiting";

const COLORS = {
  waiting: { bg: "#f2b705", fg: "#1a1a1a", label: "WAITING" },
  working: { bg: "#2f6fde", fg: "#ffffff", label: "WORKING" },
  background: { bg: "#2f6fde", fg: "#ffffff", label: "WORKING" },
  idle: { bg: "#1f7a4d", fg: "#ffffff", label: "DONE" },
  empty: { bg: "#222222", fg: "#777777", label: "" },
  off: { bg: "#3a3a3a", fg: "#bbbbbb", label: "HUB OFF" },
};

// --------------------------------------------------------------- arguments

function readArgs(argv) {
  const out = {};
  for (let i = 0; i < argv.length - 1; i++) {
    if (argv[i].startsWith("-")) out[argv[i].replace(/^-+/, "")] = argv[i + 1];
  }
  return out;
}

// --------------------------------------------------------------- WebSocket client (RFC 6455, text frames only)

function connect(port, onOpen, onMessage, onClose) {
  const key = crypto.randomBytes(16).toString("base64");
  const sock = net.connect(port, "127.0.0.1");
  let buf = Buffer.alloc(0);
  let open = false;
  let parts = [];

  sock.on("connect", () => {
    sock.write(
      "GET / HTTP/1.1\r\n" +
        `Host: 127.0.0.1:${port}\r\n` +
        "Upgrade: websocket\r\n" +
        "Connection: Upgrade\r\n" +
        `Sec-WebSocket-Key: ${key}\r\n` +
        "Sec-WebSocket-Version: 13\r\n\r\n"
    );
  });

  function send(text) {
    const data = Buffer.from(text, "utf8");
    const mask = crypto.randomBytes(4);
    let head;
    if (data.length < 126) {
      head = Buffer.from([0x81, 0x80 | data.length]);
    } else if (data.length < 65536) {
      head = Buffer.alloc(4);
      head[0] = 0x81;
      head[1] = 0x80 | 126;
      head.writeUInt16BE(data.length, 2);
    } else {
      head = Buffer.alloc(10);
      head[0] = 0x81;
      head[1] = 0x80 | 127;
      head.writeBigUInt64BE(BigInt(data.length), 2);
    }
    for (let i = 0; i < data.length; i++) data[i] ^= mask[i % 4];
    sock.write(Buffer.concat([head, mask, data]));
  }

  function control(opcode, payload) {
    const mask = crypto.randomBytes(4);
    const data = Buffer.from(payload);
    for (let i = 0; i < data.length; i++) data[i] ^= mask[i % 4];
    sock.write(Buffer.concat([Buffer.from([0x80 | opcode, 0x80 | data.length]), mask, data]));
  }

  sock.on("data", (chunk) => {
    buf = Buffer.concat([buf, chunk]);
    if (!open) {
      const end = buf.indexOf("\r\n\r\n");
      if (end < 0) return;
      const head = buf.slice(0, end).toString("latin1");
      const accept = crypto
        .createHash("sha1")
        .update(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")
        .digest("base64");
      if (!/^HTTP\/1\.1 101/.test(head) || !head.includes(accept)) {
        sock.destroy();
        return;
      }
      buf = buf.slice(end + 4);
      open = true;
      onOpen(send);
    }
    for (;;) {
      if (buf.length < 2) return;
      const fin = (buf[0] & 0x80) !== 0;
      const opcode = buf[0] & 0x0f;
      const masked = (buf[1] & 0x80) !== 0;
      let len = buf[1] & 0x7f;
      let pos = 2;
      if (len === 126) {
        if (buf.length < 4) return;
        len = buf.readUInt16BE(2);
        pos = 4;
      } else if (len === 127) {
        if (buf.length < 10) return;
        len = Number(buf.readBigUInt64BE(2));
        pos = 10;
      }
      const maskKey = masked ? buf.slice(pos, pos + 4) : null;
      if (masked) pos += 4;
      if (buf.length < pos + len) return;
      const payload = Buffer.from(buf.slice(pos, pos + len));
      buf = buf.slice(pos + len);
      if (maskKey) for (let i = 0; i < payload.length; i++) payload[i] ^= maskKey[i % 4];

      if (opcode === 0x8) {
        sock.end();
        return;
      }
      if (opcode === 0x9) {
        control(0xa, payload);
        continue;
      }
      if (opcode === 0x1 || opcode === 0x0) {
        parts.push(payload);
        if (fin) {
          const text = Buffer.concat(parts).toString("utf8");
          parts = [];
          onMessage(text);
        }
      }
    }
  });

  sock.on("close", onClose);
  sock.on("error", () => sock.destroy());
}

// --------------------------------------------------------------- hub

// claude-session-hub 0.1.7+ has the light /api/sessions; older ones only the full /api/snapshot.
let path = "/api/sessions";

function getJson(p) {
  return new Promise((resolve) => {
    const req = http.get(
      { host: "127.0.0.1", port: HUB_PORT, path: p, timeout: 10000 },
      (res) => {
        if (res.statusCode !== 200) {
          res.resume();
          resolve(res.statusCode === 404 ? 404 : null);
          return;
        }
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          try {
            resolve(JSON.parse(Buffer.concat(chunks).toString("utf8")));
          } catch (e) {
            resolve(null);
          }
        });
      }
    );
    req.on("timeout", () => req.destroy());
    req.on("error", () => resolve(null));
  });
}

async function fetchSnapshot() {
  let data = await getJson(path);
  if (data === 404 && path === "/api/sessions") {
    path = "/api/snapshot";
    data = await getJson(path);
  }
  return data && data !== 404 ? data : null;
}

const RANK = { waiting: 0, working: 1, background: 1, idle: 2 };

// Waiting sessions first (the one waiting longest first), then working, then done (most recent first).
function orderSessions(list) {
  return list
    .filter((s) => s && !s.archived)
    .slice()
    .sort((a, b) => {
      const ra = RANK[a.state] ?? 3;
      const rb = RANK[b.state] ?? 3;
      if (ra !== rb) return ra - rb;
      if (a.state === "waiting") return (a.waiting_since || 0) - (b.waiting_since || 0);
      return (b.last_activity || 0) - (a.last_activity || 0);
    });
}

// --------------------------------------------------------------- key images

function esc(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

// Words onto at most `rows` lines of `width` characters; the last line ends in … when cut.
function wrap(text, width, rows) {
  const words = String(text || "").trim().split(/\s+/).filter(Boolean);
  const lines = [];
  let line = "";
  let cut = false;
  for (const word of words) {
    const w = word.length > width ? word.slice(0, width - 1) + "…" : word;
    const next = line ? `${line} ${w}` : w;
    if (next.length <= width) {
      line = next;
      continue;
    }
    lines.push(line);
    line = w;
    if (lines.length === rows) {
      cut = true;
      line = "";
      break;
    }
  }
  if (line) lines.push(line);
  if (cut) {
    const last = lines[rows - 1].replace(/…$/, "");
    lines[rows - 1] = (last.length >= width ? last.slice(0, width - 1) : last) + "…";
  }
  return lines;
}

function keyImage(style, lines, big) {
  const c = COLORS[style] || COLORS.empty;
  let body = "";
  if (big !== undefined) {
    body += `<text x="72" y="84" font-size="64" font-weight="700" text-anchor="middle" fill="${c.fg}">${esc(big)}</text>`;
  } else {
    const size = 22;
    const top = 62 - ((lines.length - 1) * (size + 4)) / 2;
    lines.forEach((l, i) => {
      body += `<text x="72" y="${top + i * (size + 4)}" font-size="${size}" font-weight="600" text-anchor="middle" fill="${c.fg}">${esc(l)}</text>`;
    });
  }
  const label = big !== undefined ? "WAITING" : c.label;
  if (label) {
    body += `<text x="72" y="128" font-size="15" font-weight="700" letter-spacing="1" text-anchor="middle" fill="${c.fg}" opacity="0.8">${label}</text>`;
  }
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="144" height="144" viewBox="0 0 144 144">` +
    `<rect width="144" height="144" fill="${c.bg}"/>` +
    `<g font-family="Helvetica, Arial, sans-serif">${body}</g></svg>`;
  return "data:image/svg+xml;charset=utf8," + encodeURIComponent(svg);
}

// --------------------------------------------------------------- opening things

const SAFE_ID = /^[A-Za-z0-9_-]{1,100}$/;

function openUrl(url) {
  if (DRY_RUN) {
    console.log("OPEN " + url);
    return;
  }
  if (process.platform === "win32") {
    // Windows' own link opener: no cmd window, and the URL is never read by a shell.
    execFile("rundll32.exe", ["url.dll,FileProtocolHandler", url], { windowsHide: true }, () => {});
  } else if (process.platform === "darwin") {
    execFile("open", [url], () => {});
  } else {
    execFile("xdg-open", [url], () => {});
  }
}

function sessionUrl(s) {
  if (s.source === "desktop" && SAFE_ID.test(s.id)) {
    // The link the Claude app itself gives out for a session: it opens that session directly.
    return `claude://claude.ai/epitaxy/${encodeURIComponent(s.id)}`;
  }
  // Sessions run with `claude` in a terminal cannot be opened by a link: show them on the hub page.
  return `http://127.0.0.1:${HUB_PORT}/`;
}

// --------------------------------------------------------------- plugin

function main() {
  const args = readArgs(process.argv.slice(2));
  const port = Number(args.port);
  if (!port || !args.pluginUUID || !args.registerEvent) {
    console.error("Started without Stream Deck arguments.");
    process.exit(1);
  }

  // context -> { action, device, row, column }
  const keys = new Map();
  let send = null;
  let snapshot = null; // last good snapshot, or null when the hub is off
  let timer = null;
  let busy = false;
  const lastImage = new Map();

  function out(obj) {
    if (send) send(JSON.stringify(obj));
  }

  function setImage(context, image) {
    if (lastImage.get(context) === image) return;
    lastImage.set(context, image);
    out({ event: "setImage", context, payload: { image, target: 0 } });
    out({ event: "setTitle", context, payload: { title: "", target: 0 } });
  }

  // Session keys on each device, in reading order (row by row), get slot 0, 1, 2…
  function slots() {
    const byDevice = new Map();
    for (const [context, k] of keys) {
      if (k.action !== ACTION_SESSION) continue;
      if (!byDevice.has(k.device)) byDevice.set(k.device, []);
      byDevice.get(k.device).push({ context, ...k });
    }
    const slot = new Map();
    for (const list of byDevice.values()) {
      list.sort((a, b) => a.row - b.row || a.column - b.column);
      list.forEach((k, i) => slot.set(k.context, i));
    }
    return slot;
  }

  function ordered() {
    return snapshot ? orderSessions(snapshot.sessions || []) : [];
  }

  function render() {
    const slot = slots();
    const list = ordered();
    for (const [context, k] of keys) {
      if (k.action === ACTION_WAITING) {
        if (!snapshot) setImage(context, keyImage("off", ["Session", "Hub off"]));
        else {
          const n = list.filter((s) => s.state === "waiting").length;
          setImage(context, keyImage(n ? "waiting" : "empty", [], String(n)));
        }
        continue;
      }
      if (!snapshot) {
        setImage(context, keyImage("off", ["Session", "Hub off"]));
        continue;
      }
      const s = list[slot.get(context)];
      if (!s) setImage(context, keyImage("empty", ["—"]));
      else setImage(context, keyImage(s.state, wrap(s.title || "Untitled", 10, 3)));
    }
  }

  async function poll() {
    if (busy) return;
    busy = true;
    try {
      snapshot = await fetchSnapshot();
    } finally {
      busy = false;
    }
    render();
  }

  function startPolling() {
    if (timer) return;
    poll();
    timer = setInterval(poll, POLL_MS);
  }

  function stopPolling() {
    if (timer && keys.size === 0) {
      clearInterval(timer);
      timer = null;
    }
  }

  function press(context) {
    const k = keys.get(context);
    if (!k) return;
    if (!snapshot) {
      out({ event: "showAlert", context });
      return;
    }
    if (k.action === ACTION_WAITING) {
      openUrl("claude://code/needs-input");
      return;
    }
    const s = ordered()[slots().get(context)];
    if (!s) {
      out({ event: "showAlert", context });
      return;
    }
    openUrl(sessionUrl(s));
  }

  function onMessage(text) {
    let msg;
    try {
      msg = JSON.parse(text);
    } catch (e) {
      return;
    }
    const { event, action, context, device, payload } = msg;
    if (event === "willAppear") {
      const where = (payload && payload.coordinates) || { row: 0, column: 0 };
      keys.set(context, { action, device, row: where.row, column: where.column });
      lastImage.delete(context);
      startPolling();
      render();
    } else if (event === "willDisappear") {
      keys.delete(context);
      lastImage.delete(context);
      stopPolling();
      render();
    } else if (event === "keyDown") {
      press(context);
    }
  }

  connect(
    port,
    (sender) => {
      send = sender;
      out({ event: args.registerEvent, uuid: args.pluginUUID });
    },
    onMessage,
    () => process.exit(0)
  );
}

if (require.main === module) main();

module.exports = { orderSessions, wrap, keyImage, sessionUrl };
