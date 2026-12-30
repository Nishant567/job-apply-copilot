"use strict";

const state = {
  profile: {},
  usage: null,
  worker: null,
  scheduler: null,
  emailBatch: null,
  jobs: [],
  emails: [],
  linkedin: [],
  missingQuestions: [],
  sessionAlerts: [],
  logs: [],
  loginStatuses: [],
  gmailCliAvailable: false,
  jobFilter: "all",
  jobSearch: "",
  jobPage: 1,
  jobsPageSize: 20,
  emailFilter: "all",
  showAllQuotas: false,
  snapshot360: null,
  audit360: null,
};

let toastTimer = null;
let accessPin = sessionStorage.getItem("copilot-pin") || "";

function authHeaders(extra = {}) {
  const headers = { ...extra };
  if (accessPin) {
    headers["X-Copilot-Pin"] = accessPin;
  }
  return headers;
}

function showToast(msg) {
  const el = document.getElementById("toast-region");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 3600);
}

async function apiGet(url) {
  const res = await fetch(url, { headers: authHeaders() });
  if (res.status === 401) {
    await promptForPin();
    return apiGet(url);
  }
  return res.json();
}

async function apiPost(url, payload = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (res.status === 401 && url !== "/api/verify-pin") {
    await promptForPin();
    return apiPost(url, payload);
  }
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || "Request failed");
  }
  return data;
}

function promptForPin() {
  return new Promise((resolve) => {
    const dlg = document.getElementById("dlg-pin-lock");
    const err = document.getElementById("pin-error");
    const inp = document.getElementById("inp-access-pin");
    err.style.display = "none";
    inp.value = "";
    if (!dlg.open) dlg.showModal();

    const form = document.getElementById("form-pin-lock");
    const handler = async (e) => {
      e.preventDefault();
      const candidate = inp.value.trim();
      const res = await fetch("/api/verify-pin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin: candidate }),
      });
      if (res.ok) {
        accessPin = candidate;
        sessionStorage.setItem("copilot-pin", accessPin);
        form.removeEventListener("submit", handler);
        dlg.close();
        resolve();
      } else {
        err.style.display = "block";
        inp.focus();
      }
    };
    form.addEventListener("submit", handler);
  });
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

function statusBadge(status) {
  const s = (status || "discovered").toLowerCase();
  let cls = "badge";
  if (["applied", "sent", "success"].includes(s)) cls += " badge-success";
  else if (["needs_human", "pending_review", "drafted"].includes(s)) cls += " badge-warn";
  else if (["failed", "error"].includes(s)) cls += " badge-danger";
  else if (["approved", "queued"].includes(s)) cls += " badge-accent";
  return `<span class="${cls}">${escapeHtml(s.replaceAll("_", " "))}</span>`;
}

function renderUsage() {
  const u = state.usage;
  if (!u) return;
  const setBar = (usedId, limitId, barId, pctId, item) => {
    document.getElementById(usedId).textContent = item.used;
    document.getElementById(limitId).textContent = `${Math.max(0, item.limit - 1)} target · ${item.limit} max`;
    const pct = item.limit > 0 ? Math.min(100, Math.round((item.used / item.limit) * 100)) : 0;
    document.getElementById(barId).style.inlineSize = `${pct}%`;
    const pctEl = document.getElementById(pctId);
    if (pctEl) pctEl.textContent = `${pct}%`;
  };
  setBar("stat-gmail-used", "stat-gmail-limit", "bar-gmail", "pct-gmail", u.gmail);
  setBar("stat-naukri-used", "stat-naukri-limit", "bar-naukri", "pct-naukri", u.naukri);
  setBar("stat-linkedin-used", "stat-linkedin-limit", "bar-linkedin", "pct-linkedin", u.linkedin);

  const total = (u.totals?.jobs_applied || 0) + (u.totals?.emails_sent || 0) + (u.totals?.linkedin_sent || 0);
  document.getElementById("stat-total-all").textContent = String(total);
  const resumeName = state.profile?.resume_name;
  document.getElementById("stat-resume-badge").textContent = resumeName
    ? `Resume: ${resumeName}`
    : "Resume: Not uploaded yet";
  const resumeWarn = document.getElementById("gmail-resume-warning");
  if (resumeWarn) {
    resumeWarn.hidden = Boolean(resumeName);
  }

  const pillsEl = document.getElementById("portal-usage-pills");
  if (pillsEl && u.portals) {
    const entries = Object.entries(u.portals);
    const active = entries.filter(([, v]) => v.used > 0);
    const shown = state.showAllQuotas ? entries : (active.length ? active : entries.slice(0, 5));
    pillsEl.innerHTML = shown
      .map(([k, v]) => {
        const cls = v.used > 0 ? "badge badge-success" : "badge";
        return `<span class="${cls}">${escapeHtml(k)}: ${v.used}/${Math.max(0, v.limit - 1)} target (${v.limit} max)</span>`;
      })
      .join("");
  }

  const readiness = document.getElementById("autopilot-readiness-text");
  if (readiness) {
    const verifiedCnt = (state.loginStatuses || []).filter((x) => x.verified === true).length;
    const totalCnt = (state.loginStatuses || []).length || 25;
    readiness.textContent = `Verified Portals: ${verifiedCnt} / ${totalCnt} • Discovery Pool: ${u.totals?.jobs_discovered || 0} jobs`;
  }

  const schedBadge = document.getElementById("autopilot-schedule-badge");
  if (schedBadge && state.scheduler) {
    const lastRun = state.scheduler.last_result || {};
    if (state.scheduler.autopilot_running) {
      schedBadge.textContent = "Autopilot Running Now...";
    } else if (lastRun.status === "failed") {
      schedBadge.textContent = "Last daily run failed — check Activity";
    } else if (lastRun.status === "partial") {
      schedBadge.textContent = `Last run partial — sent ${lastRun.sent_count || 0}; check Activity`;
    } else if (lastRun.status === "no_eligible_emails") {
      schedBadge.textContent = `Last run found no eligible emails (${lastRun.high_matches || 0} job match(es))`;
    } else if (lastRun.status === "success") {
      schedBadge.textContent = `Last run sent ${lastRun.sent_count || 0} email(s)`;
    } else {
      schedBadge.textContent = state.scheduler.enabled
        ? `${state.scheduler.target_time_ist || "10:00 AM IST"} Daily`
        : "Daily scheduler disabled";
    }
  }

  const qaBadge = document.getElementById("autopilot-qa-badge");
  if (qaBadge) {
    const mqCnt = getActionableMissingQuestions().length;
    qaBadge.textContent = `${mqCnt} Question${mqCnt === 1 ? "" : "s"} Waiting`;
    qaBadge.hidden = mqCnt === 0;
  }

  const funnelEl = document.getElementById("funnel-metrics-strip");
  if (funnelEl && u.funnel) {
    const f = u.funnel;
    funnelEl.innerHTML = [
      `<span class="funnel-pill">Applied Today: <strong>${f.jobs_applied_today ?? 0}</strong></span>`,
      `<span class="funnel-pill">Ready Queue: <strong>${f.jobs_ready ?? 0}</strong></span>`,
      `<span class="funnel-pill">Emails Queued: <strong>${f.emails_queued ?? 0}</strong></span>`,
      `<span class="funnel-pill">Needs Answer: <strong>${f.jobs_needs_human ?? 0}</strong></span>`,
      `<span class="funnel-pill">Expired Archived: <strong>${f.jobs_expired ?? 0}</strong></span>`,
    ].join("");
  }

  const alertBanner = document.getElementById("session-alert-banner");
  const alertText = document.getElementById("session-alert-text");
  if (alertBanner && alertText) {
    const expiredAutoApply = (state.loginStatuses || []).filter(
      (x) => x.mode === "direct_apply" && x.verified === false
    );
    const latestAlert = (state.sessionAlerts || [])[0];
    if (latestAlert && expiredAutoApply.length) {
      alertText.textContent = `${latestAlert.action}: ${expiredAutoApply.slice(0, 5).map((x) => x.label).join(", ")} need 1-time sign-in in noVNC.`;
      alertBanner.hidden = false;
    } else {
      alertBanner.hidden = true;
    }
  }
}

