(() => {
  "use strict";

  const LABEL_COL_W = 192;
  const DEFAULT_TRACKS = [
    { id: "trk_video", name: "Main Video", kind: "video", order: 0, locked: false, hidden: false },
    { id: "trk_graphics", name: "Motion Graphics", kind: "graphics", order: 1, locked: false, hidden: false },
    { id: "trk_text", name: "Callouts & Titles", kind: "text", order: 2, locked: false, hidden: false },
    { id: "trk_subtitles", name: "Subtitles", kind: "subtitles", order: 3, locked: false, hidden: false },
    { id: "trk_audio", name: "Audio & SFX", kind: "audio", order: 4, locked: false, hidden: false },
  ];

  const state = {
    compositions: [],
    compId: null,
    doc: null,
    selected: null, // { kind: 'scene'|'sub', id: string }
    undoStack: [],
    redoStack: [],
    saveTimer: null,
    drag: null,
    trim: null,
    pxPerSec: 60,
    playheadSec: 0,
    snapEnabled: true,
    dirty: false,
    templates: [],
    templateCategories: [],
    lastSavedHash: "",
  };

  const $ = (id) => document.getElementById(id);
  const els = {
    saveStateBadge: $("saveStateBadge"),
    cacheBadge: $("cacheBadge"),
    undoBtn: $("undoBtn"),
    redoBtn: $("redoBtn"),
    previewBtn: $("previewBtn"),
    exportBtn: $("exportBtn"),
    compSelect: $("compSelect"),
    newCompBtn: $("newCompBtn"),
    compTitleInput: $("compTitleInput"),
    rendererSelect: $("rendererSelect"),
    themeBgInput: $("themeBgInput"),
    themeAccentInput: $("themeAccentInput"),
    toggleTemplatesBtn: $("toggleTemplatesBtn"),
    closeTemplatesBtn: $("closeTemplatesBtn"),
    templateDrawer: $("templateDrawer"),
    tplCategorySelect: $("tplCategorySelect"),
    tplSearchInput: $("tplSearchInput"),
    tplCountLabel: $("tplCountLabel"),
    templateGrid: $("templateGrid"),
    deleteCompBtn: $("deleteCompBtn"),
    stageMeta: $("stageMeta"),
    downloadExportLink: $("downloadExportLink"),
    previewVideo: $("previewVideo"),
    sceneThumbPreview: $("sceneThumbPreview"),
    stagePlaceholder: $("stagePlaceholder"),
    renderStatsBar: $("renderStatsBar"),
    stepBackBtn: $("stepBackBtn"),
    playPauseBtn: $("playPauseBtn"),
    stepFwdBtn: $("stepFwdBtn"),
    timecodeDisplay: $("timecodeDisplay"),
    snapToggle: $("snapToggle"),
    splitAtPlayheadBtn: $("splitAtPlayheadBtn"),
    zoomRange: $("zoomRange"),
    zoomOutBtn: $("zoomOutBtn"),
    zoomInBtn: $("zoomInBtn"),
    inspectorTitle: $("inspectorTitle"),
    inspectorSub: $("inspectorSub"),
    inspectorEmpty: $("inspectorEmpty"),
    sceneInspector: $("sceneInspector"),
    subInspector: $("subInspector"),
    scType: $("scType"),
    scHeadline: $("scHeadline"),
    scSubtext: $("scSubtext"),
    scMetric: $("scMetric"),
    scItems: $("scItems"),
    scStart: $("scStart"),
    scEnd: $("scEnd"),
    scX: $("scX"),
    scY: $("scY"),
    scScale: $("scScale"),
    scOpacity: $("scOpacity"),
    scEnter: $("scEnter"),
    scEasing: $("scEasing"),
    scColor: $("scColor"),
    scAccent: $("scAccent"),
    scBg: $("scBg"),
    scEnabled: $("scEnabled"),
    scMoveUpBtn: $("scMoveUpBtn"),
    scMoveDownBtn: $("scMoveDownBtn"),
    scDupBtn: $("scDupBtn"),
    scDelBtn: $("scDelBtn"),
    subText: $("subText"),
    subStart: $("subStart"),
    subEnd: $("subEnd"),
    subDelBtn: $("subDelBtn"),
    addSceneType: $("addSceneType"),
    addSceneBtn: $("addSceneBtn"),
    addSubBtn: $("addSubBtn"),
    timelineScroll: $("timelineScroll"),
    timelineSurface: $("timelineSurface"),
    timelinePlayhead: $("timelinePlayhead"),
    timelineRuler: $("timelineRuler"),
    timelineTracks: $("timelineTracks"),
  };

  const clone = (o) => JSON.parse(JSON.stringify(o));
  const fps = () => Math.max(10, Number((state.doc && state.doc.fps) || 30));
  const snapToFrame = (sec) => Math.max(0, Math.round(sec * fps()) / fps());

  function snapTime(rawSec, excludeId = "") {
    let t = Math.max(0, Number(rawSec) || 0);
    if (!state.snapEnabled || !state.doc) return Math.round(t * 1000) / 1000;
    const threshold = 10 / state.pxPerSec; // ~10px magnetic snap window
    const candidates = [0, state.playheadSec, Math.round(t * 2) / 2];
    for (const s of state.doc.scenes || []) {
      if (s.id === excludeId) continue;
      candidates.push(Number(s.start), Number(s.end));
    }
    for (const s of state.doc.subtitles || []) {
      if (s.id === excludeId) continue;
      candidates.push(Number(s.start), Number(s.end));
    }
    let best = t;
    let bestDist = threshold;
    for (const c of candidates) {
      const d = Math.abs(t - c);
      if (d < bestDist) {
        best = c;
        bestDist = d;
      }
    }
    return Math.round(best * 1000) / 1000;
  }

  function formatTimecode(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const mins = Math.floor(s / 60);
    const rem = s - mins * 60;
    const frame = Math.floor(s * fps());
    return `${String(mins).padStart(2, "0")}:${rem.toFixed(2).padStart(5, "0")} · f${frame}`;
  }

  function setPlayhead(sec, syncVideo = true) {
    const maxD = computeDuration();
    state.playheadSec = Math.max(0, Math.min(maxD, Number(sec) || 0));
    els.timecodeDisplay.textContent = formatTimecode(state.playheadSec);
    els.timelinePlayhead.style.left = `${LABEL_COL_W + state.playheadSec * state.pxPerSec}px`;
    if (syncVideo && !els.previewVideo.hidden && Math.abs((els.previewVideo.currentTime || 0) - state.playheadSec) > 0.08) {
      try { els.previewVideo.currentTime = state.playheadSec; } catch {}
    }
    // Sync active scene thumbnail preview when video isn't visible
    if (els.previewVideo.hidden && state.doc) {
      const hit = (state.doc.scenes || []).find(
        (s) => s.enabled !== false && s.type !== "video_clip" && s.type !== "audio_sfx" && s.start <= state.playheadSec && state.playheadSec <= s.end
      );
      if (hit && (!state.selected || state.selected.id !== hit.id)) {
        showSceneThumbnail(hit.id, false);
      }
    }
  }

  function setSaveBadge(text, tone = "neutral") {
    els.saveStateBadge.textContent = text;
    els.saveStateBadge.className = `status-pill status-${tone}`;
  }

  function getTrack(trackId) {
    if (!state.doc || !state.doc.tracks) return null;
    return state.doc.tracks.find((t) => t.id === trackId) || null;
  }

  function isTrackLocked(trackId) {
    const t = getTrack(trackId);
    return Boolean(t && t.locked);
  }

  function pushUndo() {
    if (!state.doc) return;
    const snap = JSON.stringify(state.doc);
    if (state.undoStack.length && state.undoStack[state.undoStack.length - 1] === snap) return;
    state.undoStack.push(snap);
    if (state.undoStack.length > 60) state.undoStack.shift();
    state.redoStack = [];
    syncUndoButtons();
  }

  function syncUndoButtons() {
    els.undoBtn.disabled = state.undoStack.length === 0;
    els.redoBtn.disabled = state.redoStack.length === 0;
  }

  function scheduleAutosave() {
    state.dirty = true;
    setSaveBadge("Saving...", "neutral");
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(() => { saveCurrentComposition(); }, 600);
  }

  async function refreshCacheStats() {
    try {
      const res = await fetch("/api/cache/stats");
      if (!res.ok) return;
      const st = await res.json();
      els.cacheBadge.textContent = `Cache: ${st.entries} · ${st.size_mb} MB (${st.hit_rate_pct}% hit)`;
    } catch {}
  }

  async function saveCurrentComposition() {
    if (!state.compId || !state.doc) return;
    const serialized = JSON.stringify(state.doc);
    if (serialized === state.lastSavedHash) {
      state.dirty = false;
      setSaveBadge("Autosaved · 0 AI credits", "ok");
      return;
    }
    try {
      const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ document: state.doc }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        setSaveBadge(err.detail || "Save failed", "err");
        return;
      }
      const data = await res.json();
      state.dirty = false;
      state.doc = data.composition.document;
      state.lastSavedHash = JSON.stringify(state.doc);
      setSaveBadge("Autosaved · 0 AI credits", "ok");
      if (state.selected && state.selected.kind === "scene") showSceneThumbnail(state.selected.id, true);
      const idx = state.compositions.findIndex((c) => c.id === state.compId);
      if (idx >= 0) state.compositions[idx].title = state.doc.title;
      renderCompSelect();
    } catch {
      setSaveBadge("Offline / Save error", "err");
    }
  }

  function showSceneThumbnail(sceneId, force = false) {
    if (!state.compId) return;
    els.previewVideo.hidden = true;
    els.stagePlaceholder.hidden = true;
    els.sceneThumbPreview.hidden = false;
    const q = force ? `?t=${Date.now()}` : "";
    els.sceneThumbPreview.src = `/api/compositions/${encodeURIComponent(state.compId)}/scenes/${encodeURIComponent(sceneId)}/thumbnail${q}`;
    els.stageMeta.textContent = `Cached scene thumbnail (${sceneId})`;
  }

  function renderCompSelect() {
    els.compSelect.innerHTML = "";
    for (const c of state.compositions) {
      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = `${c.title} (${Math.round(c.duration_sec || 0)}s)`;
      if (c.id === state.compId) opt.selected = true;
      els.compSelect.appendChild(opt);
    }
  }

  function renderHeaderFields() {
    if (!state.doc) return;
    els.compTitleInput.value = state.doc.title || "";
    els.rendererSelect.value = state.doc.renderer_backend || "pillow";
    els.themeBgInput.value = (state.doc.theme && state.doc.theme.bg_color) || "#F3F4F7";
    els.themeAccentInput.value = (state.doc.theme && state.doc.theme.accent_color) || "#FF5500";
  }

  function computeDuration() {
    if (!state.doc) return 10;
    const ms = Math.max(
      Number(state.doc.duration_sec || 0),
      ...(state.doc.scenes || []).map((s) => Number(s.end || 0)),
      ...(state.doc.subtitles || []).map((s) => Number(s.end || 0)),
      8
    );
    return Math.ceil(ms + 2);
  }

  function renderTimeline() {
    if (!state.doc) {
      els.timelineRuler.innerHTML = "";
      els.timelineTracks.innerHTML = "";
      return;
    }
    const dur = computeDuration();
    const trackW = Math.max(780, dur * state.pxPerSec);
    els.timelineSurface.style.width = `${LABEL_COL_W + trackW}px`;

    // Ruler with clickable playhead scrubbing
    els.timelineRuler.innerHTML = "";
    const rulerInner = document.createElement("div");
    rulerInner.className = "ruler-inner";
    rulerInner.style.width = `${trackW}px`;
    const step = state.pxPerSec < 38 ? 4 : state.pxPerSec > 100 ? 1 : 2;
    for (let s = 0; s <= dur; s += step) {
      const tick = document.createElement("span");
      tick.className = "ruler-tick";
      tick.style.left = `${s * state.pxPerSec}px`;
      tick.textContent = `${s}s`;
      rulerInner.appendChild(tick);
    }
    rulerInner.addEventListener("click", (e) => {
      const rect = rulerInner.getBoundingClientRect();
      setPlayhead(snapTime((e.clientX - rect.left) / state.pxPerSec));
    });
    els.timelineRuler.appendChild(rulerInner);

    els.timelineTracks.innerHTML = "";
    if (!state.doc.tracks || !state.doc.tracks.length) state.doc.tracks = clone(DEFAULT_TRACKS);
    const tracks = state.doc.tracks.slice().sort((a, b) => (a.order || 0) - (b.order || 0));

    for (const trk of tracks) {
      const row = document.createElement("div");
      row.className = `timeline-row${trk.hidden ? " is-hidden-track" : ""}${trk.locked ? " is-locked-track" : ""}`;
      row.dataset.trackId = trk.id;

      // Track header with visibility & lock controls
      const label = document.createElement("div");
      label.className = "timeline-track-label";
      const nameSpan = document.createElement("span");
      nameSpan.className = "track-name-txt";
      nameSpan.textContent = trk.name;
      label.appendChild(nameSpan);

      const ctrlWrap = document.createElement("div");
      ctrlWrap.className = "track-ctrl-btns";
      const visBtn = document.createElement("button");
      visBtn.type = "button";
      visBtn.className = `track-mini-btn${trk.hidden ? " is-off" : ""}`;
      visBtn.title = trk.hidden ? "Show track" : "Hide track";
      visBtn.textContent = trk.hidden ? "Off" : "Vis";
      visBtn.addEventListener("click", () => {
        pushUndo();
        trk.hidden = !trk.hidden;
        renderTimeline();
        scheduleAutosave();
      });

      const lockBtn = document.createElement("button");
      lockBtn.type = "button";
      lockBtn.className = `track-mini-btn${trk.locked ? " is-locked" : ""}`;
      lockBtn.title = trk.locked ? "Unlock track" : "Lock track";
      lockBtn.textContent = trk.locked ? "Lck" : "Unl";
      lockBtn.addEventListener("click", () => {
        pushUndo();
        trk.locked = !trk.locked;
        renderTimeline();
        scheduleAutosave();
      });

      ctrlWrap.appendChild(visBtn);
      ctrlWrap.appendChild(lockBtn);
      label.appendChild(ctrlWrap);
      row.appendChild(label);

      const lane = document.createElement("div");
      lane.className = "timeline-lane";
      lane.style.width = `${trackW}px`;
      lane.dataset.trackId = trk.id;

      lane.addEventListener("dragover", (e) => {
        if (state.drag && !trk.locked && trk.kind !== "subtitles") {
          e.preventDefault();
          lane.classList.add("is-drop-target");
        }
      });
      lane.addEventListener("dragleave", () => lane.classList.remove("is-drop-target"));
      lane.addEventListener("drop", (e) => {
        e.preventDefault();
        lane.classList.remove("is-drop-target");
        if (!state.drag || state.drag.kind !== "scene" || trk.locked || trk.kind === "subtitles") return;
        const sc = state.doc.scenes.find((x) => x.id === state.drag.id);
        if (!sc || isTrackLocked(sc.track_id)) return;
        pushUndo();
        const rect = lane.getBoundingClientRect();
        const newStart = snapTime((e.clientX - rect.left) / state.pxPerSec, sc.id);
        const span = Math.max(0.5, Number(sc.end) - Number(sc.start));
        sc.track_id = trk.id;
        sc.start = newStart;
        sc.end = Math.round((newStart + span) * 1000) / 1000;
        state.drag = null;
        renderTimeline();
        renderInspector();
        scheduleAutosave();
      });

      if (trk.kind === "subtitles") {
        for (const sub of state.doc.subtitles || []) {
          lane.appendChild(makeClipBlock("sub", sub.id, sub.text || "Subtitle", sub.start, sub.end, "clip-sub", false, trk.locked));
        }
      } else {
        const scenes = (state.doc.scenes || []).filter((s) => (s.track_id || "trk_graphics") === trk.id);
        for (const sc of scenes) {
          const cls = `clip-${sc.type === "video_clip" ? "video" : sc.type === "audio_sfx" ? "audio" : sc.type === "lower_third" ? "text" : "graphic"}`;
          lane.appendChild(makeClipBlock("scene", sc.id, sc.label || sc.headline || sc.type, sc.start, sc.end, cls, sc.enabled === false, trk.locked));
        }
      }
      row.appendChild(lane);
      els.timelineTracks.appendChild(row);
    }
    setPlayhead(state.playheadSec, false);
  }

  function makeClipBlock(kind, id, label, start, end, cls, disabled = false, locked = false) {
    const wrap = document.createElement("div");
    wrap.className = `timeline-clip ${cls}${disabled ? " is-disabled" : ""}${locked ? " is-locked" : ""}`;
    if (state.selected && state.selected.kind === kind && state.selected.id === id) wrap.classList.add("is-selected");
    wrap.style.left = `${Math.max(0, Number(start) * state.pxPerSec)}px`;
    wrap.style.width = `${Math.max(44, (Number(end) - Number(start)) * state.pxPerSec)}px`;
    wrap.title = `${label} (${Number(start).toFixed(2)}s – ${Number(end).toFixed(2)}s)`;

    const txt = document.createElement("span");
    txt.className = "clip-label";
    txt.textContent = label;
    wrap.appendChild(txt);

    wrap.addEventListener("click", (e) => {
      if (e.target.classList.contains("trim-handle")) return;
      state.selected = { kind, id };
      setPlayhead(start, true);
      renderTimeline();
      renderInspector();
      if (kind === "scene") {
        const sc = (state.doc.scenes || []).find((x) => x.id === id);
        if (sc && sc.type !== "video_clip" && sc.type !== "audio_sfx") showSceneThumbnail(id, false);
      }
    });

    if (!locked && kind === "scene") {
      wrap.draggable = true;
      wrap.addEventListener("dragstart", (e) => {
        if (state.trim) { e.preventDefault(); return; }
        state.drag = { kind: "scene", id };
      });
      wrap.addEventListener("dragend", () => { state.drag = null; });
    }

    // Left & right interactive trim handles
    if (!locked) {
      ["left", "right"].forEach((edge) => {
        const h = document.createElement("span");
        h.className = `trim-handle trim-${edge}`;
        h.title = `Drag to trim ${edge} edge`;
        h.addEventListener("mousedown", (e) => {
          e.stopPropagation();
          e.preventDefault();
          pushUndo();
          state.trim = { kind, id, edge, startX: e.clientX, origStart: Number(start), origEnd: Number(end) };
        });
        wrap.appendChild(h);
      });
    }
    return wrap;
  }

  window.addEventListener("mousemove", (e) => {
    if (!state.trim || !state.doc) return;
    const t = state.trim;
    const list = t.kind === "scene" ? state.doc.scenes : state.doc.subtitles;
    const item = (list || []).find((x) => x.id === t.id);
    if (!item) return;
    const dxSec = (e.clientX - t.startX) / state.pxPerSec;
    if (t.edge === "left") {
      item.start = Math.min(item.end - 0.4, snapTime(t.origStart + dxSec, item.id));
    } else {
      item.end = Math.max(item.start + 0.4, snapTime(t.origEnd + dxSec, item.id));
    }
    renderTimeline();
    renderInspector();
  });

  window.addEventListener("mouseup", () => {
    if (!state.trim) return;
    state.trim = null;
    scheduleAutosave();
  });

  function renderInspector() {
    if (!state.doc || !state.selected) {
      els.inspectorEmpty.hidden = false;
      els.sceneInspector.hidden = true;
      els.subInspector.hidden = true;
      els.inspectorTitle.textContent = "Inspector";
      els.inspectorSub.textContent = "Select a timeline item";
      return;
    }
    els.inspectorEmpty.hidden = true;

    if (state.selected.kind === "scene") {
      const sc = (state.doc.scenes || []).find((x) => x.id === state.selected.id);
      if (!sc) { state.selected = null; return renderInspector(); }
      els.sceneInspector.hidden = false;
      els.subInspector.hidden = true;
      els.inspectorTitle.textContent = sc.label || sc.type.replaceAll("_", " ");
      els.inspectorSub.textContent = `${sc.start.toFixed(2)}s – ${sc.end.toFixed(2)}s (${(sc.end - sc.start).toFixed(2)}s)`;
      els.scType.value = sc.type;
      els.scHeadline.value = sc.headline || "";
      els.scSubtext.value = sc.subtext || "";
      els.scMetric.value = sc.metric_text || "";
      els.scItems.value = (sc.items || []).join("\n");
      els.scStart.value = sc.start;
      els.scEnd.value = sc.end;
      const tr = sc.transform || {};
      els.scX.value = tr.x ?? 0.5;
      els.scY.value = tr.y ?? 0.5;
      els.scScale.value = tr.scale ?? 1.0;
      els.scOpacity.value = tr.opacity ?? 1.0;
      const an = sc.animation || {};
      els.scEnter.value = an.enter || "slide_up";
      els.scEasing.value = an.easing || "ease_out_expo";
      const st = sc.style || {};
      els.scColor.value = st.color || state.doc.theme.ink_color || "#11151C";
      els.scAccent.value = st.accent_color || state.doc.theme.accent_color || "#FF5500";
      els.scBg.value = st.bg_color || state.doc.theme.card_color || "#FFFFFF";
      els.scEnabled.checked = sc.enabled !== false;
    } else {
      const sub = (state.doc.subtitles || []).find((x) => x.id === state.selected.id);
      if (!sub) { state.selected = null; return renderInspector(); }
      els.sceneInspector.hidden = true;
      els.subInspector.hidden = false;
      els.inspectorTitle.textContent = "Subtitle Cue";
      els.inspectorSub.textContent = `${sub.start.toFixed(2)}s – ${sub.end.toFixed(2)}s`;
      els.subText.value = sub.text || "";
      els.subStart.value = sub.start;
      els.subEnd.value = sub.end;
    }
  }

  // ── 60-Template Library Drawer ────────────────────────────────────────────
  async function loadTemplates() {
    if (state.templates.length) return;
    const res = await fetch("/api/templates");
    if (!res.ok) return;
    const data = await res.json();
    state.templates = data.templates || [];
    state.templateCategories = data.categories || [];
    els.tplCategorySelect.innerHTML = '<option value="all">All Categories</option>';
    for (const c of state.templateCategories) {
      const o = document.createElement("option");
      o.value = c.id;
      o.textContent = c.label;
      els.tplCategorySelect.appendChild(o);
    }
    els.toggleTemplatesBtn.textContent = `Templates (${state.templates.length})`;
    renderTemplates();
  }

  function renderTemplates() {
    const cat = els.tplCategorySelect.value;
    const q = (els.tplSearchInput.value || "").trim().toLowerCase();
    const filtered = state.templates.filter((t) => {
      if (cat !== "all" && t.category !== cat) return false;
      if (q && !`${t.name} ${t.description} ${(t.tags || []).join(" ")}`.toLowerCase().includes(q)) return false;
      return true;
    });
    els.tplCountLabel.textContent = String(filtered.length);
    els.templateGrid.innerHTML = "";
    for (const t of filtered) {
      const card = document.createElement("div");
      card.className = "template-card";
      const st = (t.scene && t.scene.style) || {};
      const sw = document.createElement("span");
      sw.className = "tpl-accent-bar";
      sw.style.background = st.accent_color || "#FF5500";
      card.appendChild(sw);

      const h = document.createElement("strong");
      h.textContent = t.name;
      card.appendChild(h);

      const p = document.createElement("span");
      p.className = "tpl-desc";
      p.textContent = `${t.duration_sec}s · ${t.aspect_hint} · ${t.description}`;
      card.appendChild(p);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ghost-btn tpl-insert-btn";
      btn.textContent = "+ Insert at playhead";
      btn.addEventListener("click", () => insertTemplate(t.id));
      card.appendChild(btn);
      els.templateGrid.appendChild(card);
    }
  }

  async function insertTemplate(templateId) {
    if (!state.doc) return;
    const res = await fetch(`/api/templates/${encodeURIComponent(templateId)}/instantiate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ start_sec: state.playheadSec }),
    });
    if (!res.ok) return;
    const data = await res.json();
    pushUndo();
    state.doc.scenes.push(data.scene);
    state.selected = { kind: "scene", id: data.scene.id };
    renderTimeline();
    renderInspector();
    scheduleAutosave();
    setSaveBadge(`Inserted template · 0 AI credits`, "ok");
  }

  // ── Composition Load / Create / Render ────────────────────────────────────
  async function loadComposition(id) {
    const res = await fetch(`/api/compositions/${encodeURIComponent(id)}`);
    if (!res.ok) return;
    const data = await res.json();
    state.compId = data.composition.id;
    state.doc = data.composition.document;
    state.lastSavedHash = JSON.stringify(state.doc);
    state.undoStack = [];
    state.redoStack = [];
    state.selected = null;
    syncUndoButtons();
    renderCompSelect();
    renderHeaderFields();
    renderTimeline();
    renderInspector();
    setPlayhead(0, false);
    const firstGraphic = (state.doc.scenes || []).find((s) => s.type !== "video_clip" && s.type !== "audio_sfx");
    if (firstGraphic) {
      state.selected = { kind: "scene", id: firstGraphic.id };
      renderTimeline();
      renderInspector();
      showSceneThumbnail(firstGraphic.id, false);
    } else {
      els.sceneThumbPreview.hidden = true;
      els.previewVideo.hidden = true;
      els.stagePlaceholder.hidden = false;
    }
    const url = new URL(window.location.href);
    url.searchParams.set("id", id);
    window.history.replaceState({}, "", url.toString());
  }

  async function fetchCompositions() {
    const meRes = await fetch("/api/auth/me");
    if (meRes.status === 401) { window.location.href = "/login?next=/editor"; return; }
    const res = await fetch("/api/compositions");
    if (!res.ok) return;
    const data = await res.json();
    state.compositions = data.compositions || [];
    const reqId = new URLSearchParams(window.location.search).get("id");
    if (reqId && state.compositions.some((c) => c.id === reqId)) await loadComposition(reqId);
    else if (state.compositions.length > 0) await loadComposition(state.compositions[0].id);
    else await createSampleComposition();
    refreshCacheStats();
    loadTemplates();
  }

  async function createSampleComposition() {
    const doc = {
      title: "New Motion Composition",
      width: 1920, height: 1080, fps: 30, duration_sec: 12,
      renderer_backend: els.rendererSelect.value || "pillow",
      theme: {
        id: "d01_braun_swiss_orange", name: "Braun Swiss Orange",
        bg_color: "#F3F4F7", card_color: "#FFFFFF", ink_color: "#11151C",
        muted_color: "#646B78", accent_color: "#FF5500", grid_style: "grid", card_style: "elevated",
      },
      tracks: clone(DEFAULT_TRACKS),
      scenes: [
        { id: `sc_${Math.random().toString(36).slice(2, 9)}`, track_id: "trk_graphics", type: "kinetic_title", label: "Opening Hook", start: 0.0, end: 3.5, headline: "Reusable Motion Engine" },
        { id: `sc_${Math.random().toString(36).slice(2, 9)}`, track_id: "trk_graphics", type: "metric_pulse", label: "Zero Extra AI", start: 3.5, end: 7.0, headline: "Saved On Re-Edits", metric_text: "$0.00", progress_val: 0.92 },
        { id: `sc_${Math.random().toString(36).slice(2, 9)}`, track_id: "trk_graphics", type: "infographic_bar", label: "Cache Speedup", start: 7.0, end: 11.0, headline: "Scene Cache Hit Rate", bars: [{ label: "Cold Render", value: 100 }, { label: "1 Scene Edited", value: 28 }, { label: "Cached Export", value: 8 }] },
      ],
      subtitles: [{ id: "sub_1", start: 0.4, end: 3.4, text: "Edit scenes visually without spending extra AI credits." }],
    };
    const res = await fetch("/api/compositions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ document: doc }),
    });
    if (!res.ok) return;
    const data = await res.json();
    state.compositions.unshift(data.composition);
    await loadComposition(data.composition.id);
  }

  async function runRender(tier) {
    if (!state.compId) return;
    if (state.dirty) await saveCurrentComposition();
    const btn = tier === "preview" ? els.previewBtn : els.exportBtn;
    const oldLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = tier === "preview" ? "Rendering..." : "Exporting...";
    els.renderStatsBar.hidden = false;
    els.renderStatsBar.textContent = `Running ${tier} render (unchanged scenes load from cache)...`;
    try {
      const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}/${tier}`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) { els.renderStatsBar.textContent = data.detail || "Render failed."; return; }
      els.sceneThumbPreview.hidden = true;
      els.stagePlaceholder.hidden = true;
      els.previewVideo.hidden = false;
      els.previewVideo.src = data.url;
      els.stageMeta.textContent = `${tier.toUpperCase()} · ${data.resolution} · ${data.fps}fps · ${data.size_mb} MB`;
      els.renderStatsBar.textContent = `Done in ${data.elapsed_sec}s · ${data.cache_hits} cached · ${data.cache_misses} rendered · engine: ${(data.renderers_used || []).join(", ")}`;
      els.downloadExportLink.hidden = false;
      els.downloadExportLink.href = `/api/compositions/${encodeURIComponent(state.compId)}/render/${tier}?download=true`;
      els.downloadExportLink.textContent = tier === "final" ? "Download Final MP4" : "Download Preview";
      refreshCacheStats();
    } catch {
      els.renderStatsBar.textContent = "Network error during render.";
    } finally {
      btn.disabled = false;
      btn.textContent = oldLabel;
    }
  }

  function applySceneEdit() {
    if (!state.doc || !state.selected || state.selected.kind !== "scene") return;
    const sc = state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isTrackLocked(sc.track_id)) return;
    pushUndo();
    sc.type = els.scType.value;
    sc.headline = els.scHeadline.value;
    sc.label = (els.scHeadline.value || sc.type.replaceAll("_", " ")).slice(0, 36);
    sc.subtext = els.scSubtext.value;
    sc.metric_text = els.scMetric.value;
    sc.items = els.scItems.value.split("\n").map((s) => s.trim()).filter(Boolean).slice(0, 8);
    sc.start = snapToFrame(Math.max(0, Number(els.scStart.value) || 0));
    sc.end = snapToFrame(Math.max(sc.start + 0.4, Number(els.scEnd.value) || sc.start + 2));
    sc.transform = {
      ...(sc.transform || {}),
      x: Math.max(0, Math.min(1, Number(els.scX.value))),
      y: Math.max(0, Math.min(1, Number(els.scY.value))),
      scale: Math.max(0.4, Math.min(2.5, Number(els.scScale.value) || 1)),
      opacity: Math.max(0, Math.min(1, Number(els.scOpacity.value) || 1)),
    };
    sc.animation = { ...(sc.animation || {}), enter: els.scEnter.value, easing: els.scEasing.value };
    sc.style = { ...(sc.style || {}), color: els.scColor.value, accent_color: els.scAccent.value, bg_color: els.scBg.value };
    sc.enabled = els.scEnabled.checked;
    renderTimeline();
    scheduleAutosave();
  }

  function splitSelectedAtPlayhead() {
    if (!state.doc || !state.selected || state.selected.kind !== "scene") return;
    const sc = state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isTrackLocked(sc.track_id)) return;
    if (state.playheadSec <= sc.start + 0.4 || state.playheadSec >= sc.end - 0.4) return;
    pushUndo();
    const right = clone(sc);
    right.id = `sc_${Math.random().toString(36).slice(2, 9)}`;
    right.start = snapToFrame(state.playheadSec);
    sc.end = right.start;
    state.doc.scenes.push(right);
    state.selected = { kind: "scene", id: right.id };
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  }

  // Controls & keyboard bindings
  els.toggleTemplatesBtn.addEventListener("click", () => {
    els.templateDrawer.hidden = !els.templateDrawer.hidden;
    if (!els.templateDrawer.hidden) loadTemplates();
  });
  els.closeTemplatesBtn.addEventListener("click", () => { els.templateDrawer.hidden = true; });
  els.tplCategorySelect.addEventListener("change", renderTemplates);
  els.tplSearchInput.addEventListener("input", renderTemplates);

  els.zoomRange.addEventListener("input", () => { state.pxPerSec = Number(els.zoomRange.value) || 60; renderTimeline(); });
  els.zoomOutBtn.addEventListener("click", () => { state.pxPerSec = Math.max(24, state.pxPerSec - 16); els.zoomRange.value = state.pxPerSec; renderTimeline(); });
  els.zoomInBtn.addEventListener("click", () => { state.pxPerSec = Math.min(160, state.pxPerSec + 16); els.zoomRange.value = state.pxPerSec; renderTimeline(); });
  els.snapToggle.addEventListener("change", () => { state.snapEnabled = els.snapToggle.checked; });
  els.stepBackBtn.addEventListener("click", () => setPlayhead(state.playheadSec - 1 / fps()));
  els.stepFwdBtn.addEventListener("click", () => setPlayhead(state.playheadSec + 1 / fps()));
  els.playPauseBtn.addEventListener("click", () => {
    if (els.previewVideo.hidden) return;
    if (els.previewVideo.paused) { els.previewVideo.play().catch(() => {}); els.playPauseBtn.textContent = "Pause"; }
    else { els.previewVideo.pause(); els.playPauseBtn.textContent = "Play"; }
  });
  els.previewVideo.addEventListener("timeupdate", () => setPlayhead(els.previewVideo.currentTime || 0, false));
  els.previewVideo.addEventListener("play", () => { els.playPauseBtn.textContent = "Pause"; });
  els.previewVideo.addEventListener("pause", () => { els.playPauseBtn.textContent = "Play"; });
  els.splitAtPlayheadBtn.addEventListener("click", splitSelectedAtPlayhead);

  els.compSelect.addEventListener("change", () => loadComposition(els.compSelect.value));
  els.newCompBtn.addEventListener("click", createSampleComposition);
  els.deleteCompBtn.addEventListener("click", async () => {
    if (!state.compId || !confirm("Delete this composition and its cached scenes?")) return;
    await fetch(`/api/compositions/${encodeURIComponent(state.compId)}`, { method: "DELETE" });
    state.compId = null;
    await fetchCompositions();
  });

  els.compTitleInput.addEventListener("input", () => { if (!state.doc) return; state.doc.title = els.compTitleInput.value; scheduleAutosave(); });
  els.rendererSelect.addEventListener("change", () => { if (!state.doc) return; pushUndo(); state.doc.renderer_backend = els.rendererSelect.value; scheduleAutosave(); });
  [els.themeBgInput, els.themeAccentInput].forEach((inp) => {
    inp.addEventListener("input", () => {
      if (!state.doc) return;
      state.doc.theme.bg_color = els.themeBgInput.value;
      state.doc.theme.accent_color = els.themeAccentInput.value;
      scheduleAutosave();
    });
  });

  els.sceneInspector.addEventListener("change", applySceneEdit);
  els.subInspector.addEventListener("change", () => {
    if (!state.doc || !state.selected || state.selected.kind !== "sub") return;
    const sub = state.doc.subtitles.find((x) => x.id === state.selected.id);
    if (!sub || isTrackLocked("trk_subtitles")) return;
    pushUndo();
    sub.text = els.subText.value;
    sub.start = snapToFrame(Math.max(0, Number(els.subStart.value) || 0));
    sub.end = snapToFrame(Math.max(sub.start + 0.4, Number(els.subEnd.value) || sub.start + 2));
    renderTimeline();
    scheduleAutosave();
  });

  els.scMoveUpBtn.addEventListener("click", () => {
    const sc = state.selected && state.selected.kind === "scene" && state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isTrackLocked(sc.track_id)) return;
    pushUndo();
    const shift = Math.min(sc.start, 1.0);
    sc.start = snapToFrame(sc.start - shift);
    sc.end = snapToFrame(sc.end - shift);
    renderTimeline(); renderInspector(); scheduleAutosave();
  });
  els.scMoveDownBtn.addEventListener("click", () => {
    const sc = state.selected && state.selected.kind === "scene" && state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isTrackLocked(sc.track_id)) return;
    pushUndo();
    sc.start = snapToFrame(sc.start + 1.0);
    sc.end = snapToFrame(sc.end + 1.0);
    renderTimeline(); renderInspector(); scheduleAutosave();
  });
  els.scDupBtn.addEventListener("click", () => {
    const sc = state.selected && state.selected.kind === "scene" && state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isTrackLocked(sc.track_id)) return;
    pushUndo();
    const copy = clone(sc);
    copy.id = `sc_${Math.random().toString(36).slice(2, 9)}`;
    const span = sc.end - sc.start;
    copy.start = sc.end;
    copy.end = snapToFrame(sc.end + span);
    state.doc.scenes.push(copy);
    state.selected = { kind: "scene", id: copy.id };
    renderTimeline(); renderInspector(); scheduleAutosave();
  });
  els.scDelBtn.addEventListener("click", () => {
    const sc = state.selected && state.selected.kind === "scene" && state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isTrackLocked(sc.track_id)) return;
    pushUndo();
    state.doc.scenes = state.doc.scenes.filter((x) => x.id !== state.selected.id);
    state.selected = null;
    renderTimeline(); renderInspector(); scheduleAutosave();
  });
  els.subDelBtn.addEventListener("click", () => {
    if (!state.selected || state.selected.kind !== "sub" || isTrackLocked("trk_subtitles")) return;
    pushUndo();
    state.doc.subtitles = state.doc.subtitles.filter((x) => x.id !== state.selected.id);
    state.selected = null;
    renderTimeline(); renderInspector(); scheduleAutosave();
  });

  els.addSceneBtn.addEventListener("click", () => {
    if (!state.doc) return;
    pushUndo();
    const type = els.addSceneType.value;
    const endMax = Math.max(0, ...(state.doc.scenes || []).map((s) => Number(s.end || 0)));
    const newSc = {
      id: `sc_${Math.random().toString(36).slice(2, 9)}`,
      track_id: type === "lower_third" ? "trk_text" : "trk_graphics",
      type, label: type.replaceAll("_", " "),
      start: snapToFrame(endMax), end: snapToFrame(endMax + 3.2),
      headline: type === "product_reveal" ? "Featured Product" : type === "infographic_bar" ? "Key Metrics" : "New Scene Title",
      subtext: type === "product_reveal" ? "Built with modular JSON scenes" : "",
      metric_text: type === "metric_pulse" ? "92%" : "",
      items: type === "checklist_card" ? ["First Point", "Second Point", "Third Point"] : [],
      bars: type === "infographic_bar" ? [{ label: "A", value: 40 }, { label: "B", value: 85 }] : [],
    };
    state.doc.scenes.push(newSc);
    state.selected = { kind: "scene", id: newSc.id };
    renderTimeline(); renderInspector(); scheduleAutosave();
  });
  els.addSubBtn.addEventListener("click", () => {
    if (!state.doc) return;
    pushUndo();
    const last = Math.max(0, ...(state.doc.subtitles || []).map((s) => Number(s.end || 0)));
    const sub = { id: `sub_${Math.random().toString(36).slice(2, 8)}`, start: snapToFrame(last), end: snapToFrame(last + 2.5), text: "New subtitle cue" };
    state.doc.subtitles.push(sub);
    state.selected = { kind: "sub", id: sub.id };
    renderTimeline(); renderInspector(); scheduleAutosave();
  });

  els.undoBtn.addEventListener("click", () => {
    if (!state.undoStack.length) return;
    state.redoStack.push(JSON.stringify(state.doc));
    state.doc = JSON.parse(state.undoStack.pop());
    syncUndoButtons(); renderHeaderFields(); renderTimeline(); renderInspector(); scheduleAutosave();
  });
  els.redoBtn.addEventListener("click", () => {
    if (!state.redoStack.length) return;
    state.undoStack.push(JSON.stringify(state.doc));
    state.doc = JSON.parse(state.redoStack.pop());
    syncUndoButtons(); renderHeaderFields(); renderTimeline(); renderInspector(); scheduleAutosave();
  });

  window.addEventListener("keydown", (e) => {
    if (document.activeElement && ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "z" && !e.shiftKey) { e.preventDefault(); els.undoBtn.click(); }
    else if (mod && e.key.toLowerCase() === "z" && e.shiftKey) { e.preventDefault(); els.redoBtn.click(); }
    else if (mod && e.key.toLowerCase() === "d") { e.preventDefault(); els.scDupBtn.click(); }
    else if (e.key === " ") { e.preventDefault(); els.playPauseBtn.click(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); els.stepBackBtn.click(); }
    else if (e.key === "ArrowRight") { e.preventDefault(); els.stepFwdBtn.click(); }
    else if (e.key.toLowerCase() === "s") { e.preventDefault(); splitSelectedAtPlayhead(); }
    else if (e.key === "Delete" || e.key === "Backspace") {
      if (state.selected && state.selected.kind === "scene") { e.preventDefault(); els.scDelBtn.click(); }
      else if (state.selected && state.selected.kind === "sub") { e.preventDefault(); els.subDelBtn.click(); }
    }
  });

  els.previewBtn.addEventListener("click", () => runRender("preview"));
  els.exportBtn.addEventListener("click", () => runRender("final"));

  fetchCompositions();
})();
