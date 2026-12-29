(() => {
  const els = {
    queueDashBadge: document.getElementById("queueDashBadge"),
    s3Badge: document.getElementById("s3Badge"),
    pgBadge: document.getElementById("pgBadge"),
    userPill: document.getElementById("userPill"),
    logoutBtn: document.getElementById("logoutBtn"),
    scopeSubtitle: document.getElementById("scopeSubtitle"),
    exportCsvBtn: document.getElementById("exportCsvBtn"),
    refreshDashBtn: document.getElementById("refreshDashBtn"),
    kpiVideos: document.getElementById("kpiVideos"),
    kpiVideosSub: document.getElementById("kpiVideosSub"),
    kpiTokens: document.getElementById("kpiTokens"),
    kpiCost: document.getElementById("kpiCost"),
    kpiSaved: document.getElementById("kpiSaved"),
    kpiSavedSub: document.getElementById("kpiSavedSub"),
    dailyChart: document.getElementById("dailyChart"),
    userChart: document.getElementById("userChart"),
    filterUser: document.getElementById("filterUser"),
    filterProvider: document.getElementById("filterProvider"),
    filterStatus: document.getElementById("filterStatus"),
    videosTableBody: document.getElementById("videosTableBody"),
    adminUsersCard: document.getElementById("adminUsersCard"),
    usersTableBody: document.getElementById("usersTableBody"),
    createUserForm: document.getElementById("createUserForm"),
    adminUserMsg: document.getElementById("adminUserMsg"),
  };

  let isAdmin = false;
  let currentUser = null;

  function el(tag, className, text) {
    const n = document.createElement(tag);
    if (className) n.className = className;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function fmtCost(v) {
    const num = Number(v || 0);
    if (num === 0) return "$0.0000";
    if (num < 0.01) return `$${num.toFixed(5)}`;
    return `$${num.toFixed(4)}`;
  }

  function fmtDur(sec) {
    const s = Math.max(0, Math.round(Number(sec || 0)));
    if (s >= 60) {
      const m = Math.floor(s / 60);
      return `${m}m ${s % 60}s`;
    }
    return `${s}s`;
  }

  function renderDailyChart(daily) {
    els.dailyChart.replaceChildren();
    if (!daily || daily.length === 0) {
      els.dailyChart.appendChild(el("div", "chart-empty", "No video activity yet."));
      return;
    }
    const maxVal = Math.max(1, ...daily.map((d) => Math.max(d.tokens > 0 ? d.tokens : 0, d.videos)));
    const useTokens = daily.some((d) => d.tokens > 0);
    const maxMetric = Math.max(1, ...daily.map((d) => (useTokens ? d.tokens : d.videos)));

    const wrap = el("div", "bar-chart");
    for (const d of daily) {
      const val = useTokens ? d.tokens : d.videos;
      const pct = Math.max(val > 0 ? 8 : 2, Math.round((val / maxMetric) * 100));
      const col = el("div", "bar-col");
      col.title = `${d.date}: ${d.videos} video(s), ${d.tokens} tokens, ${fmtCost(d.cost_usd)}`;

      const track = el("div", "bar-track");
      const fill = el("div", `bar-fill${d.tokens > 0 ? " is-ai" : ""}`);
      fill.style.height = `${pct}%`;
      track.appendChild(fill);

      col.appendChild(el("span", "bar-val", useTokens && d.tokens > 0 ? String(d.tokens) : String(d.videos)));
      col.appendChild(track);
      col.appendChild(el("span", "bar-lbl", d.date.slice(5)));
      wrap.appendChild(col);
    }
    els.dailyChart.appendChild(wrap);
  }

  function renderUserChart(byUser) {
    els.userChart.replaceChildren();
    if (!byUser || byUser.length === 0) {
      els.userChart.appendChild(el("div", "chart-empty", "No user data yet."));
      return;
    }
    const useTokens = byUser.some((u) => u.tokens > 0);
    const maxVal = Math.max(1, ...byUser.map((u) => (useTokens ? u.tokens : u.videos)));

    const list = el("div", "h-bar-list");
    for (const u of byUser.slice(0, 8)) {
      const val = useTokens ? u.tokens : u.videos;
      const pct = Math.max(val > 0 ? 6 : 2, Math.round((val / maxVal) * 100));
      const row = el("div", "h-bar-row");
      const top = el("div", "h-bar-top");
      top.appendChild(el("span", "h-bar-name", u.user_email));
      top.appendChild(el("span", "h-bar-meta", `${u.videos} vids · ${u.tokens.toLocaleString()} tok · ${fmtCost(u.cost_usd)}`));
      const track = el("div", "h-bar-track");
      const fill = el("div", `h-bar-fill${u.tokens > 0 ? " is-ai" : ""}`);
      fill.style.width = `${pct}%`;
      track.appendChild(fill);
      row.append(top, track);
      list.appendChild(row);
    }
    els.userChart.appendChild(list);
  }

  function renderVideosTable(videos) {
    els.videosTableBody.replaceChildren();
    if (!videos || videos.length === 0) {
      const tr = document.createElement("tr");
      const msg = isAdmin
        ? "No matching videos found."
        : "No processed Studio videos yet for your account. Upload a video in Studio to track tokens, cost, and cuts here.";
      const td = el("td", "table-empty", msg);
      td.colSpan = 10;
      tr.appendChild(td);
      els.videosTableBody.appendChild(tr);
      return;
    }

    for (const v of videos) {
      const tr = document.createElement("tr");
      const nameTd = el("td", "cell-name");
      nameTd.appendChild(el("div", "cell-title", v.original_name || "Untitled"));
      const storageTag = v.media_purged ? " · File deleted" : " · File active";
      nameTd.appendChild(el("div", "cell-sub", (v.created_at || "").replace("T", " ").replace("+00:00", " UTC") + storageTag));

      const durStr = v.source_duration_sec > 0
        ? `${fmtDur(v.source_duration_sec)} → ${fmtDur(v.edited_duration_sec)}`
        : "—";
      const cutsStr = (v.retakes_removed > 0 || v.silence_removed_sec > 0)
        ? `-${v.silence_removed_sec}s / ${v.retakes_removed} ret.`
        : "—";
      const prov = (v.ai_provider || "local");
      const engLabel = prov === "local"
        ? "Local (0 cr)"
        : `${prov.toUpperCase()}${v.ai_model ? " · " + v.ai_model : ""}`;

      const statusTd = document.createElement("td");
      statusTd.appendChild(el("span", `job-badge ${v.status}`, v.status));

      tr.append(
        nameTd,
        el("td", "cell-sub", v.user_email || "—"),
        el("td", "", `${(v.mode || "auto_edit").replaceAll("_", " ")} · ${v.output_format || "16:9"}`),
        el("td", "num-mono", durStr),
        el("td", "num-mono", cutsStr),
        el("td", "", engLabel),
        el("td", "num num-mono", Number(v.ai_tokens_used || 0).toLocaleString()),
        el("td", "num num-mono", fmtCost(v.estimated_cost_usd)),
        el("td", "num num-mono", `${Number(v.elapsed_sec || 0)}s`),
        statusTd
      );
      els.videosTableBody.appendChild(tr);
    }
  }

  function renderAdminUsers(users) {
    els.usersTableBody.replaceChildren();
    // Sync filter dropdown too
    const prev = els.filterUser.value || "all";
    els.filterUser.replaceChildren();
    const allOpt = el("option", "", "All Users");
    allOpt.value = "all";
    els.filterUser.appendChild(allOpt);
    for (const u of users) {
      const opt = el("option", "", u.email);
      opt.value = u.id;
      els.filterUser.appendChild(opt);
    }
    if ([...els.filterUser.options].some((o) => o.value === prev)) {
      els.filterUser.value = prev;
    }

    for (const u of users) {
      const tr = document.createElement("tr");
      const roleTd = document.createElement("td");
      roleTd.appendChild(el("span", `job-badge ${u.role === "admin" ? "processing" : ""}`, u.role));

      const actTd = document.createElement("td");
      if (currentUser && u.id !== currentUser.id) {
        const del = el("button", "ghost-btn danger", "Remove");
        del.type = "button";
        del.addEventListener("click", async () => {
          const res = await fetch(`/api/admin/users/${encodeURIComponent(u.id)}`, { method: "DELETE" });
          if (res.ok) loadAnalytics();
        });
        actTd.appendChild(del);
      }

      tr.append(
        el("td", "cell-title", u.name || u.email),
        el("td", "cell-sub", u.email),
        roleTd,
        el("td", "num num-mono", String(u.total_videos || 0)),
        el("td", "num num-mono", Number(u.total_tokens || 0).toLocaleString()),
        el("td", "num num-mono", fmtCost(u.total_cost_usd)),
        el("td", "cell-sub", u.last_login_at ? u.last_login_at.replace("T", " ").replace("+00:00", "") : "Never"),
        actTd
      );
      els.usersTableBody.appendChild(tr);
    }
  }

  function buildFilterQuery() {
    const qs = new URLSearchParams();
    if (isAdmin && els.filterUser.value && els.filterUser.value !== "all") {
      qs.set("user_id", els.filterUser.value);
    }
    if (els.filterProvider.value !== "all") {
      qs.set("provider", els.filterProvider.value);
    }
    if (els.filterStatus.value !== "all") {
      qs.set("status", els.filterStatus.value);
    }
    return qs.toString();
  }

  async function loadAnalytics() {
    const q = buildFilterQuery();
    els.exportCsvBtn.href = `/api/analytics/export.csv${q ? "?" + q : ""}`;
    let res;
    try {
      res = await fetch(`/api/analytics${q ? "?" + q : ""}`);
    } catch {
      els.videosTableBody.replaceChildren();
      const tr = document.createElement("tr");
      const td = el("td", "table-empty", "Could not load analytics (network error). Click Refresh to retry.");
      td.colSpan = 10;
      tr.appendChild(td);
      els.videosTableBody.appendChild(tr);
      return;
    }
    if (res.status === 401) {
      window.location.href = "/login?next=/dashboard";
      return;
    }
    if (!res.ok) {
      els.videosTableBody.replaceChildren();
      const tr = document.createElement("tr");
      const td = el("td", "table-empty", `Analytics failed to load (HTTP ${res.status}).`);
      td.colSpan = 10;
      tr.appendChild(td);
      els.videosTableBody.appendChild(tr);
      return;
    }
    const data = await res.json();
    currentUser = data.current_user;
    isAdmin = Boolean(data.is_admin);

    els.userPill.textContent = `${currentUser.email} (${currentUser.role})`;
    if (data.queue) {
      const q = data.queue;
      els.queueDashBadge.textContent = `Queue: ${q.active_workers}/${q.max_concurrent_jobs} active · ${q.queued_jobs}/${q.max_queue_size} waiting`;
      els.queueDashBadge.className = q.queue_full ? "status-pill status-err" : "status-pill status-neutral";
    }
    if (data.s3 && data.s3.enabled) {
      els.s3Badge.textContent = "Cloud Storage";
      els.s3Badge.className = "status-pill status-ok";
      els.s3Badge.hidden = false;
    } else {
      els.s3Badge.hidden = true;
    }
    if (data.postgres && data.postgres.connected) {
      els.pgBadge.textContent = "PostgreSQL Synced";
      els.pgBadge.className = "status-pill status-ok";
    } else if (data.postgres && data.postgres.configured) {
      els.pgBadge.textContent = "SQLite (PG offline)";
      els.pgBadge.className = "status-pill status-err";
    } else {
      els.pgBadge.textContent = "SQLite";
      els.pgBadge.className = "status-pill status-neutral";
    }
    els.scopeSubtitle.textContent = isAdmin
      ? "Admin view: all users, per-video AI credits spent, and cost analytics."
      : "Your personal processed videos, AI credits spent, and time saved.";

    const s = data.summary || {};
    els.kpiVideos.textContent = String(s.total_videos || 0);
    const projPart = s.editor_projects > 0 ? ` · ${s.editor_projects} editor proj.` : "";
    els.kpiVideosSub.textContent = `${s.local_videos || 0} local · ${s.ai_videos || 0} AI${projPart}`;
    els.kpiTokens.textContent = Number(s.total_tokens || 0).toLocaleString();
    els.kpiCost.textContent = fmtCost(s.total_cost_usd || 0);
    els.kpiSaved.textContent = fmtDur(s.total_silence_saved_sec || 0);
    els.kpiSavedSub.textContent = `${s.total_retakes_removed || 0} retakes removed`;

    renderDailyChart(data.daily || []);
    renderUserChart(data.by_user || []);
    renderVideosTable(data.videos || []);

    els.filterUser.hidden = !isAdmin;
    els.adminUsersCard.hidden = !isAdmin;
    if (isAdmin && Array.isArray(data.users)) {
      renderAdminUsers(data.users);
    }
  }

  els.filterUser.addEventListener("change", loadAnalytics);
  els.filterProvider.addEventListener("change", loadAnalytics);
  els.filterStatus.addEventListener("change", loadAnalytics);
  els.refreshDashBtn.addEventListener("click", loadAnalytics);

  els.logoutBtn.addEventListener("click", async () => {
    await fetch("/api/auth/logout", { method: "POST" });
    window.location.href = "/login";
  });

  els.createUserForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    els.adminUserMsg.hidden = true;
    const fd = new FormData(els.createUserForm);
    const res = await fetch("/api/admin/users", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) {
      els.adminUserMsg.textContent = data.detail || "Could not create user.";
      els.adminUserMsg.hidden = false;
      return;
    }
    els.createUserForm.reset();
    loadAnalytics();
  });

  loadAnalytics();
})();
