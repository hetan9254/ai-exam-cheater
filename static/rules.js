// Pure logic: tracking students between frames and deciding when to flag.
// Landmarks follow the MediaPipe Pose numbering.
export const L = { nose: 0, ls: 11, rs: 12, lw: 15, rw: 16, le: 13, re: 14 };

export const DEFAULTS = {
  yaw: 0.28,      // head offset from baseline, in shoulder widths
  lean: 18,       // shoulder tilt from baseline, degrees
  sleeve: 0.3,    // wrist to other forearm distance, in shoulder widths
  holdSeconds: 1.5,
  cooldownSeconds: 8,
  calibrationFrames: 15,
};

const seen = (p) => p && (p.visibility ?? 1) > 0.5;
const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const median = (xs) => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)];

// pts are in pixels. Returns null if the upper body is not visible enough.
export function features(pts) {
  const n = pts[L.nose], a = pts[L.ls], b = pts[L.rs];
  if (!seen(n) || !seen(a) || !seen(b)) return null;
  const width = dist(a, b);
  if (width < 10) return null;
  let tilt = Math.atan2(b.y - a.y, b.x - a.x) * 180 / Math.PI;
  if (tilt > 90) tilt -= 180;
  if (tilt < -90) tilt += 180;
  // Wrist resting on the middle of the opposite forearm.
  let sleeve = Infinity;
  for (const [w, e, ow] of [[L.lw, L.re, L.rw], [L.rw, L.le, L.lw]]) {
    if (seen(pts[w]) && seen(pts[e]) && seen(pts[ow])) {
      const mid = { x: (pts[e].x + pts[ow].x) / 2, y: (pts[e].y + pts[ow].y) / 2 };
      sleeve = Math.min(sleeve, dist(pts[w], mid) / width);
    }
  }
  const center = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  return { yaw: (n.x - center.x) / width, tilt, sleeve, center, width };
}

export class Monitor {
  constructor(options = {}) {
    this.cfg = { ...DEFAULTS, ...options };
    this.tracks = [];
    this.nextId = 1;
  }

  // poses: array of landmark arrays; t: seconds. Returns {students, events}.
  // phones: array of {x, y} centres in pixels.
  update(poses, t, phones = []) {
    const events = [], students = [], used = new Set();
    this.tracks = this.tracks.filter((k) => t - k.last < 3);
    for (const pts of poses) {
      const f = features(pts);
      if (!f) continue;
      let track = null, best = f.width * 0.8;
      for (const k of this.tracks) {
        const d = dist(k.center, f.center);
        if (!used.has(k) && d < best) { track = k; best = d; }
      }
      if (!track) {
        track = { id: this.nextId++, samples: [], base: null, since: {}, fired: {} };
        this.tracks.push(track);
      }
      used.add(track);
      track.center = f.center;
      track.last = t;

      const flags = [], active = {};
      active.phone_visible = phones.some((p) => dist(p, f.center) < f.width * 2);
      if (!track.base) {
        track.samples.push(f);
        if (track.samples.length >= this.cfg.calibrationFrames) {
          track.base = {
            yaw: median(track.samples.map((s) => s.yaw)),
            tilt: median(track.samples.map((s) => s.tilt)),
          };
        }
      } else {
        Object.assign(active, {
          looking_sideways: Math.abs(f.yaw - track.base.yaw) > this.cfg.yaw,
          leaning: Math.abs(f.tilt - track.base.tilt) > this.cfg.lean,
          hand_on_sleeve: f.sleeve < this.cfg.sleeve,
        });
      }
      {
        for (const [kind, on] of Object.entries(active)) {
          if (!on) { delete track.since[kind]; continue; }
          track.since[kind] ??= t;
          const duration = t - track.since[kind];
          if (duration < this.cfg.holdSeconds) continue;
          flags.push(kind);
          if (t - (track.fired[kind] ?? -Infinity) >= this.cfg.cooldownSeconds) {
            track.fired[kind] = t;
            events.push({ student: track.id, kind, at_seconds: track.since[kind], duration });
          }
        }
      }
      students.push({ id: track.id, pts, flags, calibrating: !track.base });
    }
    return { students, events };
  }
}
