// RTLSDR-Airband Frequency Recorder GUI - vanilla JS, no build step.

let configData = {};
let rawText = "";
let logSince = 0;
const LOG_VIEW_MAX_LINES = 2000;
let logPollTimer = null;
let lastKnownRecordingsDir = "~/airband-recordings";

// ---------- live listening ----------
let livePortBase = 17300;
let liveSampleRate = 16000;
let audioCtx = null;
// port -> { gainNode, since, nextStartTime, timer, gotAudio, lastVolume, muted, statusEl }
const liveSessions = {};

function ensureAudioCtx() {
  if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  if (audioCtx.state === "suspended") audioCtx.resume();
  return audioCtx;
}

function findUdpOutput(ch) {
  return (ch.outputs || []).find((o) => scalarGet(o, "type", "") === "udp_stream");
}

function channelLivePort(ch, idx) {
  const existing = findUdpOutput(ch);
  return existing ? scalarGet(existing, "dest_port", livePortBase + idx) : livePortBase + idx;
}

// Channels keep their port when others are removed, so "base + position" can
// collide with a surviving channel's port; pick the lowest one nobody uses.
function freeLivePort() {
  const used = new Set();
  (configData.devices || []).forEach((d) => (d.channels || []).forEach((c) => {
    const udp = findUdpOutput(c);
    if (udp) used.add(scalarGet(udp, "dest_port", -1));
  }));
  let port = livePortBase;
  while (used.has(port)) port++;
  return port;
}

function setLiveEnabled(ch, idx, enabled) {
  if (!Array.isArray(ch.outputs)) ch.outputs = [];
  const existing = findUdpOutput(ch);
  if (enabled && !existing) {
    ch.outputs.push({
      type: scalar("string", "udp_stream"),
      dest_address: scalar("string", "127.0.0.1"),
      dest_port: scalar("int", freeLivePort()),
    });
  } else if (!enabled && existing) {
    stopListening(channelLivePort(ch, idx));
    ch.outputs.splice(ch.outputs.indexOf(existing), 1);
  }
}

function startListening(port, initialVolume, initialMuted, statusEl) {
  const ctx = ensureAudioCtx();
  const gainNode = ctx.createGain();
  gainNode.gain.value = initialMuted ? 0 : initialVolume;
  gainNode.connect(ctx.destination);
  const session = {
    gainNode,
    since: 0,
    nextStartTime: ctx.currentTime,
    gotAudio: false,
    lastVolume: initialVolume,
    muted: initialMuted,
    statusEl,
  };
  liveSessions[port] = session;
  statusEl.textContent = "Buffering…";

  session.timer = setInterval(async () => {
    const s = liveSessions[port];
    if (!s) return;
    try {
      const data = await api(`/api/live/${port}/chunk?since=${s.since}`);
      s.since = data.next;
      if (!data.chunk) return;
      const bytes = Uint8Array.from(atob(data.chunk), (c) => c.charCodeAt(0));
      const floatCount = Math.floor(bytes.length / 4);
      if (floatCount === 0) return;
      const floats = new Float32Array(bytes.buffer, 0, floatCount);
      const buffer = ctx.createBuffer(1, floatCount, liveSampleRate);
      buffer.copyToChannel(floats, 0);
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      src.connect(s.gainNode);
      const startAt = Math.max(ctx.currentTime, s.nextStartTime);
      src.start(startAt);
      s.nextStartTime = startAt + buffer.duration;
      s.gotAudio = true;
      s.statusEl.textContent = "Live";
    } catch (err) {
      s.statusEl.textContent = err.message;
    }
  }, 250);
}

function stopListening(port) {
  const session = liveSessions[port];
  if (!session) return;
  clearInterval(session.timer);
  session.gainNode.disconnect();
  delete liveSessions[port];
}

function stopAllListening() {
  Object.keys(liveSessions).forEach((port) => stopListening(Number(port)));
}

// ---------- generic helpers ----------
function makeEl(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
}
function isPlainObject(v) {
  return v !== null && typeof v === "object" && !Array.isArray(v);
}
function isScalar(v) {
  return isPlainObject(v) && v.__scalar__ === true;
}
function scalar(type, value) {
  return { __scalar__: true, type, value };
}
function scalarGet(obj, key, fallback) {
  return obj && isScalar(obj[key]) ? obj[key].value : fallback;
}
function scalarSet(obj, key, type, value) {
  if (isScalar(obj[key])) obj[key].value = value;
  else obj[key] = scalar(type, value);
}

