import { Monitor, DEFAULTS } from "./rules.js";

const MP = "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.14";
const MODEL = "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task";
const PHONE_MODEL = "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float16/1/efficientdet_lite0.tflite";
const BONES = [[11, 12], [11, 13], [13, 15], [12, 14], [14, 16], [11, 23], [12, 24], [23, 24]];

const $ = (id) => document.getElementById(id);
const video = $("video"), canvas = $("canvas"), ctx = canvas.getContext("2d");
let filter = null, monitoring = true;
let landmarker, detector, monitor, session, running = false, stream, started = 0, lastStamp = 0, run = 0;

async function api(url, method = "GET", data) {
  const res = await fetch(url, {
    method,
    headers: data ? { "Content-Type": "application/json" } : {},
    body: data ? JSON.stringify(data) : undefined,
  });
  if (!res.ok) {
    const info = await res.json().catch(() => ({}));
    throw new Error(info.error || `${method} ${url} failed (${res.status})`);
  }
  return res.status === 204 ? null : res.json();
}

const status = (text) => { $("status").textContent = text; };

async function loadModel() {
  if (landmarker && detector) return;
  status("Loading neural network models…");
  const vision = await import(`${MP}/vision_bundle.mjs`);
  const files = await vision.FilesetResolver.forVisionTasks(`${MP}/wasm`);
  landmarker = await vision.PoseLandmarker.createFromOptions(files, {
    baseOptions: { modelAssetPath: MODEL },
    runningMode: "VIDEO",
    numPoses: 8,
  });
  detector = await vision.ObjectDetector.createFromOptions(files, {
    baseOptions: { modelAssetPath: PHONE_MODEL },
    runningMode: "VIDEO",
    categoryAllowlist: ["cell phone"],
    scoreThreshold: 0.4,
  });
}

// No time limit: keep the screen on while monitoring runs.
let wakeLock = null;
async function keepAwake() {
  try { wakeLock = await navigator.wakeLock?.request("screen"); } catch { /* not supported */ }
}
document.addEventListener("visibilitychange", () => {
  if (running && document.visibilityState === "visible") keepAwake();
});

async function start(useCamera) {
  stop();
  const mine = run;
  try {
    const file = $("file").files[0];
    if (!useCamera && !file) return status("Choose a video file first.");
    await loadModel();
    if (mine !== run) return;
    if (useCamera) {
      const media = await navigator.mediaDevices.getUserMedia({ video: { width: 1280 } });
      if (mine !== run) return media.getTracks().forEach((t) => t.stop());
      stream = media;
      video.srcObject = stream;
    } else {
      video.srcObject = null;
      video.src = URL.createObjectURL(file);
    }
    await video.play();
    const name = `${useCamera ? "Camera" : file.name} ${new Date().toLocaleString()}`;
    session = (await api("/api/sessions", "POST", { name })).id;
    if (mine !== run) return;
    monitor = new Monitor({ yaw: Number($("yaw").value), holdSeconds: Number($("hold").value) });
    started = performance.now();
    running = true;
    keepAwake();
    status("Running. The first few seconds set each student's baseline.");
    await loadSessions();
    requestAnimationFrame(() => tick(mine, useCamera));
  } catch (err) {
    status(err.message);
  }
}

function stop() {
  run++;
  running = false;
  wakeLock?.release();
  wakeLock = null;
  video.pause();
  stream?.getTracks().forEach((t) => t.stop());
  stream = null;
}