function renderWorkerAndBatch() {
  const w = state.worker || { state: "idle", message: "Ready" };
  const dot = document.getElementById("worker-dot");
  dot.dataset.state = w.state || "idle";
  document.getElementById("worker-status-text").textContent = w.message || "Ready";

  const prog = w.progress || { done: 0, total: 0 };
  document.getElementById("worker-progress-text").textContent =
    prog.total > 0 ? `(${prog.done}/${prog.total})` : "";

  document.getElementById("btn-stop-inline").hidden = w.state !== "running";

  const alertBox = document.getElementById("human-alert");
  if (w.state === "waiting_human" && w.human_prompt) {
    document.getElementById("alert-message").textContent = w.human_prompt;
    alertBox.hidden = false;
  } else {
    alertBox.hidden = true;
  }

  const eb = state.emailBatch || {};
  const ebBanner = document.getElementById("gmail-batch-banner");
  const stopBtn = document.getElementById("btn-stop-gmail-daily");
  if (eb.running) {
    ebBanner.textContent = `${eb.message} (${eb.done}/${eb.total})`;
    ebBanner.hidden = false;
    stopBtn.hidden = false;
  } else {
    ebBanner.hidden = true;
    stopBtn.hidden = true;
  }
}

function renderEmails() {
  const tbody = document.getElementById("tbody-emails");
  const filtered = (state.emails || []).filter((e) => {
    if (state.emailFilter === "all") return true;
    return (e.status || "").toLowerCase() === state.emailFilter;
  });
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No emails match this filter yet. Click "+ Add HR / Recruiter Emails" or run Full Autopilot.</td></tr>`;
    return;
  }
  tbody.innerHTML = filtered
    .map((e) => {
      const canSend = !["sent", "skipped"].includes(e.status);
      const phoneBadge = e.hr_phone ? `<div class="muted">Mob: ${escapeHtml(e.hr_phone)}</div>` : "";
      return `<tr>
        <td><strong>${escapeHtml(e.company || "Company")}</strong><br><span class="muted">${escapeHtml(e.role_title || "")}</span></td>
        <td>${escapeHtml(e.recipient_email)}${phoneBadge}</td>
        <td>${escapeHtml(e.subject)}</td>
        <td>${statusBadge(e.status)}${e.error_msg ? `<div class="muted">${escapeHtml(e.error_msg)}</div>` : ""}</td>
        <td>
          <div class="cell-actions">
            <button type="button" class="btn btn-small btn-secondary" data-action="edit-email" data-id="${e.id}">Edit</button>
            ${canSend ? `<button type="button" class="btn btn-small btn-primary" data-action="send-email" data-id="${e.id}">Send</button>` : ""}
            <button type="button" class="btn btn-small btn-ghost" data-action="delete-email" data-id="${e.id}">Remove</button>
          </div>
        </td>
      </tr>`;
    })
    .join("");
}

function renderSkillsChips(rawSkills) {
  const items = String(rawSkills || "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  if (!items.length) return `<span class="muted">—</span>`;
  const shown = items.slice(0, 4).map((s) => `<span class="skill-chip">${escapeHtml(s)}</span>`).join("");
  const extra = items.length > 4 ? `<span class="skill-chip muted">+${items.length - 4}</span>` : "";
  return `<div class="skill-chips-row">${shown}${extra}</div>`;
}

function getActionableMissingQuestions() {
  return (state.missingQuestions || []).filter(
    (q) => !String(q.question_text || "").toLowerCase().includes("thank you for your responses")
  );
}

function renderMissingQuestions() {
  const box = document.getElementById("qa-trainer-card");
  const list = document.getElementById("qa-trainer-list");
  if (!box || !list) return;
  const qs = getActionableMissingQuestions();
  if (!qs.length) {
    box.hidden = true;
    list.innerHTML = "";
    return;
  }
  box.hidden = false;
  list.innerHTML = qs
    .map((q) => `<div class="qa-row">
      <div class="qa-question-meta">
        <strong>${escapeHtml(q.company || q.source || "Portal")} • ${escapeHtml(q.job_title || "")}</strong>
        <div class="hint">${escapeHtml(q.question_text)}</div>
      </div>
      <div class="qa-answer-form">
        <input type="text" id="qa-ans-${q.id}" placeholder="Type 1-time answer (e.g. Yes, 3, Noida)...">
        <button type="button" class="btn btn-small btn-primary" data-action="save-qa" data-id="${q.id}">Save Forever</button>
      </div>
    </div>`)
    .join("");
}

function renderJobs() {
  const tbody = document.getElementById("tbody-jobs");
  const minScore = Number(state.profile?.min_naukri_match_score ?? 60);
  const portalChoice = document.getElementById("portal-select")?.value || "all";
  const q = (state.jobSearch || "").trim().toLowerCase();
  const filtered = (state.jobs || []).filter((j) => {
    if (portalChoice !== "all" && j.source !== portalChoice && !(portalChoice === "naukri" && j.source === "company")) {
      return false;
    }
    if (q) {
      const hay = `${j.title || ""} ${j.company || ""} ${j.location || ""} ${j.matched_skills || ""} ${j.skills_found || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    if (state.jobFilter === "high") return Number(j.match_score || 0) >= minScore;
    if (state.jobFilter === "needs_human") return j.status === "needs_human";
    if (state.jobFilter === "applied") return j.status === "applied";
    if (state.jobFilter === "expired") return j.status === "expired";
    return j.status !== "expired";
  });

  const totalPages = Math.max(1, Math.ceil(filtered.length / state.jobsPageSize));
  if (state.jobPage > totalPages) state.jobPage = totalPages;
  if (state.jobPage < 1) state.jobPage = 1;
  const start = (state.jobPage - 1) * state.jobsPageSize;
  const pageItems = filtered.slice(start, start + state.jobsPageSize);

  const pageInfo = document.getElementById("jobs-page-info");
  if (pageInfo) {
    pageInfo.textContent = filtered.length
      ? `Showing ${start + 1}–${start + pageItems.length} of ${filtered.length} jobs (Page ${state.jobPage}/${totalPages})`
      : "Showing 0 jobs";
  }
  const prevBtn = document.getElementById("btn-jobs-prev");
  const nextBtn = document.getElementById("btn-jobs-next");
  if (prevBtn) prevBtn.disabled = state.jobPage <= 1;
  if (nextBtn) nextBtn.disabled = state.jobPage >= totalPages;

  if (!pageItems.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted">No matching jobs in this view yet. Run Full Autopilot or Search Selected Portal.</td></tr>`;
    return;
  }
  tbody.innerHTML = pageItems
    .map((j) => {
      const isHigh = Number(j.match_score || 0) >= minScore;
      const matchBadge = isHigh
        ? `<span class="badge badge-success">${j.match_score}% Match</span>`
        : `<span class="badge badge-warn">${j.match_score}% Low</span>`;
      const hrText = j.hr_email
        ? `HR: ${escapeHtml(j.hr_email)}${j.hr_phone ? `<br><span class="muted">${escapeHtml(j.hr_phone)}</span>` : ""}`
        : (j.hr_phone ? `Mob: ${escapeHtml(j.hr_phone)}` : `<span class="badge">${escapeHtml(j.source || "naukri")}</span>`);
      const linkHtml = j.job_url
        ? `<a href="${escapeHtml(j.job_url)}" target="_blank" rel="noopener noreferrer">Open link</a>`
        : "";
      return `<tr>
        <td><strong>${escapeHtml(j.title)}</strong><br><span class="muted">${escapeHtml(j.company)} ${j.location ? "• " + escapeHtml(j.location) : ""}</span><br>${linkHtml}</td>
        <td>${matchBadge}</td>
        <td>${renderSkillsChips(j.matched_skills || j.skills_found)}</td>
        <td>${hrText}</td>
        <td>${statusBadge(j.status)}${j.notes ? `<div class="muted">${escapeHtml(j.notes)}</div>` : ""}</td>
        <td>
          <div class="cell-actions">
            ${j.status !== "applied" && j.status !== "expired" ? `<button type="button" class="btn btn-small btn-primary" data-action="apply-job" data-id="${j.id}">Apply Now</button>` : ""}
            <button type="button" class="btn btn-small btn-ghost" data-action="skip-job" data-id="${j.id}">Skip</button>
          </div>
        </td>
      </tr>`;
    })
    .join("");
}