async function api(path, opts) {
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function setMsg(elId, text, isError) {
  const el = document.getElementById(elId);
  el.textContent = text;
  el.className = "save-msg" + (isError ? " error" : "");
  setTimeout(() => { el.textContent = ""; }, 4000);
}

// ================================================================
// Repeaters tab
// ================================================================
function normalizeDevice() {
  if (!Array.isArray(configData.devices)) configData.devices = [];
  if (configData.devices.length === 0) {
    configData.devices.push({
      type: scalar("string", "rtlsdr"),
      index: scalar("int", 0),
      gain: scalar("int", 30),
      centerfreq: scalar("float", 145.0),
      correction: scalar("int", 0),
      channels: [],
    });
  }
  const device = configData.devices[0];
  if (!isScalar(device.type)) device.type = scalar("string", "rtlsdr");
  if (!isScalar(device.index)) device.index = scalar("int", 0);
  if (!isScalar(device.gain)) device.gain = scalar("int", 30);
  if (!isScalar(device.centerfreq)) device.centerfreq = scalar("float", 145.0);
  if (!isScalar(device.correction)) device.correction = scalar("int", 0);
  if (!Array.isArray(device.channels)) device.channels = [];
  return device;
}

function makeDeviceField(labelText, obj, key, type) {
  const wrap = makeEl("div", "field");
  wrap.appendChild(makeEl("label", null, labelText));
  const input = document.createElement("input");
  input.type = "number";
  input.step = type === "int" ? "1" : "any";
  input.value = scalarGet(obj, key, 0);
  input.oninput = () => {
    const n = type === "int" ? parseInt(input.value, 10) : parseFloat(input.value);
    scalarSet(obj, key, type, Number.isNaN(n) ? 0 : n);
  };
  wrap.appendChild(input);
  return wrap;
}

function makeTextField(labelText, obj, key, fullWidth) {
  const wrap = makeEl("div", "field" + (fullWidth ? " full" : ""));
  wrap.appendChild(makeEl("label", null, labelText));
  const input = document.createElement("input");
  input.type = "text";
  input.value = scalarGet(obj, key, "");
  input.oninput = () => scalarSet(obj, key, "string", input.value);
  wrap.appendChild(input);
  return wrap;
}

// `fallback` is what's shown when the key is absent - the engine's own default,
// so the field tells the truth without writing anything until it's edited.
function makeNumberField(labelText, obj, key, type, fallback = 0) {
  const wrap = makeEl("div", "field");
  wrap.appendChild(makeEl("label", null, labelText));
  const input = document.createElement("input");
  input.type = "number";
  input.step = type === "int" ? "1" : "any";
  input.value = scalarGet(obj, key, fallback);
  input.oninput = () => {
    const n = type === "int" ? parseInt(input.value, 10) : parseFloat(input.value);
    scalarSet(obj, key, type, Number.isNaN(n) ? 0 : n);
  };
  wrap.appendChild(input);
  return wrap;
}

// Handheld-radio-style squelch: a 0-9 level like a Baofeng's SQL knob, mapped
// onto the engine's squelch_snr_threshold (dB above the measured noise floor).
// 0 = "always open" (the engine's own meaning for squelch_snr_threshold=0);
// the engine's built-in auto default is 9.54 dB, i.e. level 5 on this scale.
const SQUELCH_LEVEL_DB_STEP = 2;
const SQUELCH_AUTO_DEFAULT_DB = 9.54;

function squelchLevelToDb(level) {
  return level * SQUELCH_LEVEL_DB_STEP;
}
function squelchDbToLevel(db) {
  return Math.max(0, Math.min(9, Math.round(db / SQUELCH_LEVEL_DB_STEP)));
}

function makeSquelchField(ch) {
  const wrap = makeEl("div", "field full");
  if (isScalar(ch.squelch_threshold)) {
    wrap.appendChild(makeEl("label", null, "Squelch"));
    wrap.appendChild(makeEl("p", "muted", "This channel uses an advanced absolute squelch_threshold (dBFS) — edit it in the Advanced tab."));
    return wrap;
  }

  const currentDb = isScalar(ch.squelch_snr_threshold) ? ch.squelch_snr_threshold.value : SQUELCH_AUTO_DEFAULT_DB;
  const currentLevel = squelchDbToLevel(currentDb);
  const labelEl = makeEl("label", null, "");
  const setLabel = (level) => {
    labelEl.textContent = `Squelch level (like a handheld radio) · ${level === 0 ? "0 — always open" : level}`;
  };
  setLabel(currentLevel);
  wrap.appendChild(labelEl);

  const row = makeEl("div", "squelch-row");
  const slider = document.createElement("input");
  slider.type = "range";
  slider.min = "0";
  slider.max = "9";
  slider.step = "1";
  slider.value = currentLevel;
  slider.oninput = () => {
    const level = parseInt(slider.value, 10);
    setLabel(level);
    scalarSet(ch, "squelch_snr_threshold", "float", squelchLevelToDb(level));
  };
  row.appendChild(slider);
  wrap.appendChild(row);
  wrap.appendChild(makeEl("p", "muted", "0 = hear everything (noise too) · 9 = only the strongest signals open it"));
  return wrap;
}

// CTCSS tones (67-254 Hz) sit above the engine's default 100 Hz highpass, so
// they reach recordings unless notched out. The engine rejects a whole-number
// notch, so the value is always stored as a float; blank removes the key.
function makeNotchField(ch) {
  const wrap = makeEl("div", "field full");
  wrap.appendChild(makeEl("label", null, "Remove CTCSS tone · Hz (blank = off)"));
  const input = document.createElement("input");
  input.type = "number";
  input.step = "0.1";
  input.min = "0";
  input.placeholder = "e.g. 88.5";
  input.value = isScalar(ch.notch) ? ch.notch.value : "";
  input.oninput = () => {
    const n = parseFloat(input.value);
    if (input.value.trim() === "" || Number.isNaN(n) || n <= 0) delete ch.notch;
    else ch.notch = scalar("float", n);
  };
  wrap.appendChild(input);
  return wrap;
}

// Frequency (MHz, 3 decimals) both leads the filename and names its own
// subfolder, so on disk this is <recordings_dir>/<freq>/<YYYY>/<MM>/<DD>/...
// (the YYYY/MM/DD nesting comes from dated_subdirectories=true, built by the
// engine itself - see make_dated_subdirs in src/helper_functions.cpp). That
// layout groups everything for one frequency together first, then by date -
// e.g. for scripting a daily transcription pass over one frequency's clips.
function formatFreqForFilename(mhz) {
  return (typeof mhz === "number" && !Number.isNaN(mhz) ? mhz : 0).toFixed(3);
}

function makeDefaultFileOutput(name, freqMhz) {
  const freqPart = formatFreqForFilename(freqMhz);
  const namePart = (name || "").trim().replace(/\s+/g, "_");
  const template = namePart ? `${freqPart}_${namePart}` : freqPart;
  const baseDir = lastKnownRecordingsDir.replace(/\/+$/, "");
  return {
    type: scalar("string", "file"),
    directory: scalar("string", `${baseDir}/${freqPart}`),
    filename_template: scalar("string", template),
    dated_subdirectories: scalar("bool", true),
    split_on_transmission: scalar("bool", true),
    // Upstream's own example value; an engine built before this option
    // existed just ignores the key.
    split_tx_drop_shorter_than: scalar("float", 0.3),
  };
}
function makeDefaultIcecastOutput() {
  return {
    type: scalar("string", "icecast"),
    server: scalar("string", ""),
    port: scalar("int", 8000),
    mountpoint: scalar("string", ""),
    username: scalar("string", "source"),
    password: scalar("string", ""),
  };
}

function makeRepeaterCard(device, ch, idx) {
  const card = makeEl("div", "card");

  const top = makeEl("div", "card-top");
  const nameInput = document.createElement("input");
  nameInput.className = "name-input";
  nameInput.type = "text";
  nameInput.placeholder = `Frequency ${idx + 1}`;
  nameInput.value = scalarGet(ch, "label", "");
  nameInput.oninput = () => scalarSet(ch, "label", "string", nameInput.value);
  top.appendChild(nameInput);
  const removeBtn = makeEl("button", "remove-btn", "✕");
  removeBtn.title = "Remove this frequency";
  removeBtn.onclick = () => {
    if (findUdpOutput(ch)) stopListening(channelLivePort(ch, idx));
    device.channels.splice(idx, 1);
    renderRepeatersTab();
  };
  top.appendChild(removeBtn);
  card.appendChild(top);

  const freqRow = makeEl("div", "freq-row");
  const freqInput = document.createElement("input");
  freqInput.className = "freq-input";
  freqInput.type = "number";
  freqInput.step = "any";
  freqInput.value = scalarGet(ch, "freq", 0);
  freqInput.oninput = () => {
    const n = parseFloat(freqInput.value);
    scalarSet(ch, "freq", "float", Number.isNaN(n) ? 0 : n);
  };
  freqRow.appendChild(freqInput);
  freqRow.appendChild(makeEl("span", "unit", "MHz"));
  const modSelect = document.createElement("select");
  modSelect.className = "mod-select";
  [["nfm", "NFM (FM voice)"], ["am", "AM"]].forEach(([value, label]) => {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    modSelect.appendChild(opt);
  });
  // RTLSDR-Airband defaults to AM when the field is absent - reflect that
  // truthfully instead of silently writing "nfm" into a config that never had it.
  modSelect.value = scalarGet(ch, "modulation", "am");
  modSelect.onchange = () => scalarSet(ch, "modulation", "string", modSelect.value);
  freqRow.appendChild(modSelect);
  card.appendChild(freqRow);

  const fieldsWrap = makeEl("div", "card-fields");
  fieldsWrap.appendChild(makeSquelchField(ch));
  fieldsWrap.appendChild(makeNotchField(ch));
  card.appendChild(fieldsWrap);

  if (!Array.isArray(ch.outputs)) ch.outputs = [];
  const freqNow = scalarGet(ch, "freq", 0);
  if (ch.outputs.length === 0) ch.outputs.push(makeDefaultFileOutput(nameInput.value || `Frequency ${idx + 1}`, freqNow));

  // File and Icecast are independent toggles, not either/or - the engine
  // happily writes both from one channel (see the "+N more outputs" note
  // elsewhere for other output types, e.g. the live-listening udp_stream one).
  const findOutput = (type) => ch.outputs.find((o) => scalarGet(o, "type", "") === type);
  const fileOutput = findOutput("file");
  const icecastOutput = findOutput("icecast");

  const typeRow = makeEl("div", "output-type-row");
  const fileBtn = document.createElement("button");
  fileBtn.type = "button";
  fileBtn.textContent = "Record to file";
  fileBtn.className = fileOutput ? "selected" : "";
  fileBtn.onclick = () => {
    if (fileOutput) ch.outputs.splice(ch.outputs.indexOf(fileOutput), 1);
    else ch.outputs.push(makeDefaultFileOutput(nameInput.value || `Frequency ${idx + 1}`, freqNow));
    renderRepeatersTab();
  };
  const icecastBtn = document.createElement("button");
  icecastBtn.type = "button";
  icecastBtn.textContent = "Stream to Icecast";
  icecastBtn.className = icecastOutput ? "selected" : "";
  icecastBtn.onclick = () => {
    if (icecastOutput) ch.outputs.splice(ch.outputs.indexOf(icecastOutput), 1);
    else ch.outputs.push(makeDefaultIcecastOutput());
    renderRepeatersTab();
  };
  typeRow.appendChild(fileBtn);
  typeRow.appendChild(icecastBtn);
  card.appendChild(typeRow);

  const recognizedCount = (fileOutput ? 1 : 0) + (icecastOutput ? 1 : 0) + (findUdpOutput(ch) ? 1 : 0);
  if (ch.outputs.length > recognizedCount) {
    card.appendChild(makeEl("p", "muted", `+${ch.outputs.length - recognizedCount} more output(s) on this channel — edit in Advanced tab`));
  }

  if (fileOutput) {
    const fileFields = makeEl("div", "card-fields");
    fileFields.appendChild(makeTextField("Directory", fileOutput, "directory", true));
    fileFields.appendChild(makeTextField("Filename prefix", fileOutput, "filename_template", true));
    fileFields.appendChild(makeNumberField("End a clip after silence of · s", fileOutput, "split_max_idle_time", "float", 0.5));
    fileFields.appendChild(makeNumberField("Discard blips shorter than · s (0 = keep all)", fileOutput, "split_tx_drop_shorter_than", "float", 0));
    const resetRow = makeEl("div", "field full");
    const resetBtn = document.createElement("button");
    resetBtn.type = "button";
    resetBtn.textContent = "↻ Use frequency-based directory + filename";
    resetBtn.title = "Recomputes Directory and Filename prefix from this card's current frequency and name - only runs when you click it, never silently";
    resetBtn.onclick = () => {
      ch.outputs[ch.outputs.indexOf(fileOutput)] = makeDefaultFileOutput(nameInput.value || `Frequency ${idx + 1}`, freqNow);
      renderRepeatersTab();
    };
    resetRow.appendChild(resetBtn);
    fileFields.appendChild(resetRow);
    card.appendChild(fileFields);
  }

  if (icecastOutput) {
    const icecastFields = makeEl("div", "card-fields");
    icecastFields.appendChild(makeTextField("Icecast server", icecastOutput, "server", true));
    icecastFields.appendChild(makeNumberField("Port", icecastOutput, "port", "int"));
    icecastFields.appendChild(makeTextField("Mountpoint", icecastOutput, "mountpoint"));
    icecastFields.appendChild(makeTextField("Username", icecastOutput, "username"));
    icecastFields.appendChild(makeTextField("Password", icecastOutput, "password"));
    card.appendChild(icecastFields);
  }

  const liveBlock = makeEl("div", "live-block");
  const liveLabel = document.createElement("label");
  const liveToggle = document.createElement("input");
  liveToggle.type = "checkbox";
  liveToggle.checked = !!findUdpOutput(ch);
  liveLabel.appendChild(liveToggle);
  liveLabel.append(" Enable live listening (adds a UDP output — needs Save + Restart to take effect)");
  liveToggle.onchange = () => { setLiveEnabled(ch, idx, liveToggle.checked); renderRepeatersTab(); };
  liveBlock.appendChild(liveLabel);

  if (findUdpOutput(ch)) {
    const port = channelLivePort(ch, idx);
    const existingSession = liveSessions[port];
    const controls = makeEl("div", "live-controls");

    const listenBtn = document.createElement("button");
    listenBtn.type = "button";
    listenBtn.textContent = existingSession ? "Stop listening" : "Listen live";

    const volume = document.createElement("input");
    volume.type = "range";
    volume.min = "0";
    volume.max = "1";
    volume.step = "0.01";
    volume.value = existingSession ? existingSession.lastVolume : 0.8;

    const muteLabel = document.createElement("label");
    const muteCb = document.createElement("input");
    muteCb.type = "checkbox";
    muteCb.checked = existingSession ? existingSession.muted : false;
    muteLabel.appendChild(muteCb);
    muteLabel.append(" Mute");

    const statusEl = makeEl("span", "muted live-status", existingSession ? (existingSession.gotAudio ? "Live" : "Buffering…") : "Live listening off");
    if (existingSession) existingSession.statusEl = statusEl;

    listenBtn.onclick = () => {
      if (liveSessions[port]) {
        stopListening(port);
      } else {
        startListening(port, parseFloat(volume.value), muteCb.checked, statusEl);
      }
      renderRepeatersTab();
    };
    volume.oninput = () => {
      const s = liveSessions[port];
      if (!s) return;
      s.lastVolume = parseFloat(volume.value);
      s.gainNode.gain.value = s.muted ? 0 : s.lastVolume;
    };
    muteCb.onchange = () => {
      const s = liveSessions[port];
      if (!s) return;
      s.muted = muteCb.checked;
      s.gainNode.gain.value = s.muted ? 0 : s.lastVolume;
    };

    controls.appendChild(listenBtn);
    controls.appendChild(makeEl("span", "muted", "Volume"));
    controls.appendChild(volume);
    controls.appendChild(muteLabel);
    controls.appendChild(statusEl);
    liveBlock.appendChild(controls);
  }
  card.appendChild(liveBlock);

  return card;
}

function renderRepeatersTab() {
  const device = normalizeDevice();

  const grid = document.getElementById("device-grid");
  grid.innerHTML = "";
  grid.appendChild(makeDeviceField("Device index", device, "index", "int"));
  grid.appendChild(makeDeviceField("Gain · dB", device, "gain", "float"));
  grid.appendChild(makeDeviceField("Center frequency · MHz", device, "centerfreq", "float"));
  grid.appendChild(makeDeviceField("Correction · ppm", device, "correction", "int"));

  const cardsEl = document.getElementById("repeater-cards");
  cardsEl.innerHTML = "";
  device.channels.forEach((ch, idx) => cardsEl.appendChild(makeRepeaterCard(device, ch, idx)));
}

document.getElementById("btn-add-frequency").addEventListener("click", () => {
  const device = normalizeDevice();
  const idx = device.channels.length;
  device.channels.push({
    freq: scalar("float", 0),
    modulation: scalar("string", "nfm"),
    outputs: [makeDefaultFileOutput(`Frequency ${idx + 1}`, 0)],
  });
  renderRepeatersTab();
});

// ================================================================
// Advanced tab: generic recursive tree editor (fallback for anything
// the Repeaters tab doesn't model: multiple devices, mixers, scan mode, ...)
// ================================================================
function getParent(root, path) {
  let obj = root;
  for (let i = 0; i < path.length - 1; i++) obj = obj[path[i]];
  return obj;
}
function setAt(root, path, value) {
  if (path.length === 0) return;
  getParent(root, path)[path[path.length - 1]] = value;
}
function deleteAt(root, path) {
  const parent = getParent(root, path);
  const last = path[path.length - 1];
  if (Array.isArray(parent)) parent.splice(last, 1);
  else delete parent[last];
}
function getAtPath(root, path) {
  let obj = root;
  for (const p of path) obj = obj[p];
  return obj;
}

function renderRoot() {
  const container = document.getElementById("visual-editor");
  container.innerHTML = "";
  renderObject(container, configData, [], "config root");
}

function renderObject(container, obj, path, label) {
  const group = makeEl("div", "node-group");
  group.appendChild(makeEl("div", "node-title", label));
  renderObjectBody(group, obj, path);
  container.appendChild(group);
}

function renderObjectBody(container, obj, path) {
  Object.keys(obj).forEach((key) => {
    const value = obj[key];
    const childPath = [...path, key];
    if (isScalar(value)) {
      renderScalarRow(container, key, value, childPath);
    } else if (isPlainObject(value) || Array.isArray(value)) {
      const wrapper = makeEl("div");
      const wrapTitle = makeEl("div", "node-title");
      const nameSpan = makeEl("span", null, key + (Array.isArray(value) ? ` [${value.length}]` : ""));
      const removeBtn = makeEl("button", "remove-btn", "✕");
      removeBtn.onclick = () => { deleteAt(configData, childPath); renderRoot(); };
      wrapTitle.appendChild(nameSpan);
      wrapTitle.appendChild(removeBtn);
      wrapper.appendChild(wrapTitle);
      if (Array.isArray(value)) renderArrayBody(wrapper, value, childPath);
      else renderObjectBody(wrapper, value, childPath);
      container.appendChild(wrapper);
    }
  });
  container.appendChild(makeAddFieldRow(path));
}

function renderArrayBody(container, arr, path) {
  arr.forEach((item, idx) => {
    const itemPath = [...path, idx];
    const itemWrapper = makeEl("div", "list-item");
    const header = makeEl("div", "list-item-header");
    header.appendChild(makeEl("span", null, `#${idx}`));
    const removeBtn = makeEl("button", "remove-btn", "✕");
    removeBtn.onclick = () => { deleteAt(configData, itemPath); renderRoot(); };
    header.appendChild(removeBtn);
    itemWrapper.appendChild(header);
    if (isScalar(item)) renderScalarRow(itemWrapper, null, item, itemPath, true);
    else if (isPlainObject(item)) renderObjectBody(itemWrapper, item, itemPath);
    else if (Array.isArray(item)) renderArrayBody(itemWrapper, item, itemPath);
    container.appendChild(itemWrapper);
  });

  const addRow = makeEl("div", "add-row");
  const addBtn = makeEl("button", null, "+ Add item");
  addBtn.onclick = () => {
    const clone = arr.length > 0 ? JSON.parse(JSON.stringify(arr[arr.length - 1])) : {};
    arr.push(clone);
    renderRoot();
  };
  addRow.appendChild(addBtn);
  container.appendChild(addRow);
}

function renderScalarRow(container, key, scalarVal, path, isListScalar) {
  const row = makeEl("div", "node-row");
  if (!isListScalar) row.appendChild(makeEl("span", "key-label", key));

  let input;
  if (scalarVal.type === "bool") {
    input = document.createElement("input");
    input.type = "checkbox";
    input.checked = !!scalarVal.value;
    input.onchange = () => { scalarVal.value = input.checked; };
  } else if (scalarVal.type === "int" || scalarVal.type === "float") {
    input = document.createElement("input");
    input.type = "number";
    input.step = scalarVal.type === "int" ? "1" : "any";
    input.value = scalarVal.value;
    input.oninput = () => {
      const n = scalarVal.type === "int" ? parseInt(input.value, 10) : parseFloat(input.value);
      scalarVal.value = Number.isNaN(n) ? 0 : n;
    };
  } else {
    input = document.createElement("input");
    input.type = "text";
    input.value = scalarVal.value === null ? "" : scalarVal.value;
    input.oninput = () => { scalarVal.value = input.value; };
  }
  row.appendChild(input);

  const removeBtn = makeEl("button", "remove-btn", "✕");
  removeBtn.onclick = () => { deleteAt(configData, path); renderRoot(); };
  row.appendChild(removeBtn);
  container.appendChild(row);
}

function makeAddFieldRow(path) {
  const addRow = makeEl("div", "add-row");
  const keyInput = document.createElement("input");
  keyInput.type = "text";
  keyInput.placeholder = "field name";
  const typeSelect = document.createElement("select");
  ["String", "Integer", "Float", "Boolean", "Group", "List"].forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t;
    opt.textContent = t;
    typeSelect.appendChild(opt);
  });
  const addBtn = document.createElement("button");
  addBtn.textContent = "+ Add field";
  addBtn.onclick = () => {
    const key = keyInput.value.trim();
    if (!key) return;
    const target = path.length === 0 ? configData : getAtPath(configData, path);
    if (Object.prototype.hasOwnProperty.call(target, key)) {
      alert(`Field "${key}" already exists`);
      return;
    }
    const defaults = {
      String: scalar("string", ""),
      Integer: scalar("int", 0),
      Float: scalar("float", 0.0),
      Boolean: scalar("bool", false),
      Group: {},
      List: [],
    };
    target[key] = defaults[typeSelect.value];
    renderRoot();
  };
  addRow.appendChild(keyInput);
  addRow.appendChild(typeSelect);
  addRow.appendChild(addBtn);
  return addRow;
}

