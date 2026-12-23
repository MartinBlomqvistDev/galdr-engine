// Plays the browser client in Node against a server: node page.mjs SCRIPT ORIGIN
// There is no browser here, only as much of one as the client asks for. What the page looks
// like, its microphone and its real sound are not tried.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const [, , script, origin] = process.argv;
const STATIC = new URL("../static/", import.meta.url);
const HTML = readFileSync(new URL("index.html", STATIC), "utf8");
const CLIENT = readFileSync(new URL("client.js", STATIC), "utf8");

class Element {
  constructor(tag, attributes = {}) {
    Object.assign(this, { tag, children: [], hidden: "hidden" in attributes, disabled: false,
                          value: "", checked: false, attributes, dataset: {}, id: attributes.id });
    if ("data-text" in attributes) this.dataset.text = attributes["data-text"];
  }
  get textContent() { return this.children.map((one) => one.textContent ?? one).join(""); }
  set textContent(text) { this.children = [text]; }
  get childElementCount() { return this.children.length; }
  append(...more) { this.children.push(...more); }
  replaceChildren(...all) { this.children = all; }
  setAttribute(name, value) { this.attributes[name] = value; }
  focus() {}
  * all() { for (const one of this.children) if (one instanceof Element) { yield one; yield* one.all(); } }
  querySelectorAll(selectors) {
    return selectors.split(", ").flatMap((selector) => {
      const [inside, wanted] = selector.includes(" ") ? selector.split(" ") : ["", selector];
      const from = inside ? [...this.all()].find((one) => one.id === inside.slice(1)) : this;
      return [...from.all()].filter((one) => wanted === "[data-text]" ? one.dataset.text : one.tag === wanted);
    });
  }
}

function parsed(html) {
  const root = new Element("document");
  const open = [root];
  for (const [, end, tag, inside] of html.matchAll(/<(\/?)(\w+)((?:\s[^>]*)?)>/g)) {
    if (end) { open.pop(); continue; }
    const attributes = Object.fromEntries([...inside.matchAll(/([\w-]+)(?:="([^"]*)")?/g)]
      .map(([, name, value]) => [name, value ?? ""]));
    const element = new Element(tag, attributes);
    open.at(-1).append(element);
    if (!["meta", "link", "input"].includes(tag)) open.push(element);
  }
  return root;
}

async function until(what, met) {
  for (const started = Date.now(); Date.now() - started < 10000;) {
    if (met()) return;
    await new Promise((done) => setTimeout(done, 5));
  }
  assert.fail(`never: ${what}`);
}

const pages = [];

// One screen with the page open.
class Page {
  constructor(hash = "") {
    const page = this;
    pages.push(this);
    this.sent = [];
    this.played = 0;
    const document = parsed(HTML);
    const kept = new Map();
    this.$ = (id) => [...document.all()].find((one) => one.id === id);
    const location = { origin, hash, pathname: "/", hostname: new URL(origin).hostname,
                       get href() { return `${origin}/${this.hash}`; } };
    this.location = location;
    Object.assign(document, {
      documentElement: {}, body: {}, activeElement: null, getElementById: this.$,
      createElement: (tag) => new Element(tag),
    });
    const audio = {
      AudioContext: class { resume() {} async decodeAudioData(data) { return data; } },
      AudioBufferSourceNode: class {
        connect() {}
        stop() {}
        start() { page.played += 1; setTimeout(() => this.onended?.(), 1); }
      },
    };
    this.window = {
      ...audio, document, location, atob, btoa, clearTimeout, navigator: {}, console,
      setTimeout: (work, wait) => setTimeout(work, wait / 40),
      sessionStorage: { getItem: (key) => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value) },
      history: { replaceState: (state, title, to) => { location.hash = to.startsWith("#") ? to : ""; } },
      fetch: (path, options) => fetch(origin + path, options),
      Option: class extends Element {
        constructor(text, value) { super("option"); this.textContent = text; this.value = value; }
      },
      WebSocket: class extends WebSocket {
        constructor(address) { super(address); page.socket = this; }
        send(message) { page.sent.push(JSON.parse(message)); super.send(message); }
      },
    };
    this.window.window = this.window;
    vm.runInContext(CLIENT, vm.createContext(this.window), { filename: "client.js" });
  }

  shows = (id) => !this.$(id).hidden;
  lines = () => this.$("story").children.map((one) => one.textContent);
  count = (text) => this.lines().filter((one) => one.includes(text)).length;
  ready = () => until("the page takes a line", () => this.shows("controls") && !this.$("roll").disabled);
  submit = (form) => this.$(form).onsubmit({ preventDefault() {} });

  press(place, label) {
    const button = this.$(place).querySelectorAll("button").find((one) => one.textContent === label);
    assert(button, `no button ${label} among ${this.$(place).textContent}`);
    assert(!button.disabled);
    button.onclick();
  }
  say(line, seat = "") {
    this.$("line").value = line;
    this.$("seat").value = seat;
    this.submit("line-form");
    assert.equal(this.$("line").value, "", "the line was not sent");
  }
  async begin(group) {
    await until("the first page", () => this.shows("begin-form"));
    this.$("group").value = group;
    this.submit("begin-form");
  }
}

