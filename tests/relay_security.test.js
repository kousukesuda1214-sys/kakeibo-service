// 中継役（gas/relay/Code.gs）の再発防止テスト。Googleの機能はにせもので、外部には接続しない。
// 実行：node --test tests/relay_security.test.js
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const crypto = require("node:crypto");

const FRIEND = "U" + "a".repeat(32);

function load() {
  const store = {};
  const fetched = [];
  const ctx = {
    console: { log() {}, error() {} },
    PropertiesService: { getScriptProperties: () => ({
      getProperty: (k) => (k in store ? store[k] : null),
      setProperty: (k, v) => { store[k] = v; },
      deleteProperty: (k) => { delete store[k]; },
      getProperties: () => ({ ...store }),
    }) },
    Utilities: { getUuid: () => crypto.randomUUID() },
    UrlFetchApp: { fetch: (url) => {
      fetched.push(url);
      return { getResponseCode: () => (url.endsWith("/profile/" + FRIEND) || url.includes("/message/") ? 200 : 404), getContentText: () => "{}" };
    } },
    ContentService: { MimeType: {}, createTextOutput: (text) => ({ kind: "text", text, setMimeType() { return this; } }) },
    HtmlService: { createHtmlOutput: (text) => ({ kind: "html", text }) },
  };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../gas/relay/Code.gs"), "utf8"), ctx);
  const states = () => Object.keys(store).filter((k) => k.startsWith("state:"));
  const send = (userId) => ctx.handleLineEvent_({ type: "message", replyToken: "r", source: { userId }, message: { type: "text", text: "こんにちは" } });
  return { ctx, store, states, send, fetched };
}

test("the web page is plain text, so visitors get no google.script.run", () => {
  assert.strictEqual(load().ctx.doGet().kind, "text");
});

test("a malformed userId stores nothing and calls nothing", () => {
  const r = load();
  r.send("x".repeat(9000));
  assert.strictEqual(r.states().length, 0);
  assert.strictEqual(r.fetched.length, 0);
});

test("a well-formed userId that is not a friend stores nothing", () => {
  const r = load();
  r.send("U" + "b".repeat(32));
  assert.strictEqual(r.states().length, 0);
});

test("a friend gets a link, and old links are capped at three", () => {
  const r = load();
  r.send(FRIEND);
  assert.strictEqual(r.states().length, 1);
  for (let i = 0; i < 10; i++) r.send(FRIEND);
  assert.strictEqual(r.states().length, 3);
});

test("the newest link survives the cap", () => {
  const r = load();
  const links = [];
  for (let i = 0; i < 6; i++) links.push(r.ctx.newConnectLink_(FRIEND));
  assert.ok(r.store["state:" + links[5].split("?s=")[1]]);
});
