const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../design/widgets/cassette_deck.js"), "utf8");
const newDeck = () => vm.runInNewContext(source + "\ntapeDeck");
const song = { has_media: true, playing: true, pos: 134, dur: 338 };

const hubs = ["leftSpin", "rightSpin"];
const angles = frame => hubs.map(hub => frame[hub]);
// A six-tooth hub has the same silhouette every 60 degrees.
const apparentStep = (a, b) => ((b - a + 720 + 30) % 60) - 30;

test("the sample position, a pause and a repeated timestamp never advance the live hubs", () => {
  const deck = newDeck();
  deck(song);
  const start = deck({ ...song, pos: 1, now: 0 });
  assert.equal(start.rewinding, false);
  assert.equal(start.p, 1 / song.dur);
  const moving = deck({ ...song, now: 100 });
  for (const hub of hubs) assert.ok(moving[hub] < start[hub]);
  assert.deepEqual(angles(deck({ ...song, now: 100 })), angles(moving));
  assert.deepEqual(angles(deck({ ...song, playing: false, now: 300 })), angles(moving));
  assert.deepEqual(angles(deck({ ...song, now: 6000 })), angles(moving));
  const empty = deck({ has_media: false, playing: false, now: 6100 });
  assert.equal(empty.p, 0);
  assert.deepEqual(angles(empty), angles(moving));
});

test("both hubs turn counterclockwise at the same tape speed as the right reel fills", () => {
  const tick = pos => {
    const deck = newDeck();
    deck({ ...song, pos, now: 0 });
    return deck({ ...song, pos, now: 1000 / 12 });
  };
  const start = tick(0), middle = tick(song.dur / 2), end = tick(song.dur);
  assert.ok(Math.abs(start.rightSpin + 6) < 1e-8);
  assert.ok(Math.abs(start.leftSpin * 4.6 - start.rightSpin * 2.2) < 1e-8);
  assert.equal(middle.leftSpin, middle.rightSpin);
  assert.equal(end.leftSpin, start.rightSpin);
  assert.equal(end.rightSpin, start.leftSpin);
});

test("both directions remain legible at 12 fps, through a missed frame and a long gap", () => {
  const deck = newDeck();
  let now = 0;
  let previous = deck({ ...song, pos: song.dur, now });
  let rewindAt;
  for (const direction of [-1, 1]) {
    const pos = direction < 0 ? song.dur : 0;
    if (direction > 0) rewindAt = now;
    let older = previous;
    for (const dt of [1000 / 12, 80, 90, 166, 333, 500]) {
      now += dt;
      const frame = deck({ ...song, pos, now });
      assert.equal(frame.rewinding, direction > 0);
      for (const hub of hubs) {
        assert.ok(direction * apparentStep(previous[hub], frame[hub]) > 0);
        assert.ok(direction * apparentStep(older[hub], frame[hub]) > 0);
      }
      older = previous;
      previous = frame;
    }
  }
  // Rotation has a speed limit, the tape itself still rewinds a whole side in four seconds.
  for (const ms of [2000, 3000, 4000]) {
    const frame = deck({ ...song, pos: 0, now: rewindAt + ms });
    assert.ok(Math.abs(frame.p - (1 - ms / 4000)) < 1e-8);
  }
});

test("the virtual tape still runs for 90 seconds while the small window skips subpixel changes", () => {
  const deck = newDeck();
  const tick = now => deck({ ...song, now, dur: 0 });
  const start = tick(0);
  const next = tick(83);
  assert.ok(next.p > start.p);
  assert.equal(next.pack, start.pack);
  for (let s = 1; s < 90; s++) assert.equal(tick(s * 1000).rewinding, false);
  assert.equal(tick(90000).rewinding, true);
});
