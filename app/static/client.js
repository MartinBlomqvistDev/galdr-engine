// The browser client: it shows what the server says and sends what the players do.
// Every word on the page comes from the server, in the game's language.

const API = "/api/v1";
const HEARD_RATE = 16000;     // what the server's recognizer takes, in samples per second
const LONGEST_HOLD_S = 55;    // the server takes a minute
const SHORTEST_HOLD_S = 0.3;  // a slip of the finger
const KEY_NAMES = {
  azure_openai_api_key: "Azure OpenAI", azure_openai_endpoint: "Azure OpenAI endpoint",
  azure_speech_key: "Azure AI Speech", openai_api_key: "OpenAI",
  anthropic_api_key: "Anthropic", elevenlabs_api_key: "ElevenLabs",
};

const $ = (id) => document.getElementById(id);
const storage = { get: (key) => sessionStorage.getItem(key), set: (key, value) => sessionStorage.setItem(key, value) };

let game;                 // what the server says of the game
let session = "";         // the session at whose table this screen is
let socket;               // the connection to it
let retry;                // the next try to connect again
let last = null;          // the number of the last reply that was shown
let caughtUp = false;     // it has got what was said before it came
let scene = "";           // the scene whose title was shown last
let speaker = "";         // who said it
let asking = "";          // whose question about who said it is open: "mine", or "ours" at every screen
let ended = false;

/* ---------- the server ---------- */

async function ask(path, body) {
  const headers = {};
  if (storage.get("token")) headers.Authorization = `Bearer ${storage.get("token")}`;
  if (body) headers["Content-Type"] = "application/json";
  const answer = await fetch(API + path, { method: body ? "POST" : "GET", headers, body: body && JSON.stringify(body) });
  const said = await answer.json().catch(() => ({}));
  if (answer.ok) return said;
  throw Object.assign(new Error(`${answer.status}`), { status: answer.status, detail: said.detail });
}

function send(message) {
  if (socket?.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify(message));
  return true;
}

function connect() {
  clearTimeout(retry);
  const mine = new WebSocket(`${location.origin.replace(/^http/, "ws")}/ws/${session}`);
  socket = mine;
  caughtUp = false;
  mine.onopen = () => {
    if (socket !== mine) return;
    if (storage.get("token")) send({ type: "auth", token: storage.get("token") });
    send({ type: "state", after: last });
  };
  mine.onmessage = (event) => { if (socket === mine) receive(JSON.parse(event.data)); };
  mine.onclose = () => {
    if (socket !== mine || ended) return;
    speech.interrupted();
    microphone.drop();
    say(game.texts.lost);
    busy(true);
    retry = setTimeout(join, 2000);
  };
}

// Come to a session that has begun, here or on another screen.
async function join() {
  try {
    await ask(`/sessions/${encodeURIComponent(session)}/state`);
    show("story", "controls");
    connect();
  } catch (error) {
    if (error.status === 401) return showToken(join);
    if (error.status) return leave(game.texts.gone);
    say(game.texts.lost);
    retry = setTimeout(join, 4000);
  }
}

function catchUp(state) {
  caughtUp = true;
  say("");
  seats(state.seats);
  busy(false);
  state.replies.forEach(tell);
  speech.next();
  if (!state.begun) play({ type: "enter_node" });
}

function receive(message) {
  if (message.type === "state") {
    catchUp(message);
  } else if (message.type === "response") {
    if (!caughtUp) return;  // it is in the state that is on its way
    busy(false);
    tell(message);
  } else if (message.type === "audio") {
    speech.arrived(message.number, message.data);
  } else if (message.type === "error") {
    if ("number" in message) return speech.missing(message.number);
    busy(false);
    status(message.message || game.texts.failed);
  }
}

/* ---------- what is shown ---------- */

const PARTS = ["token-form", "begin-form", "question", "story", "controls", "over"];

function show(...parts) {
  for (const part of PARTS) $(part).hidden = !parts.includes(part);
  const playing = parts.includes("story");
  $("aloud-label").hidden = !(playing && game.speaks);
  $("more").hidden = !playing || ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
  if (!playing) $("invitation").hidden = true;
}

function say(trouble) {
  $("trouble").textContent = trouble;
  $("trouble").hidden = !trouble;
}

const status = (text) => { $("status").textContent = text; };

function busy(waits) {
  for (const button of $("controls").querySelectorAll("button")) button.disabled = waits;
  status(waits ? game.texts.wait : "");
}