// ================================================================
// Config file load/save (shared by Repeaters + Advanced + Raw tabs)
// ================================================================
async function loadConfigList() {
  const data = await api("/api/configs");
  const select = document.getElementById("config-select");
  select.innerHTML = "";
  data.files.forEach((f) => {
    const opt = document.createElement("option");
    opt.value = f;
    opt.textContent = f;
    if (f === data.active) opt.selected = true;
    select.appendChild(opt);
  });
}

async function loadConfig() {
  stopAllListening();
  const data = await api("/api/config");
  configData = data.data || {};
  rawText = data.raw || "";
  document.getElementById("raw-editor").value = rawText;
  if (data.error) setMsg("save-msg", `Parse error in saved file: ${data.error}`, true);
  renderRepeatersTab();
  renderRoot();
}

document.getElementById("config-select").addEventListener("change", async (e) => {
  await api("/api/configs/select", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filename: e.target.value }),
  });
  await loadConfig();
});

document.getElementById("btn-new-config").addEventListener("click", async () => {
  const name = window.prompt("New config filename (e.g. my_station.conf):");
  if (!name) return;
  try {
    await api("/api/configs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: name }),
    });
    await loadConfigList();
    const filename = name.endsWith(".conf") ? name : name + ".conf";
    document.getElementById("config-select").value = filename;
    await api("/api/configs/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename }),
    });
    await loadConfig();
  } catch (err) {
    alert(err.message);
  }
});

