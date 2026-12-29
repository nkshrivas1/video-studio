(() => {
  "use strict";

  const LABEL_W = 168;
  const DEFAULT_TRACKS = [
    { id: "trk_video", name: "Video", kind: "video", order: 0, locked: false, hidden: false },
    { id: "trk_images", name: "Images", kind: "image", order: 1, locked: false, hidden: false },
    { id: "trk_graphics", name: "Graphics", kind: "graphics", order: 2, locked: false, hidden: false },
    { id: "trk_text", name: "Text", kind: "text", order: 3, locked: false, hidden: false },
    { id: "trk_subtitles", name: "Captions", kind: "subtitles", order: 4, locked: false, hidden: false },
    { id: "trk_audio", name: "Audio / SFX", kind: "audio", order: 5, locked: false, hidden: false },
  ];

  const state = {
    compositions: [],
    compId: null,
    doc: null,
    selected: null,        // primary { kind: 'scene'|'sub', id }
    multiSelected: new Set(), // keys: "scene:<id>" or "sub:<id>"
    transcriptChecked: new Set(),
    undoStack: [],
    redoStack: [],
    saveTimer: null,
    drag: null,
    trim: null,
    pxPerSec: 60,
    playheadSec: 0,
    snapEnabled: true,
    dirty: false,
    stageMode: "live", // 'live' | 'rendered'
    templates: [],
    broll: [],
    aiSuggestions: [],
    lastSavedHash: "",
    isPlaying: false,
    rafId: 0,
    lastFrameMs: 0,
  };

  const $ = (id) => document.getElementById(id);
  const els = {
    compSelect: $("compSelect"), newCompBtn: $("newCompBtn"), compTitleInput: $("compTitleInput"),
    aspectSelect: $("aspectSelect"), saveStateBadge: $("saveStateBadge"), cacheBadge: $("cacheBadge"),
    rendererSelect: $("rendererSelect"), undoBtn: $("undoBtn"), redoBtn: $("redoBtn"),
    previewBtn: $("previewBtn"), exportBtn: $("exportBtn"), deleteCompBtn: $("deleteCompBtn"),
    mediaUploadInput: $("mediaUploadInput"), mediaUploadStatus: $("mediaUploadStatus"), mediaList: $("mediaList"),
    themeBgInput: $("themeBgInput"), themeAccentInput: $("themeAccentInput"),
    transcribeBtn: $("transcribeBtn"), captionFromSelBtn: $("captionFromSelBtn"), transcriptList: $("transcriptList"),
    brollList: $("brollList"), tplCategorySelect: $("tplCategorySelect"), tplSearchInput: $("tplSearchInput"),
    templateGrid: $("templateGrid"),
    aiProviderSelect: $("aiProviderSelect"), aiKeyWrap: $("aiKeyWrap"), aiKeyInput: $("aiKeyInput"),
    aiPromptInput: $("aiPromptInput"), aiStatus: $("aiStatus"), aiApplyAllWrap: $("aiApplyAllWrap"),
    aiApplyAllBtn: $("aiApplyAllBtn"), aiSuggestionsList: $("aiSuggestionsList"),
    modeLiveBtn: $("modeLiveBtn"), modeRenderedBtn: $("modeRenderedBtn"), stageMeta: $("stageMeta"),
    downloadExportLink: $("downloadExportLink"), stageFrame: $("stageFrame"), sourceVideo: $("sourceVideo"),
    liveOverlayLayer: $("liveOverlayLayer"), previewVideo: $("previewVideo"), sceneThumbPreview: $("sceneThumbPreview"),
    stagePlaceholder: $("stagePlaceholder"), renderStatsBar: $("renderStatsBar"),
    stepBackBtn: $("stepBackBtn"), playPauseBtn: $("playPauseBtn"), stepFwdBtn: $("stepFwdBtn"),
    timecodeDisplay: $("timecodeDisplay"), snapToggle: $("snapToggle"), splitAtPlayheadBtn: $("splitAtPlayheadBtn"),
    deleteSelectedBtn: $("deleteSelectedBtn"),
    zoomOutBtn: $("zoomOutBtn"), zoomRange: $("zoomRange"), zoomInBtn: $("zoomInBtn"),
    inspectorTitle: $("inspectorTitle"), inspectorSub: $("inspectorSub"), inspectorEmpty: $("inspectorEmpty"),
    multiInspector: $("multiInspector"), multiCountLabel: $("multiCountLabel"),
    multiShiftBackBtn: $("multiShiftBackBtn"), multiShiftFwdBtn: $("multiShiftFwdBtn"),
    multiDupBtn: $("multiDupBtn"), multiDelBtn: $("multiDelBtn"),
    sceneInspector: $("sceneInspector"), subInspector: $("subInspector"),
    grpTextContent: $("grpTextContent"), grpImage: $("grpImage"), grpShape: $("grpShape"),
    scType: $("scType"), scHeadline: $("scHeadline"), scSubtext: $("scSubtext"), scMetric: $("scMetric"),
    scItems: $("scItems"), scFontFamily: $("scFontFamily"), scFontWeight: $("scFontWeight"),
    scFontSize: $("scFontSize"), scTextAlign: $("scTextAlign"), scAssetSelect: $("scAssetSelect"),
    scImageFit: $("scImageFit"), scRadius: $("scRadius"), scShapeKind: $("scShapeKind"),
    scOutlineW: $("scOutlineW"), scStart: $("scStart"), scEnd: $("scEnd"),
    scX: $("scX"), scY: $("scY"), scScale: $("scScale"), scOpacity: $("scOpacity"),
    scColor: $("scColor"), scAccent: $("scAccent"), scBg: $("scBg"), scOutlineColor: $("scOutlineColor"),
    scEnter: $("scEnter"), scEasing: $("scEasing"), scEnabled: $("scEnabled"),
    scMoveUpBtn: $("scMoveUpBtn"), scMoveDownBtn: $("scMoveDownBtn"), scDupBtn: $("scDupBtn"), scDelBtn: $("scDelBtn"),
    subText: $("subText"), subStart: $("subStart"), subEnd: $("subEnd"), subEnabled: $("subEnabled"),
    subToOverlayBtn: $("subToOverlayBtn"), subDelBtn: $("subDelBtn"),
    timelineScroll: $("timelineScroll"), timelineSurface: $("timelineSurface"),
    timelinePlayhead: $("timelinePlayhead"), timelineRuler: $("timelineRuler"), timelineTracks: $("timelineTracks"),
  };

  const clone = (o) => JSON.parse(JSON.stringify(o));
  const fps = () => Math.max(10, Number((state.doc && state.doc.fps) || 30));
  const snapFrame = (sec) => Math.max(0, Math.round(sec * fps()) / fps());
  const selKey = (kind, id) => `${kind}:${id}`;
  const uid = (p = "sc") => `${p}_${Math.random().toString(36).slice(2, 10)}`;

  function setSaveBadge(txt, tone = "ok") {
    els.saveStateBadge.textContent = txt;
    els.saveStateBadge.className = `cf-pill${tone === "ok" ? " is-ok" : tone === "err" ? " is-err" : ""}`;
  }

  function pushUndo() {
    if (!state.doc) return;
    const snap = JSON.stringify(state.doc);
    if (state.undoStack.length && state.undoStack[state.undoStack.length - 1] === snap) return;
    state.undoStack.push(snap);
    if (state.undoStack.length > 60) state.undoStack.shift();
    state.redoStack = [];
    els.undoBtn.disabled = false;
    els.redoBtn.disabled = true;
  }

  function scheduleAutosave() {
    state.dirty = true;
    setSaveBadge("Saving...", "neutral");
    clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(saveCurrent, 550);
  }

  async function saveCurrent() {
    if (!state.compId || !state.doc) return;
    const serialized = JSON.stringify(state.doc);
    if (serialized === state.lastSavedHash) { state.dirty = false; setSaveBadge("Autosaved · $0 AI", "ok"); return; }
    try {
      const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ document: state.doc }),
      });
      if (!res.ok) {
        const e = await res.json().catch(() => ({}));
        setSaveBadge(e.detail || "Save error", "err");
        return;
      }
      const data = await res.json();
      state.dirty = false;
      state.doc = data.composition.document;
      state.lastSavedHash = JSON.stringify(state.doc);
      setSaveBadge("Autosaved · $0 AI", "ok");
      const idx = state.compositions.findIndex((c) => c.id === state.compId);
      if (idx >= 0) state.compositions[idx].title = state.doc.title;
      renderCompSelect();
    } catch { setSaveBadge("Offline", "err"); }
  }

  function ensureTracks() {
    if (!state.doc) return [];
    if (!state.doc.tracks || !state.doc.tracks.length) state.doc.tracks = clone(DEFAULT_TRACKS);
    if (!state.doc.tracks.some((t) => t.id === "trk_images")) {
      state.doc.tracks.splice(1, 0, { id: "trk_images", name: "Images", kind: "image", order: 1, locked: false, hidden: false });
      state.doc.tracks.forEach((t, i) => { t.order = i; });
    }
    return state.doc.tracks;
  }

  function getTrack(id) { return ensureTracks().find((t) => t.id === id) || null; }
  function isLocked(id) { const t = getTrack(id); return Boolean(t && t.locked); }

  function computeDuration() {
    if (!state.doc) return 10;
    const vals = [Number(state.doc.duration_sec || 0), 8];
    for (const s of state.doc.scenes || []) vals.push(Number(s.end || 0));
    for (const s of state.doc.subtitles || []) vals.push(Number(s.end || 0));
    return Math.ceil(Math.max(...vals) + 2);
  }

  function snapTime(rawSec, excludeId = "") {
    const t = Math.max(0, Number(rawSec) || 0);
    if (!state.snapEnabled || !state.doc) return Math.round(t * 1000) / 1000;
    const thr = 10 / state.pxPerSec;
    const cands = [0, state.playheadSec, Math.round(t * 2) / 2];
    for (const s of state.doc.scenes || []) if (s.id !== excludeId) cands.push(Number(s.start), Number(s.end));
    for (const s of state.doc.subtitles || []) if (s.id !== excludeId) cands.push(Number(s.start), Number(s.end));
    let best = t, bd = thr;
    for (const c of cands) { const d = Math.abs(t - c); if (d < bd) { best = c; bd = d; } }
    return Math.round(best * 1000) / 1000;
  }

  function fmtTime(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const m = Math.floor(s / 60);
    const r = s - m * 60;
    return `${String(m).padStart(2, "0")}:${r.toFixed(2).padStart(5, "0")}`;
  }

  // ── Live Synchronized Stage Overlay Renderer (60fps, Zero Server Round-Trip!) ──
  function getContentEndSec() {
    if (!state.doc) return 4;
    const vals = [Number(state.doc.duration_sec || 0)];
    for (const s of state.doc.scenes || []) vals.push(Number(s.end || 0));
    for (const s of state.doc.subtitles || []) vals.push(Number(s.end || 0));
    const vid = getPrimaryVideoAsset();
    if (vid && vid.duration_sec) vals.push(Number(vid.duration_sec));
    return Math.max(1, ...vals);
  }

  function stopPlayback() {
    state.isPlaying = false;
    if (state.rafId) {
      cancelAnimationFrame(state.rafId);
      state.rafId = 0;
    }
    state.lastFrameMs = 0;
    if (!els.sourceVideo.paused) els.sourceVideo.pause();
    if (!els.previewVideo.paused) els.previewVideo.pause();
    els.playPauseBtn.textContent = "Play";
  }

  function tickPlayback(nowMs) {
    if (!state.isPlaying) return;
    const v = state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo;
    const hasActiveVideo = !v.hidden && Boolean(v.getAttribute("src"));

    if (hasActiveVideo) {
      setPlayhead(v.currentTime || 0, false);
      if (v.ended || v.paused) {
        stopPlayback();
        return;
      }
    } else {
      const dt = state.lastFrameMs ? Math.min(0.1, (nowMs - state.lastFrameMs) / 1000) : 0;
      state.lastFrameMs = nowMs;
      const endSec = getContentEndSec();
      const next = state.playheadSec + dt;
      if (next >= endSec) {
        setPlayhead(endSec, false);
        stopPlayback();
        return;
      }
      setPlayhead(next, false);
    }
    state.rafId = requestAnimationFrame(tickPlayback);
  }

  function togglePlayback() {
    if (state.isPlaying) {
      stopPlayback();
      return;
    }
    const v = state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo;
    const hasActiveVideo = !v.hidden && Boolean(v.getAttribute("src"));

    if (hasActiveVideo) {
      const vDur = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : getContentEndSec();
      if (v.ended || state.playheadSec >= vDur - 0.05) {
        state.playheadSec = 0;
        try { v.currentTime = 0; } catch {}
      } else if (Math.abs((v.currentTime || 0) - state.playheadSec) > 0.08) {
        try { v.currentTime = state.playheadSec; } catch {}
      }
      state.isPlaying = true;
      els.playPauseBtn.textContent = "Pause";
      const p = v.play();
      if (p && typeof p.then === "function") {
        p.then(() => {
          if (!state.isPlaying) return;
          if (state.rafId) cancelAnimationFrame(state.rafId);
          state.rafId = requestAnimationFrame(tickPlayback);
        }).catch((err) => {
          stopPlayback();
          const msg = (err && err.message) ? err.message : "Could not play video";
          els.stageMeta.textContent = `Playback blocked: ${msg}`;
        });
      } else {
        state.rafId = requestAnimationFrame(tickPlayback);
      }
    } else {
      const endSec = getContentEndSec();
      if (state.playheadSec >= endSec - 0.05) {
        setPlayhead(0, false);
      }
      state.isPlaying = true;
      state.lastFrameMs = 0;
      els.playPauseBtn.textContent = "Pause";
      els.stageMeta.textContent = "Playing timeline preview · 0 AI credits";
      state.rafId = requestAnimationFrame(tickPlayback);
    }
  }

  function setStageMode(mode) {
    stopPlayback();
    state.stageMode = mode;
    els.modeLiveBtn.classList.toggle("is-active", mode === "live");
    els.modeRenderedBtn.classList.toggle("is-active", mode === "rendered");
    if (mode === "rendered") {
      els.sourceVideo.hidden = true;
      els.liveOverlayLayer.hidden = true;
      els.stagePlaceholder.hidden = !els.previewVideo.hidden;
    } else {
      els.previewVideo.hidden = true;
      els.sceneThumbPreview.hidden = true;
      els.liveOverlayLayer.hidden = false;
      syncSourceVideo();
      renderLiveOverlays();
    }
  }

  function getPrimaryVideoAsset() {
    if (!state.doc || !state.doc.media_assets) return null;
    if (state.doc.source_media_id === null || state.doc.source_media_id === "") return null;
    const byId = state.doc.media_assets.find((a) => a.id === state.doc.source_media_id);
    if (byId && byId.kind === "video") return byId;
    if (state.doc.source_media_id) return null;
    return state.doc.media_assets.find((a) => a.kind === "video") || null;
  }

  function syncSourceVideo() {
    const vid = getPrimaryVideoAsset();
    if (vid && vid.url && state.stageMode === "live") {
      if (els.sourceVideo.getAttribute("src") !== vid.url) {
        els.sourceVideo.setAttribute("src", vid.url);
      }
      els.sourceVideo.hidden = false;
      els.stagePlaceholder.hidden = true;
    } else if (state.stageMode === "live") {
      stopPlayback();
      els.sourceVideo.removeAttribute("src");
      try { els.sourceVideo.load(); } catch {}
      els.sourceVideo.hidden = true;
      els.stagePlaceholder.hidden = Boolean(state.doc && (state.doc.scenes || []).some((s) => s.type !== "video_clip"));
    }
  }

  function renderLiveOverlays() {
    if (!state.doc || state.stageMode !== "live") return;
    const t = state.playheadSec;
    const th = state.doc.theme || {};
    els.stageFrame.style.background = th.bg_color || "#11151C";
    els.liveOverlayLayer.innerHTML = "";
    const hiddenTracks = new Set(ensureTracks().filter((tr) => tr.hidden).map((tr) => tr.id));

    const activeScenes = (state.doc.scenes || [])
      .filter((s) => s.enabled !== false && s.type !== "video_clip" && s.type !== "audio_sfx" && !hiddenTracks.has(s.track_id) && s.start <= t && t <= s.end)
      .sort((a, b) => ((a.transform && a.transform.z_index) || 10) - ((b.transform && b.transform.z_index) || 10));

    const hasVid = !els.sourceVideo.hidden;
    els.stagePlaceholder.hidden = hasVid || activeScenes.length > 0;

    for (const sc of activeScenes) {
      const node = document.createElement("div");
      const tr = sc.transform || {};
      const st = sc.style || {};
      node.className = `cf-live-el cf-live-${sc.type}`;
      node.style.left = `${(tr.x ?? 0.5) * 100}%`;
      node.style.top = `${(tr.y ?? 0.5) * 100}%`;
      node.style.opacity = String(tr.opacity ?? 1);
      node.style.transform = `translate(-50%, -50%) scale(${tr.scale ?? 1})`;
      if (st.font_family) node.style.fontFamily = st.font_family === "mono" ? "ui-monospace, monospace" : st.font_family === "serif" ? "Georgia, serif" : "inherit";
      if (st.text_align) node.style.textAlign = st.text_align;
      if (st.font_weight) node.style.fontWeight = st.font_weight === "regular" ? "400" : "800";

      if (sc.type === "image_overlay") {
        const asset = (state.doc.media_assets || []).find((a) => a.local_path === sc.asset_path || a.id === sc.asset_label);
        if (asset && asset.url) {
          const img = document.createElement("img");
          img.src = asset.url;
          img.style.objectFit = st.image_fit || "contain";
          if (st.border_radius) img.style.borderRadius = `${st.border_radius}px`;
          node.appendChild(img);
        } else {
          node.textContent = sc.label || "Image";
        }
      } else if (sc.type === "shape_overlay") {
        const kind = st.shape_kind || "rect";
        node.classList.add(`cf-shape-${kind}`);
        const col = st.bg_color || st.accent_color || th.accent_color || "#FF5500";
        if (kind === "frame") {
          node.style.background = "transparent";
          node.style.border = `${Math.max(3, st.outline_width || 5)}px solid ${col}`;
        } else {
          node.style.background = col;
          if (st.outline_width > 0) node.style.border = `${st.outline_width}px solid ${st.outline_color || "#11151C"}`;
        }
      } else if (sc.type === "metric_pulse") {
        node.style.background = st.bg_color || th.card_color || "#FFFFFF";
        node.style.color = st.color || th.ink_color || "#11151C";
        const mv = document.createElement("div");
        mv.className = "cf-live-metric";
        mv.style.color = st.accent_color || th.accent_color || "#FF5500";
        mv.textContent = sc.metric_text || `${Math.round((sc.progress_val || 0.78) * 100)}%`;
        const sub = document.createElement("div");
        sub.className = "cf-live-sub";
        sub.textContent = sc.headline || "";
        node.append(mv, sub);
      } else if (sc.type === "checklist_card") {
        node.style.background = st.bg_color || th.card_color || "#FFFFFF";
        node.style.color = st.color || th.ink_color || "#11151C";
        const h = document.createElement("strong");
        h.textContent = sc.headline || "Checklist";
        node.appendChild(h);
        const ul = document.createElement("ul");
        for (const it of (sc.items || []).slice(0, 4)) { const li = document.createElement("li"); li.textContent = it; ul.appendChild(li); }
        node.appendChild(ul);
      } else if (sc.type === "infographic_bar") {
        node.style.background = st.bg_color || th.card_color || "#FFFFFF";
        node.style.color = st.color || th.ink_color || "#11151C";
        const h = document.createElement("strong");
        h.textContent = sc.headline || "Chart";
        node.appendChild(h);
        const bars = sc.bars || [{ label: "A", value: 45 }, { label: "B", value: 90 }];
        const maxV = Math.max(...bars.map((b) => Number(b.value) || 0), 1);
        for (const b of bars.slice(0, 5)) {
          const row = document.createElement("div");
          row.className = "cf-live-bar";
          const fill = document.createElement("span");
          fill.style.width = `${(Number(b.value) / maxV) * 100}%`;
          fill.style.background = b.color || st.accent_color || th.accent_color || "#FF5500";
          row.append(document.createTextNode(b.label), fill);
          node.appendChild(row);
        }
      } else if (sc.type === "lower_third") {
        node.style.background = st.bg_color || th.card_color || "#FFFFFF";
        node.style.color = st.color || th.ink_color || "#11151C";
        node.style.borderLeft = `5px solid ${st.accent_color || th.accent_color || "#FF5500"}`;
        node.textContent = sc.headline || sc.subtext || "Callout";
      } else {
        node.style.color = st.color || (hasVid ? "#FFFFFF" : (th.ink_color || "#11151C"));
        if (st.font_size) node.style.fontSize = `${Math.max(12, Math.round(st.font_size * 0.42))}px`;
        if (st.outline_width > 0) node.style.textShadow = `0 0 ${st.outline_width}px ${st.outline_color || "#000"}`;
        node.textContent = sc.headline || sc.label || sc.type;
      }
      if (state.selected && state.selected.kind === "scene" && state.selected.id === sc.id) node.classList.add("is-selected");
      node.addEventListener("click", (e) => {
        e.stopPropagation();
        selectItem("scene", sc.id, e.shiftKey || e.metaKey || e.ctrlKey);
      });
      els.liveOverlayLayer.appendChild(node);
    }

    // Active enabled caption cue from transcript
    if (!hiddenTracks.has("trk_subtitles")) {
      const cue = (state.doc.subtitles || []).find((c) => c.enabled !== false && c.start <= t && t <= c.end);
      if (cue) {
        const cap = document.createElement("div");
        cap.className = "cf-live-caption";
        cap.textContent = cue.text;
        els.liveOverlayLayer.appendChild(cap);
      }
    }
  }

  function setPlayhead(sec, syncVid = true) {
    const maxD = computeDuration();
    state.playheadSec = Math.max(0, Math.min(maxD, Number(sec) || 0));
    els.timecodeDisplay.textContent = `${fmtTime(state.playheadSec)} · f${Math.floor(state.playheadSec * fps())}`;
    els.timelinePlayhead.style.left = `${LABEL_W + state.playheadSec * state.pxPerSec}px`;
    if (syncVid) {
      const activeV = state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo;
      if (!activeV.hidden && Math.abs((activeV.currentTime || 0) - state.playheadSec) > 0.08) {
        try { activeV.currentTime = state.playheadSec; } catch {}
      }
    }
    renderLiveOverlays();
    highlightActiveTranscriptLine();
  }

  function highlightActiveTranscriptLine() {
    const items = els.transcriptList.querySelectorAll(".cf-tr-line");
    items.forEach((el) => {
      const st = Number(el.dataset.start || 0);
      const en = Number(el.dataset.end || 0);
      el.classList.toggle("is-now", st <= state.playheadSec && state.playheadSec <= en);
    });
  }

  // ── Left Panel Renders ────────────────────────────────────────────────────
  function renderMediaList() {
    const assets = (state.doc && state.doc.media_assets) || [];
    els.mediaList.innerHTML = "";
    if (!assets.length) {
      els.mediaList.innerHTML = '<div class="cf-empty">Upload raw footage or photos to drag onto the timeline.</div>';
      return;
    }
    for (const a of assets) {
      const row = document.createElement("div");
      row.className = "cf-asset-card";
      row.draggable = true;
      row.addEventListener("dragstart", () => { state.drag = { kind: "asset", asset: a }; });
      row.addEventListener("dragend", () => { state.drag = null; });

      if (a.kind === "image" && a.url) {
        const im = document.createElement("img");
        im.src = a.url; im.className = "cf-asset-thumb";
        row.appendChild(im);
      } else {
        const badge = document.createElement("span");
        badge.className = "cf-asset-badge";
        badge.textContent = a.kind.toUpperCase();
        row.appendChild(badge);
      }
      const meta = document.createElement("div");
      meta.className = "cf-asset-meta";
      meta.innerHTML = `<strong></strong><span></span>`;
      meta.querySelector("strong").textContent = a.name;
      meta.querySelector("span").textContent = a.duration_sec ? `${a.duration_sec.toFixed(1)}s · ${a.width}x${a.height}` : `${a.width}x${a.height}`;
      row.appendChild(meta);

      const addBtn = document.createElement("button");
      addBtn.type = "button"; addBtn.className = "cf-mini-btn"; addBtn.textContent = "+";
      addBtn.title = "Insert at playhead";
      addBtn.addEventListener("click", () => insertAssetAt(a, state.playheadSec));
      row.appendChild(addBtn);
      els.mediaList.appendChild(row);
    }
  }

  function insertAssetAt(asset, atSec) {
    if (!state.doc) return;
    pushUndo();
    const t = snapTime(atSec);
    if (asset.kind === "image") {
      const sc = {
        id: uid("img"), track_id: "trk_images", type: "image_overlay",
        label: asset.name.slice(0, 28), start: t, end: snapFrame(t + 3.5),
        asset_path: asset.local_path, asset_label: asset.id,
        transform: { x: 0.5, y: 0.45, scale: 0.75, rotation: 0, opacity: 1, z_index: 25 },
        style: { image_fit: "contain", border_radius: 12 },
      };
      state.doc.scenes.push(sc);
      selectItem("scene", sc.id);
    } else if (asset.kind === "video") {
      state.doc.source_media_id = asset.id;
      const sc = {
        id: "sc_base_video", track_id: "trk_video", type: "video_clip",
        label: asset.name.slice(0, 32), start: 0, end: Math.max(1, asset.duration_sec || 5),
        asset_path: asset.local_path, asset_label: asset.id,
      };
      state.doc.scenes = state.doc.scenes.filter((s) => s.id !== "sc_base_video");
      state.doc.scenes.unshift(sc);
      syncSourceVideo();
    } else {
      state.doc.scenes.push({
        id: uid("aud"), track_id: "trk_audio", type: "audio_sfx",
        label: asset.name.slice(0, 28), start: t, end: snapFrame(t + Math.max(1, asset.duration_sec || 2)),
        asset_path: asset.local_path, asset_label: asset.id,
      });
    }
    renderTimeline(); renderInspector(); renderLiveOverlays(); scheduleAutosave();
  }

  function renderTranscriptList() {
    const cues = (state.doc && state.doc.subtitles) || [];
    els.transcriptList.innerHTML = "";
    els.captionFromSelBtn.disabled = state.transcriptChecked.size === 0;
    if (!cues.length) {
      els.transcriptList.innerHTML = '<div class="cf-empty">Upload a video in <strong>Media</strong>, then click <strong>Transcribe</strong>.</div>';
      return;
    }
    for (const cue of cues) {
      const row = document.createElement("div");
      row.className = `cf-tr-line${cue.enabled === false ? " is-cut" : ""}`;
      row.dataset.start = cue.start;
      row.dataset.end = cue.end;

      const cb = document.createElement("input");
      cb.type = "checkbox"; cb.checked = state.transcriptChecked.has(cue.id);
      cb.addEventListener("change", (e) => {
        e.stopPropagation();
        if (cb.checked) state.transcriptChecked.add(cue.id); else state.transcriptChecked.delete(cue.id);
        els.captionFromSelBtn.disabled = state.transcriptChecked.size === 0;
      });
      row.appendChild(cb);

      const timeBtn = document.createElement("button");
      timeBtn.type = "button"; timeBtn.className = "cf-tr-time";
      timeBtn.textContent = fmtTime(cue.start).slice(0, 5);
      timeBtn.addEventListener("click", () => { setPlayhead(cue.start, true); selectItem("sub", cue.id); });
      row.appendChild(timeBtn);

      const txt = document.createElement("span");
      txt.className = "cf-tr-text"; txt.contentEditable = "true";
      txt.textContent = cue.text;
      txt.addEventListener("blur", () => {
        const clean = txt.textContent.trim();
        if (clean && clean !== cue.text) { pushUndo(); cue.text = clean; renderTimeline(); renderLiveOverlays(); scheduleAutosave(); }
      });
      row.appendChild(txt);

      const cutBtn = document.createElement("button");
      cutBtn.type = "button"; cutBtn.className = "cf-mini-btn";
      cutBtn.textContent = cue.enabled === false ? "Restore" : "Cut";
      cutBtn.addEventListener("click", () => {
        pushUndo(); cue.enabled = cue.enabled === false; renderTranscriptList(); renderTimeline(); renderLiveOverlays(); scheduleAutosave();
      });
      row.appendChild(cutBtn);
      els.transcriptList.appendChild(row);
    }
    highlightActiveTranscriptLine();
  }

  // ── Multi-Track Timeline (with Waveform + Trim Handles + Multi-Select!) ──
  function renderTimeline() {
    if (!state.doc) return;
    const dur = computeDuration();
    const tw = Math.max(760, dur * state.pxPerSec);
    els.timelineSurface.style.width = `${LABEL_W + tw}px`;

    // Ruler
    els.timelineRuler.innerHTML = "";
    const ri = document.createElement("div");
    ri.className = "ruler-inner"; ri.style.width = `${tw}px`;
    const step = state.pxPerSec < 38 ? 4 : state.pxPerSec > 100 ? 1 : 2;
    for (let s = 0; s <= dur; s += step) {
      const tk = document.createElement("span");
      tk.className = "ruler-tick"; tk.style.left = `${s * state.pxPerSec}px`; tk.textContent = `${s}s`;
      ri.appendChild(tk);
    }
    ri.addEventListener("click", (e) => {
      const rect = ri.getBoundingClientRect();
      setPlayhead(snapTime((e.clientX - rect.left) / state.pxPerSec), true);
    });
    els.timelineRuler.appendChild(ri);

    els.timelineTracks.innerHTML = "";
    const tracks = ensureTracks().slice().sort((a, b) => (a.order || 0) - (b.order || 0));
    const vidAsset = getPrimaryVideoAsset();

    for (const trk of tracks) {
      const row = document.createElement("div");
      row.className = `cf-tl-row${trk.hidden ? " is-hidden" : ""}${trk.locked ? " is-locked" : ""}`;

      const lbl = document.createElement("div");
      lbl.className = "cf-tl-label";
      const nm = document.createElement("span");
      nm.textContent = trk.name;
      lbl.appendChild(nm);
      const btns = document.createElement("div");
      btns.className = "cf-tl-btns";
      const vBtn = document.createElement("button");
      vBtn.type = "button"; vBtn.className = `track-mini-btn${trk.hidden ? " is-off" : ""}`;
      vBtn.textContent = trk.hidden ? "Off" : "Vis";
      vBtn.addEventListener("click", () => { pushUndo(); trk.hidden = !trk.hidden; renderTimeline(); renderLiveOverlays(); scheduleAutosave(); });
      const lBtn = document.createElement("button");
      lBtn.type = "button"; lBtn.className = `track-mini-btn${trk.locked ? " is-locked" : ""}`;
      lBtn.textContent = trk.locked ? "Lck" : "Unl";
      lBtn.addEventListener("click", () => { pushUndo(); trk.locked = !trk.locked; renderTimeline(); scheduleAutosave(); });
      btns.append(vBtn, lBtn);
      lbl.appendChild(btns);
      row.appendChild(lbl);

      const lane = document.createElement("div");
      lane.className = "cf-tl-lane"; lane.style.width = `${tw}px`;
      lane.addEventListener("dragover", (e) => { if (state.drag && !trk.locked) { e.preventDefault(); lane.classList.add("is-drop"); } });
      lane.addEventListener("dragleave", () => lane.classList.remove("is-drop"));
      lane.addEventListener("drop", (e) => {
        e.preventDefault(); lane.classList.remove("is-drop");
        if (!state.drag || trk.locked) return;
        const rect = lane.getBoundingClientRect();
        const at = snapTime((e.clientX - rect.left) / state.pxPerSec);
        if (state.drag.kind === "asset") {
          insertAssetAt(state.drag.asset, at);
        } else if (state.drag.kind === "scene" && trk.kind !== "subtitles") {
          const sc = state.doc.scenes.find((x) => x.id === state.drag.id);
          if (sc && !isLocked(sc.track_id)) {
            pushUndo();
            const span = Math.max(0.4, sc.end - sc.start);
            sc.track_id = trk.id; sc.start = at; sc.end = snapFrame(at + span);
            renderTimeline(); renderInspector(); renderLiveOverlays(); scheduleAutosave();
          }
        }
        state.drag = null;
      });

      // Draw real audio waveform SVG inside audio track from FFmpeg peaks
      if (trk.kind === "audio" && vidAsset && vidAsset.peaks && vidAsset.peaks.length) {
        const wDur = Math.max(1, vidAsset.duration_sec || dur);
        const svgNS = "http://www.w3.org/2000/svg";
        const svg = document.createElementNS(svgNS, "svg");
        const wPx = wDur * state.pxPerSec;
        svg.setAttribute("class", "cf-waveform-svg");
        svg.setAttribute("viewBox", `0 0 ${vidAsset.peaks.length} 36`);
        svg.setAttribute("preserveAspectRatio", "none");
        svg.style.width = `${wPx}px`;
        vidAsset.peaks.forEach((pk, idx) => {
          const h = Math.max(2, pk * 30);
          const bar = document.createElementNS(svgNS, "rect");
          bar.setAttribute("x", String(idx));
          bar.setAttribute("y", String((36 - h) / 2));
          bar.setAttribute("width", "0.72");
          bar.setAttribute("height", String(h));
          svg.appendChild(bar);
        });
        lane.appendChild(svg);
      }

      if (trk.kind === "subtitles") {
        for (const sub of state.doc.subtitles || []) {
          lane.appendChild(makeClip("sub", sub.id, sub.text, sub.start, sub.end, "clip-sub", sub.enabled === false, trk.locked));
        }
      } else {
        for (const sc of (state.doc.scenes || []).filter((s) => (s.track_id || "trk_graphics") === trk.id)) {
          const cls = `clip-${sc.type === "video_clip" ? "video" : sc.type === "image_overlay" ? "image" : sc.type === "audio_sfx" ? "audio" : sc.type === "lower_third" ? "text" : "graphic"}`;
          lane.appendChild(makeClip("scene", sc.id, sc.label || sc.headline || sc.type, sc.start, sc.end, cls, sc.enabled === false, trk.locked));
        }
      }
      row.appendChild(lane);
      els.timelineTracks.appendChild(row);
    }
    els.timelinePlayhead.style.left = `${LABEL_W + state.playheadSec * state.pxPerSec}px`;
  }

  function makeClip(kind, id, label, start, end, cls, disabled, locked) {
    const el = document.createElement("div");
    const isMulti = state.multiSelected.has(selKey(kind, id));
    const isPri = state.selected && state.selected.kind === kind && state.selected.id === id;
    el.className = `timeline-clip ${cls}${disabled ? " is-disabled" : ""}${locked ? " is-locked" : ""}${isPri || isMulti ? " is-selected" : ""}`;
    el.style.left = `${Math.max(0, Number(start) * state.pxPerSec)}px`;
    el.style.width = `${Math.max(36, (Number(end) - Number(start)) * state.pxPerSec)}px`;
    el.title = `${label} (${Number(start).toFixed(2)}s – ${Number(end).toFixed(2)}s)`;

    const span = document.createElement("span");
    span.className = "clip-label"; span.textContent = label;
    el.appendChild(span);

    el.addEventListener("click", (e) => {
      if (e.target.classList.contains("trim-handle") || e.target.classList.contains("clip-del-btn")) return;
      selectItem(kind, id, e.shiftKey || e.metaKey || e.ctrlKey);
      setPlayhead(start, true);
    });
    if (!locked) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "clip-del-btn";
      delBtn.textContent = "×";
      delBtn.title = "Delete from timeline";
      delBtn.setAttribute("aria-label", `Delete ${label}`);
      delBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteItems([selKey(kind, id)]);
      });
      el.appendChild(delBtn);
    }
    if (!locked && kind === "scene") {
      el.draggable = true;
      el.addEventListener("dragstart", (e) => { if (state.trim) { e.preventDefault(); return; } state.drag = { kind: "scene", id }; });
      el.addEventListener("dragend", () => { state.drag = null; });
    }
    if (!locked) {
      ["left", "right"].forEach((edge) => {
        const h = document.createElement("span");
        h.className = `trim-handle trim-${edge}`;
        h.addEventListener("mousedown", (e) => {
          e.stopPropagation(); e.preventDefault(); pushUndo();
          state.trim = { kind, id, edge, startX: e.clientX, origStart: Number(start), origEnd: Number(end) };
        });
        el.appendChild(h);
      });
    }
    return el;
  }

  window.addEventListener("mousemove", (e) => {
    if (!state.trim || !state.doc) return;
    const t = state.trim;
    const list = t.kind === "scene" ? state.doc.scenes : state.doc.subtitles;
    const item = (list || []).find((x) => x.id === t.id);
    if (!item) return;
    const dx = (e.clientX - t.startX) / state.pxPerSec;
    if (t.edge === "left") item.start = Math.min(item.end - 0.35, snapTime(t.origStart + dx, item.id));
    else item.end = Math.max(item.start + 0.35, snapTime(t.origEnd + dx, item.id));
    renderTimeline(); renderLiveOverlays(); renderInspector();
  });
  window.addEventListener("mouseup", () => { if (!state.trim) return; state.trim = null; scheduleAutosave(); });

  function selectItem(kind, id, additive = false) {
    if (additive) {
      const k = selKey(kind, id);
      if (state.multiSelected.has(k)) state.multiSelected.delete(k);
      else state.multiSelected.add(k);
      if (state.selected) state.multiSelected.add(selKey(state.selected.kind, state.selected.id));
      state.selected = { kind, id };
    } else {
      state.multiSelected = new Set([selKey(kind, id)]);
      state.selected = { kind, id };
    }
    renderTimeline(); renderInspector(); renderLiveOverlays();
  }

  // ── Contextual Right Inspector ────────────────────────────────────────────
  function renderInspector() {
    els.inspectorEmpty.hidden = true;
    els.multiInspector.hidden = true;
    els.sceneInspector.hidden = true;
    els.subInspector.hidden = true;

    if (!state.doc || (!state.selected && state.multiSelected.size === 0)) {
      els.inspectorEmpty.hidden = false;
      els.deleteSelectedBtn.disabled = true;
      els.inspectorTitle.textContent = "Inspector";
      els.inspectorSub.textContent = "Select any element";
      return;
    }
    els.deleteSelectedBtn.disabled = false;
    if (state.multiSelected.size > 1) {
      els.multiInspector.hidden = false;
      els.inspectorTitle.textContent = "Multiple Selected";
      els.inspectorSub.textContent = `${state.multiSelected.size} elements`;
      els.multiCountLabel.textContent = `Bulk actions apply to all ${state.multiSelected.size} selected clips/captions.`;
      return;
    }

    if (state.selected.kind === "scene") {
      const sc = (state.doc.scenes || []).find((x) => x.id === state.selected.id);
      if (!sc) { state.selected = null; state.multiSelected.clear(); return renderInspector(); }
      els.sceneInspector.hidden = false;
      els.inspectorTitle.textContent = sc.label || sc.type.replaceAll("_", " ");
      els.inspectorSub.textContent = `${sc.start.toFixed(2)}s – ${sc.end.toFixed(2)}s`;

      const isImg = sc.type === "image_overlay";
      const isShape = sc.type === "shape_overlay";
      els.grpTextContent.hidden = isImg || isShape;
      els.grpImage.hidden = !isImg;
      els.grpShape.hidden = !isShape;

      els.scType.value = sc.type;
      els.scHeadline.value = sc.headline || "";
      els.scSubtext.value = sc.subtext || "";
      els.scMetric.value = sc.metric_text || "";
      els.scItems.value = (sc.items || []).join("\n");
      const st = sc.style || {};
      els.scFontFamily.value = st.font_family || "sans";
      els.scFontWeight.value = st.font_weight || "bold";
      els.scFontSize.value = st.font_size || "";
      els.scTextAlign.value = st.text_align || "left";
      els.scImageFit.value = st.image_fit || "contain";
      els.scRadius.value = st.border_radius ?? 12;
      els.scShapeKind.value = st.shape_kind || "rect";
      els.scOutlineW.value = st.outline_width ?? 0;
      els.scColor.value = st.color || state.doc.theme.ink_color || "#11151C";
      els.scAccent.value = st.accent_color || state.doc.theme.accent_color || "#FF5500";
      els.scBg.value = st.bg_color || state.doc.theme.card_color || "#FFFFFF";
      els.scOutlineColor.value = st.outline_color || "#11151C";

      els.scAssetSelect.innerHTML = "";
      for (const a of (state.doc.media_assets || []).filter((x) => x.kind === "image")) {
        const o = document.createElement("option");
        o.value = a.id; o.textContent = a.name;
        if (sc.asset_label === a.id || sc.asset_path === a.local_path) o.selected = true;
        els.scAssetSelect.appendChild(o);
      }

      els.scStart.value = sc.start; els.scEnd.value = sc.end;
      const tr = sc.transform || {};
      els.scX.value = tr.x ?? 0.5; els.scY.value = tr.y ?? 0.5;
      els.scScale.value = tr.scale ?? 1; els.scOpacity.value = tr.opacity ?? 1;
      const an = sc.animation || {};
      els.scEnter.value = an.enter || "slide_up"; els.scEasing.value = an.easing || "ease_out_expo";
      els.scEnabled.checked = sc.enabled !== false;
    } else {
      const sub = (state.doc.subtitles || []).find((x) => x.id === state.selected.id);
      if (!sub) { state.selected = null; state.multiSelected.clear(); return renderInspector(); }
      els.subInspector.hidden = false;
      els.inspectorTitle.textContent = "Caption Cue";
      els.inspectorSub.textContent = `${sub.start.toFixed(2)}s – ${sub.end.toFixed(2)}s`;
      els.subText.value = sub.text || "";
      els.subStart.value = sub.start; els.subEnd.value = sub.end;
      els.subEnabled.checked = sub.enabled !== false;
    }
  }

  function applySceneEdit() {
    if (!state.doc || !state.selected || state.selected.kind !== "scene") return;
    const sc = state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isLocked(sc.track_id)) return;
    pushUndo();
    sc.type = els.scType.value;
    sc.headline = els.scHeadline.value;
    if (sc.type !== "image_overlay" && sc.type !== "shape_overlay") {
      sc.label = (els.scHeadline.value || sc.type.replaceAll("_", " ")).slice(0, 32);
    }
    sc.subtext = els.scSubtext.value;
    sc.metric_text = els.scMetric.value;
    sc.items = els.scItems.value.split("\n").map((s) => s.trim()).filter(Boolean).slice(0, 8);
    if (sc.type === "image_overlay" && els.scAssetSelect.value) {
      const a = (state.doc.media_assets || []).find((x) => x.id === els.scAssetSelect.value);
      if (a) { sc.asset_path = a.local_path; sc.asset_label = a.id; sc.label = a.name.slice(0, 28); }
    }
    sc.start = snapFrame(Math.max(0, Number(els.scStart.value) || 0));
    sc.end = snapFrame(Math.max(sc.start + 0.35, Number(els.scEnd.value) || sc.start + 2));
    const parsedX = Number(els.scX.value);
    const parsedY = Number(els.scY.value);
    const parsedScale = Number(els.scScale.value);
    const parsedOpacity = Number(els.scOpacity.value);
    sc.transform = {
      ...(sc.transform || {}),
      x: Number.isFinite(parsedX) ? Math.max(0, Math.min(1, parsedX)) : 0.5,
      y: Number.isFinite(parsedY) ? Math.max(0, Math.min(1, parsedY)) : 0.5,
      scale: Number.isFinite(parsedScale) ? Math.max(0.2, Math.min(3, parsedScale)) : 1,
      opacity: Number.isFinite(parsedOpacity) ? Math.max(0, Math.min(1, parsedOpacity)) : 1,
    };
    sc.animation = { ...(sc.animation || {}), enter: els.scEnter.value, easing: els.scEasing.value };
    sc.style = {
      ...(sc.style || {}),
      color: els.scColor.value,
      accent_color: els.scAccent.value,
      bg_color: els.scBg.value,
      outline_color: els.scOutlineColor.value,
      outline_width: Math.max(0, Math.min(24, Number(els.scOutlineW.value) || 0)),
      font_family: els.scFontFamily.value,
      font_weight: els.scFontWeight.value,
      font_size: els.scFontSize.value ? Number(els.scFontSize.value) : null,
      text_align: els.scTextAlign.value,
      image_fit: els.scImageFit.value,
      border_radius: Math.max(0, Math.min(120, Number(els.scRadius.value) || 0)),
      shape_kind: els.scShapeKind.value,
    };
    sc.enabled = els.scEnabled.checked;
    renderTimeline(); renderLiveOverlays(); renderInspector(); scheduleAutosave();
  }

  // ── Element / Template / AI Insertion ─────────────────────────────────────
  function addElement(kind) {
    if (!state.doc) return;
    pushUndo();
    const t = snapTime(state.playheadSec);
    if (kind === "subtitle") {
      const sub = { id: uid("sub"), start: t, end: snapFrame(t + 2.5), text: "New caption text", enabled: true };
      state.doc.subtitles.push(sub);
      selectItem("sub", sub.id);
      renderTranscriptList(); scheduleAutosave();
      return;
    }
    let sc;
    if (kind.startsWith("shape_")) {
      const sk = kind.replace("shape_", "");
      sc = {
        id: uid("shp"), track_id: "trk_graphics", type: "shape_overlay",
        label: `Shape: ${sk}`, start: t, end: snapFrame(t + 3.0),
        transform: { x: 0.5, y: 0.5, scale: 1, opacity: 0.9, z_index: 15 },
        style: { shape_kind: sk, bg_color: state.doc.theme.accent_color || "#FF5500", outline_width: sk === "frame" ? 6 : 0 },
      };
    } else {
      sc = {
        id: uid("sc"), track_id: kind === "lower_third" ? "trk_text" : "trk_graphics",
        type: kind, label: kind.replaceAll("_", " "),
        start: t, end: snapFrame(t + (kind === "transition" ? 1.2 : 3.2)),
        headline: kind === "metric_pulse" ? "Key Stat" : kind === "product_reveal" ? "Featured Product" : kind === "infographic_bar" ? "Comparison" : kind === "transition" ? "Next" : "Edit This Text",
        subtext: kind === "product_reveal" ? "Edit subtitle in inspector" : "",
        metric_text: kind === "metric_pulse" ? "92%" : "",
        items: kind === "checklist_card" ? ["Step 1", "Step 2", "Step 3"] : [],
        bars: kind === "infographic_bar" ? [{ label: "Before", value: 38 }, { label: "After", value: 92 }] : [],
        transform: { x: kind === "lower_third" ? 0.25 : 0.5, y: kind === "lower_third" ? 0.84 : 0.46, scale: 1, opacity: 1, z_index: kind === "lower_third" ? 30 : 20 },
      };
    }
    state.doc.scenes.push(sc);
    selectItem("scene", sc.id);
    scheduleAutosave();
  }

  async function loadTemplates() {
    const res = await fetch("/api/templates");
    if (!res.ok) return;
    const data = await res.json();
    state.templates = data.templates || [];
    els.tplCategorySelect.innerHTML = '<option value="all">All Categories</option>';
    for (const c of data.categories || []) {
      const o = document.createElement("option"); o.value = c.id; o.textContent = c.label;
      els.tplCategorySelect.appendChild(o);
    }
    renderTemplates();
  }

  function renderTemplates() {
    const cat = els.tplCategorySelect.value;
    const q = (els.tplSearchInput.value || "").trim().toLowerCase();
    els.templateGrid.innerHTML = "";
    const list = state.templates.filter((t) => (cat === "all" || t.category === cat) && (!q || `${t.name} ${t.description} ${(t.tags || []).join(" ")}`.toLowerCase().includes(q)));
    for (const t of list) {
      const card = document.createElement("div");
      card.className = "cf-tpl-card";
      card.innerHTML = `<strong></strong><span></span>`;
      card.querySelector("strong").textContent = t.name;
      card.querySelector("span").textContent = `${t.duration_sec}s · ${t.description}`;
      const btn = document.createElement("button");
      btn.type = "button"; btn.className = "cf-mini-btn"; btn.textContent = "+ Insert";
      btn.addEventListener("click", async () => {
        const res = await fetch(`/api/templates/${encodeURIComponent(t.id)}/instantiate`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ start_sec: state.playheadSec }),
        });
        if (!res.ok) return;
        const d = await res.json();
        pushUndo(); state.doc.scenes.push(d.scene); selectItem("scene", d.scene.id); scheduleAutosave();
      });
      card.appendChild(btn);
      els.templateGrid.appendChild(card);
    }
  }

  async function loadBroll() {
    if (!state.compId) return;
    const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}/broll`);
    if (!res.ok) return;
    const data = await res.json();
    state.broll = data.broll || [];
    els.brollList.innerHTML = "";
    if (!state.broll.length) {
      els.brollList.innerHTML = '<div class="cf-empty">No local B-roll clips found in Styles folder.</div>';
      return;
    }
    for (const b of state.broll) {
      const row = document.createElement("div");
      row.className = "cf-tpl-card";
      const lbl = document.createElement("strong"); lbl.textContent = b.label;
      const btn = document.createElement("button"); btn.type = "button"; btn.className = "cf-mini-btn"; btn.textContent = "+ Insert";
      btn.addEventListener("click", () => {
        pushUndo();
        const t = snapTime(state.playheadSec);
        const sc = { id: uid("br"), track_id: "trk_graphics", type: "broll_scene", label: b.label.slice(0, 28), start: t, end: snapFrame(t + 3.5), asset_path: b.path, asset_label: b.name };
        state.doc.scenes.push(sc); selectItem("scene", sc.id); scheduleAutosave();
      });
      row.append(lbl, btn);
      els.brollList.appendChild(row);
    }
  }

  // ── Media Upload, Transcribe, AI Assist, Render ───────────────────────────
  async function uploadMedia(file) {
    if (!file || !state.compId) return;
    els.mediaUploadStatus.hidden = false;
    els.mediaUploadStatus.textContent = `Uploading ${file.name}...`;
    const fd = new FormData(); fd.append("file", file);
    try {
      const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}/media`, { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) { els.mediaUploadStatus.textContent = data.detail || "Upload failed."; return; }
      state.doc = data.composition.document;
      state.lastSavedHash = JSON.stringify(state.doc);
      els.mediaUploadStatus.textContent = `Added ${data.asset.name}`;
      renderMediaList(); syncSourceVideo(); renderTimeline(); renderLiveOverlays();
    } catch { els.mediaUploadStatus.textContent = "Network error uploading media."; }
  }

  async function runTranscribe() {
    if (!state.compId) return;
    els.transcribeBtn.disabled = true; els.transcribeBtn.textContent = "Transcribing...";
    try {
      const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}/transcribe`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) { alert(data.detail || "Transcription failed."); return; }
      state.doc = data.composition.document;
      state.lastSavedHash = JSON.stringify(state.doc);
      renderTranscriptList(); renderTimeline(); renderLiveOverlays();
      setSaveBadge(`Transcribed ${data.cue_count} lines · $0 AI`, "ok");
    } finally {
      els.transcribeBtn.disabled = false; els.transcribeBtn.textContent = "Transcribe (Whisper · $0)";
    }
  }

  async function runAiSuggest(action) {
    if (!state.compId) return;
    els.aiStatus.hidden = false; els.aiStatus.textContent = "Generating suggestions...";
    const headers = { "Content-Type": "application/json" };
    const prov = els.aiProviderSelect.value;
    if (prov !== "local" && prov !== "ollama" && els.aiKeyInput.value.trim()) {
      headers["X-AI-Api-Key"] = els.aiKeyInput.value.trim();
    }
    try {
      const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}/ai-suggest`, {
        method: "POST", headers,
        body: JSON.stringify({ action, provider: prov, prompt: els.aiPromptInput.value.trim() }),
      });
      const data = await res.json();
      if (!res.ok) { els.aiStatus.textContent = data.detail || "Suggestion error."; return; }
      state.aiSuggestions = data.suggestions || [];
      els.aiStatus.textContent = data.note || `${state.aiSuggestions.length} suggestion(s) · ${data.provider}${data.model ? `/${data.model}` : ""} · $${Number(data.cost_usd || 0).toFixed(5)}`;
      els.aiApplyAllWrap.hidden = state.aiSuggestions.length === 0;
      els.aiSuggestionsList.innerHTML = "";
      state.aiSuggestions.forEach((sg, i) => {
        const card = document.createElement("div"); card.className = "cf-tpl-card";
        card.innerHTML = `<strong></strong><span></span>`;
        card.querySelector("strong").textContent = sg.label;
        card.querySelector("span").textContent = sg.reason;
        const btn = document.createElement("button"); btn.type = "button"; btn.className = "cf-mini-btn"; btn.textContent = "+ Add";
        btn.addEventListener("click", () => {
          pushUndo();
          const sc = clone(sg.scene); sc.id = uid("ai");
          state.doc.scenes.push(sc); selectItem("scene", sc.id); scheduleAutosave();
        });
        card.appendChild(btn); els.aiSuggestionsList.appendChild(card);
      });
    } catch { els.aiStatus.textContent = "Network error."; }
  }

  async function runRender(tier) {
    if (!state.compId) return;
    if (state.dirty) await saveCurrent();
    const btn = tier === "preview" ? els.previewBtn : els.exportBtn;
    const orig = btn.textContent;
    btn.disabled = true; btn.textContent = tier === "preview" ? "Rendering..." : "Exporting...";
    els.renderStatsBar.hidden = false; els.renderStatsBar.textContent = `Rendering ${tier} (reusing cached scenes)...`;
    try {
      const endpoint = tier === "preview" ? "preview" : "export";
      const res = await fetch(`/api/compositions/${encodeURIComponent(state.compId)}/${endpoint}`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) { els.renderStatsBar.textContent = data.detail || "Render failed."; return; }
      setStageMode("rendered");
      els.previewVideo.hidden = false; els.previewVideo.src = data.url;
      els.stagePlaceholder.hidden = true;
      els.stageMeta.textContent = `${tier.toUpperCase()} · ${data.resolution} · ${data.fps}fps · ${data.size_mb} MB`;
      els.renderStatsBar.textContent = `Done in ${data.elapsed_sec}s · ${data.cache_hits} cached · ${data.cache_misses} rendered · engine: ${(data.renderers_used || []).join(", ")}`;
      els.downloadExportLink.hidden = false;
      els.downloadExportLink.href = `/api/compositions/${encodeURIComponent(state.compId)}/render/${tier}?download=true`;
      refreshCacheStats();
    } finally { btn.disabled = false; btn.textContent = orig; }
  }

  async function refreshCacheStats() {
    const res = await fetch("/api/cache/stats");
    if (!res.ok) return;
    const st = await res.json();
    els.cacheBadge.textContent = `Cache: ${st.entries} · ${st.size_mb}MB (${st.hit_rate_pct}%)`;
  }

  function renderCompSelect() {
    els.compSelect.innerHTML = "";
    for (const c of state.compositions) {
      const o = document.createElement("option");
      o.value = c.id; o.textContent = c.title;
      if (c.id === state.compId) o.selected = true;
      els.compSelect.appendChild(o);
    }
  }

  function syncAspectUI() {
    if (!state.doc) return;
    const ratio = state.doc.height > state.doc.width ? "9:16" : state.doc.height === state.doc.width ? "1:1" : "16:9";
    els.aspectSelect.value = ratio;
    els.stageFrame.className = `cf-stage-frame ratio-${ratio.replace(":", "-")}`;
  }

  async function loadComp(id) {
    stopPlayback();
    const res = await fetch(`/api/compositions/${encodeURIComponent(id)}`);
    if (!res.ok) return;
    const data = await res.json();
    state.compId = data.composition.id;
    state.doc = data.composition.document;
    ensureTracks();
    state.lastSavedHash = JSON.stringify(state.doc);
    state.undoStack = []; state.redoStack = []; state.selected = null; state.multiSelected.clear(); state.transcriptChecked.clear();
    els.undoBtn.disabled = true; els.redoBtn.disabled = true;
    els.compTitleInput.value = state.doc.title || "";
    els.rendererSelect.value = state.doc.renderer_backend || "pillow";
    els.themeBgInput.value = (state.doc.theme && state.doc.theme.bg_color) || "#F3F4F7";
    els.themeAccentInput.value = (state.doc.theme && state.doc.theme.accent_color) || "#FF5500";
    renderCompSelect(); syncAspectUI(); renderMediaList(); renderTranscriptList();
    syncSourceVideo(); renderTimeline(); renderInspector(); setPlayhead(0, false); loadBroll();
    const url = new URL(window.location.href); url.searchParams.set("id", id); window.history.replaceState({}, "", url.toString());
  }

  async function createNewComp() {
    const doc = {
      title: "Untitled Edit", width: 1920, height: 1080, fps: 30, duration_sec: 12,
      renderer_backend: "pillow",
      theme: { id: "d01_braun_swiss_orange", name: "Braun Swiss Orange", bg_color: "#F3F4F7", card_color: "#FFFFFF", ink_color: "#11151C", muted_color: "#646B78", accent_color: "#FF5500", grid_style: "grid", card_style: "elevated" },
      tracks: clone(DEFAULT_TRACKS),
      scenes: [{ id: uid("sc"), track_id: "trk_graphics", type: "kinetic_title", label: "Opening Title", start: 0, end: 3.2, headline: "Your Video Story" }],
      subtitles: [],
      media_assets: [],
    };
    const res = await fetch("/api/compositions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ document: doc }) });
    if (!res.ok) return;
    const d = await res.json();
    state.compositions.unshift(d.composition);
    await loadComp(d.composition.id);
  }

  // ── Event Wiring ──────────────────────────────────────────────────────────
  document.querySelectorAll(".cf-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".cf-tab").forEach((b) => b.classList.remove("is-active"));
      document.querySelectorAll(".cf-tab-pane").forEach((p) => p.classList.remove("is-active"));
      btn.classList.add("is-active");
      $(`tab-${btn.dataset.tab}`).classList.add("is-active");
    });
  });
  document.querySelectorAll(".cf-elem-btn").forEach((b) => b.addEventListener("click", () => addElement(b.dataset.add)));
  document.querySelectorAll(".ai-act-btn").forEach((b) => b.addEventListener("click", () => runAiSuggest(b.dataset.action)));

  els.aiProviderSelect.addEventListener("change", () => {
    const p = els.aiProviderSelect.value;
    els.aiKeyWrap.hidden = p === "local" || p === "ollama";
  });
  els.aiApplyAllBtn.addEventListener("click", () => {
    if (!state.aiSuggestions.length) return;
    pushUndo();
    for (const sg of state.aiSuggestions) { const sc = clone(sg.scene); sc.id = uid("ai"); state.doc.scenes.push(sc); }
    renderTimeline(); renderLiveOverlays(); scheduleAutosave();
    setSaveBadge(`Applied ${state.aiSuggestions.length} suggestions`, "ok");
  });

  els.mediaUploadInput.addEventListener("change", () => { if (els.mediaUploadInput.files[0]) uploadMedia(els.mediaUploadInput.files[0]); els.mediaUploadInput.value = ""; });
  els.transcribeBtn.addEventListener("click", runTranscribe);
  els.captionFromSelBtn.addEventListener("click", () => {
    if (!state.transcriptChecked.size) return;
    pushUndo();
    for (const cue of state.doc.subtitles || []) {
      if (!state.transcriptChecked.has(cue.id)) continue;
      state.doc.scenes.push({ id: uid("cap"), track_id: "trk_text", type: "lower_third", label: cue.text.slice(0, 26), start: cue.start, end: cue.end, headline: cue.text.slice(0, 90), transform: { x: 0.25, y: 0.84, scale: 1, opacity: 1, z_index: 30 } });
    }
    state.transcriptChecked.clear();
    renderTranscriptList(); renderTimeline(); renderLiveOverlays(); scheduleAutosave();
  });

  els.tplCategorySelect.addEventListener("change", renderTemplates);
  els.tplSearchInput.addEventListener("input", renderTemplates);
  els.compSelect.addEventListener("change", () => loadComp(els.compSelect.value));
  els.newCompBtn.addEventListener("click", createNewComp);
  els.deleteCompBtn.addEventListener("click", async () => {
    if (!state.compId || !confirm("Delete this project and its uploaded media?")) return;
    await fetch(`/api/compositions/${encodeURIComponent(state.compId)}`, { method: "DELETE" });
    state.compId = null; await boot();
  });
  els.compTitleInput.addEventListener("input", () => { if (!state.doc) return; state.doc.title = els.compTitleInput.value; scheduleAutosave(); });
  els.aspectSelect.addEventListener("change", () => {
    if (!state.doc) return; pushUndo();
    const v = els.aspectSelect.value;
    state.doc.width = v === "9:16" ? 1080 : v === "1:1" ? 1080 : 1920;
    state.doc.height = v === "9:16" ? 1920 : 1080;
    syncAspectUI(); scheduleAutosave();
  });
  els.rendererSelect.addEventListener("change", () => { if (!state.doc) return; pushUndo(); state.doc.renderer_backend = els.rendererSelect.value; scheduleAutosave(); });
  [els.themeBgInput, els.themeAccentInput].forEach((inp) => inp.addEventListener("input", () => {
    if (!state.doc) return; state.doc.theme.bg_color = els.themeBgInput.value; state.doc.theme.accent_color = els.themeAccentInput.value; renderLiveOverlays(); scheduleAutosave();
  }));

  els.modeLiveBtn.addEventListener("click", () => setStageMode("live"));
  els.modeRenderedBtn.addEventListener("click", () => setStageMode("rendered"));
  els.previewBtn.addEventListener("click", () => runRender("preview"));
  els.exportBtn.addEventListener("click", () => runRender("final"));

  els.zoomRange.addEventListener("input", () => { state.pxPerSec = Number(els.zoomRange.value) || 60; renderTimeline(); });
  els.zoomOutBtn.addEventListener("click", () => { state.pxPerSec = Math.max(24, state.pxPerSec - 16); els.zoomRange.value = state.pxPerSec; renderTimeline(); });
  els.zoomInBtn.addEventListener("click", () => { state.pxPerSec = Math.min(160, state.pxPerSec + 16); els.zoomRange.value = state.pxPerSec; renderTimeline(); });
  els.snapToggle.addEventListener("change", () => { state.snapEnabled = els.snapToggle.checked; });
  els.stepBackBtn.addEventListener("click", () => setPlayhead(state.playheadSec - 1 / fps()));
  els.stepFwdBtn.addEventListener("click", () => setPlayhead(state.playheadSec + 1 / fps()));
  els.playPauseBtn.addEventListener("click", togglePlayback);
  [els.sourceVideo, els.previewVideo].forEach((vidEl) => {
    vidEl.addEventListener("timeupdate", () => {
      if (vidEl === (state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo) && !vidEl.hidden) {
        setPlayhead(vidEl.currentTime || 0, false);
      }
    });
    vidEl.addEventListener("play", () => {
      if (vidEl !== (state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo) || vidEl.hidden) return;
      state.isPlaying = true;
      els.playPauseBtn.textContent = "Pause";
      if (!state.rafId) state.rafId = requestAnimationFrame(tickPlayback);
    });
    vidEl.addEventListener("pause", () => {
      if (vidEl !== (state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo) || vidEl.hidden) return;
      if (!vidEl.ended && state.isPlaying) stopPlayback();
    });
    vidEl.addEventListener("ended", () => {
      if (vidEl !== (state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo) || vidEl.hidden) return;
      stopPlayback();
    });
    vidEl.addEventListener("error", () => {
      if (vidEl !== (state.stageMode === "rendered" ? els.previewVideo : els.sourceVideo) || vidEl.hidden) return;
      stopPlayback();
      els.stageMeta.textContent = "Video failed to decode in browser — click Preview to transcode MP4.";
    });
  });

  els.splitAtPlayheadBtn.addEventListener("click", () => {
    if (!state.selected || state.selected.kind !== "scene") return;
    const sc = state.doc.scenes.find((x) => x.id === state.selected.id);
    if (!sc || isLocked(sc.track_id) || state.playheadSec <= sc.start + 0.35 || state.playheadSec >= sc.end - 0.35) return;
    pushUndo();
    const right = clone(sc); right.id = uid("sc"); right.start = snapFrame(state.playheadSec); sc.end = right.start;
    state.doc.scenes.push(right); selectItem("scene", right.id); scheduleAutosave();
  });

  els.sceneInspector.addEventListener("change", applySceneEdit);
  els.subInspector.addEventListener("change", () => {
    if (!state.selected || state.selected.kind !== "sub" || isLocked("trk_subtitles")) return;
    const sub = state.doc.subtitles.find((x) => x.id === state.selected.id);
    if (!sub) return; pushUndo();
    sub.text = els.subText.value; sub.start = snapFrame(Math.max(0, Number(els.subStart.value) || 0));
    sub.end = snapFrame(Math.max(sub.start + 0.35, Number(els.subEnd.value) || sub.start + 2));
    sub.enabled = els.subEnabled.checked;
    renderTranscriptList(); renderTimeline(); renderLiveOverlays(); scheduleAutosave();
  });
  els.subToOverlayBtn.addEventListener("click", () => {
    const sub = state.selected && state.doc.subtitles.find((x) => x.id === state.selected.id);
    if (!sub) return; pushUndo();
    const sc = { id: uid("cap"), track_id: "trk_text", type: "lower_third", label: sub.text.slice(0, 26), start: sub.start, end: sub.end, headline: sub.text.slice(0, 90), transform: { x: 0.25, y: 0.84, scale: 1, opacity: 1, z_index: 30 } };
    state.doc.scenes.push(sc); selectItem("scene", sc.id); scheduleAutosave();
  });

  els.scMoveUpBtn.addEventListener("click", () => { const sc = state.doc.scenes.find((x) => x.id === state.selected.id); if (!sc || isLocked(sc.track_id)) return; pushUndo(); const d = Math.min(sc.start, 0.5); sc.start = snapFrame(sc.start - d); sc.end = snapFrame(sc.end - d); renderTimeline(); renderInspector(); renderLiveOverlays(); scheduleAutosave(); });
  els.scMoveDownBtn.addEventListener("click", () => { const sc = state.doc.scenes.find((x) => x.id === state.selected.id); if (!sc || isLocked(sc.track_id)) return; pushUndo(); sc.start = snapFrame(sc.start + 0.5); sc.end = snapFrame(sc.end + 0.5); renderTimeline(); renderInspector(); renderLiveOverlays(); scheduleAutosave(); });
  els.scDupBtn.addEventListener("click", () => { const sc = state.doc.scenes.find((x) => x.id === state.selected.id); if (!sc || isLocked(sc.track_id)) return; pushUndo(); const cp = clone(sc); cp.id = uid("sc"); const sp = sc.end - sc.start; cp.start = sc.end; cp.end = snapFrame(sc.end + sp); state.doc.scenes.push(cp); selectItem("scene", cp.id); scheduleAutosave(); });
  function deleteItems(keys) {
    if (!state.doc || !keys || !keys.length) return;
    const toRemove = [];
    for (const k of keys) {
      const [kind, id] = k.split(":");
      if (kind === "scene") {
        const sc = (state.doc.scenes || []).find((x) => x.id === id);
        if (sc && !isLocked(sc.track_id)) toRemove.push({ kind, id, sc });
      } else if (kind === "sub" && !isLocked("trk_subtitles")) {
        const sub = (state.doc.subtitles || []).find((x) => x.id === id);
        if (sub) toRemove.push({ kind, id, sub });
      }
    }
    if (!toRemove.length) return;
    pushUndo();
    let removedVideo = false;
    for (const item of toRemove) {
      if (item.kind === "scene") {
        state.doc.scenes = state.doc.scenes.filter((x) => x.id !== item.id);
        if (item.sc.type === "video_clip" || item.sc.id === "sc_base_video") {
          state.doc.source_media_id = null;
          removedVideo = true;
        }
        state.multiSelected.delete(selKey("scene", item.id));
        if (state.selected && state.selected.kind === "scene" && state.selected.id === item.id) state.selected = null;
      } else {
        state.doc.subtitles = state.doc.subtitles.filter((x) => x.id !== item.id);
        state.transcriptChecked.delete(item.id);
        state.multiSelected.delete(selKey("sub", item.id));
        if (state.selected && state.selected.kind === "sub" && state.selected.id === item.id) state.selected = null;
      }
    }
    if (removedVideo) syncSourceVideo();
    renderTranscriptList(); renderTimeline(); renderInspector(); renderLiveOverlays(); scheduleAutosave();
  }

  function deleteSelectedItems() {
    if (state.multiSelected.size > 0) deleteItems(Array.from(state.multiSelected));
    else if (state.selected) deleteItems([selKey(state.selected.kind, state.selected.id)]);
  }

  els.deleteSelectedBtn.addEventListener("click", deleteSelectedItems);
  els.scDelBtn.addEventListener("click", () => { if (state.selected && state.selected.kind === "scene") deleteItems([selKey("scene", state.selected.id)]); });
  els.subDelBtn.addEventListener("click", () => { if (state.selected && state.selected.kind === "sub") deleteItems([selKey("sub", state.selected.id)]); });

  // Multi-selection bulk actions
  function shiftMulti(delta) {
    pushUndo();
    for (const k of state.multiSelected) {
      const [kind, id] = k.split(":");
      const item = (kind === "scene" ? state.doc.scenes : state.doc.subtitles).find((x) => x.id === id);
      if (!item) continue;
      const d = delta < 0 ? Math.max(delta, -item.start) : delta;
      item.start = snapFrame(item.start + d); item.end = snapFrame(item.end + d);
    }
    renderTranscriptList(); renderTimeline(); renderLiveOverlays(); scheduleAutosave();
  }
  els.multiShiftBackBtn.addEventListener("click", () => shiftMulti(-0.5));
  els.multiShiftFwdBtn.addEventListener("click", () => shiftMulti(0.5));
  els.multiDupBtn.addEventListener("click", () => {
    pushUndo();
    for (const k of Array.from(state.multiSelected)) {
      const [kind, id] = k.split(":");
      const list = kind === "scene" ? state.doc.scenes : state.doc.subtitles;
      const item = list.find((x) => x.id === id);
      if (!item) continue;
      const cp = clone(item); cp.id = uid(kind === "scene" ? "sc" : "sub"); cp.start = item.end; cp.end = snapFrame(item.end + (item.end - item.start));
      list.push(cp);
    }
    renderTranscriptList(); renderTimeline(); renderLiveOverlays(); scheduleAutosave();
  });
  els.multiDelBtn.addEventListener("click", deleteSelectedItems);

  els.undoBtn.addEventListener("click", () => { if (!state.undoStack.length) return; state.redoStack.push(JSON.stringify(state.doc)); state.doc = JSON.parse(state.undoStack.pop()); els.undoBtn.disabled = !state.undoStack.length; els.redoBtn.disabled = false; renderMediaList(); renderTranscriptList(); syncSourceVideo(); renderTimeline(); renderInspector(); renderLiveOverlays(); scheduleAutosave(); });
  els.redoBtn.addEventListener("click", () => { if (!state.redoStack.length) return; state.undoStack.push(JSON.stringify(state.doc)); state.doc = JSON.parse(state.redoStack.pop()); els.redoBtn.disabled = !state.redoStack.length; els.undoBtn.disabled = false; renderMediaList(); renderTranscriptList(); syncSourceVideo(); renderTimeline(); renderInspector(); renderLiveOverlays(); scheduleAutosave(); });

  window.addEventListener("keydown", (e) => {
    if (document.activeElement && (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName) || document.activeElement.isContentEditable)) return;
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "z" && !e.shiftKey) { e.preventDefault(); els.undoBtn.click(); }
    else if (mod && e.key.toLowerCase() === "z" && e.shiftKey) { e.preventDefault(); els.redoBtn.click(); }
    else if (mod && e.key.toLowerCase() === "d") { e.preventDefault(); els.scDupBtn.click(); }
    else if (e.key === " ") { e.preventDefault(); els.playPauseBtn.click(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); els.stepBackBtn.click(); }
    else if (e.key === "ArrowRight") { e.preventDefault(); els.stepFwdBtn.click(); }
    else if (e.key.toLowerCase() === "s") { e.preventDefault(); els.splitAtPlayheadBtn.click(); }
    else if (e.key === "Delete" || e.key === "Backspace") {
      if (state.multiSelected.size > 0 || state.selected) { e.preventDefault(); deleteSelectedItems(); }
    }
  });

  async function boot() {
    const me = await fetch("/api/auth/me");
    if (me.status === 401) { window.location.href = "/login?next=/editor"; return; }
    const res = await fetch("/api/compositions");
    if (!res.ok) return;
    const data = await res.json();
    state.compositions = data.compositions || [];
    const reqId = new URLSearchParams(window.location.search).get("id");
    if (reqId && state.compositions.some((c) => c.id === reqId)) await loadComp(reqId);
    else if (state.compositions.length) await loadComp(state.compositions[0].id);
    else await createNewComp();
    refreshCacheStats();
    loadTemplates();
  }

  boot();
})();
