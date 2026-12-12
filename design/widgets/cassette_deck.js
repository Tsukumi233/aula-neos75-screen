// Tape transport for the cassette pages: turns the media state into how far the tape has run (--p, 0..1),
// the two hub angles (--spin) and whether the deck is rewinding.
//  - With a duration the tape follows the song: full at the start, the left reel empty at the end.
//  - Without one (some players report no duration) the tape plays a virtual side of LOOP_MS and rewinds.
//  - Whenever the tape has to go back (next song, seek backwards, end of the virtual side) it rewinds
//    visibly, hubs running backwards fast, instead of jumping.
const tapeDeck = (() => {
  const LOOP_MS = 90000, REWIND_MS = 4000;  // virtual side length; a full rewind
  // Same radii as .reelOne and .reelTwo in cassette.scss, from bare hub (2.2em) to full (4.6em).
  const radius = fraction => Math.sqrt(4.84 + 16.32 * fraction);
  let shown = 0, virtualMs = 0, leftSpin = 0, rightSpin = 0, last = null, rewinding = false;
  return (data) => {
    const playing = data.has_media && data.playing;
    // The initial sample has no host clock. Never rewind from its progress or catch up a pause.
    const now = playing && Number.isFinite(data.now) ? data.now : null;
    const dt = last === null || now === null ? 0 : Math.min(1000, Math.max(0, data.frame?.dt_ms ?? (now - last)));
    let target;
    if (!data.has_media) { target = 0; virtualMs = 0; }
    else if (data.dur) target = Math.min(1, Math.max(0, data.pos / data.dur));
    else {
      if (!rewinding) virtualMs += dt;
      if (virtualMs >= LOOP_MS) virtualMs = 0;  // side over: back to the start, rewound below
      target = virtualMs / LOOP_MS;
    }
    if (last === null || now === null) shown = target;
    last = now;
    rewinding = target < shown - (rewinding ? 0 : 0.02);
    shown = rewinding ? Math.max(target, shown - dt / REWIND_MS) : target;

    // With the head opening at the bottom, tape runs left to right and both hubs turn
    // counterclockwise. Equal tape speed means the smaller pack turns faster.
    // Limit the bare hub to 6° per frame at 12 fps (12° on rewind). Even two 100 ms
    // steps stay below half the 60° tooth pitch, so a missed frame won't reverse it.
    const step = Math.min(dt, 100) * (rewinding ? 0.144 : -0.072) * 2.2;
    leftSpin = (leftSpin + step / radius(1 - shown)) % 360;
    rightSpin = (rightSpin + step / radius(shown)) % 360;
    // One step moves the edge of the largest tape pack by less than a pixel.
    return { p: shown, pack: Math.round(shown * 128) / 128, leftSpin, rightSpin, rewinding };
  };
})();