// Shared by the header Save button and the Start/Restart buttons, which save
// first - restarting the engine against a stale on-disk config is never what
// you want, and saving unchanged content back is harmless.
async function saveConfig() {
  const data = await api("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ data: configData }),
  });
  rawText = data.raw;
  document.getElementById("raw-editor").value = rawText;
  if (data.comments_backup) {
    alert(`This config had comments inside it, which saving from this tab can't keep (the ones at the top are kept). The original, comments and all, was saved as ${data.comments_backup} next to it.`);
  }
}

document.getElementById("btn-save").addEventListener("click", async () => {
  try {
    await saveConfig();
    setMsg("save-msg", "Saved", false);
  } catch (err) {
    setMsg("save-msg", err.message, true);
  }
});

document.getElementById("btn-validate-raw").addEventListener("click", async () => {
  const raw = document.getElementById("raw-editor").value;
  try {
    const res = await api("/api/config/validate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw }),
    });
    setMsg("raw-save-msg", res.ok ? "Valid syntax" : res.error, !res.ok);
  } catch (err) {
    setMsg("raw-save-msg", err.message, true);
  }
});

document.getElementById("btn-save-raw").addEventListener("click", async () => {
  const raw = document.getElementById("raw-editor").value;
  try {
    await api("/api/config/raw", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw }),
    });
    setMsg("raw-save-msg", "Saved", false);
    await loadConfig();
  } catch (err) {
    setMsg("raw-save-msg", err.message, true);
  }
});

