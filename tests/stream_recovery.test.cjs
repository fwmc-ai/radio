const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const path = require("node:path");

const script = fs.readFileSync(path.join(__dirname, "..", "stream-recovery.js"), "utf8");

function fixture() {
  let now = 0;
  let poll;
  let state;
  const audio = new EventTarget();
  Object.assign(audio, {
    src: "", paused: true, currentTime: 0, duration: 300, readyState: 4, playbackRate: 1.5,
    volume: .3, error: null, ended: false, seeking: false,
    pause() { this.paused = true; },
    play() { this.paused = false; this.dispatchEvent(new Event("play")); return Promise.resolve(); },
    load() { this.paused = true; this.readyState = 0; this.error = null; this.currentTime = 0; },
    removeAttribute(key) { assert.equal(key, "src"); this.src = ""; },
  });
  const create = vm.runInNewContext(script + "\ncreateStreamRecovery", {
    URL, Date, document: {baseURI: "http://127.0.0.1/radio/"},
    performance: {now: () => now}, setInterval: f => { poll = f; }
  });
  const recovery = create(audio, (message, retryable) => { state = {message, retryable}; });

  function tick(ms, position) {
    now += ms;
    if (position !== undefined) audio.currentTime = position;
    poll();
  }
  recovery.select("./audio/euphoria.mp3");
  audio.src = "http://127.0.0.1/radio/audio/euphoria.mp3";
  audio.play();
  tick(250, 210);
  function stall() { tick(5000); assert.equal(state.retryable, true); }
  function ready() {
    audio.readyState = 4;
    tick(200); // restore the saved position
    tick(200); // play, but the clock has not moved yet
  }

  return {audio, recovery, tick, stall, ready, status: () => state};
}

test("short buffering heals without reloading; recovery requires forward time", () => {
  const {audio, recovery, stall, tick, ready, status} = fixture();
  tick(3000);
  audio.dispatchEvent(new Event("stalled"));
  assert.equal(status().message, "");
  tick(200, 210.3);
  assert.equal(audio.src.includes("?"), false);
  stall();
  assert.equal(recovery.retry(), true);
  assert.equal(recovery.retry(), false, "only one outstanding attempt");
  ready();
  assert.equal(audio.currentTime, 210.3);
  assert.equal(audio.playbackRate, 1.5);
  assert.equal(audio.volume, .3);
  audio.dispatchEvent(new Event("playing"));
  tick(800);
  assert.match(status().message, /reconnecting/i);
  tick(200, 210.5);
  assert.match(status().message, /reconnecting/i);
  tick(200, 210.95);
  assert.equal(status().message, "");
});

test("timeout releases the failed URL without losing the saved position", () => {
  const {audio, recovery, stall, tick, status} = fixture();
  stall();
  recovery.retry();
  const old = audio.src;
  tick(12001);
  assert.equal(audio.src, "");
  assert.equal(audio.paused, true);
  assert.equal(recovery.position(), 210);
  assert.equal(recovery.duration(), 300);
  assert.match(status().message, /connection/);
  tick(18000);
  assert.equal(audio.src, "", "never retries by itself");
  recovery.retry();
  assert.notEqual(audio.src, old);
});

test("pending play rejection cannot publish a failure over a new song", async () => {
  const {audio, recovery, stall, tick, status} = fixture();
  stall();
  recovery.retry();
  let reject;
  audio.play = () => new Promise((_, r) => { reject = r; });
  audio.readyState = 4;
  tick(200);
  tick(200);
  recovery.select("./audio/sad.mp3");
  audio.src = "http://127.0.0.1/radio/audio/sad.mp3";
  audio.paused = false;
  reject(Error("aborted retry"));
  await Promise.resolve();
  assert.match(audio.src, /sad\.mp3$/);
  assert.equal(audio.paused, false);
  assert.equal(status().message, "");
});

test("a seek after a cancelled load updates the paused resume bookmark", () => {
  const {audio, recovery, stall, tick, status} = fixture();
  stall();
  recovery.retry();
  recovery.pause();
  assert.equal(audio.src, "");
  assert.match(status().message, /paused/);
  recovery.seek(200);
  tick(20000);
  assert.equal(recovery.position(), 200);
  assert.equal(audio.paused, true);
  assert.equal(audio.src, "");
});
