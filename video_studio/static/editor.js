(() => {
  "use strict";

  const PX_PER_SEC = 56;
  const DEFAULT_TRACKS = [
    { id: "trk_video", name: "Main Video", kind: "video", order: 0 },
    { id: "trk_graphics", name: "Motion Graphics", kind: "graphics", order: 1 },
    { id: "trk_text", name: "Callouts & Titles", kind: "text", order: 2 },
    { id: "trk_subtitles", name: "Subtitles", kind: "subtitles", order: 3 },
    { id: "trk_audio", name: "Audio & SFX", kind: "audio", order: 4 },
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
    dirty: false,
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
    deleteCompBtn: $("deleteCompBtn"),
    stageMeta: $("stageMeta"),
    downloadExportLink: $("downloadExportLink"),
    previewVideo: $("previewVideo"),
    sceneThumbPreview: $("sceneThumbPreview"),
    stagePlaceholder: $("stagePlaceholder"),
    renderStatsBar: $("renderStatsBar"),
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
    timelineRuler: $("timelineRuler"),
    timelineTracks: $("timelineTracks"),
  };

  function clone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function setSaveBadge(text, tone = "neutral") {
    els.saveStateBadge.textContent = text;
    els.saveStateBadge.className = `status-pill status-${tone}`;
  }

  function pushUndo() {
    if (!state.doc) return;
    state.undoStack.push(clone(state.doc));
    if (state.undoStack.length > 40) state.undoStack.shift();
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
    state.saveTimer = setTimeout(() => {
      saveCurrentComposition();
    }, 650);
  }

  async function refreshCacheStats() {
    try {
      const res = await fetch("/api/cache/stats");
      if (!res.ok) return;
      const st = await res.json();
      els.cacheBadge.textContent = `Cache: ${st.entries} · ${st.size_mb} MB (${st.hit_rate_pct}% hit)`;
    } catch {
      // ignore
    }
  }

  async function saveCurrentComposition() {
    if (!state.compId || !state.doc) return;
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
      setSaveBadge("Autosaved · 0 AI credits", "ok");
      if (state.selected && state.selected.kind === "scene") {
        showSceneThumbnail(state.selected.id);
      }
      const idx = state.compositions.findIndex((c) => c.id === state.compId);
      if (idx >= 0) state.compositions[idx].title = state.doc.title;
      renderCompSelect();
    } catch {
      setSaveBadge("Offline / Save error", "err");
    }
  }

  function showSceneThumbnail(sceneId) {
    if (!state.compId) return;
    els.previewVideo.hidden = true;
    els.stagePlaceholder.hidden = true;
    els.sceneThumbPreview.hidden = false;
    els.sceneThumbPreview.src = `/api/compositions/${encodeURIComponent(state.compId)}/scenes/${encodeURIComponent(sceneId)}/thumbnail?t=${Date.now()}`;
    els.stageMeta.textContent = `Cached scene thumbnail preview (${sceneId})`;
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
    return Math.ceil(ms + 1);
  }

  function renderTimeline() {
    if (!state.doc) {
      els.timelineRuler.innerHTML = "";
      els.timelineTracks.innerHTML = "";
      return;
    }
    const dur = computeDuration();
    const trackW = Math.max(760, dur * PX_PER_SEC);

    els.timelineRuler.innerHTML = "";
    const rulerInner = document.createElement("div");
    rulerInner.className = "ruler-inner";
    rulerInner.style.width = `${trackW}px`;
    for (let s = 0; s <= dur; s += 2) {
      const tick = document.createElement("span");
      tick.className = "ruler-tick";
      tick.style.left = `${s * PX_PER_SEC}px`;
      tick.textContent = `${s}s`;
      rulerInner.appendChild(tick);
    }
    els.timelineRuler.appendChild(rulerInner);

    els.timelineTracks.innerHTML = "";
    const tracks = (state.doc.tracks && state.doc.tracks.length ? state.doc.tracks : DEFAULT_TRACKS)
      .slice()
      .sort((a, b) => (a.order || 0) - (b.order || 0));

    for (const trk of tracks) {
      const row = document.createElement("div");
      row.className = "timeline-row";
      row.dataset.trackId = trk.id;

      const label = document.createElement("div");
      label.className = "timeline-track-label";
      label.textContent = trk.name;
      row.appendChild(label);

      const lane = document.createElement("div");
      lane.className = "timeline-lane";
      lane.style.width = `${trackW}px`;
      lane.dataset.trackId = trk.id;

      lane.addEventListener("dragover", (e) => {
        if (state.drag && trk.kind !== "subtitles") {
          e.preventDefault();
          lane.classList.add("is-drop-target");
        }
      });
      lane.addEventListener("dragleave", () => lane.classList.remove("is-drop-target"));
      lane.addEventListener("drop", (e) => {
        e.preventDefault();
        lane.classList.remove("is-drop-target");
        if (!state.drag || state.drag.kind !== "scene" || trk.kind === "subtitles") return;
        const sc = state.doc.scenes.find((x) => x.id === state.drag.id);
        if (!sc) return;
        pushUndo();
        const rect = lane.getBoundingClientRect();
        const newStart = Math.max(0, Math.round(((e.clientX - rect.left) / PX_PER_SEC) * 10) / 10);
        const span = Math.max(0.5, Number(sc.end) - Number(sc.start));
        sc.track_id = trk.id;
        sc.start = newStart;
        sc.end = Math.round((newStart + span) * 10) / 10;
        state.drag = null;
        renderTimeline();
        renderInspector();
        scheduleAutosave();
      });

      if (trk.kind === "subtitles") {
        for (const sub of state.doc.subtitles || []) {
          const block = makeClipBlock("sub", sub.id, sub.text || "Subtitle", sub.start, sub.end, "clip-sub");
          lane.appendChild(block);
        }
      } else {
        const scenes = (state.doc.scenes || []).filter((s) => (s.track_id || "trk_graphics") === trk.id);
        for (const sc of scenes) {
          const cls = `clip-${sc.type === "video_clip" ? "video" : sc.type === "audio_sfx" ? "audio" : sc.type === "lower_third" ? "text" : "graphic"}`;
          const block = makeClipBlock("scene", sc.id, sc.label || sc.headline || sc.type, sc.start, sc.end, cls, sc.enabled === false);
          block.draggable = true;
          block.addEventListener("dragstart", () => {
            state.drag = { kind: "scene", id: sc.id };
          });
          block.addEventListener("dragend", () => {
            state.drag = null;
          });
          lane.appendChild(block);
        }
      }
      row.appendChild(lane);
      els.timelineTracks.appendChild(row);
    }
  }

  function makeClipBlock(kind, id, label, start, end, cls, disabled = false) {
    const el = document.createElement("button");
    el.type = "button";
    el.className = `timeline-clip ${cls}${disabled ? " is-disabled" : ""}`;
    if (state.selected && state.selected.kind === kind && state.selected.id === id) {
      el.classList.add("is-selected");
    }
    el.style.left = `${Math.max(0, Number(start) * PX_PER_SEC)}px`;
    el.style.width = `${Math.max(46, (Number(end) - Number(start)) * PX_PER_SEC)}px`;
    el.title = `${label} (${Number(start).toFixed(1)}s – ${Number(end).toFixed(1)}s)`;
    el.textContent = label;
    el.addEventListener("click", () => {
      state.selected = { kind, id };
      renderTimeline();
      renderInspector();
      if (kind === "scene") {
        const sc = (state.doc.scenes || []).find((x) => x.id === id);
        if (sc && sc.type !== "video_clip" && sc.type !== "audio_sfx") {
          showSceneThumbnail(id);
        }
      }
    });
    return el;
  }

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
      if (!sc) {
        state.selected = null;
        return renderInspector();
      }
      els.sceneInspector.hidden = false;
      els.subInspector.hidden = true;
      els.inspectorTitle.textContent = sc.label || sc.type.replaceAll("_", " ");
      els.inspectorSub.textContent = `${sc.start.toFixed(1)}s – ${sc.end.toFixed(1)}s`;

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
      if (!sub) {
        state.selected = null;
        return renderInspector();
      }
      els.sceneInspector.hidden = true;
      els.subInspector.hidden = false;
      els.inspectorTitle.textContent = "Subtitle Cue";
      els.inspectorSub.textContent = `${sub.start.toFixed(1)}s – ${sub.end.toFixed(1)}s`;
      els.subText.value = sub.text || "";
      els.subStart.value = sub.start;
      els.subEnd.value = sub.end;
    }
  }

  async function loadComposition(id) {
    const res = await fetch(`/api/compositions/${encodeURIComponent(id)}`);
    if (!res.ok) return;
    const data = await res.json();
    state.compId = data.composition.id;
    state.doc = data.composition.document;
    state.undoStack = [];
    state.redoStack = [];
    state.selected = null;
    syncUndoButtons();
    renderCompSelect();
    renderHeaderFields();
    renderTimeline();
    renderInspector();
    const firstGraphic = (state.doc.scenes || []).find((s) => s.type !== "video_clip" && s.type !== "audio_sfx");
    if (firstGraphic) {
      state.selected = { kind: "scene", id: firstGraphic.id };
      renderTimeline();
      renderInspector();
      showSceneThumbnail(firstGraphic.id);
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
    if (meRes.status === 401) {
      window.location.href = "/login?next=/editor";
      return;
    }
    const res = await fetch("/api/compositions");
    if (!res.ok) return;
    const data = await res.json();
    state.compositions = data.compositions || [];
    const reqId = new URLSearchParams(window.location.search).get("id");
    if (reqId && state.compositions.some((c) => c.id === reqId)) {
      await loadComposition(reqId);
    } else if (state.compositions.length > 0) {
      await loadComposition(state.compositions[0].id);
    } else {
      await createSampleComposition();
    }
    refreshCacheStats();
  }

  async function createSampleComposition() {
    const doc = {
      title: "New Motion Composition",
      width: 1920,
      height: 1080,
      fps: 30,
      duration_sec: 12,
      renderer_backend: els.rendererSelect.value || "pillow",
      theme: {
        id: "d01_braun_swiss_orange",
        name: "Braun Swiss Orange",
        bg_color: "#F3F4F7",
        card_color: "#FFFFFF",
        ink_color: "#11151C",
        muted_color: "#646B78",
        accent_color: "#FF5500",
        grid_style: "grid",
        card_style: "elevated",
      },
      tracks: DEFAULT_TRACKS,
      scenes: [
        {
          id: `sc_${Math.random().toString(36).slice(2, 9)}`,
          track_id: "trk_graphics",
          type: "kinetic_title",
          label: "Opening Hook",
          start: 0.0,
          end: 3.5,
          headline: "Reusable Motion Engine",
          subtext: "Edit once, export anywhere",
        },
        {
          id: `sc_${Math.random().toString(36).slice(2, 9)}`,
          track_id: "trk_graphics",
          type: "metric_pulse",
          label: "Zero Extra AI",
          start: 3.5,
          end: 7.0,
          headline: "Saved On Re-Edits",
          metric_text: "$0.00",
          progress_val: 0.92,
        },
        {
          id: `sc_${Math.random().toString(36).slice(2, 9)}`,
          track_id: "trk_graphics",
          type: "infographic_bar",
          label: "Cache Speedup",
          start: 7.0,
          end: 11.0,
          headline: "Scene Cache Hit Rate",
          bars: [
            { label: "Cold Render", value: 100 },
            { label: "1 Scene Edited", value: 28 },
            { label: "Cached Export", value: 8 },
          ],
        },
      ],
      subtitles: [
        { id: "sub_1", start: 0.4, end: 3.4, text: "Edit scenes visually without spending extra AI credits." },
      ],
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
      if (!res.ok) {
        els.renderStatsBar.textContent = data.detail || "Render failed.";
        return;
      }
      els.sceneThumbPreview.hidden = true;
      els.stagePlaceholder.hidden = true;
      els.previewVideo.hidden = false;
      els.previewVideo.src = data.url;
      els.previewVideo.play().catch(() => {});
      els.stageMeta.textContent = `${tier.toUpperCase()} · ${data.resolution} · ${data.fps}fps · ${data.size_mb} MB`;
      els.renderStatsBar.textContent = `Done in ${data.elapsed_sec}s · ${data.cache_hits} cached scene(s) reused · ${data.cache_misses} rendered · engine: ${(data.renderers_used || []).join(", ")}`;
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
    if (!sc) return;
    pushUndo();
    sc.type = els.scType.value;
    sc.headline = els.scHeadline.value;
    sc.label = (els.scHeadline.value || sc.type.replaceAll("_", " ")).slice(0, 36);
    sc.subtext = els.scSubtext.value;
    sc.metric_text = els.scMetric.value;
    sc.items = els.scItems.value.split("\n").map((s) => s.trim()).filter(Boolean).slice(0, 8);
    sc.start = Math.max(0, Number(els.scStart.value) || 0);
    sc.end = Math.max(sc.start + 0.5, Number(els.scEnd.value) || sc.start + 2);
    sc.transform = {
      ...(sc.transform || {}),
      x: Math.max(0, Math.min(1, Number(els.scX.value))),
      y: Math.max(0, Math.min(1, Number(els.scY.value))),
      scale: Math.max(0.4, Math.min(2.5, Number(els.scScale.value) || 1)),
      opacity: Math.max(0, Math.min(1, Number(els.scOpacity.value) || 1)),
    };
    sc.animation = {
      ...(sc.animation || {}),
      enter: els.scEnter.value,
      easing: els.scEasing.value,
    };
    sc.style = {
      ...(sc.style || {}),
      color: els.scColor.value,
      accent_color: els.scAccent.value,
      bg_color: els.scBg.value,
    };
    sc.enabled = els.scEnabled.checked;
    renderTimeline();
    scheduleAutosave();
  }

  // Event bindings
  els.compSelect.addEventListener("change", () => loadComposition(els.compSelect.value));
  els.newCompBtn.addEventListener("click", createSampleComposition);
  els.deleteCompBtn.addEventListener("click", async () => {
    if (!state.compId || !confirm("Delete this composition and its cached scenes?")) return;
    await fetch(`/api/compositions/${encodeURIComponent(state.compId)}`, { method: "DELETE" });
    state.compId = null;
    await fetchCompositions();
  });

  els.compTitleInput.addEventListener("input", () => {
    if (!state.doc) return;
    state.doc.title = els.compTitleInput.value;
    scheduleAutosave();
  });
  els.rendererSelect.addEventListener("change", () => {
    if (!state.doc) return;
    pushUndo();
    state.doc.renderer_backend = els.rendererSelect.value;
    scheduleAutosave();
  });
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
    if (!sub) return;
    pushUndo();
    sub.text = els.subText.value;
    sub.start = Math.max(0, Number(els.subStart.value) || 0);
    sub.end = Math.max(sub.start + 0.4, Number(els.subEnd.value) || sub.start + 2);
    renderTimeline();
    scheduleAutosave();
  });

  els.scMoveUpBtn.addEventListener("click", () => {
    if (!state.selected || state.selected.kind !== "scene") return;
    const sc = state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc) return;
    pushUndo();
    const shift = Math.min(sc.start, 1.0);
    sc.start = Math.round((sc.start - shift) * 10) / 10;
    sc.end = Math.round((sc.end - shift) * 10) / 10;
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.scMoveDownBtn.addEventListener("click", () => {
    if (!state.selected || state.selected.kind !== "scene") return;
    const sc = state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc) return;
    pushUndo();
    sc.start = Math.round((sc.start + 1.0) * 10) / 10;
    sc.end = Math.round((sc.end + 1.0) * 10) / 10;
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.scDupBtn.addEventListener("click", () => {
    if (!state.selected || state.selected.kind !== "scene") return;
    const sc = state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc) return;
    pushUndo();
    const copy = clone(sc);
    copy.id = `sc_${Math.random().toString(36).slice(2, 9)}`;
    const span = sc.end - sc.start;
    copy.start = sc.end;
    copy.end = Math.round((sc.end + span) * 10) / 10;
    state.doc.scenes.push(copy);
    state.selected = { kind: "scene", id: copy.id };
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.scDelBtn.addEventListener("click", () => {
    if (!state.selected || state.selected.kind !== "scene") return;
    pushUndo();
    state.doc.scenes = state.doc.scenes.filter((x) => x.id !== state.selected.id);
    state.selected = null;
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.subDelBtn.addEventListener("click", () => {
    if (!state.selected || state.selected.kind !== "sub") return;
    pushUndo();
    state.doc.subtitles = state.doc.subtitles.filter((x) => x.id !== state.selected.id);
    state.selected = null;
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.addSceneBtn.addEventListener("click", () => {
    if (!state.doc) return;
    pushUndo();
    const type = els.addSceneType.value;
    const endMax = Math.max(0, ...(state.doc.scenes || []).map((s) => Number(s.end || 0)));
    const newSc = {
      id: `sc_${Math.random().toString(36).slice(2, 9)}`,
      track_id: type === "lower_third" ? "trk_text" : "trk_graphics",
      type,
      label: type.replaceAll("_", " "),
      start: Math.round(endMax * 10) / 10,
      end: Math.round((endMax + 3.2) * 10) / 10,
      headline: type === "product_reveal" ? "Featured Product" : type === "infographic_bar" ? "Key Metrics" : "New Scene Title",
      subtext: type === "product_reveal" ? "Built with modular JSON scenes" : "",
      metric_text: type === "metric_pulse" ? "92%" : "",
      items: type === "checklist_card" ? ["First Point", "Second Point", "Third Point"] : [],
      bars: type === "infographic_bar" ? [{ label: "A", value: 40 }, { label: "B", value: 85 }] : [],
    };
    state.doc.scenes.push(newSc);
    state.selected = { kind: "scene", id: newSc.id };
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.addSubBtn.addEventListener("click", () => {
    if (!state.doc) return;
    pushUndo();
    const last = Math.max(0, ...(state.doc.subtitles || []).map((s) => Number(s.end || 0)));
    const sub = { id: `sub_${Math.random().toString(36).slice(2, 8)}`, start: last, end: last + 2.5, text: "New subtitle cue" };
    state.doc.subtitles.push(sub);
    state.selected = { kind: "sub", id: sub.id };
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.undoBtn.addEventListener("click", () => {
    if (!state.undoStack.length) return;
    state.redoStack.push(clone(state.doc));
    state.doc = state.undoStack.pop();
    syncUndoButtons();
    renderHeaderFields();
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  els.redoBtn.addEventListener("click", () => {
    if (!state.redoStack.length) return;
    state.undoStack.push(clone(state.doc));
    state.doc = state.redoStack.pop();
    syncUndoButtons();
    renderHeaderFields();
    renderTimeline();
    renderInspector();
    scheduleAutosave();
  });

  window.addEventListener("keydown", (e) => {
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "z" && !e.shiftKey) {
      if (document.activeElement && ["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
      e.preventDefault();
      els.undoBtn.click();
    } else if (mod && e.key.toLowerCase() === "z" && e.shiftKey) {
      if (document.activeElement && ["INPUT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
      e.preventDefault();
      els.redoBtn.click();
    }
  });

  els.previewBtn.addEventListener("click", () => runRender("preview"));
  els.exportBtn.addEventListener("click", () => runRender("final"));

  fetchCompositions();
})();
