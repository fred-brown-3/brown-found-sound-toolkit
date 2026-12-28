const $ = id => document.getElementById(id);
const canvas = $("canvas"), scroller = $("scroll"), ctx = canvas.getContext("2d");
const GUTTER = 112, FLAG_LANE = 23, HEADER = 83, RHYTHM = 21, LYRIC = 35;
const DEFAULT_WAVES = ["mix"];
const AUDIO_ID = key => "audio:"+key;
const FOCUS_COLOR = "#ffe36a";
const PITCHES = ["C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B"];
const DRUMS = {35:"Acoustic kick",36:"Kick",37:"Side stick",38:"Snare",39:"Clap",40:"Electric snare",
  41:"Low floor tom",42:"Closed hi-hat",43:"High floor tom",44:"Pedal hi-hat",45:"Low tom",
  46:"Open hi-hat",47:"Low-mid tom",48:"High-mid tom",49:"Crash 1",50:"High tom",51:"Ride 1",
  52:"China cymbal",53:"Ride bell",54:"Tambourine",55:"Splash cymbal",56:"Cowbell",57:"Crash 2",
  58:"Vibraslap",59:"Ride 2",60:"High bongo",61:"Low bongo",62:"Mute hi conga",63:"Open hi conga",
  64:"Low conga",65:"High timbale",66:"Low timbale",67:"High agogo",68:"Low agogo",
  69:"Cabasa",70:"Maracas",71:"Short whistle",72:"Long whistle",73:"Short güiro",74:"Long güiro",
  75:"Claves",76:"High woodblock",77:"Low woodblock",78:"Mute cuíca",79:"Open cuíca",
  80:"Mute triangle",81:"Open triangle"};
const state = {
  score: null, slug: "", draft: null, saved: "", undo: [], redo: [], focus: "", muted: new Set(),
  waves: new Set(), peaks: new Map(), waveLoading: new Map(), selection: null, drag: null,
  pendingFlag: null, activeFlag: null, tick: 0, playing: false, mix: new Map(), buses: new Map(), players: new Map(), focused: new Set(),
  frame: 0, dirty: false, saving: false, loading: false
};
const clamp = (v, min, max) => Math.max(min, Math.min(v, max));
const pitchName = p => PITCHES[p % 12] + (Math.floor(p / 12) - 1);
const freshDraft = score => ({fingerprint:score.fingerprint, revision:0, changes:{}, added:{}, lyrics:{}});
const snapshot = () => JSON.stringify([state.draft.changes, state.draft.added, state.draft.lyrics]);
const api = action => "/api/song/" + encodeURIComponent(state.slug) + "/" + action;
const visible = id => !state.muted.has(id);
const trackById = id => state.score?.tracks.find(t => t.id === id);

async function request(path, data, binary = false) {
  const response = await fetch(path, data === undefined ? {} : {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data)
  });
  if (!response.ok) {
    const info = await response.json().catch(() => ({}));
    throw new Error(info.error || "Request failed (" + response.status + ")");
  }
  return binary ? response.blob() : response.json();
}

