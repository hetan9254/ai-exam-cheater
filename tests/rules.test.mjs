import test from "node:test";
import assert from "node:assert";
import { Monitor } from "../static/rules.js";

function pose(noseX = 100) {
  const p = Array.from({ length: 33 }, () => ({ x: 0, y: 0, visibility: 0 }));
  const set = (i, x, y) => (p[i] = { x, y, visibility: 1 });
  set(0, noseX, 60); set(11, 130, 100); set(12, 70, 100);
  return p;
}

function run(monitor, noseX, from, to) {
  const events = [];
  for (let i = from * 10; i < to * 10; i++) events.push(...monitor.update([pose(noseX)], i / 10).events);
  return events;
}

test("flags a sustained head turn once", () => {
  const m = new Monitor();
  assert.equal(run(m, 100, 0, 3).length, 0);
  const events = run(m, 130, 3, 7);
  assert.equal(events.length, 1);
  assert.equal(events[0].kind, "looking_sideways");
  assert.equal(events[0].student, 1);
});

test("ignores a quick glance", () => {
  const m = new Monitor();
  run(m, 100, 0, 3);
  assert.equal(run(m, 130, 3, 4).length, 0);
  assert.equal(run(m, 100, 4, 6).length, 0);
});

test("flags a phone held near a student", () => {
  const m = new Monitor();
  const events = [];
  for (let i = 0; i < 30; i++) events.push(...m.update([pose()], i / 10, [{ x: 100, y: 130 }]).events);
  assert.deepEqual(events.map((e) => e.kind), ["phone_visible"]);
});
