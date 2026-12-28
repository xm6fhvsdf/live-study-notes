#!/usr/bin/env node
/**
 * Real-browser UI check + screenshots over the Chrome DevTools Protocol.
 *
 * Uses the already installed Microsoft Edge (headless) and Node's built-in
 * WebSocket. No Playwright/Selenium download is needed.
 *
 *   node scripts/capture_ui.mjs --base http://127.0.0.1:8765
 *
 * Run this unconfined on Windows when DSH's sandbox blocks Edge's own sandbox.
 * It clicks the demo button, waits for live captions/notes, waits for the
 * final document, downloads nothing, and writes PNGs under artifacts/screenshots.
 */
import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");
const { values } = parseArgs({
  options: {
    base: { type: "string", default: process.env.STUDY_APP_URL || "http://127.0.0.1:8765" },
    out: { type: "string", default: path.join(ROOT, "artifacts", "screenshots") },
    edge: {
      type: "string",
      default: "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
    },
    width: { type: "string", default: "1440" },
    height: { type: "string", default: "1100" },
    "layout-only": { type: "boolean", default: false },
  },
});

const base = values.base.replace(/\/$/, "");
const outDir = path.resolve(values.out);
const WIDTH = Number(values.width);
const HEIGHT = Number(values.height);
const profile = path.join(ROOT, ".tmp", `edge-cdp-${Date.now()}`);
fs.mkdirSync(outDir, { recursive: true });
fs.mkdirSync(profile, { recursive: true });

let edge = null;
let cdp = null;
const summary = { base, screenshots: [], checks: {}, errors: [] };

class CDP {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.seq = 0;
    this.pending = new Map();
    this.openPromise = new Promise((resolve, reject) => {
      this.ws.addEventListener("open", () => resolve(), { once: true });
      this.ws.addEventListener("error", () => reject(new Error("CDP WebSocket error")), { once: true });
    });
    this.ws.addEventListener("message", (event) => {
      let msg;
      try { msg = JSON.parse(String(event.data)); } catch { return; }
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject, timer } = this.pending.get(msg.id);
        clearTimeout(timer);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`${msg.error.message || "CDP error"}`));
        else resolve(msg.result);
      }
    });
    this.ws.addEventListener("close", () => {
      for (const { reject, timer } of this.pending.values()) {
        clearTimeout(timer);
        reject(new Error("CDP socket closed"));
      }
      this.pending.clear();
    });
  }

  async open() {
    await this.openPromise;
    return this;
  }

  send(method, params = {}, timeoutMs = 40000) {
    return new Promise((resolve, reject) => {
      const id = ++this.seq;
      const timer = setTimeout(() => {
        if (this.pending.has(id)) {
          this.pending.delete(id);
          reject(new Error(`CDP timeout: ${method}`));
        }
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  close() {
    try { this.ws.close(); } catch { /* ignore */ }
  }
}

async function evaluate(expression) {
  const result = await cdp.send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
    userGesture: true,
  });
  if (result.exceptionDetails) {
    const text = result.exceptionDetails.exception?.description || result.exceptionDetails.text || "evaluation failed";
    throw new Error(`page evaluate failed: ${text}`);
  }
  return result.result?.value;
}

async function waitFor(expression, label, timeoutMs = 180000, intervalMs = 400) {
  const start = Date.now();
  let lastLog = 0;
  while (Date.now() - start < timeoutMs) {
    let value = false;
    try { value = await evaluate(expression); } catch { value = false; }
    if (value) {
      console.log(`  ✓ ${label} (${((Date.now() - start) / 1000).toFixed(1)}s)`);
      return value;
    }
    const now = Date.now();
    if (now - lastLog >= 8000) {
      lastLog = now;
      try {
        const status = await evaluate(`({
          status: (document.getElementById('statusPill') || {}).textContent || '',
          timer: (document.getElementById('timer') || {}).textContent || '',
          lines: document.querySelectorAll('#transcriptList .transcript-line').length,
          sections: document.querySelectorAll('#sectionsList .note-section').length
        })`);
        console.log(`    … waiting for ${label}: ${JSON.stringify(status)}`);
      } catch { /* page may be navigating */ }
    }
    await sleep(intervalMs);
  }
  throw new Error(`Timed out waiting for: ${label}`);
}

async function screenshot(name) {
  await evaluate(`document.fonts && document.fonts.ready ? document.fonts.ready.then(() => true) : true`);
  const result = await cdp.send("Page.captureScreenshot", {
    format: "png",
    fromSurface: true,
    captureBeyondViewport: false,
  });
  const file = path.join(outDir, name);
  fs.writeFileSync(file, Buffer.from(result.data, "base64"));
  summary.screenshots.push(file);
  console.log(`  saved ${path.relative(ROOT, file)}`);
}

async function setViewport(width, height) {
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width,
    height,
    deviceScaleFactor: 1,
    mobile: false,
  });
  await sleep(250);
}

