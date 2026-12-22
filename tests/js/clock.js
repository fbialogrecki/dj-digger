// Virtual time for the harnesses: once nothing else is left to run, the next timer is due at once. A scenario
// reads as in real time but waits for none of it, and a slow machine cannot reorder it.
"use strict";
const timers = new Map(); // id -> {at, run, every}
let now = Date.now(), serial = 0, running = true;

function set(run, ms = 0, every) {
  timers.set(++serial, { at: now + Math.max(0, ms), run, every });
  return serial;
}
class VirtualDate extends Date {
  constructor(...args) { super(...(args.length ? args : [now])); }
  static now() { return now; }
}

async function pump() {
  const end = now + 3_600_000;
  for (let idle = 0; running && idle < 1000 && now < end; idle++) {
    await new Promise(setImmediate); // every promise job first
    const [id, next] = [...timers].reduce((a, b) => (b[1].at < a[1].at ? b : a), [0, { at: Infinity }]);
    if (!id) continue;
    idle = 0;
    now = Math.max(now, next.at);
    if (next.every) next.at += next.every;
    else timers.delete(id);
    next.run();
  }
  if (running) console.error("a scenario waits for something that never comes"); // and node ends, with exit code 1
}

module.exports = {
  Date: VirtualDate,
  setTimeout: (run, ms) => set(run, ms),
  setInterval: (run, ms) => set(run, ms, ms),
  clearTimeout: (id) => timers.delete(id),
  wait: (ms) => new Promise((resolve) => set(resolve, ms)),
  // Runs the scenarios one after another; exits non-zero with every failed assertion.
  async run(...scenarios) {
    process.exitCode = 1; // until they have all ended
    pump();
    let failed = 0;
    for (const scenario of scenarios) {
      try {
        await scenario();
      } catch (error) {
        failed++;
        console.error(`${scenario.name}:`, error);
      }
      timers.clear();
    }
    running = false;
    process.exitCode = failed ? 1 : 0;
  },
};