function tick(mine, live) {
  if (!running || mine !== run) return;
  if (video.ended) { stop(); return status("Finished. Review the flags below."); }
  canvas.width = video.videoWidth;
  canvas.height = video.videoHeight;
  ctx.drawImage(video, 0, 0);
  // MediaPipe needs strictly increasing timestamps, even across videos.
  lastStamp = Math.max(lastStamp + 1, performance.now());
  const result = landmarker.detectForVideo(video, lastStamp);
  const poses = result.landmarks.map((p) =>
    p.map((l) => ({ x: l.x * canvas.width, y: l.y * canvas.height, visibility: l.visibility })));
  const t = live ? (performance.now() - started) / 1000 : video.currentTime;
  const phones = detector.detectForVideo(video, lastStamp).detections.map(({ boundingBox: b }) => {
    ctx.strokeStyle = "#ffb020";
    ctx.strokeRect(b.originX, b.originY, b.width, b.height);
    return { x: b.originX + b.width / 2, y: b.originY + b.height / 2 };
  });
  const { students, events } = monitor.update(poses, t, phones);
  const snaps = events.map((e) => crop(students.find((s) => s.id === e.student), students));
  students.forEach(draw);
  if (monitoring) events.forEach((e, i) => save(session, { ...e, snapshot: snaps[i] }));
  requestAnimationFrame(() => tick(mine, live));
}

function box(pts) {
  const v = pts.slice(0, 25).filter((p) => (p.visibility ?? 1) > 0.5);
  const xs = v.map((p) => p.x), ys = v.map((p) => p.y), pad = 20;
  const x = Math.max(0, Math.min(...xs) - pad), y = Math.max(0, Math.min(...ys) - pad * 2);
  return [x, y, Math.min(canvas.width, Math.max(...xs) + pad) - x,
    Math.min(canvas.height, Math.max(...ys) + pad) - y];
}

// Save only the flagged student's area, not the whole room.
function crop(s, everyone) {
  const [x, y, w, h] = box(s.pts);
  const c = document.createElement("canvas");
  const k = Math.min(1, 320 / Math.max(w, h));
  c.width = Math.max(1, w * k);
  c.height = Math.max(1, h * k);
  c.getContext("2d").drawImage(canvas, x, y, w, h, 0, 0, c.width, c.height);
  // Privacy: pixelate every detected head that falls inside the crop.
  const g = c.getContext("2d");
  for (const { pts } of everyone) {
    const n = pts[0], r = Math.hypot(pts[11].x - pts[12].x, pts[11].y - pts[12].y) * 0.4 * (c.width / w);
    const hx = (n.x - x) * (c.width / w) - r, hy = (n.y - y) * (c.height / h) - r;
    const tiny = document.createElement("canvas");
    tiny.width = tiny.height = 6;
    tiny.getContext("2d").drawImage(c, hx, hy, r * 2, r * 2, 0, 0, 6, 6);
    g.imageSmoothingEnabled = false;
    g.drawImage(tiny, hx, hy, r * 2, r * 2);
  }
  return c.toDataURL("image/jpeg", 0.8);
}

function draw(s) {
  const color = s.flags.length ? "#ff5a5f" : "#2ec4a0";
  const [x, y, w, h] = box(s.pts);
  ctx.strokeStyle = ctx.fillStyle = color;
  ctx.lineWidth = 2;
  ctx.strokeRect(x, y, w, h);
  for (const [a, b] of BONES) {
    const p = s.pts[a], q = s.pts[b];
    if (p.visibility > 0.5 && q.visibility > 0.5) {
      ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); ctx.stroke();
    }
  }
  const label = `STUDENT ${s.id}` + (s.calibrating ? " · calibrating"
    : s.flags.length ? ` · REVIEW: ${s.flags.join(", ").replaceAll("_", " ")}` : "");
  ctx.font = "bold 16px system-ui";
  ctx.fillRect(x, y - 22, ctx.measureText(label).width + 12, 22);
  ctx.fillStyle = "#000";
  ctx.fillText(label, x + 6, y - 6);
}

async function save(sid, event) {
  try {
    await api(`/api/sessions/${sid}/events`, "POST", event);
    if (Number($("sessions").value) === sid) await loadSessions();
  } catch (err) {
    status(err.message);
  }
}

async function loadSessions() {
  const list = await api("/api/sessions");
  $("sessions").replaceChildren(...list.map((s) => new Option(`${s.name} (${s.events})`, s.id)));
  if (session) $("sessions").value = session;
  await loadEvents();
}