// ================================================================
// Recordings tab
// ================================================================
function formatBytes(n) {
  if (n > 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
  return (n / 1024).toFixed(0) + " KB";
}

async function fetchAndRenderRecordings() {
  const list = document.getElementById("recordings-list");
  const meta = document.getElementById("recordings-meta");
  list.textContent = "Loading…";
  try {
    const data = await api("/api/recordings");
    if (!data.exists) {
      meta.textContent = `Folder does not exist yet: ${data.base_dir} (it's created automatically once recording starts)`;
    } else {
      meta.textContent = `${data.recordings.length} clip(s) in ${data.base_dir}`;
    }
    list.innerHTML = "";
    if (data.recordings.length === 0) {
      list.appendChild(makeEl("p", "muted", "No recordings yet."));
      return;
    }
    let lastDate = null;
    data.recordings.forEach((r) => {
      if (r.date !== lastDate) {
        list.appendChild(makeEl("h3", null, r.date));
        lastDate = r.date;
      }
      const row = makeEl("div", "clip");
      const info = makeEl("div", "clip-info");
      info.appendChild(makeEl("strong", null, r.name));
      info.appendChild(makeEl("small", null, `${formatBytes(r.bytes)} · ${new Date(r.mtime * 1000).toLocaleTimeString()}`));
      row.appendChild(info);
      const audio = document.createElement("audio");
      audio.controls = true;
      audio.preload = "none";
      audio.src = "/audio/" + r.path.split("/").map(encodeURIComponent).join("/");
      row.appendChild(audio);
      const link = document.createElement("a");
      link.href = audio.src;
      link.download = r.name;
      link.textContent = "Download";
      row.appendChild(link);
      const deleteBtn = document.createElement("button");
      deleteBtn.className = "danger";
      deleteBtn.textContent = "Delete";
      deleteBtn.onclick = async () => {
        if (!confirm(`Delete "${r.name}"? This cannot be undone.`)) return;
        try {
          await api(`/api/recordings/${r.path.split("/").map(encodeURIComponent).join("/")}`, { method: "DELETE" });
          fetchAndRenderRecordings();
        } catch (err) {
          alert(err.message);
        }
      };
      row.appendChild(deleteBtn);
      list.appendChild(row);
    });
  } catch (err) {
    list.textContent = "";
    meta.textContent = err.message;
  }
}

document.getElementById("btn-refresh-recordings").addEventListener("click", fetchAndRenderRecordings);
document.getElementById("btn-open-recordings-dir").addEventListener("click", async () => {
  try {
    await api("/api/recordings/open", { method: "POST" });
  } catch (err) {
    alert(err.message);
  }
});
document.getElementById("btn-save-recordings-dir").addEventListener("click", async () => {
  const input = document.getElementById("recordings-dir");
  try {
    const saved = await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ recordings_dir: input.value }),
    });
    input.value = lastKnownRecordingsDir = saved.recordings_dir;
  } catch (err) {
    alert(err.message);
  }
  fetchAndRenderRecordings();
});

// ================================================================
// Net sessions
// ================================================================
function formatClock(timestamp) {
  // "20261221_071503" -> "07:15:03"
  const t = timestamp.split("_")[1];
  return `${t.slice(0, 2)}:${t.slice(2, 4)}:${t.slice(4, 6)}`;
}