function renderLinkedIn() {
  const tbody = document.getElementById("tbody-linkedin");
  if (!state.linkedin.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted">No LinkedIn contacts queued yet. Click "Find Connections & Followers" or "Run Today's Full Autopilot".</td></tr>`;
    return;
  }
  tbody.innerHTML = state.linkedin
    .map((c) => {
      const canSend = c.status !== "sent" && c.status !== "skipped";
      const relLabel = (c.relationship || "connection").replaceAll("_", " ");
      const relBadge = ["connection", "follower"].includes(c.relationship)
        ? `<span class="badge badge-success">${escapeHtml(relLabel)}</span>`
        : `<span class="badge">${escapeHtml(relLabel)}</span>`;
      return `<tr>
        <td><strong>${escapeHtml(c.person_name)}</strong><br><span class="muted">${escapeHtml(c.headline)}</span><br><a href="${escapeHtml(c.profile_url)}" target="_blank" rel="noopener noreferrer">Profile</a></td>
        <td>${escapeHtml(c.company || "—")}</td>
        <td>${relBadge}<br><span class="badge">${escapeHtml(c.role_category)}</span></td>
        <td><div class="snippet-box">${escapeHtml(c.connection_note || c.message_text)}</div></td>
        <td>${statusBadge(c.status)}</td>
        <td>
          <div class="cell-actions">
            <button type="button" class="btn btn-small btn-secondary" data-action="edit-linkedin" data-id="${c.id}">Edit Message</button>
            ${canSend ? `<button type="button" class="btn btn-small btn-primary" data-action="send-linkedin" data-id="${c.id}">Send</button>` : ""}
          </div>
        </td>
      </tr>`;
    })
    .join("");
}