async function loadEvents() {
  const sid = $("sessions").value;
  $("export").hidden = $("remove").hidden = !sid;
  if (!sid) return $("events").replaceChildren();
  $("export").href = `/api/sessions/${sid}/export.csv`;
  let events = await api(`/api/sessions/${sid}/events`);
  if (sid !== $("sessions").value) return;
  if (filter) {
    events = events.filter((e) =>
      (filter.student === undefined || e.student === filter.student) &&
      (!filter.kind || e.kind === filter.kind) &&
      (!filter.status || e.status === filter.status) &&
      (filter.after === undefined || e.at_seconds >= filter.after) &&
      (filter.before === undefined || e.at_seconds <= filter.before));
  }
  $("events").replaceChildren(...events.map(card));
}

function card(e) {
  const li = document.createElement("li");
  li.className = e.status;
  if (e.has_snapshot) {
    const img = new Image();
    img.src = `/api/events/${e.id}/snapshot`;
    img.alt = `Student ${e.student}`;
    li.append(img);
  }
  const text = document.createElement("p");
  text.textContent = `${e.roll_no || `Student ${e.student}`} · ${e.note ? `${e.note} · ` : ""}${e.kind.replaceAll("_", " ")} · at ${e.at_seconds.toFixed(1)}s · ${e.status}`;
  li.append(text);
  for (const [label, value] of [["Confirm", "confirmed"], ["Dismiss", "dismissed"]]) {
    const button = document.createElement("button");
    button.textContent = label;
    button.onclick = async () => {
      const data = { status: value, note: e.note };
      if (value === "confirmed") {
        data.roll_no = prompt("Roll number of this student:", e.roll_no)?.trim();
        if (!data.roll_no) return;
        data.note = prompt("Remarks (what did you verify?):", e.note) ?? e.note;
      }
      await api(`/api/events/${e.id}`, "PATCH", data);
      await loadEvents();
      await loadRegister();
    };
    li.append(button);
  }
  return li;
}

async function busy(out, work) {
  out.textContent = "Working…";
  try { out.textContent = await work(); } catch (err) { out.textContent = err.message; }
}