function formatDuration(seconds) {
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rest = String(s % 60).padStart(2, "0");
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m ${rest}s`;
}

function audioUrl(rel) {
  return "/audio/" + rel.split("/").map(encodeURIComponent).join("/");
}

async function findSessions() {
  const date = document.getElementById("session-date").value;
  const gap = parseFloat(document.getElementById("session-gap").value) || 60;
  const meta = document.getElementById("sessions-meta");
  const list = document.getElementById("sessions-list");
  if (!date) { meta.textContent = "Pick a date first."; return; }
  meta.textContent = "Measuring clips\u2026 (a busy day can take a few seconds)";
  list.innerHTML = "";
  try {
    await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_gap_seconds: gap }),
    });
    const data = await api(`/api/sessions?date=${encodeURIComponent(date)}&gap=${gap}`);
    if (!data.ffmpeg) {
      meta.textContent = "Merging needs ffmpeg. Run: pip install -r requirements.txt (or install ffmpeg on this machine), then restart the GUI.";
      return;
    }
    if (data.sessions.length === 0) {
      meta.textContent = "No stretch of two or more transmissions on this date at this gap setting.";
      return;
    }
    meta.textContent = `${data.sessions.length} session(s) found. Original clips are always kept; merging only adds a new file.`;
    data.sessions.forEach((s) => list.appendChild(makeSessionRow(s)));
  } catch (err) {
    meta.textContent = err.message;
  }
}

function makeSessionRow(session) {
  const wrapper = makeEl("div", "session");
  const row = makeEl("div", "clip");
  wrapper.appendChild(row);
  const info = makeEl("div", "clip-info");
  info.appendChild(makeEl("strong", null, `${session.dir || "(recordings folder)"} \u00b7 ${formatClock(session.first_timestamp)} \u2192 ${formatClock(session.last_timestamp)}`));
  info.appendChild(makeEl("small", null,
    `${session.clip_count} transmissions \u00b7 ${formatDuration(session.speech_seconds)} of speech over ${formatDuration(session.span_seconds)}`));
  row.appendChild(info);

  if (session.merged) {
    const audio = document.createElement("audio");
    audio.controls = true;
    audio.preload = "none";
    audio.src = audioUrl(session.output);
    row.appendChild(audio);
    const timing = document.createElement("a");
    timing.href = audioUrl(session.output.replace(/\.mp3$/, ".json"));
    timing.textContent = "Timing (JSON)";
    timing.title = "Where each transmission sits in the merged file, with its original timestamp - for lining up a transcript";
    row.appendChild(timing);
    wrapper.appendChild(makeTranscriptionBlock(session));
  } else {
    const mergeBtn = document.createElement("button");
    mergeBtn.className = "primary";
    mergeBtn.textContent = "Merge";
    mergeBtn.onclick = async () => {
      mergeBtn.disabled = true;
      mergeBtn.textContent = "Merging\u2026";
      try {
        await api("/api/sessions/merge", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ clips: session.clips }),
        });
        findSessions();
        fetchAndRenderRecordings();
      } catch (err) {
        alert(err.message);
        mergeBtn.disabled = false;
        mergeBtn.textContent = "Merge";
      }
    };
    row.appendChild(mergeBtn);
  }
  return wrapper;
}

// ================================================================
// Transcription
// ================================================================
const DENOISE_ORDER = ["off", "light", "strong"];
let transcriptionJobs = [];
let transcriptionPollTimer = null;
const finishedJobIds = new Set();

function makeTranscriptionBlock(session) {
  const block = makeEl("div", "transcription");
  block.dataset.session = session.output;

  const actions = makeEl("div", "button-row");
  const transcribeBtn = makeEl("button", null, "Transcribe");
  transcribeBtn.onclick = () => submitTranscription(session.output, [document.getElementById("denoise").value]);
  const compareBtn = makeEl("button", null, "Compare denoise");
  compareBtn.title = "Transcribes twice - denoise off, and the level chosen above (Light if that's Off) - and shows them side by side";
  compareBtn.onclick = () => {
    const level = document.getElementById("denoise").value;
    submitTranscription(session.output, ["off", level === "off" ? "light" : level]);
  };
  actions.appendChild(transcribeBtn);
  actions.appendChild(compareBtn);

  const viewer = makeEl("div", "transcript-view");
  for (const task of ["transcribe", "translate"]) {
    const variants = session.transcripts.filter((t) => t.task === task);
    if (!variants.length) continue;
    const label = task === "translate" ? "English translation" : "transcript";
    const viewBtn = makeEl("button", null, variants.length > 1 ? `View ${label}s side by side` : `View ${label}`);
    viewBtn.onclick = () => {
      if (viewer.dataset.showing === task) { viewer.innerHTML = ""; viewer.dataset.showing = ""; return; }
      viewer.dataset.showing = task;
      renderTranscripts(viewer, variants);
    };
    actions.appendChild(viewBtn);
  }

  block.appendChild(actions);
  block.appendChild(makeEl("p", "muted transcription-status"));
  block.appendChild(viewer);
  updateTranscriptionStatus(block);
  return block;
}

async function renderTranscripts(viewer, variants) {
  viewer.textContent = "Loading\u2026";
  const sorted = [...variants].sort((a, b) => DENOISE_ORDER.indexOf(a.denoise) - DENOISE_ORDER.indexOf(b.denoise));
  try {
    const docs = await Promise.all(sorted.map((v) => fetch(audioUrl(v.json)).then((r) => r.json())));
    const table = makeEl("table", "transcript-table");
    const head = makeEl("tr");
    head.appendChild(makeEl("th", null, "Time"));
    sorted.forEach((v) => {
      const th = makeEl("th");
      const link = makeEl("a", null, `Denoise: ${v.denoise}`);
      link.href = audioUrl(v.txt);
      link.title = "Open as plain text";
      th.appendChild(link);
      head.appendChild(th);
    });
    table.appendChild(head);
    docs[0].transmissions.forEach((tx, i) => {
      const tr = makeEl("tr");
      tr.appendChild(makeEl("td", "transcript-time", formatClock(tx.original_timestamp)));
      docs.forEach((doc) => {
        const t = doc.transmissions[i] || {};
        const td = makeEl("td");
        td.appendChild(makeEl("span", "transcript-lang", t.language || ""));
        td.appendChild(document.createTextNode(" " + (t.text || "(nothing recognized)")));
        tr.appendChild(td);
      });
      table.appendChild(tr);
    });
    viewer.innerHTML = "";
    viewer.appendChild(table);
  } catch (err) {
    viewer.textContent = err.message;
  }
}

function updateTranscriptionStatus(block) {
  const status = block.querySelector(".transcription-status");
  const jobs = transcriptionJobs.filter((j) => j.session === block.dataset.session);
  const active = jobs.filter((j) => j.status === "queued" || j.status === "running");
  const failed = jobs.filter((j) => j.status === "error").slice(-1)[0];
  if (active.length) {
    status.className = "muted transcription-status";
    status.textContent = active.map((j) => `Denoise ${j.denoise}: ${j.message}`).join(" \u00b7 ");
  } else if (failed) {
    status.className = "save-msg error transcription-status";
    status.textContent = `Transcription failed: ${failed.message}`;
  } else {
    status.textContent = "";
  }
}

async function submitTranscription(sessionRel, levels) {
  try {
    for (const denoise of levels) {
      await api("/api/transcription/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session: sessionRel, denoise }),
      });
    }
  } catch (err) {
    alert(err.message);
  }
  pollTranscription();
}

async function pollTranscription() {
  clearTimeout(transcriptionPollTimer);
  try {
    const data = await api("/api/transcription");
    transcriptionJobs = data.jobs;
    showTranscriptionMeta(data);
    document.querySelectorAll(".transcription").forEach(updateTranscriptionStatus);

    const newlyDone = data.jobs.filter((j) => j.status === "done" && !finishedJobIds.has(j.id));
    newlyDone.forEach((j) => finishedJobIds.add(j.id));
    if (newlyDone.length && document.getElementById("sessions-list").children.length) findSessions();

    if (data.jobs.some((j) => j.status === "queued" || j.status === "running")) {
      transcriptionPollTimer = setTimeout(pollTranscription, 2000);
    }
  } catch (_err) {
    transcriptionPollTimer = setTimeout(pollTranscription, 5000);
  }
}

function showTranscriptionMeta(data) {
  const meta = document.getElementById("transcription-meta");
  const model = document.getElementById("whisper-model").value;
  const notes = [];
  if (!data.available) {
    notes.push("Transcription isn't installed \u2014 run pip install -r requirements.txt, then restart the GUI.");
  } else if (!data.model_downloaded) {
    notes.push(`The ${model} speech model downloads by itself the first time you transcribe (once; up to ~3 GB for large-v3, ~1.6 GB for large-v3-turbo).`);
  }
  if (document.getElementById("whisper-task").value === "translate" && model === "large-v3-turbo") {
    notes.push("large-v3-turbo was trained without translation data and translates poorly \u2014 pick medium or large-v3 to translate.");
  }
  meta.textContent = notes.join(" ");
}

async function saveTranscriptionSetting(body) {
  try {
    await api("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch (err) {
    alert(err.message);
    loadSettings();
  }
  pollTranscription();
}

document.getElementById("whisper-model").addEventListener("change", (e) => saveTranscriptionSetting({ whisper_model: e.target.value }));
document.getElementById("whisper-task").addEventListener("change", (e) => saveTranscriptionSetting({ whisper_task: e.target.value }));
document.getElementById("denoise").addEventListener("change", (e) => saveTranscriptionSetting({ denoise: e.target.value }));
document.getElementById("whisper-languages").addEventListener("change", (e) => {
  const langs = e.target.value.split(/[\s,]+/).map((s) => s.trim().toLowerCase()).filter(Boolean);
  saveTranscriptionSetting({ whisper_languages: langs });
});

// ================================================================
// Transcript search
// ================================================================
const searchPlayer = new Audio();
let searchStopAt = null;
searchPlayer.addEventListener("timeupdate", () => {
  if (searchStopAt !== null && searchPlayer.currentTime >= searchStopAt) {
    searchPlayer.pause();
    searchStopAt = null;
  }
});

function playTransmission(hit) {
  const src = audioUrl(hit.session);
  const seek = () => {
    searchPlayer.currentTime = hit.offset_seconds;
    searchStopAt = hit.offset_seconds + hit.duration_seconds;
    searchPlayer.play();
  };
  if (searchPlayer.dataset.src === src) return seek();
  searchPlayer.dataset.src = src;
  searchPlayer.src = src;
  searchPlayer.addEventListener("loadedmetadata", seek, { once: true });
}

function formatDate(timestamp) {
  const d = timestamp.split("_")[0];
  return `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}`;
}

// Highlights only an exact (case-insensitive) occurrence; a hit found by the
// space-insensitive callsign match is shown without a highlight.
function highlightedText(text, query) {
  const frag = document.createDocumentFragment();
  const at = query ? text.toLowerCase().indexOf(query.toLowerCase()) : -1;
  if (at < 0) {
    frag.appendChild(document.createTextNode(text));
    return frag;
  }
  frag.appendChild(document.createTextNode(text.slice(0, at)));
  frag.appendChild(makeEl("mark", null, text.slice(at, at + query.length)));
  frag.appendChild(document.createTextNode(text.slice(at + query.length)));
  return frag;
}

function makeSearchHit(hit, query) {
  const row = makeEl("div", "clip search-hit");
  const info = makeEl("div", "clip-info");
  const freq = hit.session.split("/")[0];
  info.appendChild(makeEl("small", null,
    `${formatDate(hit.original_timestamp)} ${formatClock(hit.original_timestamp)} \u00b7 ${freq}${hit.task === "translate" ? " \u00b7 English translation" : ""}`));
  const line = makeEl("div", "search-text");
  line.appendChild(makeEl("span", "transcript-lang", hit.language || ""));
  line.appendChild(document.createTextNode(" "));
  line.appendChild(highlightedText(hit.text, query));
  info.appendChild(line);
  row.appendChild(info);

  const actions = makeEl("div", "button-row");
  const play = makeEl("button", null, "\u25b6 Play");
  play.title = "Plays just this transmission from the merged session";
  play.onclick = () => playTransmission(hit);
  const showNet = makeEl("button", null, "Show net");
  showNet.onclick = () => {
    document.getElementById("session-date").value = formatDate(hit.original_timestamp);
    findSessions().then(() => document.getElementById("sessions-list").scrollIntoView({ behavior: "smooth" }));
  };
  actions.appendChild(play);
  actions.appendChild(showNet);
  row.appendChild(actions);
  return row;
}

document.getElementById("search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const query = document.getElementById("search-query").value.trim();
  const meta = document.getElementById("search-meta");
  const list = document.getElementById("search-results");
  list.innerHTML = "";
  if (!query) { meta.textContent = ""; return; }
  const params = new URLSearchParams({ q: query });
  const from = document.getElementById("search-from").value;
  const to = document.getElementById("search-to").value;
  if (from) params.set("from", from);
  if (to) params.set("to", to);
  meta.textContent = "Searching\u2026";
  try {
    const data = await api("/api/search?" + params);
    meta.textContent = data.hits.length
      ? `${data.hits.length} transmission(s)${data.limit_reached ? " \u2014 showing the newest 200; narrow the dates to see older ones" : ""}.`
      : "No transcribed transmission mentions that. Only nets you've transcribed are searched.";
    data.hits.forEach((hit) => list.appendChild(makeSearchHit(hit, query)));
  } catch (err) {
    meta.textContent = err.message;
  }
});

document.getElementById("btn-find-sessions").addEventListener("click", findSessions);
document.getElementById("session-date").value = (() => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
})();

// ================================================================
// Tabs
// ================================================================
// ================================================================
// Activity tab
// ================================================================
const LEVEL_FLOOR_DBFS = -80;
let activityLiveTimer = null;
let activityHistoryTimer = null;

function startActivityPolling() {
  stopActivityPolling();
  refreshLiveLevels();
  refreshActivityHistory();
  activityLiveTimer = setInterval(refreshLiveLevels, 1500);
  activityHistoryTimer = setInterval(refreshActivityHistory, 60000);
}
function stopActivityPolling() {
  clearInterval(activityLiveTimer);
  clearInterval(activityHistoryTimer);
}

function levelPercent(dbfs) {
  if (dbfs === null || dbfs === undefined) return 0;
  return Math.max(0, Math.min(100, (dbfs - LEVEL_FLOOR_DBFS) / -LEVEL_FLOOR_DBFS * 100));
}

function makeLevelRow(ch) {
  const row = makeEl("div", "level-row" + (ch.open ? " open" : ""));
  const name = makeEl("div", "level-name");
  name.appendChild(makeEl("strong", null, ch.label || ch.freq));
  name.appendChild(makeEl("small", null, ch.label ? `${ch.freq} MHz` : "MHz"));
  row.appendChild(name);
  const meter = makeEl("div", "level-meter");
  meter.title = `signal ${ch.signal_dbfs} dBFS \u00b7 noise ${ch.noise_dbfs} dBFS` + (ch.squelch_dbfs !== null ? ` \u00b7 squelch opens at ${ch.squelch_dbfs} dBFS` : "");
  const noise = makeEl("div", "level-noise");
  noise.style.width = levelPercent(ch.noise_dbfs) + "%";
  const signal = makeEl("div", "level-signal");
  signal.style.width = levelPercent(ch.signal_dbfs) + "%";
  meter.appendChild(noise);
  meter.appendChild(signal);
  if (ch.squelch_dbfs !== null) {
    const mark = makeEl("div", "level-squelch");
    mark.style.left = levelPercent(ch.squelch_dbfs) + "%";
    meter.appendChild(mark);
  }
  row.appendChild(meter);
  row.appendChild(makeEl("span", "level-badge", ch.open ? "ON AIR" : `${Math.round(ch.signal_dbfs ?? LEVEL_FLOOR_DBFS)} dBFS`));
  return row;
}

async function enableLiveLevels(path) {
  configData.stats_filepath = scalar("string", path);
  configData.stats_update_interval = scalar("float", 1.0);
  try {
    await saveConfig();
    alert("Live levels are turned on in this config. Press Restart (or Start) for the engine to begin writing them.");
  } catch (err) {
    alert(err.message);
  }
  refreshLiveLevels();
}

async function refreshLiveLevels() {
  const box = document.getElementById("live-levels");
  const meta = document.getElementById("live-levels-meta");
  let data;
  try {
    data = await api("/api/activity/live");
  } catch (err) {
    meta.textContent = err.message;
    return;
  }
  box.innerHTML = "";
  if (!data.stats_path) {
    meta.textContent = "";
    box.appendChild(makeEl("p", "muted", "See each frequency's signal against its squelch level as it happens. This asks the engine to write its levels to a small file every second."));
    const btn = makeEl("button", "primary", "Turn on live levels");
    btn.onclick = () => enableLiveLevels(data.suggested_path);
    box.appendChild(btn);
    return;
  }
  if (!data.running) {
    meta.textContent = "Engine stopped";
  } else if (data.age_seconds === null) {
    meta.textContent = "Waiting for the engine's first update\u2026 (needs a Restart after turning this on)";
  } else if (data.age_seconds > 20) {
    meta.textContent = `No update for ${Math.round(data.age_seconds)} s`;
  } else {
    meta.textContent = "Bar = signal \u00b7 shaded = noise \u00b7 line = squelch level";
  }
  if (data.running) data.channels.forEach((ch) => box.appendChild(makeLevelRow(ch)));
}

function stampToDate(stamp) {
  // Filenames are in the engine's clock: local time with localtime = true, else UTC.
  const y = +stamp.slice(0, 4), mo = +stamp.slice(4, 6) - 1, d = +stamp.slice(6, 8);
  const h = +stamp.slice(9, 11), mi = +stamp.slice(11, 13), s = +stamp.slice(13, 15);
  const local = configData.localtime && configData.localtime.value === true;
  return local ? new Date(y, mo, d, h, mi, s) : new Date(Date.UTC(y, mo, d, h, mi, s));
}

function timeAgo(date) {
  const minutes = Math.round((Date.now() - date.getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} days ago`;
}