const SCRIPTS = {
  async evening() {
    const one = new Page();
    await one.begin("fredag");
    await until("the first lines", () => one.lines().length > 1);
    await one.ready();
    assert.equal(one.sent.filter((message) => message.type === "enter_node").length, 1);
    assert.equal(one.lines()[0], "Kajen vid Vega 9");

    // A button from a shared screen: the page asks who pressed it, and then it is done.
    one.press("actions", "Gå till luckan");
    await until("the question", () => one.shows("ask"));
    assert(!one.shows("choices"));
    assert.equal(one.$("asked").textContent, "Gå till luckan");
    one.press("ask-names", "Lina");
    await until("the next scene", () => one.count("Den frusna luckan") === 1);
    assert(!one.shows("ask"));
    assert.deepEqual(one.sent.at(-1), {
      type: "text", text: "Gå till luckan", action_id: "ga_till_luckan", seat: "Lina" });

    // Another screen comes by the link and says something, and both show it.
    const two = new Page(one.location.hash);
    await until("the table on the other screen", () => two.lines().length > 0);
    await two.ready();
    assert.equal(two.lines()[0], "Den frusna luckan");
    two.say("Är du rädd?", "Ana");
    for (const page of [one, two]) await until("the line", () => page.count("Ana: Är du rädd?") === 1);

    // A screen that loses its connection gets all that was said, once and in order.
    await two.ready();
    two.socket.close();
    await one.ready();
    for (const line of ["Vad ser vi?", "Vad hör vi?"]) {
      one.say(line, "Kestrel");
      await until(line, () => one.count(line) === 1);
      await one.ready();
    }
    await until("what it missed", () => two.count("Vad hör vi?") === 1);
    await two.ready();
    assert(!two.shows("trouble"));
    assert.deepEqual(two.lines().slice(-4), one.lines().slice(-4));
    assert.equal(two.count("Vad ser vi?"), 1);
    assert(![...one.sent, ...two.sent].some((message) => message.type === "speech"));
    assert.equal(two.sent.filter((message) => message.type === "enter_node").length, 0);

    // What a screen has shown already it does not show again.
    one.socket.send(JSON.stringify({ type: "enter_node" }));
    one.say("Vad gör vi nu?", "Kestrel");
    await until("the last line", () => one.count("Vad gör vi nu?") === 1);
    await one.ready();
    assert.equal(one.count("Vad hör vi?"), 1);

    one.say("avsluta");
    for (const page of [one, two]) await until("the end", () => page.shows("over"));
    assert.equal(one.location.hash, "");
  },

  async aloud() {
    const page = new Page();
    await page.begin("fredag");
    await until("the first lines", () => page.lines().length > 1);
    await page.ready();
    assert(page.shows("aloud-label"));
    page.$("aloud").checked = true;
    page.$("aloud").onchange();
    page.say("Vad hände här egentligen?", "Lina");
    await until("the reply", () => page.count("Vad hände här egentligen?") === 1);
    const spoken = page.$("story").children.filter((one) => one.className === "said").length;
    await until("a line is read", () => page.played > 0);
    const asked = page.sent.filter((message) => message.type === "speech").length;
    assert(asked > 0 && asked < spoken, "only what is said from now on is read aloud");
  },

  async away() {
    const page = new Page();
    await until("the first page", () => page.shows("begin-form") && page.shows("away-part"));
    const boxes = page.$("away").querySelectorAll("input");
    assert.deepEqual(boxes.map((one) => one.name), ["Ada", "Bo", "Cia"]);
    for (const box of boxes) box.checked = true;
    await page.begin("fredag");
    await until("too few", () => page.shows("trouble") && page.shows("begin-form"));
    boxes[0].checked = boxes[2].checked = false;
    await page.begin("fredag");
    await until("the first lines", () => page.lines().length > 1);
    assert.equal(page.count("Bo är med i kväll utan spelare."), 1);
    await page.ready();
    page.press("actions", "Gå till anfall");
    await until("the question", () => page.shows("ask"));
    assert.deepEqual(page.$("ask-names").children.map((one) => one.textContent), ["Ada", "Cia"]);
  },

  async token() {
    const page = new Page();
    await page.begin("fredag");
    await until("the token is asked for", () => page.shows("token-form"));
    for (const [token, taken] of [["wrong", false], [process.env.TOKEN, true]]) {
      page.$("token").value = token;
      page.submit("token-form");
      if (!taken) await until("it is wrong", () => page.shows("trouble") && page.shows("token-form"));
    }
    await until("the first lines", () => page.lines().length > 1);
    assert.deepEqual(page.sent[0], { type: "auth", token: process.env.TOKEN });
  },

  async keys() {
    const page = new Page();
    await until("the first page", () => page.shows("begin-form") && page.shows("keys-part"));
    const fields = page.$("keys").querySelectorAll("input");
    const given = JSON.parse(process.env.KEYS);
    assert.deepEqual(fields.map((one) => one.name).sort(), Object.keys(given).sort());
    for (const field of fields) field.value = given[field.name];
    await page.begin("fredag");
    await until("the first lines", () => page.lines().length > 1);
    assert(fields.every((one) => one.value === ""), "the keys are still on the page");
  },
};

await SCRIPTS[script]();
for (const page of pages) page.$("again").onclick();  // it lets go of the table, and Node can end