function renderLogs() {
  const tbody = document.getElementById("tbody-logs");
  if (!state.logs.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No activity recorded yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = state.logs
    .map((l) => `<tr>
      <td>${escapeHtml(l.created_at)}</td>
      <td><span class="badge">${escapeHtml(l.channel)}</span></td>
      <td>${escapeHtml(l.action)}</td>
      <td>${statusBadge(l.status)}</td>
      <td>${escapeHtml(l.details)}</td>
    </tr>`)
    .join("");
}

function fillProfileForm() {
  const p = state.profile || {};
  const setVal = (id, val) => {
    const el = document.getElementById(id);
    if (el && document.activeElement !== el) {
      el.value = val ?? "";
    }
  };
  setVal("pf-full-name", p.full_name);
  setVal("pf-email", p.email);
  setVal("pf-phone", p.phone);
  setVal("pf-linkedin", p.linkedin_url);
  setVal("pf-github", p.github_url);
  setVal("pf-role", p.target_role);
  setVal("pf-stack", p.tech_stack);
  setVal("pf-exp", p.experience_years);
  setVal("pf-notice", p.notice_period);
  setVal("pf-current-ctc", p.current_ctc);
  setVal("pf-expected-ctc", p.expected_ctc);
  setVal("pf-locations", p.preferred_locations);
  setVal("pf-companies", p.target_companies);
  setVal("pf-summary", p.resume_summary);
  setVal("pf-gmail-mode", p.gmail_mode || "auto");
  setVal("pf-app-pass", p.gmail_app_password);
  setVal("pf-gemini-key", p.gemini_api_key);
  setVal("pf-lim-gmail", p.daily_gmail_limit ?? 10);
  setVal("pf-lim-naukri", p.daily_naukri_limit ?? 10);
  setVal("pf-lim-linkedin", p.daily_linkedin_limit ?? 7);
  setVal("pf-min-match", p.min_naukri_match_score ?? 60);
  setVal("pf-li-audience", p.linkedin_audience || "connections_and_followers");
  setVal("linkedin-audience", p.linkedin_audience || "connections_and_followers");
  syncSlidersUI();

  const resumeLbl = document.getElementById("resume-current-label");
  resumeLbl.textContent = p.resume_name
    ? `Current resume: ${p.resume_name}`
    : "No resume uploaded yet";
}

async function refreshAll() {
  const data = await apiGet("/api/bootstrap");
  state.profile = data.profile || {};
  state.usage = data.usage;
  state.worker = data.worker;
  state.scheduler = data.scheduler || null;
  state.emailBatch = data.email_batch;
  state.jobs = data.jobs || [];
  state.emails = data.emails || [];
  state.linkedin = data.linkedin_contacts || [];
  state.missingQuestions = data.missing_questions || [];
  state.sessionAlerts = data.session_alerts || [];
  state.logs = data.logs || [];
  state.loginStatuses = data.login_statuses || [];
  state.gmailCliAvailable = Boolean(data.gmail_cli_available);
  state.snapshot360 = data.snapshot_360 || null;

  const vncBtn = document.getElementById("btn-cloud-vnc");
  if (vncBtn) {
    vncBtn.hidden = !Boolean(data.is_cloud_container);
  }

  renderUsage();
  renderWorkerAndBatch();
  renderMissingQuestions();
  renderEmails();
  renderJobs();
  renderLinkedIn();
  renderLogs();
  renderLoginHub();
  render360Plan();
  fillProfileForm();
}

function renderLoginHub() {
  const grid = document.getElementById("login-hub-grid");
  const summary = document.getElementById("login-hub-summary");
  if (!grid) return;
  const list = state.loginStatuses || [];
  const savedCount = list.filter((x) => x.logged_in).length;
  const verifiedCount = list.filter((x) => x.verified === true).length;
  if (summary) {
    summary.textContent = verifiedCount > 0
      ? `${verifiedCount} Verified / ${savedCount} Active of ${list.length || 25}`
      : `${savedCount} / ${list.length || 25} Active`;
  }
  if (!list.length) {
    grid.innerHTML = `<span class="muted">Loading login statuses...</span>`;
    return;
  }
  grid.innerHTML = list
    .map((item) => {
      let badge = `<span class="badge badge-warn">Login Needed</span>`;
      if (item.verified === true) {
        badge = `<span class="badge badge-success">Verified Live</span>`;
      } else if (item.logged_in) {
        badge = `<span class="badge badge-accent">Session Saved</span>`;
      }
      const modeMap = {
        direct_apply: "Auto-Apply",
        discovery_only: "Discovery Only",
        captcha_gated: "Manual Check",
      };
      const modeLabel = modeMap[item.mode] || "Auto-Apply";
      const btnLabel = item.logged_in ? "Re-Login" : "Log In";
      const reasonAttr = item.verify_reason ? ` title="${escapeHtml(item.verify_reason)}"` : "";
      return `<div class="login-tile"${reasonAttr}>
        <div class="login-tile-meta">
          <span class="login-tile-title">${escapeHtml(item.label)}</span>
          <div class="btn-row">${badge}<span class="mode-badge">${escapeHtml(modeLabel)}</span></div>
        </div>
        <button type="button" class="btn btn-small ${item.logged_in ? "btn-secondary" : "btn-primary"}" data-login-portal="${escapeHtml(item.key)}">${btnLabel}</button>
      </div>`;
    })
    .join("");
}

function geoTierBadge(location) {
  const loc = (location || "").toLowerCase();
  if (/noida|greater noida|sector 62|sector 63|sector 135|sector 142|sector 144|nsez/.test(loc)) {
    return `<span class="badge badge-success">Priority 1: Noida/GN</span>`;
  }
  if (/gurgaon|gurugram|delhi|ncr|faridabad|ghaziabad/.test(loc)) {
    return `<span class="badge badge-accent">Priority 2: NCR</span>`;
  }
  if (/india|bengaluru|bangalore|hyderabad|pune|chennai|mumbai/.test(loc)) {
    return `<span class="badge">Priority 3: India</span>`;
  }
  return `<span class="badge">Remote / Other</span>`;
}

function render360Plan() {
  const snap = state.snapshot360;
  if (!snap) return;
  const m = snap.metrics || {};

  const strip = document.getElementById("metrics-360-strip");
  if (strip) {
    const aiActive = Boolean((state.profile?.gemini_api_key || "").trim());
    strip.innerHTML = [
      `<span class="funnel-pill">AI Brain: <strong>${aiActive ? "Gemini Active" : "Rules Only"}</strong></span>`,
      `<span class="funnel-pill">Portal Applied Today: <strong>${m.portal_applied_today ?? 0} / ${m.portal_target_today ?? 9}</strong></span>`,
      `<span class="funnel-pill">Unsubmitted / Needs Review: <strong>${m.needs_human_unsubmitted ?? 0}</strong></span>`,
      `<span class="funnel-pill">Verified Sent Emails: <strong>${m.emails_sent_total ?? 0}</strong> (${m.emails_with_resume_total ?? 0} w/ Resume)</span>`,
      `<span class="funnel-pill">Daily 5 Calls: <strong>${m.followups_done_today ?? 0} / ${m.followups_target_daily ?? 5}</strong></span>`,
      `<span class="funnel-pill">IT Park Referrals Today: <strong>${m.referrals_sent_today ?? 0}</strong></span>`,
      `<span class="funnel-pill">Interview Prep Today: <strong>${m.prep_minutes_today ?? 0} / ${m.prep_target_min ?? 60}–${m.prep_target_max ?? 90} min</strong></span>`,
    ].join("");
  }

  const auditBanner = document.getElementById("audit-360-banner");
  if (auditBanner) {
    if (state.audit360) {
      const a = state.audit360;
      const repliesHtml = (a.urgent_replies || []).length
        ? `<br><strong>Urgent Replies (Answer Same Day):</strong> ${a.urgent_replies
            .map((r) => `${escapeHtml(r.from)} — ${escapeHtml(r.subject)}`)
            .join(" | ")}`
        : "<br>No new unread HR replies in the last 48h.";
      auditBanner.innerHTML =
        `<strong>Live Sent &amp; Delivery Audit (${escapeHtml(a.checked_at)}):</strong> ` +
        `Gmail Sent (7d): <strong>${a.gmail_sent_7d_count}</strong> · DB Resume-Verified Sent: <strong>${a.db_sent_with_resume}</strong> · ` +
        `Bounces Detected: <strong>${a.bounced_detected}</strong>${repliesHtml}`;
      auditBanner.hidden = false;
    } else {
      auditBanner.hidden = true;
    }
  }

  const scriptEl = document.getElementById("txt-call-script-360");
  if (scriptEl && snap.call_script) {
    scriptEl.textContent = snap.call_script;
  }

  const fuBody = document.getElementById("tbody-followups-360");
  if (fuBody) {
    const items = snap.followups || [];
    fuBody.innerHTML = items.length
      ? items
          .map(
            (f) => `<tr data-fu-row="${f.id}">
              <td><strong>${escapeHtml(f.company)}</strong><br><span class="hint">${escapeHtml(f.phone || "Call on office #")} · ${escapeHtml(f.email)}</span></td>
              <td>
                <div class="two-col">
                  <input type="text" class="fu-emp" placeholder="Employer name" value="${escapeHtml(f.employer_name)}">
                  <input type="text" class="fu-loc" placeholder="Exact location" value="${escapeHtml(f.exact_location)}">
                  <input type="text" class="fu-sal" placeholder="Salary offered" value="${escapeHtml(f.salary_offered)}">
                  <input type="text" class="fu-mode" placeholder="Mode & Interview date" value="${escapeHtml(f.work_mode)}">
                </div>
              </td>
              <td>
                <select class="fu-fee">
                  <option value="-1" ${Number(f.fee_free_confirmed) === -1 ? "selected" : ""}>Fee Unknown</option>
                  <option value="1" ${Number(f.fee_free_confirmed) === 1 ? "selected" : ""}>Zero Fee Confirmed</option>
                  <option value="0" ${Number(f.fee_free_confirmed) === 0 ? "selected" : ""}>Asked Fee (Avoid)</option>
                </select>
                <select class="fu-status mt-gap-sm">
                  <option value="pending" ${f.call_status === "pending" ? "selected" : ""}>Pending Call</option>
                  <option value="called" ${f.call_status === "called" ? "selected" : ""}>Called / Follow-Up</option>
                  <option value="active_mandate" ${f.call_status === "active_mandate" ? "selected" : ""}>Active .NET Mandate</option>
                  <option value="interview_scheduled" ${f.call_status === "interview_scheduled" ? "selected" : ""}>Interview Scheduled</option>
                  <option value="avoid_fee" ${f.call_status === "avoid_fee" ? "selected" : ""}>Avoid (Fee Issue)</option>
                  <option value="closed" ${f.call_status === "closed" ? "selected" : ""}>No Active Role</option>
                </select>
              </td>
              <td>
                <input type="text" class="fu-notes" placeholder="Outcome notes" value="${escapeHtml(f.notes)}">
                <button type="button" class="btn btn-small btn-primary mt-gap-sm" data-action="save-followup-360" data-id="${f.id}">Save Call</button>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="4" class="muted">Click "Load Daily 5 Calls" above to queue follow-ups from contacted agencies.</td></tr>`;
  }

  const trBody = document.getElementById("tbody-tracker-360");
  if (trBody) {
    const jobs = snap.tracker_jobs || [];
    trBody.innerHTML = jobs.length
      ? jobs
          .map(
            (j) => `<tr>
              <td><strong>${escapeHtml(j.title)}</strong><br><span class="hint">${escapeHtml(j.company || "Company")} · ${j.match_score || 0}% match</span></td>
              <td>${escapeHtml(j.location || "India / Remote")}<br>${geoTierBadge(j.location)}</td>
              <td>${escapeHtml(j.hr_email || j.apply_type || j.source)}</td>
              <td>${escapeHtml((j.applied_at || j.created_at || "").slice(0, 10))}<br>${
              j.job_url ? `<a href="${escapeHtml(j.job_url)}" target="_blank" rel="noopener">Open link</a>` : ""
            }</td>
              <td>${statusBadge(j.status)}<br><span class="hint">${escapeHtml((j.notes || "").slice(0, 60))}</span></td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="5" class="muted">No tracked jobs yet.</td></tr>`;
  }

  const refBody = document.getElementById("tbody-referrals-360");
  if (refBody) {
    const refs = snap.referrals || [];
    refBody.innerHTML = refs.length
      ? refs
          .map(
            (r) => `<tr>
              <td><strong>${escapeHtml(r.sector)}</strong><br>${escapeHtml(r.company)}<br><span class="hint">${escapeHtml(r.contact_name)}</span></td>
              <td><textarea class="ref-note" rows="3" data-ref-note="${r.id}">${escapeHtml(r.custom_note)}</textarea></td>
              <td>${statusBadge(r.status)}</td>
              <td class="btn-row">
                <button type="button" class="btn btn-small btn-secondary" data-action="copy-referral-360" data-id="${r.id}">Copy Note</button>
                <button type="button" class="btn btn-small btn-primary" data-action="mark-referral-sent-360" data-id="${r.id}">Mark Sent</button>
              </td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="4" class="muted">Add a Noida IT Park company above or click "Refresh IT Park Targets".</td></tr>`;
  }

  const prepGrid = document.getElementById("prep-modules-grid");
  if (prepGrid) {
    const mods = snap.prep_modules || [];
    prepGrid.innerHTML = mods
      .map(
        (mod) => `<div class="login-tile" data-prep-card="${escapeHtml(mod.key)}">
          <div class="login-tile-meta">
            <span class="login-tile-title">${escapeHtml(mod.title)} (${mod.target_minutes} min)</span>
            <span class="hint">${escapeHtml(mod.focus)}</span>
            <span class="hint"><strong>Ask yourself:</strong> ${escapeHtml((mod.sample_prompts || [])[0] || "")}</span>
            <div class="two-col mt-gap-sm">
              <input type="number" min="0" max="120" class="prep-mins" value="${mod.minutes_done || mod.target_minutes}" aria-label="Minutes practiced">
              <label style="display:flex;align-items:center;gap:0.4rem;"><input type="checkbox" class="prep-done" ${mod.completed ? "checked" : ""}> Completed</label>
            </div>
            <input type="text" class="prep-notes mt-gap-sm" placeholder="Key takeaway / weak point to revise..." value="${escapeHtml(mod.notes)}">
            <button type="button" class="btn btn-small btn-primary mt-gap-sm" data-action="save-prep-360" data-module="${escapeHtml(mod.key)}">Save Practice</button>
          </div>
        </div>`
      )
      .join("");
  }
}

function setupTabs() {
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));

  function selectTab(tab) {
    for (const t of tabs) {
      const selected = t === tab;
      t.setAttribute("aria-selected", selected ? "true" : "false");
      t.tabIndex = selected ? 0 : -1;
    }
    for (const p of panels) {
      p.hidden = p.id !== tab.dataset.panel;
    }
    tab.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  for (const tab of tabs) {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (e) => {
      const idx = tabs.indexOf(tab);
      if (e.key === "ArrowRight") {
        e.preventDefault();
        const next = tabs[(idx + 1) % tabs.length];
        next.focus();
        selectTab(next);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        const prev = tabs[(idx - 1 + tabs.length) % tabs.length];
        prev.focus();
        selectTab(prev);
      }
    });
  }
}

function setupProfileValidation() {
  const form = document.getElementById("form-profile");
  const syncAria = (el) => {
    if (!el.matches?.("input, select, textarea")) return;
    const invalid = !el.validity.valid && el.dataset.touched === "true";
    el.setAttribute("aria-invalid", invalid ? "true" : "false");
    el.classList.toggle("user-invalid-fallback", invalid);
  };

  form.addEventListener(
    "blur",
    (e) => {
      if (e.target.matches?.("input, select, textarea")) {
        e.target.dataset.touched = "true";
        syncAria(e.target);
      }
    },
    true
  );

  form.addEventListener("input", (e) => {
    if (e.target.matches?.("input, select, textarea")) {
      syncAria(e.target);
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const controls = Array.from(form.querySelectorAll("input, select, textarea"));
    let firstInvalid = null;
    for (const ctrl of controls) {
      ctrl.dataset.touched = "true";
      syncAria(ctrl);
      if (!ctrl.validity.valid && !firstInvalid) {
        firstInvalid = ctrl;
      }
    }
    if (firstInvalid) {
      firstInvalid.focus();
      showToast("Please fix the highlighted profile fields first.");
      return;
    }

    const fd = new FormData(form);
    const payload = Object.fromEntries(fd.entries());
    try {
      await apiPost("/api/profile", payload);
      showToast("Profile & daily limits saved!");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("pf-resume-file").addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        await apiPost("/api/resume", {
          filename: file.name,
          content_base64: reader.result,
        });
        showToast(`Resume uploaded: ${file.name}`);
        await refreshAll();
      } catch (err) {
        showToast(err.message);
      }
    };
    reader.readAsDataURL(file);
  });
}

function syncSlidersUI() {
  const configs = [
    ["pf-lim-gmail", "val-lim-gmail", " / day"],
    ["pf-lim-linkedin", "val-lim-linkedin", " / day"],
    ["pf-lim-naukri", "val-lim-naukri", " / day"],
    ["pf-min-match", "val-min-match", "%"],
  ];
  for (const [inputId, badgeId, suffix] of configs) {
    const el = document.getElementById(inputId);
    const badge = document.getElementById(badgeId);
    if (!el || !badge) continue;
    const min = Number(el.min || 0);
    const max = Number(el.max || 100);
    const val = Number(el.value || min);
    const pct = max > min ? ((val - min) / (max - min)) * 100 : 0;
    el.style.setProperty("--pct", `${pct}%`);
    badge.textContent = `${val}${suffix}`;
  }
}

function updateThemeButton(theme) {
  const icon = document.getElementById("theme-icon");
  const label = document.getElementById("theme-label");
  if (!icon || !label) return;
  if (theme === "dark") {
    icon.textContent = "☀️";
    label.textContent = "Light Mode";
  } else {
    icon.textContent = "🌙";
    label.textContent = "Dark Mode";
  }
}

function setupActions() {
  document.getElementById("btn-theme-toggle").addEventListener("click", () => {
    const root = document.documentElement;
    const current = root.dataset.theme;
    const next = current === "dark" ? "light" : "dark";
    root.dataset.theme = next;
    localStorage.setItem("copilot-theme", next);
    updateThemeButton(next);
  });

  document.querySelectorAll(".sleek-slider").forEach((sl) => {
    sl.addEventListener("input", syncSlidersUI);
  });

  document.querySelectorAll("[data-close-dialog]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.closeDialog).close();
    });
  });

  document.getElementById("btn-open-login").addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login");
      showToast("Opening Chrome for Naukri & LinkedIn sign-in...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-resume-human").addEventListener("click", async () => {
    await apiPost("/api/browser/resume");
    showToast("Resuming browser workflow...");
    await refreshAll();
  });

  const stopWorker = async () => {
    await apiPost("/api/browser/stop");
    showToast("Stopping browser task...");
    await refreshAll();
  };
  document.getElementById("btn-stop-worker").addEventListener("click", stopWorker);
  document.getElementById("btn-stop-inline").addEventListener("click", stopWorker);

  // Gmail controls
  document.getElementById("btn-add-hr-emails").addEventListener("click", () => {
    document.getElementById("dlg-hr-emails").showModal();
  });

  document.getElementById("form-hr-emails").addEventListener("submit", async (e) => {
    e.preventDefault();
    const bulk_text = document.getElementById("inp-hr-bulk").value;
    try {
      const res = await apiPost("/api/emails/queue", { bulk_text });
      document.getElementById("dlg-hr-emails").close();
      document.getElementById("inp-hr-bulk").value = "";
      showToast(`Prepared ${res.created_count} personalized email(s)!`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-run-gmail-daily").addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/emails/run-daily", {});
      showToast(`Started human-paced Gmail run with ${res.queued} approved email(s)`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-stop-gmail-daily").addEventListener("click", async () => {
    await apiPost("/api/emails/stop-daily");
    showToast("Stopping Gmail batch after current email...");
  });

  document.getElementById("btn-extract-url")?.addEventListener("click", async () => {
    const url = document.getElementById("inp-extract-url").value.trim();
    try {
      await apiPost("/api/extract/url", { url });
      showToast("Opening URL in Chrome to extract published HR emails & numbers...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-scan-linkedin-posts")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/linkedin/hiring-posts", {});
      showToast("Scanning public LinkedIn hiring posts for HR emails & numbers...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-harvest-contacts")?.addEventListener("click", async () => {
    const source = document.getElementById("harvest-source-select")?.value || "all";
    try {
      await apiPost("/api/harvest/contacts", { source });
      showToast(`Extracting posts & HR contacts (${source === "all" ? "NextHire, Hirist, Apna, Glassdoor, LinkedIn & Instagram" : source})...`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Multi-portal controls
  document.getElementById("btn-search-naukri").addEventListener("click", async () => {
    try {
      const platform = document.getElementById("portal-select").value || "all";
      await apiPost("/api/portals/search", { platform, max_jobs: 12 });
      showToast(`Searching ${platform === "all" ? "all 23 job portals" : platform}...`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-apply-naukri-daily").addEventListener("click", async () => {
    try {
      const platform = document.getElementById("portal-select").value || "all";
      const payload = platform === "all" ? {} : { platforms: [platform] };
      await apiPost("/api/portals/apply", payload);
      showToast("Applying to high-match jobs across selected portal(s)...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-cloud-vnc")?.addEventListener("click", async () => {
    if (state.worker?.state === "idle") {
      try {
        await apiPost("/api/browser/login", { platform: "missing" });
        showToast("Opening Chrome with your next 5 missing portals inside noVNC...");
        await refreshAll();
      } catch {
        // Ignore if another task started simultaneously
      }
    }
  });

  document.getElementById("autopilot-qa-badge")?.addEventListener("click", () => {
    document.getElementById("tab-naukri")?.click();
    document.getElementById("qa-trainer-card")?.scrollIntoView({ behavior: "smooth", block: "center" });
  });

  document.getElementById("btn-run-autopilot")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/autopilot/run", {});
      showToast("Started full daily autopilot (Portals + Naukri 9-10 + LinkedIn 6-7 + Gmail 10)...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-quick-verify")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/verify-logins", {});
      showToast("Checking real live logins across all 25 portals...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-quick-login-missing")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "missing" });
      showToast("Opened next 5 missing portals in Cloud Browser / noVNC!");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-toggle-all-quotas")?.addEventListener("click", () => {
    state.showAllQuotas = !state.showAllQuotas;
    const btn = document.getElementById("btn-toggle-all-quotas");
    if (btn) btn.textContent = state.showAllQuotas ? "Hide Empty Quotas" : "All 23 Portal Quotas";
    renderUsage();
  });

  document.getElementById("portal-select")?.addEventListener("change", () => {
    state.jobPage = 1;
    renderJobs();
  });

  document.getElementById("job-search-input")?.addEventListener("input", (e) => {
    state.jobSearch = e.target.value || "";
    state.jobPage = 1;
    renderJobs();
  });

  document.getElementById("btn-jobs-prev")?.addEventListener("click", () => {
    if (state.jobPage > 1) {
      state.jobPage -= 1;
      renderJobs();
    }
  });

  document.getElementById("btn-jobs-next")?.addEventListener("click", () => {
    state.jobPage += 1;
    renderJobs();
  });

  document.getElementById("btn-archive-stale")?.addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/jobs/archive-stale", { days: 21 });
      showToast(`Archived ${res.archived || 0} stale job(s).`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-fix-blocked-novnc")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "missing" });
      showToast("Opened blocked portals in noVNC — sign in then click Resume.");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-reverify-alerts")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/verify-logins", {});
      showToast("Re-verifying live logins across portals...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.querySelectorAll("[data-job-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.jobFilter = btn.dataset.jobFilter;
      state.jobPage = 1;
      document.querySelectorAll("[data-job-filter]").forEach((b) =>
        b.setAttribute("aria-pressed", b === btn ? "true" : "false")
      );
      renderJobs();
    });
  });

  document.querySelectorAll("[data-email-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.emailFilter = btn.dataset.emailFilter;
      document.querySelectorAll("[data-email-filter]").forEach((b) =>
        b.setAttribute("aria-pressed", b === btn ? "true" : "false")
      );
      renderEmails();
    });
  });

  document.getElementById("btn-verify-logins")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/verify-logins", {});
      showToast("Checking real live logins across all 25 portals (not just cookies)...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-login-missing")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "missing" });
      showToast("Opening up to 5 missing portals in Chrome / noVNC for 1-time login...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-login-all-portals")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "batch1" });
      showToast("Opening Batch 1 (Naukri, LinkedIn, Hirist, Instahyre, Cutshort) for 1-time login...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-login-batch2")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "batch2" });
      showToast("Opening Batch 2 (NextHire, Apna, Glassdoor, WorkIndia, Shine) for login...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-login-batch3")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "batch3" });
      showToast("Opening Batch 3 (Uplers, Snaphunt, Foundit, TimesJobs, Wellfound) for login...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-login-batch4")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "batch4" });
      showToast("Opening Batch 4 (Indeed, Weekday, NaukriGulf, GulfTalent, Instagram, JobRapido) for login...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-login-batch5")?.addEventListener("click", async () => {
    try {
      await apiPost("/api/browser/login", { platform: "batch5" });
      showToast("Opening Batch 5 (WWR, Welcome to the Jungle, YC Jobs, Himalayas) for login...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-export-cloud-session")?.addEventListener("click", async () => {
    try {
      showToast("Exporting your browser session...");
      const res = await apiPost("/api/cloud/export-session", {});
      if (res.session_b64) {
        const box = document.getElementById("inp-cloud-session-b64");
        box.value = res.session_b64;
        document.getElementById("dlg-cloud-session").showModal();
        try {
          if (navigator.clipboard) {
            await navigator.clipboard.writeText(res.session_b64);
            showToast("Cloud session copied to clipboard!");
          }
        } catch {
          // Modal shows text for manual copy if clipboard blocked
        }
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-import-cloud-session")?.addEventListener("click", () => {
    document.getElementById("dlg-import-session").showModal();
  });

  document.getElementById("form-import-session")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const b64 = document.getElementById("inp-import-session-b64").value.trim();
    try {
      const res = await apiPost("/api/cloud/import-session", { session_b64: b64 });
      document.getElementById("dlg-import-session").close();
      document.getElementById("inp-import-session-b64").value = "";
      showToast(`Imported ${res.imported_cookies} saved session cookie(s)!`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-copy-cloud-session")?.addEventListener("click", async () => {
    const box = document.getElementById("inp-cloud-session-b64");
    box.select();
    try {
      if (navigator.clipboard) {
        await navigator.clipboard.writeText(box.value);
      } else {
        document.execCommand("copy");
      }
      showToast("Copied CLOUD_SESSION_B64!");
    } catch {
      showToast("Selected text — press Ctrl+C to copy.");
    }
  });

  document.getElementById("btn-add-manual-job").addEventListener("click", () => {
    document.getElementById("dlg-manual-job").showModal();
  });

  document.getElementById("form-manual-job").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiPost("/api/jobs/manual", {
        title: document.getElementById("inp-job-title").value,
        company: document.getElementById("inp-job-company").value,
        hr_email: document.getElementById("inp-job-hr-email").value,
        job_url: document.getElementById("inp-job-url").value,
        description: document.getElementById("inp-job-desc").value,
      });
      document.getElementById("dlg-manual-job").close();
      e.target.reset();
      showToast(`Job matched (${res.match_score}%) and queued!`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  // LinkedIn controls
  document.getElementById("btn-search-linkedin").addEventListener("click", async () => {
    try {
      await apiPost("/api/linkedin/search", {
        query: document.getElementById("linkedin-custom-query").value,
        audience: document.getElementById("linkedin-audience").value,
        max_people: 10,
      });
      showToast("Scanning LinkedIn contacts (Connections & Followers first)...");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-run-linkedin-daily").addEventListener("click", async () => {
    try {
      await apiPost("/api/linkedin/run-daily", {});
      const limit = state.profile?.daily_linkedin_limit || 7;
      showToast(`Starting human-paced LinkedIn outreach (up to ${limit} people)...`);
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-add-linkedin-person").addEventListener("click", () => {
    document.getElementById("dlg-linkedin-person").showModal();
  });

  document.getElementById("form-linkedin-person").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiPost("/api/linkedin/add", {
        person_name: document.getElementById("inp-li-name").value,
        profile_url: document.getElementById("inp-li-url").value,
        company: document.getElementById("inp-li-company").value,
        headline: document.getElementById("inp-li-headline").value,
        relationship: document.getElementById("inp-li-relationship").value,
      });
      document.getElementById("dlg-linkedin-person").close();
      e.target.reset();
      showToast("Added LinkedIn person with personalized message!");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Edit modal save
  document.getElementById("form-edit-message").addEventListener("submit", async (e) => {
    e.preventDefault();
    const kind = document.getElementById("edit-kind").value;
    const id = document.getElementById("edit-id").value;
    const subj = document.getElementById("edit-subject").value;
    const body = document.getElementById("edit-body").value;

    try {
      if (kind === "email") {
        await apiPost(`/api/emails/${id}/update`, { subject: subj, body, status: "approved" });
      } else {
        await apiPost(`/api/linkedin/${id}/update`, {
          connection_note: subj.slice(0, 295),
          message_text: body,
          status: "approved",
        });
      }
      document.getElementById("dlg-edit-message").close();
      showToast("Message updated!");
      await refreshAll();
    } catch (err) {
      showToast(err.message);
    }
  });

  // Table row actions & Login Hub portal triggers (event delegation)
  document.addEventListener("click", async (e) => {
    const loginBtn = e.target.closest("[data-login-portal]");
    if (loginBtn) {
      const pkey = loginBtn.dataset.loginPortal;
      try {
        await apiPost("/api/browser/login", { platform: pkey });
        showToast(`Opening ${pkey} login tab in Chrome...`);
        await refreshAll();
      } catch (err) {
        showToast(err.message);
      }
      return;
    }
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const id = Number(btn.dataset.id);

    try {
      if (action === "edit-email") {
        const item = state.emails.find((x) => x.id === id);
        if (!item) return;
        document.getElementById("edit-modal-title").textContent = `Edit Email to ${item.recipient_email}`;
        document.getElementById("edit-kind").value = "email";
        document.getElementById("edit-id").value = String(id);
        document.getElementById("edit-subject").value = item.subject;
        document.getElementById("edit-body").value = item.body;
        document.getElementById("dlg-edit-message").showModal();
      } else if (action === "send-email") {
        const res = await apiPost(`/api/emails/${id}/send`, {});
        showToast(res.ok ? `Sent (${res.method})` : res.error || "Could not send");
        await refreshAll();
      } else if (action === "delete-email") {
        await apiPost(`/api/emails/${id}/delete`, {});
        showToast("Removed from queue");
        await refreshAll();
      } else if (action === "apply-job") {
        await apiPost("/api/naukri/apply", { job_id: id });
        showToast("Opening job in browser to apply...");
        await refreshAll();
      } else if (action === "skip-job") {
        await apiPost(`/api/jobs/${id}/status`, { status: "skipped" });
        await refreshAll();
      } else if (action === "edit-linkedin") {
        const item = state.linkedin.find((x) => x.id === id);
        if (!item) return;
        document.getElementById("edit-modal-title").textContent = `Edit Outreach for ${item.person_name}`;
        document.getElementById("edit-kind").value = "linkedin";
        document.getElementById("edit-id").value = String(id);
        document.getElementById("edit-subject").value = item.connection_note;
        document.getElementById("edit-body").value = item.message_text;
        document.getElementById("dlg-edit-message").showModal();
      } else if (action === "send-linkedin") {
        await apiPost("/api/linkedin/run-daily", { contact_id: id });
        showToast("Opening LinkedIn profile to send outreach...");
        await refreshAll();
      } else if (action === "save-qa") {
        const inp = document.getElementById(`qa-ans-${id}`);
        const ans = (inp?.value || "").trim();
        if (!ans) {
          showToast("Please enter an answer first.");
          return;
        }
        await apiPost(`/api/missing-questions/${id}/resolve`, { suggested_answer: ans });
        showToast("Answer saved forever! Future applications will auto-fill this.");
        await refreshAll();
      } else if (action === "save-followup-360") {
        const row = btn.closest("tr");
        const res = await apiPost("/api/360/followup", {
          id,
          employer_name: row.querySelector(".fu-emp")?.value || "",
          exact_location: row.querySelector(".fu-loc")?.value || "",
          salary_offered: row.querySelector(".fu-sal")?.value || "",
          work_mode: row.querySelector(".fu-mode")?.value || "",
          fee_free_confirmed: Number(row.querySelector(".fu-fee")?.value ?? -1),
          call_status: row.querySelector(".fu-status")?.value || "called",
          notes: row.querySelector(".fu-notes")?.value || "",
        });
        state.snapshot360 = res.snapshot;
        render360Plan();
        showToast("Recruiter follow-up saved!");
      } else if (action === "copy-referral-360") {
        const noteEl = document.querySelector(`[data-ref-note="${id}"]`);
        if (noteEl && navigator.clipboard) {
          await navigator.clipboard.writeText(noteEl.value);
          showToast("Unique referral note copied!");
        }
      } else if (action === "mark-referral-sent-360") {
        const noteEl = document.querySelector(`[data-ref-note="${id}"]`);
        const res = await apiPost("/api/360/referral", {
          id,
          custom_note: noteEl?.value || "",
          status: "sent",
        });
        state.snapshot360 = res.snapshot;
        render360Plan();
        showToast("Referral outreach marked sent!");
      } else if (action === "save-prep-360") {
        const modKey = btn.dataset.module;
        const card = btn.closest("[data-prep-card]");
        const res = await apiPost("/api/360/prep", {
          module_key: modKey,
          minutes_done: Number(card?.querySelector(".prep-mins")?.value || 0),
          completed: Boolean(card?.querySelector(".prep-done")?.checked),
          notes: card?.querySelector(".prep-notes")?.value || "",
        });
        state.snapshot360 = res.snapshot;
        render360Plan();
        showToast("Interview practice saved!");
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  // 360 Command Center static buttons & forms
  document.getElementById("btn-audit-360")?.addEventListener("click", async () => {
    try {
      const res = await apiPost("/api/360/audit-sent", {});
      state.audit360 = res.audit;
      state.snapshot360 = res.snapshot;
      render360Plan();
      showToast(`Audit complete: ${res.audit.gmail_sent_7d_count} sent verified, ${res.audit.urgent_replies_count} replies.`);
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("btn-seed-followups-360")?.addEventListener("click", async () => {
    const res = await apiPost("/api/360/followup", { seed_only: true });
    state.snapshot360 = res.snapshot;
    render360Plan();
    showToast(`Loaded follow-up calls (+${res.added || 0}).`);
  });

  document.getElementById("btn-seed-referrals-360")?.addEventListener("click", async () => {
    const res = await apiPost("/api/360/referral", { seed_only: true });
    state.snapshot360 = res.snapshot;
    render360Plan();
    showToast(`Updated IT Park referral targets (+${res.added || 0}).`);
  });

  document.getElementById("btn-copy-call-script")?.addEventListener("click", async () => {
    const txt = document.getElementById("txt-call-script-360")?.textContent || "";
    if (txt && navigator.clipboard) {
      await navigator.clipboard.writeText(txt);
      showToast("5-question call script copied!");
    }
  });

  document.getElementById("form-add-followup-360")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await apiPost("/api/360/followup", {
        company: document.getElementById("fu-company").value,
        phone: document.getElementById("fu-phone").value,
        email: document.getElementById("fu-email").value,
      });
      e.target.reset();
      state.snapshot360 = res.snapshot;
      render360Plan();
      showToast("Added recruiter follow-up!");
    } catch (err) {
      showToast(err.message);
    }
  });

  document.getElementById("form-add-referral-360")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const linkVal = document.getElementById("ref-link").value.trim();
      const res = await apiPost("/api/360/referral", {
        sector: document.getElementById("ref-sector").value,
        company: document.getElementById("ref-company").value,
        contact_name: document.getElementById("ref-contact").value,
        email: linkVal.includes("@") ? linkVal : "",
        linkedin_url: linkVal.includes("http") ? linkVal : "",
      });
      e.target.reset();
      state.snapshot360 = res.snapshot;
      render360Plan();
      showToast("Generated unique IT Park referral message!");
    } catch (err) {
      showToast(err.message);
    }
  });
}

(async function init() {
  const savedTheme = localStorage.getItem("copilot-theme") || "light";
  document.documentElement.dataset.theme = savedTheme;
  updateThemeButton(savedTheme);
  setupTabs();
  setupProfileValidation();
  setupActions();
  syncSlidersUI();
  await refreshAll();

  setInterval(async () => {
    try {
      const s = await apiGet("/api/status");
      const prevActive = ["running", "waiting_human"].includes(state.worker?.state) || state.emailBatch?.running;
      state.usage = s.usage;
      state.worker = s.worker;
      state.scheduler = s.scheduler || state.scheduler;
      state.emailBatch = s.email_batch;
      if (Array.isArray(s.missing_questions)) {
        state.missingQuestions = s.missing_questions;
        renderMissingQuestions();
      }
      if (Array.isArray(s.login_statuses)) {
        state.loginStatuses = s.login_statuses;
        renderLoginHub();
      }
      renderUsage();
      renderWorkerAndBatch();
      const nowActive = ["running", "waiting_human"].includes(state.worker?.state) || state.emailBatch?.running;
      if (prevActive && !nowActive) {
        await refreshAll();
      }
    } catch {
      // Ignore transient poll errors
    }
  }, 3000);
})();