$("report").onclick = () => busy($("reportText"), async () => {
  const sid = $("sessions").value;
  if (!sid) return "Choose a session first.";
  return (await api(`/api/sessions/${sid}/report`, "POST", {})).text;
});
$("ask").onclick = () => busy($("askText"), async () => {
  filter = (await api("/api/query", "POST", { text: $("question").value })).filter;
  await loadEvents();
  return Object.keys(filter).length ? `Filter: ${JSON.stringify(filter)}` : "Not understood; showing all.";
});
$("clear").onclick = async () => {
  filter = null;
  $("question").value = $("askText").textContent = "";
  await loadEvents();
};
$("compare").onclick = () => busy($("pairs"), async () => {
  const answers = $("answers").value.split("\n").filter((l) => l.includes(":")).map((l) => {
    const i = l.indexOf(":");
    return { student: l.slice(0, i).trim(), text: l.slice(i + 1) };
  });
  const { pairs } = await api("/api/similarity", "POST", { answers });
  return pairs.map((p) => `${p.a} and ${p.b}: ${Math.round(p.score * 100)}% shared\n  “${p.shared[0]}”`)
    .join("\n") || "No strongly overlapping answers.";
});
function showControl(state) {
  monitoring = state.monitoring;
  $("pause").textContent = monitoring ? "Pause flagging" : "Resume flagging (paused)";
}
$("pause").onclick = async () => showControl(await api("/api/control", "POST", { monitoring: !monitoring }));
setInterval(() => api("/api/control").then(showControl).catch(() => {}), 2000);
async function loadRegister() {
  const rows = await api("/api/malpractice");
  $("register").replaceChildren(...rows.map((r) => {
    const li = document.createElement("li");
    const text = document.createElement("p");
    text.textContent = `${r.roll_no} · ${r.kind.replaceAll("_", " ")} · ${r.exam} · ` +
      `${new Date(r.confirmed_at).toLocaleString()} · ${r.remarks}`;
    const button = document.createElement("button");
    button.textContent = "Remove record";
    button.onclick = async () => {
      if (!confirm("Remove this malpractice record?")) return;
      await api(`/api/malpractice/${r.id}`, "DELETE");
      await loadEvents();
      await loadRegister();
    };
    li.append(text, button);
    return li;
  }));
}
loadRegister().catch((err) => status(err.message));
async function loadStudents() {
  const list = await api("/api/students");
  $("students").replaceChildren(...list.map((s) => {
    const li = document.createElement("li");
    const text = document.createElement("p");
    text.textContent = [s.roll_no, s.name, s.course, s.seat && `seat ${s.seat}`].filter(Boolean).join(" · ");
    const flag = document.createElement("button");
    flag.textContent = "Flag";
    flag.onclick = async () => {
      // Note the time before the prompt, so typing does not shift it.
      const at = !running ? 0 : video.srcObject ? (performance.now() - started) / 1000 : video.currentTime;
      const reason = prompt(`Why are you flagging ${s.name} (${s.roll_no})?`)?.trim();
      if (!reason) return;
      try {
        let sid = running ? session : Number($("sessions").value);
        if (!sid) sid = (await api("/api/sessions", "POST", { name: `Manual ${new Date().toLocaleString()}` })).id;
        await api(`/api/sessions/${sid}/manual`, "POST", { roll_no: s.roll_no, reason, at_seconds: at });
        session = sid;
        filter = null;
        await loadSessions();
        status(`Flagged ${s.roll_no}. It is waiting for review.`);
      } catch (err) { status(err.message); }
    };
    const remove = document.createElement("button");
    remove.textContent = "Remove";
    remove.onclick = async () => {
      if (!confirm(`Remove ${s.roll_no} from the student list?`)) return;
      await api(`/api/students/${encodeURIComponent(s.roll_no)}`, "DELETE");
      await loadStudents();
    };
    li.append(text, flag, remove);
    return li;
  }));
}
$("addStudent").onsubmit = async (event) => {
  event.preventDefault();
  try {
    await api("/api/students", "POST", Object.fromEntries(new FormData(event.target)));
    event.target.reset();
    await loadStudents();
  } catch (err) { status(err.message); }
};
loadStudents().catch((err) => status(err.message));
async function loadKeys() {
  const { keys, llm } = await api("/api/keys");
  $("llmStatus").textContent = llm ? "Claude API key: set" : "Claude API key: not set (add it to .env)";
  $("keys").replaceChildren(...keys.map((k) => {
    const li = document.createElement("li");
    const text = document.createElement("p");
    text.textContent = `${k.label} · ${k.scope} · used ${k.uses} times · expires ${k.expires.slice(0, 10)}`;
    const button = document.createElement("button");
    button.textContent = "Revoke";
    button.onclick = async () => {
      if (!confirm(`Revoke the key for ${k.label}?`)) return;
      await api(`/api/keys/${k.id}`, "DELETE");
      $("newKey").textContent = "";
      await loadKeys();
    };
    li.append(text, button);
    return li;
  }));
}
$("addKey").onsubmit = async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target));
  try {
    const { key } = await api("/api/keys", "POST", { ...data, days: Number(data.days) });
    $("newKey").textContent = `Copy now, it is shown only once:\n${key}`;
    event.target.reset();
    await loadKeys();
  } catch (err) { status(err.message); }
};
loadKeys().catch((err) => status(err.message));
$("yaw").value = DEFAULTS.yaw;
$("hold").value = DEFAULTS.holdSeconds;
$("play").onclick = () => start(false);
$("camera").onclick = () => start(true);
$("stop").onclick = () => { stop(); status("Stopped."); };
$("sessions").onchange = () => { $("reportText").textContent = ""; return loadEvents(); };
$("remove").onclick = async () => {
  if (!confirm("Delete this session? Confirmed malpractice records are kept.")) return;
  const sid = Number($("sessions").value);
  if (sid === session) { stop(); session = null; }
  await api(`/api/sessions/${sid}`, "DELETE");
  await loadSessions();
};
loadSessions().catch((err) => status(err.message));
