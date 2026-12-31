(() => {
  const STORAGE_TOKEN_KEY = "video_studio_access_token";
  const STORAGE_AI_KEY = "video_studio_ai_api_key";

  const state = {
    file: null,
    maxUploadMb: 4096,
    authRequired: false,
    token: sessionStorage.getItem(STORAGE_TOKEN_KEY) || "",
    aiKey: sessionStorage.getItem(STORAGE_AI_KEY) || "",
    serverAiProviders: { gemini: false, openai: false },
    pollTimer: null,
    selectedTheme: "d01_braun_swiss_orange",
    builtinThemes: [],
    customThemes: [],
    s3Enabled: false,
  };

  const els = {
    queueBadge: document.getElementById("queueBadge"),
    ffmpegBadge: document.getElementById("ffmpegBadge"),
    currentUserBadge: document.getElementById("currentUserBadge"),
    logoutBtn: document.getElementById("logoutBtn"),
    tokenBtn: document.getElementById("tokenBtn"),
    tokenDialog: document.getElementById("tokenDialog"),
    tokenForm: document.getElementById("tokenForm"),
    tokenInput: document.getElementById("tokenInput"),
    tokenCancelBtn: document.getElementById("tokenCancelBtn"),
    form: document.getElementById("jobForm"),
    dropzone: document.getElementById("dropzone"),
    fileInput: document.getElementById("fileInput"),
    dropEmpty: document.getElementById("dropEmpty"),
    dropSelected: document.getElementById("dropSelected"),
    selectedName: document.getElementById("selectedName"),
    selectedSpecs: document.getElementById("selectedSpecs"),
    clearFileBtn: document.getElementById("clearFileBtn"),
    maxUploadLabel: document.getElementById("maxUploadLabel"),
    retentionLabel: document.getElementById("retentionLabel"),
    framingGroup: document.getElementById("framingGroup"),
    autoEditControls: document.getElementById("autoEditControls"),
    themeSwatches: document.getElementById("themeSwatches"),
    activeStyleNote: document.getElementById("activeStyleNote"),
    openStyleModalBtn: document.getElementById("openStyleModalBtn"),
    styleDialog: document.getElementById("styleDialog"),
    styleForm: document.getElementById("styleForm"),
    styleCloseBtn: document.getElementById("styleCloseBtn"),
    styleCancelBtn: document.getElementById("styleCancelBtn"),
    styleSaveBtn: document.getElementById("styleSaveBtn"),
    styleError: document.getElementById("styleError"),
    stRefImage: document.getElementById("stRefImage"),
    extractPaletteBtn: document.getElementById("extractPaletteBtn"),
    stBg: document.getElementById("stBg"),
    stCard: document.getElementById("stCard"),
    stInk: document.getElementById("stInk"),
    stAccent: document.getElementById("stAccent"),
    stGrid: document.getElementById("stGrid"),
    stCardLook: document.getElementById("stCardLook"),
    stylePreviewCanvas: document.getElementById("stylePreviewCanvas"),
    stylePreviewCard: document.getElementById("stylePreviewCard"),
    stylePreviewTitle: document.getElementById("stylePreviewTitle"),
    stylePreviewBar: document.getElementById("stylePreviewBar"),
    editPromptInput: document.getElementById("editPromptInput"),
    aiProviderSelect: document.getElementById("aiProviderSelect"),
    aiKeyControl: document.getElementById("aiKeyControl"),
    aiApiKeyInput: document.getElementById("aiApiKeyInput"),
    testAiKeyBtn: document.getElementById("testAiKeyBtn"),
    aiKeyHint: document.getElementById("aiKeyHint"),
    autoShortsControls: document.getElementById("autoShortsControls"),
    customTrimControls: document.getElementById("customTrimControls"),
    submitBtn: document.getElementById("submitBtn"),
    formError: document.getElementById("formError"),
    uploadProgressWrap: document.getElementById("uploadProgressWrap"),
    uploadLabel: document.getElementById("uploadLabel"),
    uploadPct: document.getElementById("uploadPct"),
    uploadBar: document.getElementById("uploadBar"),
    jobsList: document.getElementById("jobsList"),
    refreshBtn: document.getElementById("refreshBtn"),
  };

  function authHeaders() {
    return state.token ? { "X-Access-Token": state.token } : {};
  }

  function withTokenParam(url) {
    if (!state.token) return url;
    const sep = url.includes("?") ? "&" : "?";
    return `${url}${sep}token=${encodeURIComponent(state.token)}`;
  }

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return "";
    const mb = bytes / (1024 * 1024);
    if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
    if (mb >= 1) return `${mb.toFixed(mb >= 100 ? 0 : 1)} MB`;
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  function formatDuration(sec) {
    if (!Number.isFinite(sec) || sec <= 0) return "0:00";
    const total = Math.round(sec);
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function showError(msg) {
    if (!msg) {
      els.formError.hidden = true;
      els.formError.textContent = "";
      return;
    }
    els.formError.textContent = msg;
    els.formError.hidden = false;
  }

  function setSelectedFile(file) {
    showError("");
    state.file = file;
    if (!file) {
      els.fileInput.value = "";
      els.dropEmpty.hidden = false;
      els.dropSelected.hidden = true;
      return;
    }

    const maxBytes = state.maxUploadMb * 1024 * 1024;
    if (file.size > maxBytes) {
      state.file = null;
      els.fileInput.value = "";
      showError(`File exceeds the ${state.maxUploadMb} MB upload limit.`);
      return;
    }

    els.dropEmpty.hidden = true;
    els.dropSelected.hidden = false;
    els.selectedName.textContent = file.name;
    els.selectedSpecs.textContent = `${formatBytes(file.size)} · Reading metadata...`;

    // Client-side metadata probe (zero server cost)
    const probeUrl = URL.createObjectURL(file);
    const video = document.createElement("video");
    video.preload = "metadata";
    video.onloadedmetadata = () => {
      const dims = video.videoWidth && video.videoHeight ? `${video.videoWidth}×${video.videoHeight}` : "video";
      const dur = formatDuration(video.duration);
      els.selectedSpecs.textContent = `${dims} · ${dur} · ${formatBytes(file.size)}`;
      URL.revokeObjectURL(probeUrl);
    };
    video.onerror = () => {
      els.selectedSpecs.textContent = `${formatBytes(file.size)}`;
      URL.revokeObjectURL(probeUrl);
    };
    video.src = probeUrl;
  }

  function syncConditionalControls() {
    const formatVal = els.form.elements.output_format.value;
    const modeVal = els.form.elements.mode.value;
    els.framingGroup.classList.toggle("is-disabled", formatVal === "source");
    els.autoEditControls.hidden = modeVal !== "auto_edit";
    els.autoShortsControls.hidden = modeVal !== "auto_shorts";
    els.customTrimControls.hidden = modeVal !== "custom_trim";

    const prov = els.aiProviderSelect.value;
    if (prov === "off" || prov === "ollama") {
      els.aiKeyControl.hidden = true;
    } else if (prov === "auto") {
      els.aiKeyControl.hidden = true;
    } else {
      els.aiKeyControl.hidden = false;
      const serverHas = Boolean(state.serverAiProviders && state.serverAiProviders[prov]);
      const keyHints = {
        claude: "Paste Anthropic API key (sk-ant-...)",
        gemini: "Paste Google AI Studio key (AIza...)",
        openai: "Paste OpenAI API key (sk-...)",
        groq: "Paste Groq API key (gsk_...)",
        deepseek: "Paste DeepSeek API key (sk-...)",
        openrouter: "Paste OpenRouter API key (sk-or-...)",
        mistral: "Paste Mistral API key",
        xai: "Paste xAI Grok API key (xai-...)",
      };
      if (els.aiApiKeyInput) els.aiApiKeyInput.placeholder = keyHints[prov] || "Paste API key";
      if (serverHas) {
        els.aiKeyHint.textContent = `Server ${prov.toUpperCase()} key detected — leave blank to use it.`;
      } else {
        els.aiKeyHint.textContent = "Only the short text transcript is sent (never video frames).";
      }
    }
  }

  function updateActiveStyleNote() {
    const found = state.customThemes.find((t) => t.id === state.selectedTheme);
    if (found && found.style_prompt) {
      els.activeStyleNote.textContent = `Saved style guide: "${found.style_prompt}"`;
      els.activeStyleNote.hidden = false;
    } else {
      els.activeStyleNote.hidden = true;
      els.activeStyleNote.textContent = "";
    }
  }

  function renderThemeSwatches(builtinList, customList) {
    if (builtinList) state.builtinThemes = builtinList;
    if (customList) state.customThemes = customList;

    els.themeSwatches.replaceChildren();
    const combined = [
      ...state.customThemes,
      ...(state.builtinThemes.length ? state.builtinThemes : [
        { id: "d01_braun_swiss_orange", name: "Braun Orange", bg: "#F3F4F7", accent: "#FF5500" },
      ]),
    ];

    if (!combined.some((t) => t.id === state.selectedTheme)) {
      state.selectedTheme = combined[0].id;
    }

    for (const t of combined) {
      const label = document.createElement("label");
      label.className = `swatch-card${t.custom ? " is-custom" : ""}`;
      if (t.custom && t.style_prompt) label.title = t.style_prompt;

      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "theme_id";
      radio.value = t.id;
      radio.checked = t.id === state.selectedTheme;
      radio.addEventListener("change", () => {
        state.selectedTheme = t.id;
        updateActiveStyleNote();
      });

      if (t.custom && t.ref_image_url) {
        const thumb = document.createElement("img");
        thumb.className = "swatch-ref-thumb";
        thumb.src = t.ref_image_url;
        thumb.alt = "";
        label.append(radio, thumb);
      } else {
        const chip = el("span", "swatch-chip");
        chip.style.background = t.bg;
        const dot = el("span", "swatch-dot");
        dot.style.background = t.accent;
        chip.appendChild(dot);
        label.append(radio, chip);
      }

      const shortName = t.custom ? t.name : t.name.replace("Quant ", "").replace("Swiss ", "").replace("Editorial ", "");
      label.appendChild(el("span", "", shortName));

      if (t.custom) {
        const delBtn = el("button", "swatch-del", "×");
        delBtn.type = "button";
        delBtn.title = "Delete saved style";
        delBtn.addEventListener("click", async (evt) => {
          evt.preventDefault();
          evt.stopPropagation();
          const res = await fetch(`/api/styles/${encodeURIComponent(t.id)}`, { method: "DELETE" });
          if (res.ok) {
            if (state.selectedTheme === t.id) state.selectedTheme = "d01_braun_swiss_orange";
            await fetchStyles();
          }
        });
        label.appendChild(delBtn);
      }

      els.themeSwatches.appendChild(label);
    }
    updateActiveStyleNote();
  }

  async function fetchStyles() {
    try {
      const res = await fetch("/api/styles");
      if (!res.ok) return;
      const data = await res.json();
      renderThemeSwatches(data.builtin || [], data.custom || []);
    } catch {
      // keep existing swatches
    }
  }

  function updateStylePreview() {
    const bg = els.stBg.value;
    const card = els.stCard.value;
    const ink = els.stInk.value;
    const accent = els.stAccent.value;
    const grid = els.stGrid.value;
    const look = els.stCardLook.value;

    els.stylePreviewCanvas.style.backgroundColor = bg;
    const r = parseInt(bg.slice(1, 3), 16), g = parseInt(bg.slice(3, 5), 16), b = parseInt(bg.slice(5, 7), 16);
    const isDark = (0.299 * r + 0.587 * g + 0.114 * b) < 128;
    const lc = isDark ? "rgba(255,255,255,0.10)" : "rgba(17,21,28,0.07)";
    if (grid === "none") {
      els.stylePreviewCanvas.style.backgroundImage = "none";
    } else if (grid === "dots") {
      els.stylePreviewCanvas.style.backgroundImage = `radial-gradient(${isDark ? "rgba(255,255,255,0.22)" : "rgba(17,21,28,0.18)"} 1.5px, transparent 1.5px)`;
      els.stylePreviewCanvas.style.backgroundSize = "18px 18px";
    } else {
      els.stylePreviewCanvas.style.backgroundImage = `linear-gradient(to right, ${lc} 1px, transparent 1px), linear-gradient(to bottom, ${lc} 1px, transparent 1px)`;
      els.stylePreviewCanvas.style.backgroundSize = "28px 28px";
    }

    els.stylePreviewCard.style.backgroundColor = card;
    els.stylePreviewTitle.style.color = ink;
    els.stylePreviewBar.style.backgroundColor = accent;
    if (look === "brutalist") {
      els.stylePreviewCard.style.border = `3px solid ${ink}`;
      els.stylePreviewCard.style.boxShadow = `6px 6px 0px ${ink}`;
    } else if (look === "bordered") {
      els.stylePreviewCard.style.border = `2px solid ${accent}`;
      els.stylePreviewCard.style.boxShadow = "0 10px 24px rgba(17,21,28,0.08)";
    } else {
      els.stylePreviewCard.style.border = "0";
      els.stylePreviewCard.style.boxShadow = "0 12px 28px rgba(17,21,28,0.12)";
    }
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderJobs(jobs) {
    els.jobsList.replaceChildren();
    if (!jobs || jobs.length === 0) {
      els.jobsList.appendChild(el("div", "empty-state", "No jobs yet. Upload a video to start processing."));
      return;
    }

    for (const job of jobs) {
      const item = el("article", "job-item");

      const top = el("div", "job-top");
      const info = el("div");
      info.appendChild(el("p", "job-title", job.original_name));
      const opts = job.options || {};
      const parts = [opts.output_format || "9:16"];
      if (opts.output_format !== "source") parts.push(opts.framing || "crop");
      parts.push((opts.mode || "auto_shorts").replace("_", " "));
      if (opts.normalize_audio) parts.push("-14 LUFS");
    state.openLogs = state.openLogs || new Set();
    function fmtDuration(sec) {
      const s = Math.max(0, Math.round(Number(sec) || 0));
      const m = Math.floor(s / 60);
      const r = s % 60;
      return m > 0 ? `${m}m ${String(r).padStart(2, "0")}s` : `${r}s`;
    }
    if (job.status !== "processing") {
      if (job.result && job.result.elapsed_sec !== undefined) {
        parts.push(`${job.result.elapsed_sec}s`);
      } else if (job.elapsed_live_sec && job.elapsed_live_sec > 0) {
        parts.push(`Elapsed ${fmtDuration(job.elapsed_live_sec)}`);
      }
    }
      info.appendChild(el("p", "job-meta", parts.join(" · ")));

      const badge = el("span", `job-badge ${job.status}`, job.status);
      top.append(info, badge);
      item.appendChild(top);

      if (job.status === "queued" || job.status === "processing") {
        const wrap = el("div", "job-progress-wrap");
        const head = el("div", "progress-head");
        const stageText = (job.status === "queued" && job.queue_position)
          ? `Waiting in queue · Position #${job.queue_position}`
          : (job.stage || "Processing...");
        const rightText = (job.status === "processing" && job.elapsed_live_sec > 0)
          ? `${fmtDuration(job.elapsed_live_sec)} · ${Math.round(job.progress || 0)}%`
          : `${Math.round(job.progress || 0)}%`;
        head.append(
          el("span", "", stageText),
          el("span", "", rightText)
        );
        const bar = document.createElement("progress");
        bar.max = 100;
        bar.value = job.status === "queued" ? 4 : Math.max(2, Math.round(job.progress || 0));
        wrap.append(head, bar);
        item.appendChild(wrap);
      }

      if (job.logs && job.logs.length) {
        const logDetails = document.createElement("details");
        logDetails.className = "edit-logs-box";
        if (state.openLogs.has(job.id)) logDetails.open = true;
        logDetails.addEventListener("toggle", () => {
          if (logDetails.open) state.openLogs.add(job.id);
          else state.openLogs.delete(job.id);
        });
        logDetails.appendChild(el("summary", "edit-logs-summary", `Edit Logs (${job.logs.length} steps)`));
        const list = el("ul", "edit-logs-list");
        for (const entry of job.logs) {
          const li = el("li", "edit-logs-item");
          li.appendChild(el("span", "log-time", fmtDuration(entry.elapsed_sec || 0)));
          li.appendChild(el("span", "log-pct", `${Math.round(entry.pct || 0)}%`));
          li.appendChild(el("span", "log-stage", entry.stage || ""));
          list.appendChild(li);
        }
        logDetails.appendChild(list);
        item.appendChild(logDetails);
      }

      if (job.status === "failed" && job.error) {
        item.appendChild(el("p", "job-error", job.error));
      }

      if (job.status === "completed" && job.result && job.result.edit_summary) {
        const es = job.result.edit_summary;
        const stats = el("div", "edit-stats");
        if (es.audio_synced) {
          stats.appendChild(el("span", "stat-chip", `Audio-synced (${(es.transcript_language || "en").toUpperCase()})`));
        }
        stats.appendChild(el("span", "stat-chip", `${es.segments_kept} cuts`));
        if (es.retakes_removed > 0) {
          stats.appendChild(el("span", "stat-chip", `${es.retakes_removed} retake${es.retakes_removed > 1 ? "s" : ""} cut`));
        }
        if (es.silence_removed_sec > 0.2) {
          stats.appendChild(el("span", "stat-chip", `-${es.silence_removed_sec}s silence`));
        }
        if (es.events_rendered && es.events_rendered.length) {
          stats.appendChild(el("span", "stat-chip", `${es.events_rendered.length} graphics/PiP`));
        }
        if (es.sfx_count > 0) {
          stats.appendChild(el("span", "stat-chip", `${es.sfx_count} SFX`));
        }
        if (es.subtitles_burned) {
          stats.appendChild(el("span", "stat-chip", "Subtitles burned"));
        }
        if (es.ai_director && es.ai_director.used) {
          stats.appendChild(el("span", "stat-chip", `AI: ${es.ai_director.model}`));
        } else if (es.ai_director && es.ai_director.error) {
          stats.appendChild(el("span", "stat-chip warn", `AI fallback: ${es.ai_director.error}`));
        }
        if (es.broll_used) {
          stats.appendChild(el("span", "stat-chip", "B-Roll"));
        }
        item.appendChild(stats);

        if ((es.beat_table && es.beat_table.length) || es.transcript_text) {
          const details = document.createElement("details");
          details.className = "beat-details";
          details.appendChild(el("summary", "", `Transcript & Visual Beats (${(es.beat_table || []).length})`));

          const list = el("div", "beat-list");
          for (const b of es.beat_table || []) {
            const row = el("div", "beat-row");
            row.appendChild(el("div", "beat-time", b.time));
            const right = el("div");
            right.appendChild(el("div", "beat-visual", `${b.type}: ${b.visual}`));
            if (b.spoken) {
              right.appendChild(el("div", "beat-spoken", `"${b.spoken}"`));
            }
            row.appendChild(right);
            list.appendChild(row);
          }
          details.appendChild(list);

          if (es.edit_prompt) {
            details.appendChild(el("div", "transcript-block", `Prompt: ${es.edit_prompt}`));
          }
          if (es.transcript_text) {
            details.appendChild(el("div", "transcript-block", es.transcript_text));
          }
          item.appendChild(details);
        }
      }

      if (job.status === "completed" && job.media_purged) {
        item.appendChild(el("div", "job-meta", "Video file deleted to save disk. Metadata & credits remain saved until you delete this entry."));
      } else if (job.status === "completed" && job.result && Array.isArray(job.result.outputs)) {
        const grid = el("div", "outputs-grid");
        for (const out of job.result.outputs) {
          const card = el("div", "output-card");
          const fileUrl = withTokenParam(`/api/jobs/${encodeURIComponent(job.id)}/files/${encodeURIComponent(out.filename)}`);
          const dlUrl = withTokenParam(`/api/jobs/${encodeURIComponent(job.id)}/files/${encodeURIComponent(out.filename)}?download=true`);

          const video = document.createElement("video");
          video.controls = true;
          video.preload = "metadata";
          video.playsInline = true;
          video.src = fileUrl;
          card.appendChild(video);

          const row = el("div", "output-row");
          const meta = el("span", "output-info");
          meta.appendChild(el("strong", "", out.resolution));
          meta.appendChild(document.createTextNode(` · ${formatDuration(out.duration_sec)} · ${out.size_mb} MB`));
          if (out.stream_copied) {
            meta.appendChild(document.createTextNode(" · Direct copy"));
          }

          const dl = el("a", "ghost-btn", "Download MP4");
          dl.href = dlUrl;
          dl.setAttribute("download", out.filename);

          row.append(meta, dl);
          card.appendChild(row);
          grid.appendChild(card);
        }
        item.appendChild(grid);
      }

      const footer = el("div", "job-footer");
      const creditLabel = (job.ai_credits_used && job.ai_credits_used > 0)
        ? `AI transcript: ${job.ai_credits_used} tokens`
        : "0 AI credits used";
      footer.appendChild(el("span", "job-credits", creditLabel));
      const actions = el("div", "job-actions");
      if (job.status === "completed") {
        const expDefs = [
          { fmt: "premiere", label: "Premiere XML", title: "Download Adobe Premiere Pro / DaVinci Resolve FCP7 XML timeline" },
          { fmt: "capcut", label: "CapCut", title: "Download CapCut Desktop draft folder ZIP (draft_content.json + SRT)" },
          { fmt: "vn", label: "VN", title: "Download VN-compatible ZIP (FCPXML v1.9 + FCP7 XML + SRT + markers CSV)" },
        ];
        for (const exp of expDefs) {
          const link = el("a", "ghost-btn", exp.label);
          link.href = withTokenParam(`/api/jobs/${encodeURIComponent(job.id)}/export/${exp.fmt}`);
          link.title = exp.title;
          actions.appendChild(link);
        }
      }
      if (job.status === "completed" && !job.media_purged && job.result && job.result.edit_summary && job.result.edit_summary.srt_file) {
        const srtName = job.result.edit_summary.srt_file;
        const srtLink = el("a", "ghost-btn", "Download SRT");
        srtLink.href = withTokenParam(`/api/jobs/${encodeURIComponent(job.id)}/files/${encodeURIComponent(srtName)}?download=true`);
        srtLink.setAttribute("download", srtName);
        actions.appendChild(srtLink);
      }
      if (job.status === "completed" && !job.media_purged && job.result && job.result.outputs && job.result.outputs.length > 1) {
        const zipLink = el("a", "ghost-btn", "Download ZIP");
        zipLink.href = withTokenParam(`/api/jobs/${encodeURIComponent(job.id)}/zip`);
        actions.appendChild(zipLink);
      }
      if (job.can_retry) {
        const retryBtn = el("button", "ghost-btn", job.has_checkpoint ? "Resume" : "Retry");
        retryBtn.type = "button";
        if (job.has_checkpoint) {
          retryBtn.title = "Resume from saved checkpoint (reuses transcript, base cut & AI plan with 0 extra AI credits)";
        }
        retryBtn.addEventListener("click", () => retryJob(job.id));
        actions.appendChild(retryBtn);
      }
      if (job.status === "queued" || job.status === "processing") {
        const cancelBtn = el("button", "ghost-btn danger", job.status === "processing" ? "Stop" : "Cancel");
        cancelBtn.type = "button";
        cancelBtn.addEventListener("click", () => cancelQueuedJob(job.id));
        actions.appendChild(cancelBtn);
      }
      if (job.status === "completed" && !job.media_purged) {
        const purgeBtn = el("button", "ghost-btn", "Clear File");
        purgeBtn.type = "button";
        purgeBtn.title = "Delete video file now while keeping analytics metadata";
        purgeBtn.addEventListener("click", () => purgeJobMedia(job.id));
        actions.appendChild(purgeBtn);
      }
      const delBtn = el("button", "ghost-btn danger", "Delete");
      delBtn.type = "button";
      delBtn.addEventListener("click", () => deleteJob(job.id));
      actions.appendChild(delBtn);

      footer.appendChild(actions);
      item.appendChild(footer);
      els.jobsList.appendChild(item);
    }
  }

  async function fetchConfig() {
    const meRes = await fetch("/api/auth/me");
    if (meRes.status === 401) {
      window.location.href = "/login?next=/";
      return;
    }
    if (meRes.ok) {
      const me = await meRes.json();
      if (me.user) {
        els.currentUserBadge.textContent = me.user.email;
        els.currentUserBadge.hidden = false;
        els.logoutBtn.hidden = false;
      }
    }

    const res = await fetch("/api/config");
    if (!res.ok) return;
    const cfg = await res.json();
    state.maxUploadMb = cfg.max_upload_mb || 4096;
    state.authRequired = false;
    state.serverAiProviders = cfg.server_ai_providers || { gemini: false, openai: false };
    state.s3Enabled = Boolean(cfg.s3 && cfg.s3.enabled);
    els.maxUploadLabel.textContent = String(state.maxUploadMb);
    els.retentionLabel.textContent = String(cfg.file_retention_minutes || 15);
    els.tokenBtn.hidden = true;
    if (cfg.queue) updateQueueBadge(cfg.queue);
    if (state.aiKey) els.aiApiKeyInput.value = state.aiKey;

    if (cfg.ffmpeg && cfg.ffmpeg.available) {
      els.ffmpegBadge.textContent = cfg.styles_assets_available ? "FFmpeg + Styles Ready" : "FFmpeg Ready";
      els.ffmpegBadge.className = "status-pill status-ok";
    } else {
      els.ffmpegBadge.textContent = "FFmpeg Missing";
      els.ffmpegBadge.className = "status-pill status-err";
    }

    renderThemeSwatches(cfg.themes || [], []);
    await fetchStyles();

    if (state.authRequired && !state.token) {
      openTokenDialog();
    }
  }

  function updateQueueBadge(q) {
    if (!els.queueBadge || !q) return;
    const act = q.active_workers || 0;
    const wait = q.queued_jobs || 0;
    const maxW = q.max_concurrent_jobs || 1;
    const maxQ = q.max_queue_size || 20;
    const s3Tag = q.s3_enabled ? " · S3" : "";
    if (q.queue_full) {
      els.queueBadge.textContent = `Queue Full (${wait}/${maxQ})${s3Tag}`;
      els.queueBadge.className = "status-pill status-err";
    } else if (act > 0 || wait > 0) {
      els.queueBadge.textContent = `Queue: ${act}/${maxW} active · ${wait} waiting${s3Tag}`;
      els.queueBadge.className = "status-pill status-neutral";
    } else {
      els.queueBadge.textContent = `Queue: Ready${s3Tag}`;
      els.queueBadge.className = "status-pill status-ok";
    }
  }

  async function fetchQueueStatus() {
    try {
      const res = await fetch("/api/queue");
      if (res.ok) updateQueueBadge(await res.json());
    } catch {
      // ignore
    }
  }

  async function cancelQueuedJob(jobId) {
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
    if (res.ok) {
      fetchJobs();
      fetchQueueStatus();
    }
  }

  async function fetchJobs() {
    try {
      const res = await fetch("/api/jobs", { headers: authHeaders() });
      if (res.status === 401) {
        window.location.href = "/login?next=/";
        return;
      }
      if (!res.ok) return;
      const data = await res.json();
      const jobs = data.jobs || [];
      renderJobs(jobs);
      fetchQueueStatus();

      const hasActive = jobs.some((j) => j.status === "queued" || j.status === "processing");
      schedulePolling(hasActive ? 1500 : 8000);
    } catch {
      schedulePolling(5000);
    }
  }

  function schedulePolling(delayMs) {
    if (state.pollTimer) clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(fetchJobs, delayMs);
  }

  async function retryJob(jobId) {
    const headers = authHeaders();
    const liveAiKey = (els.aiApiKeyInput && els.aiApiKeyInput.value ? els.aiApiKeyInput.value.trim() : "") || state.aiKey;
    if (liveAiKey) headers["X-AI-Api-Key"] = liveAiKey;
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/retry`, {
      method: "POST",
      headers,
    });
    if (res.status === 401) {
      window.location.href = "/login?next=/";
      return;
    }
    if (!res.ok) {
      const txt = await res.text();
      let detail = "Could not retry job.";
      try { detail = JSON.parse(txt).detail || detail; } catch {}
      showError(detail);
      return;
    }
    fetchJobs();
    fetchQueueStatus();
  }

  async function purgeJobMedia(jobId) {
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/purge-media`, {
      method: "POST",
      headers: authHeaders(),
    });
    if (res.status === 401) {
      window.location.href = "/login?next=/";
      return;
    }
    fetchJobs();
  }

  async function deleteJob(jobId) {
    const res = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, {
      method: "DELETE",
      headers: authHeaders(),
    });
    if (res.status === 401) {
      openTokenDialog();
      return;
    }
    fetchJobs();
  }

  function openTokenDialog() {
    if (typeof els.tokenDialog.showModal === "function" && !els.tokenDialog.open) {
      els.tokenInput.value = state.token;
      els.tokenDialog.showModal();
    }
  }

  async function uploadJobViaS3(file, formData) {
    els.submitBtn.disabled = true;
    els.uploadProgressWrap.hidden = false;
    els.uploadLabel.textContent = "Preparing direct S3 upload...";
    els.uploadPct.textContent = "0%";
    els.uploadBar.value = 0;

    try {
      const pfd = new FormData();
      pfd.append("filename", file.name);
      pfd.append("content_type", file.type || "video/mp4");
      pfd.append("size_bytes", String(file.size));
      const pRes = await fetch("/api/uploads/presign", { method: "POST", body: pfd });
      const pText = await pRes.text();
      let pData = {};
      try {
        pData = pText ? JSON.parse(pText) : {};
      } catch {
        pData = { detail: pText.slice(0, 200) || `Server error (HTTP ${pRes.status})` };
      }
      if (!pRes.ok) {
        showError(pData.detail || "Could not start S3 upload.");
        els.submitBtn.disabled = false;
        els.uploadProgressWrap.hidden = true;
        return;
      }

      // Upload bytes directly from browser -> Amazon S3 (0 bytes touch EC2!)
      els.uploadLabel.textContent = "Uploading directly to S3...";
      await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("PUT", pData.upload_url);
        xhr.setRequestHeader("Content-Type", pData.content_type || "video/mp4");
        xhr.upload.onprogress = (evt) => {
          if (!evt.lengthComputable) return;
          const pct = Math.round((evt.loaded / evt.total) * 100);
          els.uploadBar.value = pct;
          els.uploadPct.textContent = `${pct}%`;
        };
        xhr.onload = () => (xhr.status >= 200 && xhr.status < 300 ? resolve() : reject(new Error(`S3 upload HTTP ${xhr.status}`)));
        xhr.onerror = () => reject(new Error("Direct S3 upload failed (check bucket CORS)."));
        xhr.send(file);
      });

      els.uploadLabel.textContent = "Queuing job...";
      formData.delete("file");
      formData.append("s3_key", pData.key);
      formData.append("filename", pData.filename || file.name);

      const headers = {};
      const activeAiProv = els.aiProviderSelect.value;
      const liveAiKey = (els.aiApiKeyInput.value || "").trim() || state.aiKey;
      if (activeAiProv !== "off" && liveAiKey) headers["X-AI-Api-Key"] = liveAiKey;

      const jRes = await fetch("/api/jobs/s3", { method: "POST", headers, body: formData });
      const jText = await jRes.text();
      let jData = {};
      try {
        jData = jText ? JSON.parse(jText) : {};
      } catch {
        jData = { detail: jText.slice(0, 200) || `Server error (HTTP ${jRes.status})` };
      }
      if (!jRes.ok) {
        showError(jData.detail || "Could not queue S3 job.");
      } else {
        setSelectedFile(null);
        fetchJobs();
      }
    } catch (err) {
      showError(err.message || "S3 upload failed.");
    } finally {
      els.submitBtn.disabled = false;
      els.uploadProgressWrap.hidden = true;
    }
  }

  function uploadJob(formData) {
    if (state.s3Enabled && state.file) {
      uploadJobViaS3(state.file, formData);
      return;
    }
    els.submitBtn.disabled = true;
    els.uploadProgressWrap.hidden = false;
    els.uploadLabel.textContent = "Uploading video...";
    els.uploadPct.textContent = "0%";
    els.uploadBar.value = 0;

    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/jobs");
    if (state.token) xhr.setRequestHeader("X-Access-Token", state.token);
    const activeAiProv = els.aiProviderSelect.value;
    const liveAiKey = (els.aiApiKeyInput.value || "").trim() || state.aiKey;
    if (activeAiProv !== "off" && liveAiKey) {
      state.aiKey = liveAiKey;
      sessionStorage.setItem(STORAGE_AI_KEY, liveAiKey);
      xhr.setRequestHeader("X-AI-Api-Key", liveAiKey);
    }

    xhr.upload.onprogress = (evt) => {
      if (!evt.lengthComputable) return;
      const pct = Math.round((evt.loaded / evt.total) * 100);
      els.uploadBar.value = pct;
      els.uploadPct.textContent = `${pct}%`;
      if (pct >= 100) {
        els.uploadLabel.textContent = "Upload complete. Queuing job...";
      }
    };

    xhr.onload = () => {
      els.submitBtn.disabled = false;
      els.uploadProgressWrap.hidden = true;
      if (xhr.status === 401) {
        openTokenDialog();
        showError("Enter a valid access key to process videos.");
        return;
      }
      if (xhr.status < 200 || xhr.status >= 300) {
        let detail = "Upload failed.";
        try {
          detail = JSON.parse(xhr.responseText).detail || detail;
        } catch {
          // keep default message
        }
        showError(detail);
        return;
      }
      setSelectedFile(null);
      fetchJobs();
    };

    xhr.onerror = () => {
      els.submitBtn.disabled = false;
      els.uploadProgressWrap.hidden = true;
      showError("Network error while uploading. Please try again.");
    };

    xhr.send(formData);
  }

  // Event bindings
  els.dropzone.addEventListener("click", (evt) => {
    if (evt.target === els.clearFileBtn) return;
    els.fileInput.click();
  });

  els.dropzone.addEventListener("keydown", (evt) => {
    if (evt.key === "Enter" || evt.key === " ") {
      evt.preventDefault();
      els.fileInput.click();
    }
  });

  els.fileInput.addEventListener("change", () => {
    const picked = els.fileInput.files && els.fileInput.files[0];
    if (picked) setSelectedFile(picked);
  });

  els.clearFileBtn.addEventListener("click", (evt) => {
    evt.stopPropagation();
    setSelectedFile(null);
  });

  ["dragenter", "dragover"].forEach((evtName) => {
    els.dropzone.addEventListener(evtName, (evt) => {
      evt.preventDefault();
      els.dropzone.classList.add("is-dragover");
    });
  });

  ["dragleave", "drop"].forEach((evtName) => {
    els.dropzone.addEventListener(evtName, (evt) => {
      evt.preventDefault();
      els.dropzone.classList.remove("is-dragover");
    });
  });

  els.dropzone.addEventListener("drop", (evt) => {
    const dropped = evt.dataTransfer && evt.dataTransfer.files && evt.dataTransfer.files[0];
    if (dropped) setSelectedFile(dropped);
  });

  els.aiApiKeyInput.addEventListener("input", () => {
    state.aiKey = els.aiApiKeyInput.value.trim();
    if (state.aiKey) sessionStorage.setItem(STORAGE_AI_KEY, state.aiKey);
    else sessionStorage.removeItem(STORAGE_AI_KEY);
    els.aiKeyHint.className = "control-hint";
  });

  els.testAiKeyBtn.addEventListener("click", async () => {
    const prov = els.aiProviderSelect.value;
    const liveKey = (els.aiApiKeyInput.value || "").trim() || state.aiKey;
    if (prov === "off") return;
    if (liveKey) {
      state.aiKey = liveKey;
      sessionStorage.setItem(STORAGE_AI_KEY, liveKey);
    }
    els.testAiKeyBtn.disabled = true;
    els.aiKeyHint.className = "control-hint";
    els.aiKeyHint.textContent = `Testing ${prov.toUpperCase()} connection...`;
    try {
      const fd = new FormData();
      fd.append("ai_provider", prov);
      const headers = { ...authHeaders() };
      if (liveKey) headers["X-AI-Api-Key"] = liveKey;
      const res = await fetch("/api/test-ai-key", { method: "POST", headers, body: fd });
      const data = await res.json();
      if (data.ok) {
        els.aiKeyHint.className = "control-hint ok";
        els.aiKeyHint.textContent = `Connected to ${data.model} (${data.tokens || 0} tokens used for test).`;
      } else {
        els.aiKeyHint.className = "control-hint err";
        els.aiKeyHint.textContent = data.error || "Key test failed.";
      }
    } catch {
      els.aiKeyHint.className = "control-hint err";
      els.aiKeyHint.textContent = "Network error testing key.";
    } finally {
      els.testAiKeyBtn.disabled = false;
    }
  });

  els.form.addEventListener("change", syncConditionalControls);

  els.form.addEventListener("submit", (evt) => {
    evt.preventDefault();
    showError("");
    if (!state.file) {
      showError("Choose a video file before processing.");
      return;
    }
    const modeVal = els.form.elements.mode.value;
    if (modeVal === "custom_trim" && !els.form.elements.custom_clips.value.trim()) {
      showError("Enter at least one timestamp range, e.g. 0-30, 1:05-1:35.");
      return;
    }
    const fd = new FormData();
    fd.append("file", state.file);
    fd.append("output_format", els.form.elements.output_format.value);
    fd.append("framing", els.form.elements.framing.value);
    fd.append("mode", modeVal);
    fd.append("max_clips", els.form.elements.max_clips.value || "3");
    fd.append("clip_len", els.form.elements.clip_len.value || "30");
    fd.append("custom_clips", els.form.elements.custom_clips.value || "");
    fd.append("quality", els.form.elements.quality.value || "balanced");
    fd.append("normalize_audio", els.form.elements.normalize_audio.checked ? "true" : "false");
    if (modeVal === "auto_edit") {
      fd.append("theme_id", state.selectedTheme || "d01_braun_swiss_orange");
      fd.append("headline", els.form.elements.headline.value || "");
      fd.append("keywords", els.form.elements.keywords.value || "");
      fd.append("broll_category", els.form.elements.broll_category.value || "auto");
      fd.append("trim_silences", els.form.elements.trim_silences.checked ? "true" : "false");
      fd.append("enable_zooms", els.form.elements.enable_zooms.checked ? "true" : "false");
      fd.append("enable_sfx", els.form.elements.enable_sfx.checked ? "true" : "false");
      fd.append("include_broll", els.form.elements.include_broll.checked ? "true" : "false");
      fd.append("enable_subtitles", els.form.elements.enable_subtitles.checked ? "true" : "false");
      fd.append("export_srt", "true");
      fd.append("ai_provider", els.aiProviderSelect.value || "off");
      fd.append("edit_prompt", els.editPromptInput.value || "");
      fd.append("layout_style", (els.form.elements.layout_style && els.form.elements.layout_style.value) || "pip_corner");
    }
    uploadJob(fd);
  });

  els.refreshBtn.addEventListener("click", fetchJobs);
  els.logoutBtn.addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });
  els.tokenBtn.addEventListener("click", openTokenDialog);
  els.tokenCancelBtn.addEventListener("click", () => els.tokenDialog.close());
  els.tokenForm.addEventListener("submit", () => {
    state.token = els.tokenInput.value.trim();
    if (state.token) {
      sessionStorage.setItem(STORAGE_TOKEN_KEY, state.token);
    } else {
      sessionStorage.removeItem(STORAGE_TOKEN_KEY);
    }
    fetchJobs();
  });

  // Custom style builder modal bindings
  els.openStyleModalBtn.addEventListener("click", () => {
    els.styleError.hidden = true;
    updateStylePreview();
    els.styleDialog.showModal();
  });
  els.styleCloseBtn.addEventListener("click", () => els.styleDialog.close());
  els.styleCancelBtn.addEventListener("click", () => els.styleDialog.close());
  [els.stBg, els.stCard, els.stInk, els.stAccent, els.stGrid, els.stCardLook].forEach((node) => {
    node.addEventListener("input", updateStylePreview);
    node.addEventListener("change", updateStylePreview);
  });

  els.stRefImage.addEventListener("change", () => {
    els.extractPaletteBtn.disabled = !(els.stRefImage.files && els.stRefImage.files[0]);
  });

  els.extractPaletteBtn.addEventListener("click", async () => {
    const f = els.stRefImage.files && els.stRefImage.files[0];
    if (!f) return;
    els.extractPaletteBtn.disabled = true;
    els.extractPaletteBtn.textContent = "Reading...";
    const fd = new FormData();
    fd.append("ref_image", f);
    try {
      const res = await fetch("/api/styles/extract-palette", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) {
        els.styleError.textContent = data.detail || "Could not extract colors.";
        els.styleError.hidden = false;
      } else {
        els.styleError.hidden = true;
        els.stBg.value = data.bg_color;
        els.stCard.value = data.card_color;
        els.stInk.value = data.ink_color;
        els.stAccent.value = data.accent_color;
        updateStylePreview();
      }
    } catch {
      els.styleError.textContent = "Network error extracting colors.";
      els.styleError.hidden = false;
    } finally {
      els.extractPaletteBtn.disabled = false;
      els.extractPaletteBtn.textContent = "Extract Colors";
    }
  });

  els.styleForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    els.styleError.hidden = true;
    const fd = new FormData(els.styleForm);
    if (!(fd.get("name") || "").trim()) {
      els.styleError.textContent = "Enter a name for your custom style.";
      els.styleError.hidden = false;
      return;
    }
    els.styleSaveBtn.disabled = true;
    els.styleSaveBtn.textContent = "Saving...";
    try {
      const res = await fetch("/api/styles", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) {
        els.styleError.textContent = data.detail || "Could not save style.";
        els.styleError.hidden = false;
        return;
      }
      state.selectedTheme = data.style.id;
      els.styleForm.reset();
      els.extractPaletteBtn.disabled = true;
      els.styleDialog.close();
      await fetchStyles();
    } catch {
      els.styleError.textContent = "Network error saving style.";
      els.styleError.hidden = false;
    } finally {
      els.styleSaveBtn.disabled = false;
      els.styleSaveBtn.textContent = "Save Style";
    }
  });

  syncConditionalControls();
  fetchConfig().then(fetchJobs);
})();