function makeBars(values, labels, title) {
  const wrap = makeEl("div", "bars-wrap");
  wrap.appendChild(makeEl("small", "muted", title));
  const bars = makeEl("div", "bars");
  const max = Math.max(1, ...values);
  values.forEach((v, i) => {
    const bar = makeEl("div", "bar");
    bar.style.height = `${Math.max(v ? 6 : 2, (v / max) * 100)}%`;
    if (!v) bar.classList.add("empty");
    bar.title = `${labels[i]}: ${v}`;
    bars.appendChild(bar);
  });
  wrap.appendChild(bars);
  return wrap;
}

async function refreshActivityHistory() {
  const grid = document.getElementById("activity-history");
  let data;
  try {
    data = await api("/api/activity?days=14");
  } catch (err) {
    grid.textContent = err.message;
    return;
  }
  grid.innerHTML = "";
  if (!data.stations.length) {
    grid.appendChild(makeEl("p", "muted", "Nothing recorded yet. Frequencies appear here once they have a recordings folder."));
    return;
  }
  data.stations.forEach((s) => {
    const card = makeEl("div", "activity-card");
    card.appendChild(makeEl("strong", null, s.label ? `${s.label} \u00b7 ${s.station}` : s.station));
    const heard = s.last_heard ? `Last heard ${timeAgo(stampToDate(s.last_heard))}` : "Not heard in 14 days";
    card.appendChild(makeEl("p", "muted", `${heard} \u00b7 ${s.today} today \u00b7 ${s.week} this week`));
    const hours = [...Array(24).keys()].map((h) => `${String(h).padStart(2, "0")}:00`);
    card.appendChild(makeBars(s.hourly, hours, "By hour of day, last 7 days"));
    card.appendChild(makeBars(s.daily.map((d) => d.count), s.daily.map((d) => d.date), "Per day, last 14 days"));
    grid.appendChild(card);
  });
}

function activateTab(tabName) {
  const btn = document.querySelector(`.tab-btn[data-tab="${tabName}"]`);
  if (!btn) return;
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
  btn.classList.add("active");
  document.getElementById("tab-" + tabName).classList.add("active");
  if (tabName === "process") startLogPolling();
  else stopLogPolling();
  // Repeaters and Advanced both edit the same configData in place, but each
  // only re-renders itself on its own edits - re-render whichever tab we're
  // entering so it picks up changes made from the other one.
  if (tabName === "activity") startActivityPolling();
  else stopActivityPolling();
  if (tabName === "recordings") { fetchAndRenderRecordings(); pollTranscription(); }
  else if (tabName === "process") refreshStorage();
  else if (tabName === "repeaters") renderRepeatersTab();
  else if (tabName === "advanced") renderRoot();
}

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => activateTab(btn.dataset.tab));
});

// Inline links (e.g. "See Help for how to pick a center frequency") that jump
// straight to another tab instead of naming it and leaving you to find it.
document.querySelectorAll("[data-tab-link]").forEach((link) => {
  link.addEventListener("click", (e) => {
    e.preventDefault();
    activateTab(link.dataset.tabLink);
  });
});

// ================================================================
// Theme
// ================================================================
function applyTheme(theme) {
  if (theme === "light") {
    document.documentElement.dataset.theme = "light";
    document.getElementById("btn-theme-toggle").textContent = "☀️";
  } else {
    delete document.documentElement.dataset.theme;
    document.getElementById("btn-theme-toggle").textContent = "🌙";
  }
}