function add(kind, text, speaker = "") {
  const line = document.createElement(kind === "scene" ? "h2" : "p");
  line.className = kind;
  if (speaker) {
    const name = document.createElement("span");
    name.className = "speaker";
    name.textContent = `${speaker}: `;
    line.append(name);
  }
  line.append(text);
  $("story").append(line);
}

function enter(title) {
  if (!title || title === scene) return;
  scene = title;
  add("scene", title);
}

function tell(reply) {
  if (reply.number) {  // everybody at the table got it
    if (last !== null && reply.number <= last) return offer(reply);
    last = reply.number;
  }
  const from = $("story").childElementCount;
  if (!scene) enter(reply.segments[0]?.scene || reply.scene);  // this screen is new at the table
  if (reply.heard) {
    add("player", reply.heard, reply.seat);
    speaker = "";
  }
  if (reply.check) add("check", reply.check);
  for (const one of reply.segments) {
    enter(one.scene);
    add("said", one.text, one.speaker === speaker ? "" : one.speaker);
    speaker = one.speaker;
    speech.wants(one.number);
  }
  enter(reply.scene);
  offer(reply);
  const first = $("story").children[from];
  if (first) $("story").scrollTop = first.offsetTop - $("story").offsetTop - 12;
  if (document.activeElement === document.body) $("story").focus({ preventScroll: true });
}

function offer(reply) {
  if (reply.ask.length) {
    const asked = { type: "text", text: reply.asked, action_id: reply.asked_action };
    $("asked").textContent = reply.asked;  // a recognizer can have heard something else
    buttons($("ask-names"), reply.ask, (name) => name, (name) => play({ ...asked, seat: name }));
    asking = reply.number ? "ours" : "mine";
  } else if (asking === "ours" && reply.number) {
    asking = "";  // another screen has answered, or gone on without
  }
  buttons($("actions"), reply.available_actions, (one) => one.label,
          (one) => play({ type: "text", text: one.label, action_id: one.id, seat: seat() }));
  $("ask").hidden = !asking;
  $("choices").hidden = Boolean(asking) || !reply.available_actions.length || Boolean(reply.window);
  $("roll").hidden = reply.window?.phase !== "confirm";  // a die on the table is rolled there
  $("line").placeholder = reply.window?.phase === "dice" ? game.texts.die : game.texts.say;
  $("line").setAttribute("aria-label", $("line").placeholder);
  if (reply.ended || reply.closed) {
    ended = true;
    history.replaceState(null, "", location.pathname);
    show("story", "over");
  }
}

function buttons(place, list, label, chosen) {
  place.replaceChildren(...list.map((one) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button";
    button.textContent = label(one);
    button.onclick = () => chosen(one);
    return button;
  }));
}

function seats(names) {
  const choices = [["", game.texts.shared_screen], ...names.map((name) => [name, name])];
  const chosen = $("seat").value;
  $("seat").replaceChildren(...choices.map(([value, text]) => new Option(text, value)));
  $("seat").value = names.includes(chosen) ? chosen : "";
  $("seat").hidden = !names.length;
  $("seat").setAttribute("aria-label", game.texts.seat);
}

const seat = () => $("seat").value;

function play(message) {
  if (!send(message)) return false;
  speech.stop();
  asking = "";
  $("ask").hidden = true;
  busy(true);
  return true;
}

/* ---------- beginning ---------- */

let afterToken = () => {};

function showToken(next) {
  say(storage.get("token") ? game.texts.token_wrong : "");
  afterToken = next;
  show("token-form");
  $("token").focus();
}

$("token-form").onsubmit = (event) => {
  event.preventDefault();
  storage.set("token", $("token").value.trim());
  $("token").value = "";
  say("");
  afterToken();
};

function leave(trouble = "") {
  clearTimeout(retry);
  const old = socket;
  socket = undefined;
  old?.close();
  session = "";
  scene = speaker = "";
  last = null;
  asking = "";
  ended = false;
  speech.stop();
  microphone.drop();
  forgetKeys();
  history.replaceState(null, "", location.pathname);
  $("story").replaceChildren();
  say(trouble);
  show("begin-form");
}

let answers = {};

const forgetKeys = () => { for (const field of $("keys").querySelectorAll("input")) field.value = ""; };

function opening(waits) {
  for (const button of document.querySelectorAll("#begin-form button, #question button")) button.disabled = waits;
}