function message(text) { $("status").textContent = text; }
function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
function check(label, checked, change) {
  const input = element("input");
  input.type = "checkbox";
  input.checked = checked;
  input.setAttribute("aria-label", label);
  input.onchange = () => change(input.checked);
  return input;
}
function trackNotes(track) {
  const changed = state.draft.changes;
  return track.notes.filter(n => changed[n.id] !== null).map(n => ({...n, ...changed[n.id]}))
    .concat(Object.entries(state.draft.added).filter(([, n]) => n.track === track.id)
      .map(([id, n]) => ({...n, id, velocity:80})))
    .sort((a, b) => a.start - b.start || a.pitch - b.pitch);
}
function rebuild() {
  state.notes = new Map(state.score.tracks.map(t => [t.id, trackNotes(t)]));
  state.noteIndex = new Map([...state.notes.values()].flat().map(n => [n.id, n]));
  state.cells = new Map();
  for (const track of state.score.tracks.filter(t => visible(t.id))) {
    for (const note of state.notes.get(track.id)) {
      const key = laneKey(track, note.pitch);
      if (!state.cells.has(key)) state.cells.set(key, []);
      state.cells.get(key).push({...note, track});
    }
  }
  state.slices = new Map([...state.cells].map(([key, notes]) => [key, splitNotes(notes)]));
  requestDraw();
}
function laneKey(track, pitch) {
  if (track.role === "click" || (track.role === "rhythm" && track.channel !== 9)) return track.id;
  if (track.role === "rhythm") return track.id + ":" + pitch;
  return "pitch:" + pitch;
}
function splitNotes(notes) {
  const edges = notes.flatMap(n => [{tick:n.start,n,on:true},{tick:n.end,n,on:false}])
    .sort((a,b) => a.tick - b.tick);
  const active = new Map(), segments = [];
  let last = edges[0]?.tick;
  for (const {tick,n,on} of edges) {
    if (tick > last && active.size) {
      // A voice occupies one band, even when it repeats the same pitch before release.
      const voices = new Map();
      for (const note of active.values()) voices.set(note.track.id, note);
      segments.push({start:last,end:tick,notes:[...voices.values()]});
    }
    if (on) active.set(n.id,n); else active.delete(n.id);
    last = tick;
  }
  return segments;
}
function barIndex(tick) {
  const bars = state.score.bars;
  let lo = 0, hi = bars.length - 1;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (bars[mid] <= tick) lo = mid; else hi = mid;
  }
  return lo;
}
function location(tick) {
  const index = barIndex(tick);
  const beat = 1 + (tick - state.score.bars[index]) / state.score.tpb;
  return "Bar " + (index + 1) + " · beat " + Number(beat.toFixed(2));
}
function settings(id) {
  if (!state.mix.has(id)) state.mix.set(id,{volume:80,pan:0});
  return state.mix.get(id);
}
function midiGroup(t) {
  const name=t.label.toLowerCase();
  if (/backing|choir/.test(name)) return "backing";
  if (t.role==="vocal") return "lead";
  if (/guitar|chord/.test(name)) return "guitar";
  if (/piano|keyboar/.test(name)) return "piano";
  return t.role;
}
function audioMatch(stem, group) {
  if (group==="lead") return stem.key==="vocals" || /^lead vocal/i.test(stem.label);
  if (group==="backing") return stem.key==="backing" || /^back(?:ing|up) vocal/i.test(stem.label);
  if (group==="piano") return stem.key==="piano" || /piano|keyboard/i.test(stem.label);
  if (group==="guitar") return /guitar/i.test(stem.key+" "+stem.label);
  return group==="rhythm" && waveGroup(stem)==="rhythm";
}
function applyFocus(group, trackId) {
  const resume=state.playing || state.playToken;
  stop();
  const midi=state.score.tracks;
  const targets=trackId ? midi.filter(t=>t.id===trackId) : midi.filter(t=>midiGroup(t)===group);
  const related=state.score.audio.filter(a=>audioMatch(a,group)).map(a=>a.key);
  const neutral=group==="mix" || group==="none";
  state.focus=neutral ? "" : targets[0]?.id ?? (group==="guitar" ? "chords" : "");
  state.focusMode=trackId ? "" : group;
  state.focused=new Set(targets.map(t=>t.id));
  state.selection=null;
  if (group==="mix") {
    state.muted.clear();
    $("preset").value="all";
    setWaves(state.score.audio.some(a=>a.key==="mix") ? ["mix"] : state.score.audio.map(a=>a.key));
  } else if (!neutral) {
    for (const t of targets) state.muted.delete(t.id);
    if (targets.length) $("preset").value="manual";
    if (!trackId) setWaves(related);
    else if (related.length) {
      const keys=new Set(state.waves);
      keys.delete("mix");
      related.forEach(k=>keys.add(k));
      setWaves([...keys]);
    }
  }
  for (const t of midi) settings(t.id).volume=neutral?80:state.focused.has(t.id)?90:50;
  for (const a of state.score.audio) settings(AUDIO_ID(a.key)).volume=neutral?80:related.includes(a.key)?90:50;
  applyMixerSettings();
  refreshTracks();
  waveChecks();
  for (const button of document.querySelectorAll("[data-focus]")) {
    button.setAttribute("aria-pressed",String(button.dataset.focus===state.focusMode));
  }
  if (group==="guitar" && !targets.length) {
    message("Guitar chords are printed in this score. Review the chord lane and the guitar stem.");
  }
  if (resume) play();
}
function mixerStrip(id, label, row) {
  const strip=element("div",undefined,"mixer-strip");
  const controls=element("div",undefined,"mixer-controls");
  const level=element("input"), value=element("output"), pan=element("select");
  const mix=settings(id);
  level.type="range";
  level.min=0;
  level.max=100;
  level.value=mix.volume;
  value.value=mix.volume+"%";
  level.title=label+" volume";
  level.setAttribute("aria-label",level.title);
  level.oninput=()=>{
    mix.volume=Number(level.value);
    value.value=level.value+"%";
    applyMixerSettings(id);
  };
  pan.replaceChildren(new Option("Left","-1"),new Option("Center","0"),new Option("Right","1"));
  pan.value=mix.pan;
  pan.title=label+" stereo position";
  pan.setAttribute("aria-label",pan.title);
  pan.onchange=()=>{mix.pan=Number(pan.value);applyMixerSettings(id);};
  controls.append(level,value,pan);
  strip.append(row,controls);
  return strip;
}
function trackList() {
  $("tracks").replaceChildren(...state.score.tracks.map(t => {
    const row = element("div", undefined, "track");
    const dot = element("i", undefined, "dot");
    dot.style.backgroundColor = t.color;
    const name = element("span", t.label);
    name.title = t.label;
    row.append(check("Show and hear " + t.label, visible(t.id), on => {
      if (on) state.muted.delete(t.id); else state.muted.add(t.id);
      $("preset").value = "manual";
      if (!on && state.focused.has(t.id)) applyFocus("none");
      else { refreshTracks(); restartPlayback(); }
    }), dot, name);
    if (t.role !== "click") {
      const focused = state.focused.has(t.id);
      const button = element("button", state.focus===t.id ? "Editing" : focused ? "Focused" : "Focus");
      button.setAttribute("aria-pressed", focused);
      button.setAttribute("aria-label", "Focus " + t.label);
      button.onclick = () => {
        applyFocus(midiGroup(t),t.id);
        scroller.focus({preventScroll:true});
      };
      row.append(button);
    }
    return mixerStrip(t.id,t.label,row);
  }));
}
function refreshTracks() {
  if (state.selection?.track && !visible(state.selection.track)) state.selection=null;
  trackList();
  rebuild();
  inspector();
}
function waveGroup(stem) {
  if (stem.key === "mix") return "mix";
  if (/vocal|backing|choir|spoken/i.test(stem.key + " " + stem.label)) return "vocals";
  if (/drum|percussion|rhythm/i.test(stem.key + " " + stem.label)) return "rhythm";
  return "accomp";
}
function waveChecks() {
  $("stems").replaceChildren(...state.score.audio.map(a => {
    const row = element("label", undefined, "track");
    row.append(check("Show and hear " + a.label + " audio", state.waves.has(a.key), on => {
      if (on) {
        state.waves.add(a.key);
        loadWave(a.key);
      } else state.waves.delete(a.key);
      state.revealWave = on ? a.key : null;
      restartPlayback();
      requestDraw();
    }), element("span", a.label));
    return mixerStrip(AUDIO_ID(a.key),a.label+" audio",row);
  }));
}
function setWaves(keys) {
  state.waves = new Set(keys);
  state.waveOffset = 0;
  state.revealWave = null;
  waveChecks();
  for (const key of keys) loadWave(key);
  requestDraw();
}
async function loadWave(key) {
  if (state.peaks.get(key)?.peaks?.length || state.waveLoading.has(key)) return;
  const token = {};
  state.waveLoading.set(key, token);
  try {
    const data = await request(api("wave/" + key));
    if (state.waveLoading.get(key) === token) state.peaks.set(key, data);
  } catch (error) {
    if (state.waveLoading.get(key) === token) state.peaks.set(key, { error:error.message });
  } finally {
    if (state.waveLoading.get(key) === token) state.waveLoading.delete(key);
    requestDraw();
  }
}
function flagState(flag) {
  if (flag.piano_roll_disposition === "deleted") return "deleted";
  return flag.status === "fixed" ? "closed" : "open";
}
function flagRange(flag) {
  const bars = state.score.bars;
  const start = flag.start_tick ?? bars[flag.start_bar - 1];
  if (start === undefined || start >= state.score.length) return null;
  return {start, end:clamp(flag.end_tick ?? (bars[flag.end_bar] || state.score.length)-1,start,state.score.length-1)};
}
function selectFlag(flag, fromTimeline=false) {
  const range = flagRange(flag);
  if (!range) return;
  state.activeFlag = range;
  state.reviewFlag = flag;
  $("flagFilter").value = flagState(flag);
  $("copyReview").hidden = false;
  seek(range.start,!fromTimeline);
  flagList();
  $("flags").querySelector(".active")?.scrollIntoView({block:"nearest"});
}
function flagList() {
  const filter = $("flagFilter").value || "open";
  const flags = state.score.flags.filter(f => flagState(f)===filter).slice()
    .sort((a,b) => a.start_bar-b.start_bar || a.id-b.id);
  $("flags").replaceChildren(...flags.map(f => {
    const row = element("div", undefined, "flag-entry" + (state.reviewFlag?.id===f.id?" active":""));
    const range = f.start_bar === f.end_bar ? "Bar " + f.start_bar : "Bars " + f.start_bar + "–" + f.end_bar;
    const button = element("button", [range, ...(f.categories || []), (f.comment ?? f.note)].filter(Boolean).join(" · "), "flag-row");
    button.title = f.review_requested ? "Jump to flagged passage · deeper review requested" : "Jump to flagged passage";
    button.onclick = () => selectFlag(f);
    row.append(button);
    const actions = element("div", undefined, "flag-actions");
    const choices = filter==="open" ? [["Close","close"],["Delete","delete"]] :
      filter==="closed" ? [["Reopen","reopen"],["Delete","delete"]] : [["Restore","restore"]];
    for (const [label, action] of choices) {
      const control = element("button",label);
      control.title = label + " flag at " + range.toLowerCase();
      control.disabled = state.flagUpdating;
      control.onclick = () => updateFlag(f,action);
      actions.append(control);
    }
    row.append(actions);
    return row;
  }));
  if (!flags.length) $("flags").append(element("p","No " + filter + " flags.","subtle"));
}
async function updateFlag(flag, action) {
  if (state.flagUpdating) return;
  const slug = state.slug;
  state.flagUpdating = true;
  flagList();
  try {
    const flags = await request(api("flags/state"),{id:flag.id, action});
    if (state.slug !== slug) return;
    state.score.flags = flags;
    if (state.reviewFlag?.id === flag.id) clearFlagSelection();
    message({close:"Flag closed.",delete:"Flag moved to Deleted flags. You can restore it there.",
      reopen:"Flag reopened.",restore:"Flag restored."}[action]);
  } catch(error) {
    message(/endpoint could not be found/i.test(error.message) ?
      "Restart Piano Roll QC to enable flag actions." : error.message);
  } finally {
    state.flagUpdating = false;
    flagList();
    requestDraw();
  }
}
function clearFlagSelection() {
  state.activeFlag = state.reviewFlag = null;
  $("copyReview").hidden = true;
}
function buildSongMap() {
  const {bars,chords,sections} = state.score;
  const count = bars.length-1;
  const named = Object.entries(sections).map(([bar,name])=>[Number(bar),name])
    .filter(([bar])=>bar>=1 && bar<=count).sort((a,b)=>a[0]-b[0]);
  if (named.length && named[0][0]!==1) named.unshift([1,"Opening"]);
  const anchors = named.length ? named : Array.from({length:Math.ceil(count/8)},(_,i)=>[i*8+1,""]);
  state.mapSections = anchors.map(([bar,name],i) => {
    const next = anchors[i+1]?.[0] ?? count+1;
    const chord = chords[bar];
    const text = name || (chord ? "Bar "+bar+" · "+chord : "Bar "+bar);
    const button = element("button",text);
    button.title = text+(name ? " · Bar "+bar : "")+(name && chord ? " · "+chord : "");
    button.style.flex = (next-bar) + " 1 0";
    button.onclick = () => seek(bars[bar-1],true);
    return {bar,button};
  });
  $("mapSections").replaceChildren(...state.mapSections.map(s=>s.button));
  state.mapBars = bars.slice(0,-1).map((start,i) => {
    const number = i+1;
    const text = [("Bar "+number),sections[number],chords[number]].filter(Boolean).join(" · ");
    const button = element("button",count <= 24 || number%4===1 ? String(number) : "");
    button.title = text;
    button.setAttribute("aria-label",text);
    button.tabIndex = -1;
    button.onclick = ()=>seek(start,true);
    button.onkeydown = event=>{
      if (!["ArrowLeft","ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      const target = clamp(i+(event.key==="ArrowLeft"?-1:1),0,count-1);
      seek(bars[target],true);
      state.mapBars[target].focus();
    };
    return button;
  });
  $("mapBars").replaceChildren(...state.mapBars);
  state.mapBar = null;
}
function updateSongMap(index) {
  if (state.mapBar === index || !state.mapBars?.[index]) return;
  const prev = state.mapBars[state.mapBar];
  if (prev) { prev.removeAttribute("aria-current"); prev.tabIndex = -1; }
  const current = state.mapBars[index];
  current.setAttribute("aria-current","true");
  current.tabIndex = 0;
  const section = state.mapSections.findLast(s=>s.bar<=index+1);
  for (const row of state.mapSections) row.button.setAttribute("aria-current",row===section?"true":"false");
  $("mapLocation").textContent = ["Bar "+(index+1),state.score.sections[section?.bar],
    state.score.chords[index+1]].filter(Boolean).join(" · ");
  state.mapBar = index;
  if (state.playing && state.selection?.type!=="note") reviewPerformance();
}
async function loadSong(slug) {
  if (state.loading || state.saving) { $("song").value = state.slug; return; }
  if (state.dirty && !confirm("Switch recordings and discard unsaved edits?")) {
    $("song").value = state.slug;
    return;
  }
  state.loading = true;
  $("song").disabled = true;
  stop();
  $("loading").hidden = false;
  $("loading").textContent = "Loading recording…";
  try {
    const score = await request("/api/song/" + encodeURIComponent(slug) + "/score");
    state.slug = slug;
    $("song").value = slug;
    state.score = score;
    state.draft = score.draft || freshDraft(score);
    state.saved = snapshot();
    state.undo = [];
    state.redo = [];
    state.selection = state.activeFlag = state.drag = state.reviewFlag = null;
    $("copyReview").hidden = true;
    state.tick = 0;
    state.centerPitch = true;
    state.rhythmOffset = state.waveOffset = 0;
    state.muted.clear();
    state.waves = new Set(DEFAULT_WAVES.filter(k => score.audio.some(a => a.key === k)));
    state.peaks.clear();
    state.waveLoading.clear();
    for (const player of state.players.values()) {
      player.source.disconnect();
      player.audio.removeAttribute("src");
      player.audio.load();
    }
    state.players.clear();
    for (const bus of state.buses.values()) bus.pan.disconnect();
    state.buses.clear();
    state.mix.clear();
    $("preset").value = "all";
    $("bar").max = score.bars.length - 1;
    $("bar").value = 1;
    scroller.scrollTop = scroller.scrollLeft = 0;
    applyFocus("none");
    $("flagFilter").value = "open";
    flagList();
    buildSongMap();
    rebuild();
    updateButtons();
    inspector();
    message(score.stale_draft ? "The source score changed. The previous draft will be archived when you save a new one." :
      score.lyric_warning || "Drag a note’s right edge to resize it. Right-click or ⌘-drag to flag a passage.");
    $("loading").hidden = true;
    history.replaceState(null, "", "/song/" + encodeURIComponent(slug));
    for (const key of state.waves) loadWave(key);
  } catch (error) {
    message(error.message);
    $("loading").textContent = error.message;
    $("song").value = state.slug;
    if (state.score) $("loading").hidden = true;
  } finally {
    state.loading = false;
    $("song").disabled = false;
  }
}

function requestDraw() {
  if (!state.frame) state.frame = requestAnimationFrame(() => {
    state.frame = 0;
    if (state.score) draw();
  });
}
const zoom = () => Number($("zoom").value) / state.score.tpb;
const rowHeight = () => Number($("pitchzoom").value);
const xAt = tick => GUTTER + tick * zoom() - scroller.scrollLeft;
const tickAt = x => clamp((x - GUTTER + scroller.scrollLeft) / zoom(), 0, state.score.length - 1);
const pitchAt = y => 127 - Math.floor((y - state.layout.pitchTop + scroller.scrollTop) / rowHeight());
function rhythmLanes() {
  const rows = [];
  for (const t of state.score.tracks.filter(t => visible(t.id) && ["click","rhythm"].includes(t.role))) {
    if (t.channel === 9) {
      const pitches = [...new Set(t.notes.concat(state.notes.get(t.id)).map(n => n.pitch))].sort((a,b) => a-b);
      for (const p of pitches) rows.push({key:laneKey(t,p), label:DRUMS[p] || "Percussion " + p, track:t, p});
    } else rows.push({key:t.id, label:t.label, track:t, p:state.notes.get(t.id)[0]?.pitch ?? 60});
  }
  return rows;
}
function rect(x, y, w, h, color) {
  ctx.fillStyle = color;
  ctx.fillRect(x, y, w, h);
}
function label(text,x,y,color = "#aeb9ca", font = "11px system-ui", maxWidth) {
  ctx.fillStyle = color;
  ctx.font = font;
  ctx.textBaseline = "middle";
  ctx.fillText(text, x, y, maxWidth);
}
function clip(x,y,w,h,fn) {
  if (w <= 0 || h <= 0) return;
  ctx.save();
  ctx.beginPath();
  ctx.rect(x,y,w,h);
  ctx.clip();
  fn();
  ctx.restore();
}
function draw() {
  const width = scroller.clientWidth, height = scroller.clientHeight;
  if (!width || !height) return;
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(width*dpr) || canvas.height !== Math.round(height*dpr)) {
    canvas.width = Math.round(width*dpr);
    canvas.height = Math.round(height*dpr);
    canvas.style.width = width + "px";
    canvas.style.height = height + "px";
  }
  ctx.setTransform(dpr,0,0,dpr,0,0);
  const rhythm = rhythmLanes();
  const lyricTracks = state.score.tracks.filter(t => visible(t.id) &&
    state.score.lyrics.some(l => l.track === t.id));
  const audio = state.score.audio.filter(a => state.waves.has(a.key));
  const rhythmHeight = Math.min(rhythm.length * RHYTHM, Math.max(RHYTHM, Math.floor(height*.21/RHYTHM)*RHYTHM));
  const lyricHeight = lyricTracks.length * LYRIC;
  const pitchTop = HEADER + rhythmHeight + lyricHeight;
  const waveHeight = 38;
  const waveBudget = Math.min(Math.floor(height*.37),Math.max(waveHeight,height-pitchTop-64));
  const waveRows = Math.max(1,Math.floor(waveBudget/waveHeight));
  const audioHeight = Math.min(audio.length,waveRows)*waveHeight;
  const audioTop = Math.max(pitchTop, height - audioHeight);
  state.rhythmOffset = clamp(state.rhythmOffset || 0,0,Math.max(0,rhythm.length - rhythmHeight/RHYTHM));
  if (state.revealWave) {
    const index = audio.findIndex(a=>a.key===state.revealWave);
    if (index >= 0 && (index < state.waveOffset || index >= state.waveOffset+waveRows)) {
      state.waveOffset = index;
    }
    state.revealWave = null;
  }
  state.waveOffset = clamp(state.waveOffset || 0,0,Math.max(0,audio.length - waveRows));
  state.layout = {width,height,pitchTop,audioTop,rhythm,lyricTracks,rhythmHeight,waveHeight,waveRows,audio};
  $("waveNav").hidden = !state.score.audio.length;
  const shown = Math.min(audio.length,waveRows);
  const summary = shown ? "Waveforms · "+(state.waveOffset+1)+"–"+(state.waveOffset+shown)+" of "+audio.length :
    "Waveforms · use the checkboxes or presets to show audio";
  if ($("waveSummary").textContent !== summary) $("waveSummary").textContent = summary;
  $("waveUp").disabled = !state.waveOffset;
  $("waveDown").disabled = audio.length <= state.waveOffset+waveRows;
  $("spacer").style.width = Math.max(width, GUTTER + state.score.length * zoom()) + "px";
  $("spacer").style.height = Math.max(height, pitchTop + 128*rowHeight() + audioHeight) + "px";

  if (state.centerPitch) {
    state.centerPitch = false;
    const pitches = state.score.tracks.filter(t=>["vocal","instrument"].includes(t.role))
      .flatMap(t=>t.notes.map(n=>n.pitch)).sort((a,b)=>a-b);
    const center = pitches[Math.floor(pitches.length*.55)] ?? 60;
    scroller.scrollTop = Math.max(0,(127-center)*rowHeight()-(audioTop-pitchTop)/2);
  }
  const lo = tickAt(GUTTER), hi = tickAt(width) + 1;
  rect(0,0,width,height,"#11151c");
  paintPitchRows();
  for (let i = 0; i < rhythmHeight/RHYTHM; i++) {
    const row = rhythm[i+state.rhythmOffset];
    const y = HEADER+i*RHYTHM;
    rect(0,y,width,RHYTHM-1,"#1c232d");
    label(row.label,9,y+RHYTHM/2,row.track.color,undefined,GUTTER-16);
  }
  for (const [i,track] of lyricTracks.entries()) {
    const y = HEADER+rhythmHeight+i*LYRIC;
    rect(0,y,width,LYRIC-1,"#202630");
    label(track.label + " syllables",9,y+LYRIC/2,track.color,undefined,GUTTER-16);
  }
  rect(0,0,width,HEADER,"#232b36");
  rect(0,0,GUTTER,HEADER,"#282f3a");
  label("BARS / BEATS",9,FLAG_LANE+12,"#c7d2e1","bold 10px system-ui");
  label("GUITAR CHORDS",9,FLAG_LANE+30,state.focus==="chords"?FOCUS_COLOR:"#e5bb85","bold 10px system-ui");
  label("DYNAMICS",9,FLAG_LANE+47,"#ddbe9b","bold 10px system-ui");
  const tpb = state.score.tpb;
  const step = zoom()*tpb >= 64 ? tpb/4 : tpb;
  for (let i = barIndex(lo); i < state.score.bars.length-1; i++) {
    const start = state.score.bars[i], end = state.score.bars[i+1];
    if (start >= hi) break;
    for (let tick = start; tick < Math.min(hi,end); tick += step) {
      const x = xAt(tick);
      if (x < GUTTER) continue;
      const beat = (tick-start)/tpb;
      const bar = tick === start;
      rect(x,bar?0:HEADER,1,height,bar?"#4b5664":Number.isInteger(beat)?"#303845":"#252c36");
      if (bar) {
        const section = state.score.sections[i+1];
        const chord = state.score.chords[i+1];
        label(section ? (i+1)+"  "+section : String(i+1),x+5,FLAG_LANE+12,"#f0f3f7","bold 12px system-ui",
          section ? Math.max(20,zoom()*tpb-10) : undefined);
        if (chord) label(chord,x+5,FLAG_LANE+30,state.focus==="chords"?FOCUS_COLOR:"#e5bb85","11px system-ui",Math.max(10,xAt(end)-x-9));
        const cues = dynamicsAt(i+1);
        if (cues) label(cues,x+5,FLAG_LANE+47,"#f1cd9d","11px system-ui",Math.max(10,xAt(end)-x-9));
      } else if (Number.isInteger(beat) && zoom()*tpb > 30) label(String(beat+1),x+4,FLAG_LANE+12,"#8795a8");
    }
  }
  state.hitLyrics = [];
  clip(GUTTER, HEADER, width-GUTTER, height-HEADER, () => {
    for (let i = 0; i < rhythmHeight/RHYTHM; i++) {
      paintNotes(rhythm[i+state.rhythmOffset].key,HEADER+i*RHYTHM,RHYTHM,lo,hi);
    }
    for (const [i,track] of lyricTracks.entries()) paintLyrics(track,HEADER+rhythmHeight+i*LYRIC,lo,hi);
    clip(GUTTER,pitchTop,width-GUTTER,audioTop-pitchTop,() => {
      const first = Math.min(127,pitchAt(pitchTop)), last = Math.max(0,pitchAt(audioTop));
      for (let p = first; p >= last; p--) paintNotes("pitch:"+p,pitchY(p),rowHeight(),lo,hi);
    });
  });
  if (audio.length) {
    const count = Math.round(audioHeight/waveHeight);
    for (let i=0;i<count;i++) paintWave(audio[i+state.waveOffset],audioTop+i*waveHeight,waveHeight);
  }
  paintFlagLane();
  paintCellSelection();
  rect(GUTTER-1,0,1,height,"#495665");
  const flag = state.drag?.type === "flag" ? state.drag : state.activeFlag;
  clip(GUTTER,0,width-GUTTER,height,() => {
    if (flag) {
      const start = xAt(Math.min(flag.start,flag.end)), end = xAt(Math.max(flag.start,flag.end));
      rect(start,HEADER,Math.max(3,end-start),height-HEADER,"#e8b56827");
      rect(start,0,2,height,"#e8b568");
      if (end-start > 3) rect(end,0,1,height,"#e8b568");
    }
    const x = xAt(state.tick);
    rect(x,0,1.5,height,"#f5f8ff");
    rect(x-3,0,7,6,"#f5f8ff");
  });
  const b = barIndex(state.tick);
  updateSongMap(b);
  $("position").value = (b+1)+"."+(Math.floor((state.tick-state.score.bars[b])/tpb)+1);
}

function paintCellSelection() {
  const cell = state.selection;
  if (cell?.type !== "cell") return;
  const {pitchTop,audioTop,width} = state.layout;
  const track = trackById(cell.track);
  const x = xAt(snapped(cell.tick));
  let y = pitchY(cell.pitch), h = rowHeight(), top = pitchTop, bottom = audioTop;
  if (track.role === "rhythm") {
    const key = laneKey(track,cell.pitch);
    const lane = state.layout.rhythm.findIndex(row=>row.key===key)-state.rhythmOffset;
    y = HEADER+lane*RHYTHM;
    h = RHYTHM;
    top = HEADER;
    bottom = HEADER+state.layout.rhythmHeight;
  }
  clip(GUTTER,top,width-GUTTER,bottom-top,()=>{
    rect(x,y+1,Math.max(2,snapStep()*zoom()),h-2,"#ffe36a55");
  });
}

function paintFlagLane() {
  const {width}=state.layout;
  rect(0,0,width,FLAG_LANE-1,"#24242c");
  label("REVIEW FLAGS",9,FLAG_LANE/2,"#d9bb84","bold 10px system-ui");
  state.hitFlags = [];
  const display = $("flagFilter").value || "open";
  clip(GUTTER,0,width-GUTTER,FLAG_LANE,()=>{
    for (const f of state.score.flags) {
      if (flagState(f)!==display) continue;
      const range = flagRange(f);
      if (!range) continue;
      const start = Math.max(GUTTER,xAt(range.start));
      const end = Math.min(width,Math.max(xAt(range.end),xAt(range.start)+10));
      if (end <= start) continue;
      const row = [0,1,2].find(i => !state.hitFlags.some(hit=>hit.row===i && start<hit.end && end>hit.start));
      const lane = row ?? 2, y=3+lane*6;
      rect(start,y,end-start,5,state.reviewFlag?.id===f.id ? FOCUS_COLOR : "#c68e61");
      state.hitFlags.push({flag:f,start,end,y,row:lane});
    }
  });
}
function hitFlag(point) {
  return state.hitFlags?.findLast(hit=>point.x>=hit.start && point.x<hit.end && point.y>=hit.y-1 && point.y<hit.y+6);
}

const pitchY = pitch => state.layout.pitchTop + (127-pitch)*rowHeight() - scroller.scrollTop;
function paintPitchRows() {
  const {width,pitchTop,audioTop} = state.layout, h = rowHeight();
  clip(0,pitchTop,width,audioTop-pitchTop,() => {
    for (let p = Math.min(127,pitchAt(pitchTop)); p >= Math.max(0,pitchAt(audioTop)); p--) {
      const y = pitchY(p), sharp = PITCHES[p%12].includes("♯"), c = p%12===0;
      rect(0,y,width,h,sharp?"#151a22":c?"#222b36":"#1a202a");
      rect(0,y,GUTTER-1,h-1,sharp?"#19202a":"#2b3441");
      rect(0,y+h-1,width,1,c?"#43505e":"#242c37");
      label(pitchName(p),GUTTER-37,y+h/2,c?"#e0e9f5":"#93a0b1",h<11?"9px system-ui":"11px system-ui");
    }
  });
}
function paintNotes(key,y,h,lo,hi) {
  for (const slice of state.slices.get(key) || []) {
    if (slice.end < lo) continue;
    if (slice.start > hi) break;
    const x = xAt(slice.start), w = Math.max(1,xAt(slice.end)-x);
    const band = (h-2)/slice.notes.length;
    slice.notes.forEach((n,i) => {
      const top = y+1+i*band;
      const focused = state.focused.has(n.track.id);
      const selected = state.selection?.id === n.id;
      ctx.globalAlpha = state.focus && !focused ? .46 : 1;
      rect(x,top,w,band,n.track.color);
      ctx.globalAlpha = 1;
      if (selected || focused) {
        ctx.strokeStyle = selected ? "#fffabe" : FOCUS_COLOR;
        ctx.lineWidth = selected ? 2 : 1.25;
        ctx.strokeRect(x+.5,top+.5,Math.max(0,w-1),Math.max(0,band-1));
      }
    });
  }
  const d = state.drag;
  if (d?.type !== "note" || !d.changed || laneKey(d.track,d.preview.pitch) !== key) return;
  const x = xAt(d.preview.start), w = Math.max(2,xAt(d.preview.end)-x);
  rect(x,y+1,w,h-2,d.track.color+"9c");
  ctx.strokeStyle = "#fff";
  ctx.strokeRect(x+.5,y+1.5,w-1,h-3);
}
function lyricNote(l) { return state.noteIndex.get(Object.hasOwn(state.draft.lyrics,l.id) ? state.draft.lyrics[l.id] : l.note); }
function lyricTick(l) { return lyricNote(l)?.start ?? (l.note || Object.hasOwn(state.draft.lyrics,l.id) ? null : l.tick); }
function paintLyrics(track, y, lo, hi) {
  const items = state.score.lyrics.filter(l => l.track===track.id)
    .map(l => ({...l,tick:lyricTick(l)})).filter(l=>l.tick!==null).sort((a,b)=>a.tick-b.tick);
  let ends = [-Infinity,-Infinity];
  items.forEach((l,i) => {
    if (l.tick < lo-state.score.tpb || l.tick > hi) return;
    const x = xAt(l.tick);
    const text = l.text + (l.hyphen ? "–" : "");
    ctx.font = "11px system-ui";
    const natural = ctx.measureText(text).width+8;
    const lane = x >= ends[0] ? 0 : (x >= ends[1] ? 1 : null);
    if (lane === null && state.selection?.id !== l.id) {
      rect(x,y+LYRIC-4,2,3,track.color);
      state.hitLyrics.push({l, x, y:y+LYRIC-8, w:6, h:8});
      return;
    }
    const line = lane ?? 1;
    const w = Math.max(10, Math.min(natural, Math.max(10,xAt(items[i+2]?.tick ?? hi+state.score.tpb)-x-1)));
    const top = y+1+line*16;
    ends[line] = x+w+2;
    rect(x,top,w,15,state.selection?.id===l.id ? track.color : track.color+"28");
    label(text,x+3,top+7.5,state.selection?.id===l.id?"#10151b":track.color,undefined,Math.max(1,w-5));
    state.hitLyrics.push({l,x,y:top,w,h:15});
  });
}
function paintWave(stem,y,h) {
  const {width} = state.layout;
  const peak = state.peaks.get(stem.key);
  rect(0,y,width,h-1,"#1a2730");
  rect(0,y,GUTTER-1,h-1,"#263541");
  label(stem.label,9,y+h/2,"#a4cfdf",undefined,GUTTER-15);
  if (!peak?.peaks?.length) {
    label(peak?.error ? "Couldn’t load waveform · "+peak.error : "Loading waveform…",
      GUTTER+10,y+h/2,"#b4c3d1",undefined,Math.max(1,width-GUTTER-20));
    return;
  }
  const middle = y+h/2;
  rect(GUTTER,middle,width-GUTTER,1,"#304651");
  clip(GUTTER,y,width-GUTTER,h-1,()=>{
    const first = barIndex(tickAt(GUTTER));
    for (const tick of state.score.bars.slice(first)) {
      const x=xAt(tick);
      if (x>width) break;
      if (x>=GUTTER) rect(x,y,1,h-1,"#374b58");
    }
    ctx.strokeStyle = stem.key === "mix" ? "#a8e5f5" : "#7bdac5";
    ctx.beginPath();
    for (let x=GUTTER;x<width && x<=xAt(state.score.length);x++) {
      const a = Math.max(0,Math.floor(secondsAt(tickAt(x))*peak.rate));
      const b = Math.min(peak.peaks.length,Math.max(a+1,Math.ceil(secondsAt(tickAt(x+1))*peak.rate)));
      let min=0,max=0;
      for (let n=a;n<b;n++) {
        min=Math.min(min,peak.peaks[n][0]);
        max=Math.max(max,peak.peaks[n][1]);
      }
      if (min!==max) {
        const scale = amplitude => Math.sign(amplitude)*Math.sqrt(Math.abs(amplitude))*(h/2-2);
        ctx.moveTo(x+.5,middle-scale(max));
        ctx.lineTo(x+.5,middle-scale(min));
      }
    }
    ctx.stroke();
  });
}

function updateButtons() {
  state.dirty = !!state.draft && snapshot() !== state.saved;
  $("undo").disabled = !state.undo.length || state.saving;
  $("redo").disabled = !state.redo.length || state.saving;
  $("save").disabled = !state.dirty || state.saving;
  $("export").disabled = !state.score;
}
function restore(from,to) {
  if (!from.length || state.saving) return;
  stop();
  to.push(snapshot());
  [state.draft.changes,state.draft.added,state.draft.lyrics] = JSON.parse(from.pop());
  state.selection = null;
  rebuild();
  inspector();
  updateButtons();
}
function commit(change) {
  if (state.saving) return;
  stop();
  const before = snapshot();
  change();
  if (snapshot() !== before) {
    state.undo.push(before);
    if (state.undo.length > 100) state.undo.shift();
    state.redo.length = 0;
  }
  rebuild();
  inspector();
  updateButtons();
}
const markLabel = mark => ({"<":"crescendo",">":"decrescendo","!":"end hairpin",glissando:"glissando"}[mark] ?? mark);
function dynamicsAt(bar) {
  const tracks=state.score.tracks.filter(t=>state.focused.size ? state.focused.has(t.id) : visible(t.id));
  return tracks.flatMap(t=>(t.notation||[]).filter(e=>e.bar===bar)
    .map(e=>tracks.length>1 ? t.label+": "+markLabel(e.mark) : markLabel(e.mark))).join(" · ");
}
function reviewPerformance() {
  const selection=state.selection;
  const note=selection?.type==="note" ? state.noteIndex.get(selection.id) : null;
  const track=trackById(note ? selection.track : state.focus);
  const tick=note?.start ?? state.tick;
  const bar=barIndex(tick)+1;
  const report=[];
  if (track) {
    const cues=track.notation||[];
    const mark=cues.findLast(e=>e.bar<=bar && /^(?:[pf]+|mp|mf|sfz|sfp|fp|rfz|sf)$/.test(e.mark));
    const hairpin=cues.findLast(e=>e.bar<=bar && e.mark!=="glissando");
    if (mark) report.push("Score "+mark.mark+" (bar "+mark.bar+")");
    if (hairpin && ["<",">","cresc","decresc","dim"].includes(hairpin.mark)) report.push(markLabel(hairpin.mark)+" from bar "+hairpin.bar);
    if (cues.some(e=>e.bar===bar && e.mark==="glissando")) report.push("Score glissando");
    if (note) {
      report.push("Velocity "+note.velocity+"/127");
      const bends=(track.performance||[]).filter(e=>e.kind==="bend" && e.tick>note.start && e.tick<note.end);
      const values=[channelValue(track,"bend",note.start)?.semitones ?? 0,...bends.map(e=>e.semitones)];
      if (values.some(value=>value!==0)) {
        const signed=value=>(value>0?"+":"")+Number(value.toFixed(2));
        report.push("Pitch bend "+signed(Math.min(...values))+" to "+signed(Math.max(...values))+" st");
      }
    }
    for (const [kind,name] of [["volume","MIDI volume"],["expression","Expression"],["pan","MIDI pan"]]) {
      const event=channelValue(track,kind,tick);
      if (event) report.push(name+" "+event.value+"/127");
      if (note) {
        const changes=(track.performance||[]).filter(e=>e.kind===kind && e.tick>note.start && e.tick<note.end);
        if (changes.length) report.push(name+" → "+changes.at(-1).value+"/127 within note");
      }
    }
  } else {
    const marks=dynamicsAt(bar);
    if (marks) report.push(marks);
  }
  const panel=$("performance");
  panel.hidden=!report.length;
  panel.textContent=report.join(" · ");
  $("flagPerformance").hidden=!note && !track && !report.length && state.focus!=="chords";
}
function inspector() {
  const selection = state.selection;
  $("lyricTools").hidden = selection?.type !== "lyric" || !state.focus;
  let details = state.focus==="chords" ? "Select a measure to review its guitar chords." : state.focus ?
    "Drag notes to move them. Double-click to add or remove. ⌘-drag to flag a passage." :
    "Click a note to inspect it, or an empty cell to move the playhead. Focus a MIDI track to edit.";
  if (selection?.type === "note") {
    const n = state.noteIndex.get(selection.id);
    if (n) details = trackById(selection.track).label + " · " + pitchName(n.pitch) + " · " + location(n.start);
  } else if (selection?.type === "cell") {
    details = trackById(selection.track).label+" · "+pitchName(selection.pitch)+" · "+location(selection.tick)+" · Press N to add";
  } else if (selection?.type === "lyric") {
    const l = state.score.lyrics.find(lyric=>lyric.id===selection.id);
    if (l) details = "“"+l.text+"” · "+trackById(l.track).label+" · "+location(lyricTick(l) ?? l.tick);
  }
  $("selection").textContent = details;
  reviewPerformance();
}
const snapStep = () => Math.max(1,Math.round(state.score.tpb/(Number($("snap").value)||state.score.tpb)));
function snapped(tick) {
  const subdivisions = Number($("snap").value);
  if (!subdivisions) return Math.round(tick);
  const bar = state.score.bars[barIndex(tick)];
  const step = state.score.tpb/subdivisions;
  return Math.round(bar+Math.round((tick-bar)/step)*step);
}
function point(e) {
  const bounds=canvas.getBoundingClientRect();
  return {x:e.clientX-bounds.left,y:e.clientY-bounds.top};
}
function rhythmAt(y) {
  return y>=HEADER && y<HEADER+state.layout.rhythmHeight
    ? state.layout.rhythm[Math.floor((y-HEADER)/RHYTHM)+state.rhythmOffset] : null;
}
function focusCell(p) {
  let track = trackById(state.focus);
  if (p.x < GUTTER) return null;
  const tick = tickAt(p.x);
  let pitch;
  if (p.y>=state.layout.pitchTop && p.y<state.layout.audioTop && track?.role!=="rhythm") {
    pitch = pitchAt(p.y);
    if (pitch<0 || pitch>127) return null;
  } else {
    const row = rhythmAt(p.y);
    if (!row || (track && row.track.id !== track.id)) return null;
    pitch = row.p;
    track ||= row.track;
  }
  const key = track ? laneKey(track,pitch) : "pitch:"+pitch;
  const notes = state.cells.get(key) || [];
  if (!trackById(state.focus)) {
    const slice = (state.slices.get(key)||[]).find(s=>s.start<=tick&&tick<s.end);
    if (!slice) return null;
    const row=rhythmAt(p.y);
    const y=row ? HEADER+(state.layout.rhythm.indexOf(row)-state.rhythmOffset)*RHYTHM : pitchY(pitch);
    const h=row ? RHYTHM : rowHeight();
    const band=clamp(Math.floor((p.y-y-1)*slice.notes.length/(h-2)),0,slice.notes.length-1);
    const note=slice.notes[band];
    return {track:note.track,tick,pitch,note,inspect:true};
  }
  const note = notes.findLast(n => n.track.id===track.id && n.start<=tick && tick<n.end);
  return {track,tick,pitch,note};
}
function canPlace(track, note, ignore) {
  if (state.notes.get(track.id).some(n => n.id !== ignore && n.pitch===note.pitch &&
      n.start<note.end && note.start<n.end)) {
    message("That would overlap the same pitch in the focused track.");
    return false;
  }
  return true;
}
function deleteNote(id) {
  const attached = state.score.lyrics.some(lyric => lyricNote(lyric)?.id === id);
  commit(() => {
    if (state.draft.added[id]) delete state.draft.added[id];
    else state.draft.changes[id] = null;
    for (const [lyric,target] of Object.entries(state.draft.lyrics)) {
      if (target===id) state.draft.lyrics[lyric] = null;
    }
    state.selection = null;
  });
  if (attached) message("The attached syllable was hidden with the note. Undo restores it.");
}
function editNote(track, id, note) {
  if (!canPlace(track,note,id)) return;
  commit(() => {
    if (state.draft.added[id]) Object.assign(state.draft.added[id],note);
    else state.draft.changes[id] = note;
  });
}
function syllableShift(dir) {
  if (!state.focus || state.selection?.type !== "lyric") return;
  const sequence = state.score.lyrics.filter(l=>l.track===state.selection.track);
  let index = sequence.findIndex(l=>l.id===state.selection.id), end = index;
  if ($("word").checked) {
    while (index>0 && sequence[index-1].hyphen) index--;
    while (end<sequence.length-1 && sequence[end].hyphen) end++;
  }
  const group = sequence.slice(index,end+1);
  const notes = state.notes.get(state.selection.track);
  const source = group.map(l => notes.indexOf(lyricNote(l)));
  const targets = source.map(i=>i+dir);
  if (source.some(i=>i<0) || targets.some(i=>i<0 || i>=notes.length)) {
    message("There is no neighboring note for this selection.");
    return;
  }
  const sourceSet = new Set(source), targetSet = new Set(targets);
  if (sourceSet.size!==source.length) return;
  const bars = [...source,...targets].map(i=>barIndex(notes[i].start));
  const span = Math.max(...bars)-Math.min(...bars);
  if (span > ($("boundary").checked ? 1 : 0)) {
    message($("boundary").checked ? "Syllable shifts are limited to two adjacent bars." :
      "This shift crosses a bar line. Enable Adjacent bar to allow it.");
    return;
  }
  const other = sequence.filter(l => !group.includes(l) && targetSet.has(notes.indexOf(lyricNote(l))));
  const freed = source.filter(i=>!targetSet.has(i));
  commit(() => {
    group.forEach((l,i)=>state.draft.lyrics[l.id]=notes[targets[i]].id);
    other.forEach((l,i)=>state.draft.lyrics[l.id]=notes[freed[i]].id);
  });
  message((group.length===1 ? "Syllable" : "Word")+" shifted "+(dir<0?"left.":"right."));
}

canvas.addEventListener("pointerdown", e => {
  if (!state.layout || e.button!==0 || state.loading) return;
  const p = point(e);
  if (p.x<GUTTER) return;
  e.preventDefault();
  scroller.focus({preventScroll:true});
  if (e.metaKey || e.ctrlKey) {
    const tick = Math.round(tickAt(p.x));
    state.drag = {type:"flag",start:tick,end:tick};
  } else {
    const marker = hitFlag(p);
    if (marker) {selectFlag(marker.flag,true);return;}
    const lyric = state.hitLyrics.findLast(hit=>p.x>=hit.x && p.x<hit.x+hit.w && p.y>=hit.y && p.y<hit.y+hit.h);
    if (lyric) {
      state.selection = {type:"lyric",id:lyric.l.id,track:lyric.l.track};
      inspector();
      requestDraw();
      return;
    }
    const hit = focusCell(p);
    if (hit?.note) {
      const {note,track} = hit;
      state.selection = {type:"note",id:note.id,track:track.id};
      if (hit.inspect) {
        seek(Math.round(hit.tick));
        inspector();
        return;
      }
      state.drag = {type:"note",origin:p,track,note,changed:false,
        mode:xAt(note.end)-p.x<Math.min(7,(note.end-note.start)*zoom()/3)?"resize":"move"};
    } else {
      state.selection = hit ? {type:"cell",track:hit.track.id,tick:hit.tick,pitch:hit.pitch} : null;
      clearFlagSelection();
      seek(Math.round(tickAt(p.x)));
      inspector();
      return;
    }
  }
  canvas.setPointerCapture(e.pointerId);
  inspector();
  requestDraw();
});
canvas.addEventListener("pointermove", e=>{
  const d = state.drag;
  if (!state.layout) return;
  const p = point(e);
  if (!d) {
    const lyric = state.hitLyrics.findLast(hit => p.x>=hit.x && p.x<hit.x+hit.w && p.y>=hit.y && p.y<hit.y+hit.h);
    const cell = focusCell(p);
    const marker = hitFlag(p);
    canvas.title = marker ? [location(marker.flag.start_tick ?? flagRange(marker.flag).start),
      ...(marker.flag.categories||[]),marker.flag.comment ?? marker.flag.note].filter(Boolean).join(" · ") :
      lyric ? lyric.l.text+" · ←/→ to shift" : cell?.note ?
      trackById(cell.track.id).label + " · " + pitchName(cell.note.pitch) + " · " + location(cell.note.start) +
      " · Arrows to move, Shift+←/→ to resize, Delete to remove" : cell ? "N or double-click to add a note" : "";
    return;
  }
  if (d.type==="flag") d.end = Math.round(tickAt(p.x));
  else {
    d.changed ||= Math.abs(d.origin.x-p.x)>=3 || Math.abs(d.origin.y-p.y)>=3;
    if (!d.changed) return;
    const delta = tickAt(p.x)-tickAt(d.origin.x);
    const {note} = d;
    if (d.mode==="resize") {
      d.preview = {start:note.start,end:clamp(snapped(note.end+delta),note.start+1,state.score.length),pitch:note.pitch};
    } else {
      const duration = note.end-note.start;
      const start = Math.abs(d.origin.x-p.x)<3 ? note.start :
        clamp(snapped(note.start+delta),0,state.score.length-duration);
      const row = rhythmAt(p.y);
      const pitch = d.track.role==="rhythm" ? (row?.track.id===d.track.id ? row.p : note.pitch) :
        clamp(pitchAt(p.y),0,127);
      d.preview = {start,end:start+duration,pitch};
    }
  }
  requestDraw();
});
canvas.addEventListener("pointerup",()=>{
  const d=state.drag;
  state.drag=null;
  if (d?.type==="flag") openFlag(d.start,d.end);
  else if (d?.changed && d.preview) {
    editNote(d.track,d.note.id,d.preview);
    if (window.performance) state.dragEnded = performance.now();
  }
  requestDraw();
});
canvas.addEventListener("pointercancel",()=>{state.drag=null;requestDraw();});
canvas.addEventListener("dblclick",e=>{
  if (e.metaKey || e.ctrlKey || !state.layout || performance.now()-(state.dragEnded ?? -Infinity)<300) return;
  const hit = focusCell(point(e));
  if (!hit || hit.inspect) return;
  if (hit.note) {
    deleteNote(hit.note.id);
    return;
  }
  addNoteAt(hit.track,hit.tick,hit.pitch);
});
function addNoteAt(track,tick,pitch) {
  const start = clamp(snapped(tick),0,state.score.length-1);
  const step = Number($("snap").value) ? snapStep() : Math.max(1,Math.round(state.score.tpb/4));
  const note = {track:track.id,start,end:Math.min(state.score.length,start+step),pitch};
  if (canPlace(track,note)) commit(()=>{
    const id = "new:"+crypto.randomUUID();
    state.draft.added[id] = note;
    state.selection = {type:"note",id,track:track.id};
  });
}
function nudgeNote(event) {
  const {id,track:trackId} = state.selection;
  const track = trackById(trackId), previous = state.noteIndex.get(id);
  if (!previous || trackId!==state.focus) return;
  const {key,shiftKey} = event;
  const direction = key==="ArrowLeft" || key==="ArrowDown" ? -1 : 1;
  const step = snapStep();
  const note = {start:previous.start,end:previous.end,pitch:previous.pitch};
  if (key==="ArrowLeft" || key==="ArrowRight") {
    if (shiftKey) note.end=clamp(note.end+direction*step,note.start+1,state.score.length);
    else {
      const length=note.end-note.start;
      note.start=clamp(note.start+direction*step,0,state.score.length-length);
      note.end=note.start+length;
    }
  } else if (track.role==="rhythm") {
    if (track.channel!==9) return;
    const rows=rhythmLanes().filter(row=>row.track.id===trackId);
    const index=rows.findIndex(row=>row.p===note.pitch);
    note.pitch=rows[clamp(index-direction,0,rows.length-1)].p;
  } else note.pitch=clamp(note.pitch+direction*(shiftKey?12:1),0,127);
  if (note.start===previous.start && note.end===previous.end && note.pitch===previous.pitch) return;
  editNote(track,id,note);
  if (state.noteIndex.get(id)?.start===note.start) {
    const min=scroller.scrollLeft/zoom(), max=tickAt(scroller.clientWidth);
    if (note.start<min || note.start>=max) scroller.scrollLeft=note.start*zoom();
    if (track.role!=="rhythm" && state.layout) {
      const y=pitchY(note.pitch);
      if (y<state.layout.pitchTop) scroller.scrollTop-=state.layout.pitchTop-y;
      else if (y+rowHeight()>state.layout.audioTop) scroller.scrollTop+=y+rowHeight()-state.layout.audioTop;
    }
  }
}
canvas.addEventListener("contextmenu",e=>{
  if (!state.layout || point(e).x<GUTTER) return;
  e.preventDefault();
  const tick = Math.round(tickAt(point(e).x));
  openFlag(tick,tick);
});
scroller.addEventListener("wheel",e=>{
  if (!state.layout || Math.abs(e.deltaX)>Math.abs(e.deltaY) || e.shiftKey) return;
  const {y}=point(e), layout=state.layout;
  const dir=Math.sign(e.deltaY);
  if (y>=layout.audioTop && layout.audio.length>layout.waveRows) {
    state.waveOffset+=dir;
  } else if (rhythmAt(y) && layout.rhythm.length>layout.rhythmHeight/RHYTHM) {
    state.rhythmOffset+=dir;
  } else return;
  e.preventDefault();
  requestDraw();
},{passive:false});

function openFlag(a,b) {
  if (!state.score) return;
  const clampTick = tick => clamp(Math.round(tick),0,state.score.length-1);
  const start=clampTick(Math.min(a,b)),end=clampTick(Math.max(a,b));
  state.pendingFlag={start,end};
  $("flagForm").reset();
  $("flagError").textContent="";
  $("flagLocation").textContent = location(start)+(end>start?" → "+location(end):"");
  $("flagDialog").showModal();
}
$("flagForm").onsubmit=async e=>{
  e.preventDefault();
  const save=e.submitter;
  save.disabled=true;
  try {
    const flag=await request(api("flags"),{
      ...state.pendingFlag, focus:state.focus || state.selection?.track,
      categories:[...document.querySelectorAll("#categories :checked")].map(el=>el.value),
      note:$("note").value, review:$("review").checked,
      active:[...state.score.tracks.filter(t=>visible(t.id)).map(t=>t.id),
        ...[...state.waves].map(AUDIO_ID)].filter(id=>settings(id).volume>0),
      levels:Object.fromEntries([...state.mix].map(([id,mix])=>[id,mix.volume]))
    });
    state.score.flags.push(flag);
    $("flagFilter").value="open";
    state.reviewFlag=flag;
    $("copyReview").hidden=false;
    state.activeFlag=state.pendingFlag;
    $("flagDialog").close();
    flagList();
    requestDraw();
    message(flag.review_requested ? "Flag saved for deeper review." : "Flag saved to QC Studio.");
  } catch(error) { $("flagError").textContent=error.message; }
  finally { save.disabled=false; }
};

$("copyReview").onclick=async ()=>{
  const flag=state.reviewFlag;
  if (!flag) return;
  const details=[
    'Please review the Piano Roll QC flag for "'+state.score.title+'" in the sheet-music project.',
    "Read _work/"+state.slug+"/user_qc_notes.json for flag "+flag.id+" and check the saved piano-roll draft if present.",
    "Bars "+flag.start_bar+"–"+flag.end_bar+(flag.focus_track?" · Track: "+flag.focus_track:""),
    (flag.categories || []).join(", "),
    flag.comment ?? flag.note,
    "Compare the registered MIDI and beat grid with the relevant isolated stem and original mix."
  ].filter(Boolean).join("\n");
  try {
    await navigator.clipboard.writeText(details);
    message("Review prompt copied. Paste it into ChatGPT to start analysis.");
  } catch { message("Clipboard unavailable. Ask ChatGPT to review flag "+flag.id+" for this song."); }
};

$("save").onclick=async ()=>{
  if (!state.dirty || state.saving) return;
  state.saving=true;
  updateButtons();
  try {
    const {revision}=await request(api("draft"),state.draft);
    state.draft.revision=revision;
    state.saved=snapshot();
    message("Draft saved with note edits and syllable assignments.");
  } catch(error) { message(error.message); }
  finally { state.saving=false;updateButtons(); }
};
$("export").onclick=async ()=>{
  if (!state.score) return;
  try {
    const slug=state.slug, blob=await request(api("export"),state.draft,true);
    const url=URL.createObjectURL(blob);
    const a=element("a");
    a.href=url;
    a.download=slug+"_piano_roll.mid";
    a.click();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
    message("MIDI exported. Save the draft to retain any syllable reassignments.");
  } catch(error) { message(error.message); }
};

let audioContext, master, timer, clock, sequence, cursor;
const sounding = new Set();
function secondsAt(tick) {
  const {tpb,beat_times,tempos}=state.score;
  if (beat_times.length>=2) {
    const beat=tick/tpb;
    const i=clamp(Math.floor(beat),0,beat_times.length-2);
    return beat_times[i]+(beat-i)*(beat_times[i+1]-beat_times[i]);
  }
  let seconds=0, last=0, tempo=tempos[0][1];
  for (const [start,next] of tempos.slice(1)) {
    if (start>=tick) break;
    seconds+=(start-last)*tempo/tpb/1e6;
    last=start;
    tempo=next;
  }
  return seconds+(tick-last)*tempo/tpb/1e6;
}
function tickForSeconds(seconds) {
  let lo=0,hi=state.score.length;
  while (lo<hi) {
    const mid=Math.ceil((lo+hi)/2);
    if (secondsAt(mid)<=seconds) lo=mid; else hi=mid-1;
  }
  return lo;
}
function seek(tick, reveal = false) {
  const resume=state.playing;
  if (resume) stop();
  state.tick=clamp(tick,0,state.score.length-1);
  $("bar").value=barIndex(state.tick)+1;
  reviewPerformance();
  if (reveal) scroller.scrollLeft=state.tick*zoom();
  requestDraw();
  if (resume) play();
}
function mixerBus(id) {
  if (!state.buses.has(id)) {
    const gain=audioContext.createGain(), pan=audioContext.createStereoPanner();
    gain.connect(pan).connect(master);
    state.buses.set(id,{gain,pan});
    applyMixerSettings(id);
  }
  return state.buses.get(id);
}
function applyMixerSettings(only) {
  if (!audioContext) return;
  for (const [id,bus] of state.buses) {
    if (only && only!==id) continue;
    const {volume,pan}=settings(id);
    bus.gain.gain.setTargetAtTime(volume/100,audioContext.currentTime,.015);
    bus.pan.pan.setTargetAtTime(pan,audioContext.currentTime,.015);
  }
}
function audioPlayer(key) {
  if (!state.players.has(key)) {
    const audio=new Audio();
    audio.preload="auto";
    audio.src=api("audio/"+key);
    audio.preservesPitch=true;
    const source=audioContext.createMediaElementSource(audio);
    source.connect(mixerBus(AUDIO_ID(key)).gain);
    state.players.set(key,{audio,source});
  }
  return state.players.get(key).audio;
}
function channelValue(track,kind,tick) {
  return (track.performance||[]).findLast(event=>event.kind===kind && event.tick<=tick);
}
function voice({start,end,n,t}, current, contextTime, speed) {
  const begin=contextTime+Math.max(0,start-current)/speed;
  const duration=Math.max(.018,(end-Math.max(start,current))/speed);
  const hit=["click","rhythm"].includes(t.role);
  const osc=audioContext.createOscillator(), gain=audioContext.createGain(), expression=audioContext.createGain();
  osc.type=t.role==="vocal"?"sine":hit?"square":"triangle";
  osc.frequency.value=t.role==="click"?(n.pitch===76?1450:990):
    hit?105+((n.pitch*17)%130):440*Math.pow(2,(n.pitch-69)/12);
  const tick= current > start ? tickForSeconds(current) : n.start;
  const ctl={volume:channelValue(t,"volume",tick)?.value ?? 127,expression:channelValue(t,"expression",tick)?.value ?? 127};
  expression.gain.setValueAtTime(ctl.volume*ctl.expression/(127*127),begin);
  if (!hit) osc.detune.setValueAtTime((channelValue(t,"bend",tick)?.semitones ?? 0)*100,begin);
  for (const event of t.performance||[]) {
    if (event.tick<=tick || event.tick>=n.end) continue;
    const time=begin+(secondsAt(event.tick)-Math.max(start,current))/speed;
    if (time<begin) continue;
    if (event.kind==="bend" && !hit) osc.detune.setValueAtTime(event.semitones*100,time);
    if (event.kind==="volume" || event.kind==="expression") {
      ctl[event.kind]=event.value;
      expression.gain.setValueAtTime(ctl.volume*ctl.expression/(127*127),time);
    }
  }
  const volume=(t.role==="click"?.067:hit?.045:t.role==="vocal"?.105:.061)*(n.velocity/100);
  gain.gain.setValueAtTime(.0001,begin);
  gain.gain.exponentialRampToValueAtTime(volume,begin+.008);
  gain.gain.exponentialRampToValueAtTime(.0001,begin+(hit?Math.min(duration,.07):duration)+.016);
  osc.connect(gain).connect(expression).connect(mixerBus(t.id).gain);
  osc.start(begin);
  osc.stop(begin+(hit?Math.min(duration,.07):duration)+.020);
  sounding.add(osc);
  osc.onended=()=>{sounding.delete(osc);osc.disconnect();gain.disconnect();expression.disconnect();};
}
function stop() {
  state.playing=false;
  state.playToken=null;
  clearInterval(timer);
  for (const {audio} of state.players.values()) audio.pause();
  for (const osc of sounding) {
    try {osc.stop();} catch {}
  }
  sounding.clear();
  $("play").textContent="▶";
  $("play").setAttribute("aria-label","Play");
  requestDraw();
}
async function play() {
  if (state.playing || state.playToken) {stop();return;}
  if (!state.score) return;
  const token=Symbol();
  state.playToken=token;
  if (!audioContext) {
    audioContext=new AudioContext();
    master=audioContext.createDynamicsCompressor();
    master.connect(audioContext.destination);
  }
  try { await audioContext.resume(); } catch(error) {stop();message(error.message);return;}
  if (state.playToken!==token || state.playing) return;
  const from=Math.max(0,secondsAt(state.tick));
  const speed=Number($("speed").value);
  const keys=[...state.waves];
  const players=keys.map(audioPlayer);
  const results=await Promise.allSettled(players.map(async audio=>{
    audio.currentTime=from;
    audio.playbackRate=speed;
    await audio.play();
  }));
  if (state.playToken!==token) return;
  const playingAudio=players.filter((audio,i)=>results[i].status==="fulfilled" && !audio.paused);
  if (playingAudio.length<players.length) message("Some audio stems couldn’t start. Playing the available tracks.");
  // Align tracks after media startup, which may take different times per stem.
  for (const audio of playingAudio) if (Math.abs(audio.currentTime-from)>.045) audio.currentTime=from;
  state.playing=true;
  $("play").textContent="❚❚";
  $("play").setAttribute("aria-label","Pause");
  clock={from,zero:audioContext.currentTime,players:playingAudio};
  sequence=state.score.tracks.filter(t=>visible(t.id)).flatMap(t=>state.notes.get(t.id).map(n=>({
    n,t,start:secondsAt(n.start),end:secondsAt(n.end)
  }))).filter(item=>item.end>from).sort((a,b)=>a.start-b.start);
  cursor=0;
  const next=()=>{
    if (!state.playing) return;
    const now=audioContext.currentTime;
    const elapsed=clock.from+(now-clock.zero)*speed;
    const current=elapsed;
    for (const audio of clock.players) {
      if (!audio.ended && !audio.seeking && audio.readyState>=2 && Math.abs(audio.currentTime-current)>.14) {
        audio.currentTime=current;
      }
    }
    if (current>=secondsAt(state.score.length)) {stop();seek(0);return;}
    while (cursor<sequence.length&&sequence[cursor].start<current+.095*speed) {
      const item=sequence[cursor++];
      if (item.end>current) voice(item,current,now,speed);
    }
    state.tick=tickForSeconds(current);
    if (xAt(state.tick)>scroller.clientWidth-23) {
      scroller.scrollLeft=Math.max(0,state.tick*zoom()-(scroller.clientWidth-GUTTER)*.19);
    }
    requestDraw();
  };
  timer=setInterval(next,28);
  next();
}

$("undo").onclick=()=>restore(state.undo,state.redo);
$("redo").onclick=()=>restore(state.redo,state.undo);
$("left").onclick=()=>syllableShift(-1);
$("right").onclick=()=>syllableShift(1);
$("flag").onclick=()=>openFlag(state.tick,state.tick);
$("flagPerformance").onclick=()=>{
  const note=state.selection?.type==="note" ? state.noteIndex.get(state.selection.id) : null;
  const bar=barIndex(state.tick);
  openFlag(note?.start ?? state.score.bars[bar],note ? note.end-1 : state.score.bars[bar+1]-1);
  const report=$("performance").textContent;
  const category=/Pitch bend|glissando/i.test(report) ? "Pitch slide" : "Dynamics";
  $("categories").querySelector('[value="'+category+'"]').checked=true;
};
$("cancel").onclick=()=>$("flagDialog").close();
$("song").onchange=()=>loadSong($("song").value);
$("play").onclick=play;
$("home").onclick=()=>seek(0,true);
$("bar").onchange=()=>{
  if (!state.score) return;
  const bars=state.score.bars;
  seek(bars[clamp(Math.round(Number($("bar").value)||1),1,bars.length-1)-1],true);
};
function restartPlayback() {
  if (!state.playing && !state.playToken) return;
  stop();
  play();
}
$("speed").onchange=restartPlayback;
$("shortcuts").onclick=()=>$("shortcutDialog").showModal();
$("flagFilter").onchange=()=>{
  clearFlagSelection();
  flagList();
  requestDraw();
};
$("waveUp").onclick=()=>{state.waveOffset--;requestDraw();};
$("waveDown").onclick=()=>{state.waveOffset++;requestDraw();};
for (const button of document.querySelectorAll("[data-wave]")) button.onclick=()=>{
  if (!state.score) return;
  const group=button.dataset.wave;
  setWaves(state.score.audio.filter(a=>group==="all" || waveGroup(a)===group).map(a=>a.key));
  restartPlayback();
};
for (const button of document.querySelectorAll("[data-focus]")) button.onclick=()=>{
  if (state.score) applyFocus(button.dataset.focus);
};
$("reset").onclick=()=>{
  if (!state.score) return;
  stop();
  clearFlagSelection();
  state.selection=state.drag=null;
  state.centerPitch=true;
  state.rhythmOffset=0;
  state.muted.clear();
  $("preset").value="all";
  state.mix.clear();
  $("speed").value="1";
  $("snap").value="4";
  $("zoom").value=previousZoom=Number($("zoom").defaultValue);
  $("pitchzoom").value=previousPitch=Number($("pitchzoom").defaultValue);
  $("word").checked=$("boundary").checked=false;
  $("flagFilter").value="open";
  applyFocus("none");
  setWaves(DEFAULT_WAVES.filter(key=>state.score.audio.some(a=>a.key===key)));
  refreshTracks();
  flagList();
  seek(0,true);
  message("View reset. Draft edits and flags are kept.");
};
$("preset").onchange=()=>{
  if (!state.score) return;
  const role=$("preset").value;
  state.muted=new Set(state.score.tracks.filter(t=>role!=="all"&&t.role!=="click"&&t.role!==role).map(t=>t.id));
  if (state.focus && !visible(state.focus)) applyFocus("none");
  else { refreshTracks(); restartPlayback(); }
};
let previousZoom=Number($("zoom").value), previousPitch=rowHeight();
$("zoom").oninput=()=>{
  const value=Number($("zoom").value);
  if (state.score) {
    const anchor=scroller.scrollLeft+Math.max(0,scroller.clientWidth-GUTTER)/2;
    $("spacer").style.width=Math.max(scroller.clientWidth,GUTTER+state.score.length*zoom())+"px";
    scroller.scrollLeft=anchor*value/previousZoom-Math.max(0,scroller.clientWidth-GUTTER)/2;
  }
  previousZoom=value;
  requestDraw();
};
$("pitchzoom").oninput=()=>{
  if (state.layout) {
    const midpoint=(state.layout.audioTop-state.layout.pitchTop)/2;
    $("spacer").style.height=state.layout.pitchTop+128*rowHeight()+state.layout.height-state.layout.audioTop+"px";
    scroller.scrollTop=(scroller.scrollTop+midpoint)*rowHeight()/previousPitch-midpoint;
  }
  previousPitch=rowHeight();
  requestDraw();
};
scroller.addEventListener("scroll",requestDraw,{passive:true});
new ResizeObserver(requestDraw).observe(scroller);
document.addEventListener("keydown",e=>{
  if (!state.score || state.loading || $("flagDialog").open || $("shortcutDialog").open ||
      /INPUT|SELECT|TEXTAREA/.test(e.target.tagName) || e.isComposing) return;
  const key=e.key.toLowerCase(), primary=e.metaKey||e.ctrlKey;
  const selection=state.selection;
  let action;
  if (primary && key==="z") action=()=>e.shiftKey ? restore(state.redo,state.undo) : restore(state.undo,state.redo);
  else if (primary && key==="s") action=()=>$("save").click();
  else if (primary || e.altKey) return;
  else if (e.code==="Space" && e.target.tagName!=="BUTTON") action=play;
  else if (key==="home") action=()=>seek(0,true);
  else if (key==="f") action=()=>openFlag(state.tick,state.tick);
  else if (key==="?") action=()=>$("shortcutDialog").showModal();
  else if (["-","=","+"].includes(key)) action=()=>{
    const speed=$("speed");
    speed.selectedIndex=clamp(speed.selectedIndex+(key==="-"?-1:1),0,speed.options.length-1);
    restartPlayback();
    message("Playback speed "+speed.options[speed.selectedIndex].text+".");
  };
  else if (e.target.tagName==="BUTTON") return;
  else if (["backspace","delete"].includes(key) && selection?.type==="note" && selection.track===state.focus) action=()=>deleteNote(selection.id);
  else if (key==="n" && selection?.type==="cell") action=()=>addNoteAt(trackById(selection.track),selection.tick,selection.pitch);
  else if (key.startsWith("arrow") && selection?.type==="note") action=()=>nudgeNote(e);
  else if (["arrowleft","arrowright"].includes(key) && selection?.type==="lyric")
    action=()=>syllableShift(key==="arrowleft"?-1:1);
  if (action) {e.preventDefault();action();}
});
window.addEventListener("beforeunload",e=>{
  if (state.dirty) {e.preventDefault();e.returnValue="";}
});

updateButtons();
try {
  const songs=await request("/api/songs");
  if (!songs.length) throw new Error("No recordings are registered in MIDI QC Studio.");
  const preferred=decodeURIComponent(window.location.pathname.split("/")[2]||"");
  $("song").replaceChildren(...songs.map(s=>new Option(s.title,s.slug)));
  const initial=songs.find(s=>s.slug===preferred)||songs.find(s=>s.slug==="rah_rah_rah_ramen")||songs[0];
  await loadSong(initial.slug);
} catch(error) {
  $("loading").textContent=error.message;
  message(error.message);
}