async function collectLayoutMetrics(view) {
  const selectors =
    view === "home"
      ? [".topbar", ".hero-copy", ".setup-card", ".home-rail", ".specimen", ".engine-card", ".history-section"]
      : [".topbar", ".session-bar", ".workspace", "#transcriptPanel", ".notes-panel", ".summary-card", "#exportActions", ".panel-head"];
  return evaluate(`(() => {
    const vw = window.innerWidth, vh = window.innerHeight;
    const rect = (el) => {
      const r = el.getBoundingClientRect();
      return { left: Math.round(r.left), top: Math.round(r.top), right: Math.round(r.right),
               bottom: Math.round(r.bottom), width: Math.round(r.width), height: Math.round(r.height) };
    };
    const out = {
      viewport: { width: vw, height: vh },
      document: {
        scrollWidth: document.documentElement.scrollWidth,
        scrollHeight: document.documentElement.scrollHeight,
        horizontalOverflow: document.documentElement.scrollWidth - vw
      },
      elements: {},
      outOfViewportHorizontally: []
    };
    for (const sel of ${JSON.stringify(selectors)}) {
      const el = document.querySelector(sel);
      if (!el || el.offsetParent === null) continue;
      const r = rect(el);
      out.elements[sel] = r;
      if (r.left < -1 || r.right > vw + 1) out.outOfViewportHorizontally.push(sel);
    }
    const at = (sel) => out.elements[sel] || null;
    if (${view === "home"}) {
      out.startButton = rect(document.getElementById('startBtn'));
      out.startButtonFullyAboveFold = out.startButton.bottom <= vh;
      out.deviceSelect = rect(document.getElementById('deviceSelect'));
      out.fonts = {
        hero: getComputedStyle(document.querySelector('.hero-copy h1')).fontFamily,
        body: getComputedStyle(document.body).fontFamily
      };
    } else {
      out.workspaceWithinViewport = at('.workspace') ? at('.workspace').bottom <= vh + 1 : null;
      out.exportButtonsVisible = !document.getElementById('exportActions').hidden;
      out.documentScrolls = document.documentElement.scrollHeight > vh + 1;
      out.notesScroll = {
        clientHeight: document.getElementById('notesScroll').clientHeight,
        scrollHeight: document.getElementById('notesScroll').scrollHeight
      };
      out.transcriptScroll = {
        clientHeight: document.getElementById('transcriptScroll').clientHeight,
        scrollHeight: document.getElementById('transcriptScroll').scrollHeight
      };
    }
    return out;
  })()`);
}

async function waitForDevTools() {
  const activePort = path.join(profile, "DevToolsActivePort");
  for (let i = 0; i < 100; i += 1) {
    if (fs.existsSync(activePort)) {
      const lines = fs.readFileSync(activePort, "utf8").trim().split(/\r?\n/);
      if (lines[0]) return Number(lines[0]);
    }
    await sleep(200);
  }
  throw new Error("Edge did not write DevToolsActivePort");
}