async function begin() {
  const keys = {};
  for (const field of $("keys").querySelectorAll("input")) keys[field.name] = field.value.trim();
  opening(true);
  try {
    const opened = await ask("/sessions", {
      character_name: $("name").value.trim() || undefined,
      group: game.saves_groups ? $("group").value.trim() : "",
      answers, keys: game.needs_keys.length ? keys : undefined,
      away: [...$("away").querySelectorAll("input")].filter((one) => one.checked).map((one) => one.name),
    });
    say("");
    forgetKeys();
    session = opened.session_id;
    history.replaceState(null, "", `#${session}`);
    show("story", "controls");
    busy(true);
    connect();
  } catch (error) {
    opening(false);
    const { code, text } = error.detail || {};
    if (error.status === 401) return showToken(begin);
    if (text) return question(code, text);
    show("begin-form");
    if (code === "save_kept") return say("");
    say({ server_full: game.texts.full, group_name: game.texts.group_letters,
          group_playing: game.texts.group_playing, missing_key: game.texts.keys_wrong,
          too_few: game.texts.too_few }[code]
        || (error.status === 422 && game.needs_keys.length ? game.texts.keys_wrong : game.texts.failed));
    return;
  }
  opening(false);
}

$("begin-form").onsubmit = (event) => {
  event.preventDefault();
  answers = {};
  begin();
};

function question(code, text) {
  say("");
  $("question-text").textContent = text;
  show("question");
  $("question-text").focus();
  const answer = (word) => () => { answers[code] = word; begin(); };
  $("yes").onclick = answer(game.texts.yes);
  $("no").onclick = answer(game.texts.no);
}

$("again").onclick = () => leave();

$("more").onclick = () => {
  const opens = $("invitation").hidden;
  $("invitation").hidden = !opens;
  $("more").setAttribute("aria-expanded", opens);
  $("link").href = $("link").textContent = location.href;
};

/* ---------- playing ---------- */

$("line-form").onsubmit = (event) => {
  event.preventDefault();
  const text = $("line").value.trim();
  if (!text) return;
  if (play({ type: "text", text, seat: seat() })) $("line").value = "";
};
$("roll").onclick = () => play({ type: "text", text: "", seat: seat() });

/* ---------- speech out ---------- */

const speech = {
  context: null,
  waiting: [],  // the numbers of lines to be said, in order
  now: null,    // the one that is being fetched or said
  playing: null,

  wants(number) {
    if (!$("aloud").checked) return;
    this.waiting.push(number);
    this.next();
  },
  next() {
    if (this.now !== null || !this.waiting.length || !caughtUp) return;
    if (send({ type: "speech", number: this.waiting[0] })) this.now = this.waiting.shift();
  },
  missing(number) {
    if (this.now !== number) return;
    this.now = null;
    this.next();
  },
  interrupted() {  // the connection was lost: what had not begun to sound is asked for again
    caughtUp = false;
    if (this.now === null || this.playing) return;
    this.waiting.unshift(this.now);
    this.now = null;
  },
  async arrived(number, data) {
    if (this.now !== number) return;  // it was stopped while it was on its way
    const bytes = Uint8Array.from(atob(data), (one) => one.charCodeAt(0));
    const sound = await this.context.decodeAudioData(bytes.buffer).catch(() => null);
    if (this.now !== number) return;
    if (!sound) return this.missing(number);
    this.playing = new AudioBufferSourceNode(this.context, { buffer: sound });
    this.playing.connect(this.context.destination);
    this.playing.onended = () => { this.playing = null; this.missing(number); };
    this.playing.start();
  },
  stop() {
    this.waiting = [];
    this.now = null;
    if (this.playing) this.playing.onended = null;
    this.playing?.stop();
    this.playing = null;
  },
};

$("aloud").onchange = () => {
  speech.context ??= new AudioContext();
  speech.context.resume();
  if (!$("aloud").checked) speech.stop();
};

/* ---------- speech in ---------- */