(function initTheme() {
  let saved = null;
  try { saved = localStorage.getItem("theme"); } catch (_e) { /* private browsing etc. */ }
  applyTheme(saved === "light" ? "light" : "dark");
})();

document.getElementById("btn-theme-toggle").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  applyTheme(next);
  try { localStorage.setItem("theme", next); } catch (_e) { /* ignore */ }
});

// ================================================================
// Process control
// ================================================================
async function loadSettings() {
  const data = await api("/api/settings");
  document.getElementById("binary-path").value = data.binary_path || "";
  document.getElementById("recordings-dir").value = data.recordings_dir || lastKnownRecordingsDir;
  document.getElementById("live-sample-rate").value = data.live_sample_rate || liveSampleRate;
  document.getElementById("session-gap").value = data.session_gap_seconds || 60;
  document.getElementById("whisper-model").value = data.whisper_model;
  document.getElementById("whisper-languages").value = (data.whisper_languages || []).join(", ");
  document.getElementById("whisper-task").value = data.whisper_task;
  document.getElementById("denoise").value = data.denoise;
  lastKnownRecordingsDir = data.recordings_dir || lastKnownRecordingsDir;
  liveSampleRate = data.live_sample_rate || liveSampleRate;
  livePortBase = data.live_port_base || livePortBase;
  showAccessStatus(data);
  document.getElementById("auto-restart-engine").checked = data.auto_restart_engine;
  document.getElementById("start-engine-on-launch").checked = data.start_engine_on_launch;
  document.getElementById("retention-days").value = data.retention_days;
}

function showAccessStatus(data) {
  const parts = [data.password_set ? "A password is set." : "No password set \u2014 other devices are refused."];
  parts.push(data.lan_mode
    ? "The GUI is listening on the network (--lan)."
    : "The GUI only listens on this computer; start it with --lan to allow other devices.");
  document.getElementById("access-status").textContent = parts.join(" ");
  document.getElementById("btn-remove-password").disabled = !data.password_set;
  document.getElementById("btn-logout").hidden = !(data.remote_client && data.password_set);
}

async function savePassword(password) {
  try {
    await api("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    document.getElementById("access-password").value = "";
  } catch (err) {
    alert(err.message);
  }
  loadSettings();
}

document.getElementById("btn-save-password").addEventListener("click", () =>
  savePassword(document.getElementById("access-password").value));
document.getElementById("btn-remove-password").addEventListener("click", () => {
  if (confirm("Remove the password? Other devices will be refused until you set a new one.")) savePassword("");
});

async function saveSetting(body) {
  try {
    await api("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return true;
  } catch (err) {
    alert(err.message);
    loadSettings();
    return false;
  }
}

document.getElementById("btn-save-binary").addEventListener("click", () =>
  saveSetting({ binary_path: document.getElementById("binary-path").value }));

document.getElementById("btn-save-live-rate").addEventListener("click", async () => {
  const rate = parseInt(document.getElementById("live-sample-rate").value, 10);
  if (await saveSetting({ live_sample_rate: rate })) liveSampleRate = rate;
});

document.getElementById("btn-start").addEventListener("click", async () => {
  logSince = 0;
  document.getElementById("log-view").textContent = "";
  try {
    await saveConfig();
    await api("/api/process/start", { method: "POST" });
  } catch (err) {
    alert(err.message);
  }
  refreshStatus();
});
document.getElementById("btn-stop").addEventListener("click", async () => {
  await api("/api/process/stop", { method: "POST" });
  refreshStatus();
});
document.getElementById("btn-restart").addEventListener("click", async () => {
  logSince = 0;
  document.getElementById("log-view").textContent = "";
  try {
    await saveConfig();
    await api("/api/process/restart", { method: "POST" });
  } catch (err) {
    alert(err.message);
  }
  refreshStatus();
});

function formatBytes(bytes) {
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 ** 2) return `${Math.round(bytes / 1024 ** 2)} MB`;
  return `${Math.round(bytes / 1024)} KB`;
}

async function refreshStatus() {
  const status = await api("/api/process/status");
  const pill = document.getElementById("status-pill");
  const procStatus = document.getElementById("proc-status");
  const waiting = status.next_restart_in !== null;
  document.getElementById("btn-start").disabled = status.running;
  document.getElementById("btn-restart").disabled = !status.running;
  document.getElementById("btn-stop").disabled = !status.running && !waiting;
  if (status.running) {
    pill.textContent = `running \u00b7 pid ${status.pid}`;
    pill.className = "status-pill running";
    procStatus.textContent = status.restarts ? `restarted ${status.restarts}\u00d7 by itself` : "";
  } else if (waiting) {
    pill.textContent = `restarting in ${status.next_restart_in} s`;
    pill.className = "status-pill warn";
    procStatus.textContent = "";
  } else {
    pill.textContent = "stopped";
    pill.className = "status-pill";
    procStatus.textContent = status.last_exit_code !== null ? `last exit code ${status.last_exit_code}` : "";
  }

  const warnings = [];
  if (status.problem) warnings.push(status.problem);
  if (status.disk && status.disk.low) {
    warnings.push(`Disk space is low: ${formatBytes(status.disk.free_bytes)} free. Recording stops when the disk is full \u2014 free some space, or set clips to be deleted after some days (Process Control).`);
  }
  const banner = document.getElementById("health-banner");
  banner.hidden = !warnings.length;
  banner.textContent = warnings.join("  \u00b7  ");
}

async function refreshStorage() {
  const info = document.getElementById("storage-info");
  try {
    const data = await api("/api/storage");
    const parts = [`Recordings use ${formatBytes(data.recordings_bytes)}; ${formatBytes(data.disk.free_bytes)} free of ${formatBytes(data.disk.total_bytes)} on that drive.`];
    if (data.last_cleanup && data.last_cleanup.files) {
      parts.push(`Last clean-up deleted ${data.last_cleanup.files} clips (${formatBytes(data.last_cleanup.bytes)}).`);
    }
    info.textContent = parts.join(" ");
  } catch (err) {
    info.textContent = err.message;
  }
}

document.getElementById("auto-restart-engine").addEventListener("change", (e) => saveSetting({ auto_restart_engine: e.target.checked }));
document.getElementById("start-engine-on-launch").addEventListener("change", (e) => saveSetting({ start_engine_on_launch: e.target.checked }));
document.getElementById("btn-save-retention").addEventListener("click", async () => {
  const days = parseInt(document.getElementById("retention-days").value, 10) || 0;
  if (days > 0) {
    const preview = await api(`/api/storage?days=${days}`);
    const what = preview.would_delete.files
      ? `${preview.would_delete.files} clips (${formatBytes(preview.would_delete.bytes)}) are already older than that and will be deleted within the hour.`
      : "Nothing is that old yet.";
    if (!confirm(`Delete single-transmission clips older than ${days} days, from now on? ${what} Merged sessions and transcripts are kept. Deleted clips can't be recovered.`)) {
      loadSettings();
      return;
    }
  }
  if (await saveSetting({ retention_days: days })) refreshStorage();
});

async function pollLogs() {
  const data = await api(`/api/process/logs?since=${logSince}`);
  if (data.lines.length) {
    const view = document.getElementById("log-view");
    const kept = (view.textContent + data.lines.join("\n") + "\n").split("\n");
    view.textContent = kept.slice(-LOG_VIEW_MAX_LINES).join("\n");
    view.scrollTop = view.scrollHeight;
  }
  logSince = data.next;
}
function startLogPolling() {
  stopLogPolling();
  pollLogs();
  logPollTimer = setInterval(pollLogs, 2000);
}
function stopLogPolling() {
  if (logPollTimer) clearInterval(logPollTimer);
  logPollTimer = null;
}

// ================================================================
// Init
// ================================================================
(async function init() {
  await loadSettings();
  await loadConfigList();
  await loadConfig();
  await refreshStatus();
  setInterval(refreshStatus, 3000);
})();