async function waitForPageTarget(port) {
  for (let i = 0; i < 60; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/list`);
      if (res.ok) {
        const list = await res.json();
        const page = list.find((x) => x.type === "page" && x.webSocketDebuggerUrl);
        if (page) return page;
      }
    } catch { /* wait */ }
    await sleep(250);
  }
  throw new Error("No page target from Edge DevTools");
}

async function cleanup() {
  try {
    if (cdp) {
      try { await cdp.send("Browser.close", {}, 1500); } catch { /* already closed */ }
      cdp.close();
    }
  } catch { /* ignore */ }
  if (edge && edge.pid) {
    await sleep(700);
    try {
      spawnSync("taskkill", ["/PID", String(edge.pid), "/T", "/F"], { stdio: "ignore" });
    } catch { /* ignore */ }
  }
  await sleep(250);
  try { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 3, retryDelay: 200 }); } catch { /* ignore */ }
}

async function main() {
  const args = [
    "--headless=new",
    "--no-sandbox",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--hide-scrollbars",
    "--remote-debugging-port=0",
    `--user-data-dir=${profile}`,
    `--window-size=${WIDTH},${HEIGHT}`,
    "about:blank",
  ];
  edge = spawn(values.edge, args, {
    cwd: ROOT,
    stdio: ["ignore", "ignore", "ignore"],
    windowsHide: true,
  });
  const port = await waitForDevTools();
  const page = await waitForPageTarget(port);
  cdp = await new CDP(page.webSocketDebuggerUrl).open();
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await setViewport(WIDTH, HEIGHT);

  console.log("→ opening", base);
  await cdp.send("Page.navigate", { url: `${base}/` });
  await waitFor(
    `document.getElementById('loadingScreen') && document.getElementById('loadingScreen').hidden === true`,
    "app loaded and loading screen dismissed",
    30000,
  );
  const homeState = await evaluate(`({
    title: document.title,
    homeVisible: !document.getElementById('homeView').hidden,
    asr: document.getElementById('asrState').textContent,
    llm: document.getElementById('llmState').textContent,
    devices: Array.from(document.getElementById('deviceSelect').options).map(o => o.textContent),
    demoVisible: !document.getElementById('demoBtn').hidden,
    startDisabled: document.getElementById('startBtn').disabled,
    historyCount: document.querySelectorAll('#historyList .history-item').length
  })`);
  summary.checks.home = homeState;
  console.log("  home:", JSON.stringify(homeState));

  // Models can still be loading when the page first opens; the page polls meta.
  await waitFor(
    `document.getElementById('asrState').textContent === '就绪'
      && document.getElementById('llmState').textContent === '就绪'
      && !document.getElementById('demoBtn').hidden
      && document.getElementById('resumeBanner').hidden === true
      && document.getElementById('startBtn').disabled === false`,
    "ASR + LLM ready and home usable",
    180000,
  );

  if (values["layout-only"]) {
    const homeLayout = await collectLayoutMetrics("home");
    summary.checks.layoutHome = homeLayout;
    console.log("  layout home:", JSON.stringify(homeLayout));
    const hasHistory = await evaluate(`document.querySelector('#historyList .history-item') !== null`);
    if (hasHistory) {
      await evaluate(`document.querySelector('#historyList .history-item').click(); true`);
      await waitFor(
        `!document.getElementById('liveView').hidden
          && document.getElementById('statusPill').textContent === '已定稿'`,
        "completed session opened from history for layout check",
        20000,
      );
      await setViewport(WIDTH, 1000);
      await sleep(350);
      const finalLayout = await collectLayoutMetrics("final");
      summary.checks.layoutFinal = finalLayout;
      console.log("  layout final:", JSON.stringify(finalLayout));
    }
    fs.writeFileSync(
      path.join(ROOT, "artifacts", "ui-layout.json"),
      JSON.stringify(summary.checks, null, 2),
      "utf8",
    );
    console.log("Layout-only check finished.");
    return;
  }

  // Exercise the two source tabs without starting a loopback recording.
  await evaluate(`document.querySelector('.source-tab[data-source="file"]').click(); true`);
  const fileTab = await evaluate(`({
    fileShown: !document.getElementById('fileFields').hidden,
    loopbackHidden: document.getElementById('loopbackFields').hidden
  })`);
  summary.checks.fileTab = fileTab;
  if (!fileTab.fileShown || !fileTab.loopbackHidden) throw new Error("File source tab did not switch panels");
  await evaluate(`document.querySelector('.source-tab[data-source="loopback"]').click(); true`);

  await sleep(350);
  await screenshot("home.png");

  console.log("→ clicking the demo button in the page (95 s, 1x)");
  await evaluate(`document.getElementById('demoBtn').click(); true`);
  await waitFor(
    `!document.getElementById('liveView').hidden
      && ['正在聆听', '等待声音'].includes(document.getElementById('statusPill').textContent)`,
    "demo session entered live view",
    30000,
  );
  const liveStart = await evaluate(`({
    title: document.getElementById('sessionTitle').textContent,
    subtitle: document.getElementById('sessionSub').textContent,
    status: document.getElementById('statusPill').textContent
  })`);
  summary.checks.liveStart = liveStart;
  console.log("  live start:", JSON.stringify(liveStart));

  await waitFor(
    `document.querySelectorAll('#transcriptList .transcript-line').length >= 4
      && document.querySelectorAll('#sectionsList .note-section').length >= 1`,
    "first live captions and first note section are visible",
    140000,
  );
  await setViewport(WIDTH, 1000);
  await evaluate(`(() => {
    document.getElementById('transcriptScroll').scrollTop = 0;
    document.getElementById('notesScroll').scrollTop = 0;
    return true;
  })()`);
  await sleep(500);
  await screenshot("live.png");
  const liveMid = await evaluate(`({
    status: document.getElementById('statusPill').textContent,
    timer: document.getElementById('timer').textContent,
    lines: document.querySelectorAll('#transcriptList .transcript-line').length,
    sections: document.querySelectorAll('#sectionsList .note-section').length,
    notes: document.getElementById('summaryText').textContent,
    noteStatus: document.getElementById('noteStatus').textContent
  })`);
  summary.checks.liveMid = liveMid;
  console.log("  live mid:", JSON.stringify(liveMid));

  await waitFor(
    `document.getElementById('statusPill').textContent === '已定稿'
      && document.getElementById('exportActions').hidden === false`,
    "final study doc and export buttons",
    200000,
    500,
  );
  await sleep(600);
  await setViewport(WIDTH, 1000);
  await evaluate(`(() => {
    document.getElementById('transcriptScroll').scrollTop = 0;
    document.getElementById('notesScroll').scrollTop = 0;
    return true;
  })()`);
  await sleep(300);
  await screenshot("final.png");
  const finalState = await evaluate(`({
    title: document.getElementById('sessionTitle').textContent,
    timer: document.getElementById('timer').textContent,
    status: document.getElementById('statusPill').textContent,
    segments: document.querySelectorAll('#transcriptList .transcript-line').length,
    sections: document.querySelectorAll('#sectionsList .note-section').length,
    headings: Array.from(document.querySelectorAll('#sectionsList .note-section h3')).map(e => e.textContent),
    sectionTimes: Array.from(document.querySelectorAll('#sectionsList .sec-time')).map(e => e.textContent),
    terms: document.querySelectorAll('#termsList .term-row').length,
    quiz: document.querySelectorAll('#quizList .quiz-item').length,
    summary: document.getElementById('summaryText').textContent,
    exportVisible: !document.getElementById('exportActions').hidden
  })`);
  summary.checks.final = finalState;
  console.log("  final:", JSON.stringify(finalState));

  // Go back to the library through the page button and confirm the card exists.
  await evaluate(`document.getElementById('homeNavBtn').click(); true`);
  await waitFor(
    `!document.getElementById('homeView').hidden
      && document.getElementById('resumeBanner').hidden === true
      && document.getElementById('startBtn').disabled === false
      && document.querySelectorAll('#historyList .history-item').length >= 1`,
    "returned to library with completed session listed",
    20000,
  );
  await setViewport(WIDTH, HEIGHT);
  await sleep(500);
  await screenshot("home-after.png");
  summary.checks.after = await evaluate(`({
    historyCount: document.querySelectorAll('#historyList .history-item').length,
    firstTitle: (document.querySelector('#historyList .history-item strong') || {}).textContent || '',
    resumeHidden: document.getElementById('resumeBanner').hidden,
    startDisabled: document.getElementById('startBtn').disabled
  })`);
  console.log("  after:", JSON.stringify(summary.checks.after));

  fs.writeFileSync(
    path.join(ROOT, "artifacts", "ui-test-result.json"),
    JSON.stringify(summary, null, 2),
    "utf8",
  );
  console.log("UI check passed. Screenshots:", summary.screenshots.map((p) => path.relative(ROOT, p)).join(", "));
}

try {
  await main();
} catch (error) {
  summary.errors.push(String(error && error.stack ? error.stack : error));
  console.error("UI check failed:", error);
  try { await screenshot("error.png"); } catch { /* no page */ }
  try {
    fs.writeFileSync(
      path.join(ROOT, "artifacts", "ui-test-result.json"),
      JSON.stringify(summary, null, 2),
      "utf8",
    );
  } catch { /* ignore */ }
  process.exitCode = 1;
} finally {
  await cleanup();
}