const microphone = {
  press: null,  // the press of the button that is held, with a stream of its own

  async open() {
    if (this.press || $("hold").disabled) return;
    const press = { blocks: [], recording: false };
    this.press = press;
    speech.stop();
    try {
      press.stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
      press.context = new AudioContext();
      await press.context.audioWorklet.addModule("/static/recorder.js");
      if (this.press !== press) return this.close(press);  // let go before the browser had opened it
      const recorder = new AudioWorkletNode(press.context, "recorder", { numberOfOutputs: 0 });
      recorder.port.onmessage = (event) => press.blocks.push(event.data);
      new MediaStreamAudioSourceNode(press.context, { mediaStream: press.stream }).connect(recorder);
    } catch {
      this.close(press);
      if (this.press === press) this.press = null;
      status(game.texts.no_microphone);
      return;
    }
    press.recording = true;
    press.limit = setTimeout(() => this.release(), LONGEST_HOLD_S * 1000);
    this.shows(true);
  },

  // Let go of the button: the press that was held, or null.
  drop() {
    const press = this.press;
    this.press = null;
    if (!press?.recording) return null;  // open() closes one that has not begun
    clearTimeout(press.limit);
    this.close(press);
    this.shows(false);
    return press;
  },

  async release() {
    const press = this.drop();
    if (!press) return;
    const rate = press.context.sampleRate;
    const length = press.blocks.reduce((sum, block) => sum + block.length, 0);
    if (length < SHORTEST_HOLD_S * rate) return;
    busy(true);
    const data = wav(await resampled(press.blocks, length, rate));
    if (!play({ type: "audio", data, seat: seat() })) busy(false);
  },

  close(press) {
    press.stream?.getTracks().forEach((track) => track.stop());
    press.context?.close();
  },

  shows(held) {
    $("hold").setAttribute("aria-pressed", held);
    $("hold").textContent = held ? game.texts.hearing : game.texts.hold;
  },
};

async function resampled(blocks, length, rate) {
  const whole = new AudioBuffer({ length, numberOfChannels: 1, sampleRate: rate });
  let at = 0;
  for (const block of blocks) {
    whole.copyToChannel(block, 0, at);
    at += block.length;
  }
  const context = new OfflineAudioContext(1, Math.ceil(length * HEARD_RATE / rate), HEARD_RATE);
  const source = new AudioBufferSourceNode(context, { buffer: whole });
  source.connect(context.destination);
  source.start();
  return (await context.startRendering()).getChannelData(0);
}

// 16-bit mono samples as a WAV file, in base64.
function wav(samples) {
  const bytes = new Uint8Array(44 + samples.length * 2);
  const view = new DataView(bytes.buffer);
  const text = (at, word) => [...word].forEach((letter, i) => view.setUint8(at + i, letter.charCodeAt(0)));
  text(0, "RIFF"); view.setUint32(4, bytes.length - 8, true); text(8, "WAVEfmt ");
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, HEARD_RATE, true); view.setUint32(28, HEARD_RATE * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  text(36, "data"); view.setUint32(40, samples.length * 2, true);
  samples.forEach((one, i) => view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, one)) * 32767, true));
  let letters = "";
  for (let at = 0; at < bytes.length; at += 32768) letters += String.fromCharCode(...bytes.subarray(at, at + 32768));
  return btoa(letters);
}

const hold = $("hold");
hold.onpointerdown = (event) => { hold.setPointerCapture(event.pointerId); microphone.open(); };
hold.onpointerup = hold.onpointercancel = () => microphone.release();
hold.oncontextmenu = (event) => event.preventDefault();
hold.onkeydown = (event) => {
  if (event.key !== " " && event.key !== "Enter") return;
  event.preventDefault();
  if (!event.repeat) microphone.open();
};
hold.onkeyup = hold.onblur = () => microphone.release();

/* ---------- the page ---------- */

async function start() {
  game = await ask("/scenario");
  document.documentElement.lang = game.language;
  document.title = $("title").textContent = game.title;
  for (const place of document.querySelectorAll("[data-text]")) place.textContent = game.texts[place.dataset.text];
  $("group-part").hidden = $("group").disabled = !game.saves_groups;
  $("name-part").hidden = game.saves_groups;
  $("away-part").hidden = !game.can_be_away.length;
  $("away").replaceChildren(...game.can_be_away.map((name) => {
    const label = document.createElement("label");
    const box = document.createElement("input");
    label.className = "switch";
    box.type = "checkbox";
    box.name = name;
    label.append(box, name);
    return label;
  }));
  $("keys-part").hidden = !game.needs_keys.length;
  $("keys").replaceChildren(...game.needs_keys.flatMap((key) => {
    const label = document.createElement("label");
    const field = document.createElement("input");
    label.textContent = KEY_NAMES[key] || key;
    label.htmlFor = field.id = `key-${key}`;
    field.name = key;
    field.type = key.endsWith("endpoint") ? "url" : "password";
    field.autocomplete = "off";
    field.required = true;
    return [label, field];
  }));
  $("hold").hidden = !(game.listens && navigator.mediaDevices);
  $("aloud").checked = false;  // a browser can restore it, and speech needs a press to begin
  session = location.hash.slice(1);
  if (session) join();
  else show("begin-form");
}

// A link to a table that is opened in a page that is here already.
window.onhashchange = () => {
  const link = location.hash.slice(1);
  if (!game || !link || link === session) return;
  leave();
  session = link;
  history.replaceState(null, "", `#${session}`);
  join();
};

start();
