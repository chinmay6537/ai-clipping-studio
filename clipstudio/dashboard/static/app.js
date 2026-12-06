// Review dashboard front end. Plain JavaScript, no build step.
"use strict";

const state = { summary: null, tab: "review", clips: [], focus: 0, polling: new Set() };
const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const PLATFORM_NAMES = { youtube: "YouTube", tiktok: "TikTok", instagram: "Instagram", x: "X" };

async function api(path, options = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || `Request failed (${res.status})`);
  return body;
}
const post = (path, data) => api(path, { method: "POST", body: JSON.stringify(data) });

function toast(message, ms = 3200) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove("show"), ms);
}

// ---- header ----------------------------------------------------------------
async function loadSummary() {
  const s = await api("/api/summary");
  state.summary = s;
  const c = s.counts || {};
  $("#count-review").textContent = (c.review || 0) + (c.rendering || 0) + (c.failed_qa || 0) || "";
  $("#count-queue").textContent = s.due_posts ? `${s.due_posts} due` : "";
  $("#count-dropped").textContent = (c.dropped || 0) + (c.blocked || 0) || "";
  const capChips = (s.due_posts ? `<span class="stat bad">${s.due_posts} post${s.due_posts > 1 ? "s" : ""} due now</span>` : "") +
    (s.paused_accounts ? `<span class="stat bad">${s.paused_accounts} account${s.paused_accounts > 1 ? "s" : ""} paused</span>` : "");
  const spend = s.spend_cap_usd ? `$${s.spend_today_usd.toFixed(2)} / $${s.spend_cap_usd.toFixed(2)}` : `$${s.spend_today_usd.toFixed(2)}`;
  $("#stats").innerHTML = `${capChips}<span class="stat">AI today ${spend}</span>` +
    `<span class="stat ${s.watcher_running ? "good" : "bad"}">${s.watcher_running ? `Watching ${s.streams}` : "Watcher off"}</span>` +
    `<span class="stat ${s.disk_free_gb < s.disk_min_gb * 2 ? "bad" : ""}">Disk ${s.disk_free_gb} GB free</span>`;
}

// ---- tabs --------------------------------------------------------------------
function showTab(tab) {
  state.tab = tab;
  document.querySelectorAll(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab)));
  document.querySelectorAll(".tab").forEach((s) => (s.hidden = s.id !== `tab-${tab}`));
  ({ create: loadJobs, review: loadReview, queue: loadQueue, dropped: loadDropped, campaigns: loadCampaigns, insights: loadInsights,
     accounts: loadAccounts, streams: loadStreams })[tab]();
}

// ---- review ---------------------------------------------------------------------
function chipsFor(clip) {
  const chips = [];
  if (clip.virality != null) chips.push(`<span class="chip ${clip.virality >= 75 ? "good" : ""}">Virality ${Math.round(clip.virality)}</span>`);
  chips.push(`<span class="chip">${esc(clip.duration)}s</span>`);
  if (clip.moment_type) chips.push(`<span class="chip">${esc(clip.moment_type.replaceAll("_", " "))}</span>`);
  if (clip.channel) chips.push(`<span class="chip">${esc(clip.platform)}/${esc(clip.channel)}</span>`);
  chips.push(`<span class="chip">${clip.language === "en" ? "English" : "Hinglish"}</span>`);
  if (clip.campaign) chips.push(`<span class="chip warn">Campaign: ${esc(clip.campaign.name)}</span>`);
  if (clip.critic && clip.critic.overall != null) {
    const sc = Object.entries(clip.critic.scores).map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`).join(", ");
    chips.push(`<span class="chip ${clip.critic.overall >= 7 ? "good" : "bad"}" title="${esc(sc)}">Critic ${clip.critic.overall}/10${clip.critic.re_edited ? " (re-edited)" : ""}</span>`);
  } else if (clip.critic && clip.critic.skipped) {
    chips.push(`<span class="chip" title="${esc(clip.critic.skipped)}">Critic skipped</span>`);
  }
  chips.push(clip.qa_passed ? `<span class="chip good">QA passed</span>`
    : `<span class="chip bad" title="${esc(clip.qa_failed.join(", "))}">QA failed: ${esc(clip.qa_failed.join(", "))}</span>`);
  return chips.join("");
}

function reviewCard(clip, index) {
  const s = state.summary;
  const allowed = clip.campaign && clip.campaign.allowed_platforms.length ? clip.campaign.allowed_platforms : s.all_platforms;
  const platforms = s.all_platforms.map((p) => {
    const ok = allowed.includes(p);
    const checked = ok && s.platforms.includes(p) ? "checked" : "";
    return `<label><input type="checkbox" name="platform" value="${p}" ${checked} ${ok ? "" : "disabled"}> ${PLATFORM_NAMES[p]}</label>`;
  }).join("");
  const hooks = clip.hooks.map((h, i) => `
    <label class="hook"><input type="radio" name="hook-${clip.id}" value="${i}" aria-label="Hook ${i + 1}: ${esc(h.text)}" ${i === clip.hook_index ? "checked" : ""}>
      <span><strong>${i + 1}. ${esc(h.text)}</strong><small>Voice: “${esc(h.voice)}”</small></span></label>`).join("");
  const rendering = clip.status === "rendering";
  const layouts = ["blur_fill", "focus", "center_crop"].concat(clip.facecam ? ["facecam_split"] : [])
    .map((l) => `<option value="${l}" ${l === clip.layout ? "selected" : ""}>${{ blur_fill: "Full frame + blur", focus: "Follow the action", center_crop: "Centre crop", facecam_split: "Facecam on top" }[l]}</option>`).join("");
  const reasons = s.reject_reasons.map((r) => `<option>${esc(r)}</option>`).join("");
  return `
  <article class="card" tabindex="-1" data-id="${clip.id}" data-index="${index}">
    <div class="videobox">
      <video src="/api/clips/${clip.id}/video?v=${clip.version}" muted loop playsinline preload="metadata"></video>
      ${rendering ? `<div class="overlay">Re-rendering…</div>` : ""}
    </div>
    <div class="body">
      <div class="chips">${chipsFor(clip)}</div>
      ${clip.why ? `<p class="why">${esc(clip.why)}</p>` : ""}
      ${clip.critic && clip.critic.summary ? `<p class="why">Critic: ${esc(clip.critic.summary)}</p>` : ""}
      ${clip.error ? `<p class="error">${esc(clip.error)}</p>` : ""}
      <fieldset class="hooks" ${rendering || !clip.can_fix ? "disabled" : ""}><legend>Hook</legend>${hooks}</fieldset>
      <div><div class="label">Post to</div><div class="platforms">${platforms}</div></div>
      <div class="actions">
        <button class="primary" data-act="approve" ${rendering || !clip.qa_passed ? "disabled" : ""}>Approve</button>
        <select data-role="reason" aria-label="Reject reason">${reasons}</select>
        <button class="danger" data-act="reject" ${rendering ? "disabled" : ""}>Reject</button>
      </div>
      ${clip.can_fix ? `
      <details class="fix"><summary>Quick fix</summary>
        <div class="fixgrid">
          <label class="toggle"><input type="checkbox" data-role="voice" ${clip.voice ? "checked" : ""}> AI voice on the hook</label>
          <label class="toggle"><input type="checkbox" data-role="memes" ${clip.memes ? "checked" : ""}> Meme effects (freeze, shake, emoji, sounds)</label>
          <label>Cut from start (s)<input type="number" data-role="trim_start" min="0" step="0.5" value="0"></label>
          <label>Cut from end (s)<input type="number" data-role="trim_end" min="0" step="0.5" value="0"></label>
          <label>Layout<select data-role="layout">${layouts}</select></label>
          <label>Caption style<select data-role="style">${(s.styles || []).map((st) => `<option ${st === clip.style ? "selected" : ""}>${esc(st)}</option>`).join("")}</select></label>
        </div>
        <div class="actions" style="margin-top:8px"><button class="secondary" data-act="fix" ${rendering ? "disabled" : ""}>Re-render</button></div>
      </details>` : ""}
    </div>
  </article>`;
}

async function loadReview() {
  const list = $("#review-list");
  state.clips = await api("/api/clips?status=review");
  if (!state.clips.length) {
    list.innerHTML = `<p class="empty">Nothing to review. New clips appear here as the watcher finds moments.</p>`;
    return;
  }
  list.innerHTML = state.clips.map(reviewCard).join("");
  state.focus = Math.min(state.focus, state.clips.length - 1);
  setupVideos(list);
  state.clips.filter((c) => c.status === "rendering").forEach((c) => pollClip(c.id));
}

// Only the video in view plays (a page of autoplaying videos would melt a phone).
let observer;
function setupVideos(root) {
  observer?.disconnect();
  observer = new IntersectionObserver((entries) => entries.forEach((e) => {
    const v = e.target;
    if (e.isIntersecting && e.intersectionRatio > 0.6) v.play().catch(() => {});
    else v.pause();
  }), { threshold: [0, 0.6, 1] });
  root.querySelectorAll("video").forEach((v) => {
    observer.observe(v);
    v.addEventListener("click", () => { v.muted = !v.muted; if (v.paused) v.play(); });
  });
}

function cardOf(el) { return el.closest(".card"); }
function clipOf(card) { return state.clips.find((c) => c.id === Number(card.dataset.id)); }

async function approve(card) {
  const platforms = [...card.querySelectorAll('input[name="platform"]:checked')].map((i) => i.value);
  if (!platforms.length) return toast("Tick at least one platform first");
  try {
    const res = await post(`/api/clips/${card.dataset.id}/approve`, { platforms });
    const plan = res.scheduled.map((p) => `${PLATFORM_NAMES[p.platform]} ${when(p.scheduled_at)}`).join(", ");
    toast(`Scheduled: ${plan}${res.problems.length ? " · Skipped: " + res.problems.join("; ") : ""}`, res.problems.length ? 8000 : 4500);
    removeCard(card);
  } catch (e) { toast(e.message, 6000); }
}

async function reject(card) {
  const reason = card.querySelector('[data-role="reason"]').value;
  try {
    await post(`/api/clips/${card.dataset.id}/reject`, { reason });
    toast(`Rejected: ${reason}`);
    removeCard(card);
  } catch (e) { toast(e.message, 6000); }
}

async function fix(card, changes) {
  try {
    await post(`/api/clips/${card.dataset.id}/fix`, changes);
    toast("Re-rendering… (about 10-20 seconds)");
    const clip = clipOf(card);
    clip.status = "rendering";
    clip.error = "";
    replaceCard(clip);
    pollClip(clip.id);
  } catch (e) { toast(e.message, 6000); }
}

function fixChanges(card) {
  const clip = clipOf(card);
  const changes = {};
  const voice = card.querySelector('[data-role="voice"]').checked;
  if (voice !== clip.voice) changes.voice = voice;
  const memes = card.querySelector('[data-role="memes"]').checked;
  if (memes !== clip.memes) changes.memes = memes;
  const ts = parseFloat(card.querySelector('[data-role="trim_start"]').value) || 0;
  const te = parseFloat(card.querySelector('[data-role="trim_end"]').value) || 0;
  if (ts < 0 || te < 0) return null;
  if (ts) changes.trim_start = ts;
  if (te) changes.trim_end = te;
  const layout = card.querySelector('[data-role="layout"]').value;
  if (layout !== clip.layout) changes.layout = layout;
  const style = card.querySelector('[data-role="style"]')?.value;
  if (style && style !== clip.style) changes.style = style;
  return changes;
}

function replaceCard(clip) {
  const old = document.querySelector(`.card[data-id="${clip.id}"]`);
  if (!old) return;
  const index = Number(old.dataset.index);
  old.outerHTML = reviewCard(clip, index);
  const fresh = document.querySelector(`.card[data-id="${clip.id}"]`);
  observer?.observe(fresh.querySelector("video"));
  if (index === state.focus) focusCard(index, false);
}

function removeCard(card) {
  const id = Number(card.dataset.id);
  state.clips = state.clips.filter((c) => c.id !== id);
  card.remove();
  document.querySelectorAll("#review-list .card").forEach((c, i) => (c.dataset.index = i));
  if (!state.clips.length) loadReview();
  else focusCard(Math.min(state.focus, state.clips.length - 1));
  loadSummary();
}

function pollClip(id) {
  if (state.polling.has(id)) return;
  state.polling.add(id);
  const tick = async () => {
    try {
      const clip = await api(`/api/clips/${id}`);
      if (clip.status === "rendering") return setTimeout(tick, 2000);
      state.polling.delete(id);
      const i = state.clips.findIndex((c) => c.id === id);
      if (i >= 0) { state.clips[i] = clip; replaceCard(clip); }
      toast(clip.error ? clip.error : `Clip ${id} re-rendered`, clip.error ? 6000 : 2500);
    } catch (e) { state.polling.delete(id); }
  };
  setTimeout(tick, 2000);
}

function focusCard(index, scroll = true) {
  const cards = document.querySelectorAll("#review-list .card");
  if (!cards.length) return;
  state.focus = Math.max(0, Math.min(index, cards.length - 1));
  cards.forEach((c, i) => c.classList.toggle("focused", i === state.focus));
  const card = cards[state.focus];
  if (scroll) card.scrollIntoView({ behavior: "smooth", block: "center" });
}

$("#review-list").addEventListener("click", (e) => {
  const card = cardOf(e.target);
  if (!card) return;
  state.focus = Number(card.dataset.index);
  focusCard(state.focus, false);
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (act === "approve") approve(card);
  if (act === "reject") reject(card);
  if (act === "fix") {
    const changes = fixChanges(card);
    if (changes === null) return toast("Cut times cannot be negative");
    if (!Object.keys(changes).length) return toast("Change something first (voice, effects, cut, layout or style)");
    fix(card, changes);
  }
});
$("#review-list").addEventListener("change", (e) => {
  if (e.target.type === "radio" && e.target.name.startsWith("hook-")) fix(cardOf(e.target), { hook_index: Number(e.target.value) });
});

document.addEventListener("keydown", (e) => {
  if (state.tab !== "review" || e.metaKey || e.ctrlKey || e.altKey) return;
  if (["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  const cards = document.querySelectorAll("#review-list .card");
  const card = cards[state.focus];
  if (!card) return;
  const clip = clipOf(card);
  const video = card.querySelector("video");
  const key = e.key.toLowerCase();
  if (key === "j") focusCard(state.focus + 1);
  else if (key === "k") focusCard(state.focus - 1);
  else if (key === "a") approve(card);
  else if (key === "r") reject(card);
  else if (key === "v" && clip.can_fix && clip.status !== "rendering") fix(card, { voice: !clip.voice });
  else if (["1", "2", "3"].includes(key) && clip.can_fix && clip.status !== "rendering") {
    const i = Number(key) - 1;
    if (i < clip.hooks.length && i !== clip.hook_index) fix(card, { hook_index: i });
  } else if (key === " ") { video.paused ? video.play() : video.pause(); }
  else if (key === "m") video.muted = !video.muted;
  else return;
  e.preventDefault();
});

// ---- post queue -----------------------------------------------------------------------
function when(unix) {
  if (!unix) return "";
  const d = new Date(unix * 1000), now = new Date();
  const day = d.toDateString() === now.toDateString() ? "today"
    : d.toDateString() === new Date(now.getTime() + 86400000).toDateString() ? "tomorrow"
    : d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  return `${day} ${d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`;
}

function queueCard(p) {
  const t = p.text || {};
  const full = [t.title, t.text].filter(Boolean).join("\n\n");
  const state = p.delivery === "tiktok_drafts" ? `<span class="chip good">in your TikTok drafts - add a sound and post</span>`
    : p.auto ? `<span class="chip good">uploads automatically</span>`
    : p.status === "held" ? `<span class="chip bad">held - account paused</span>`
    : p.due ? `<span class="chip bad">due now</span>` : `<span class="chip">${esc(when(p.scheduled_at))}</span>`;
  return `
  <article class="card" data-post="${p.id}">
    <div class="videobox"><video src="/api/clips/${p.clip.id}/video?v=${p.clip.version}" muted loop playsinline preload="metadata" controls></video></div>
    <div class="body">
      <div class="chips"><span class="chip warn">${PLATFORM_NAMES[p.platform]}</span>${p.account ? `<span class="chip">@${esc(p.account)}</span>` : `<span class="chip bad">no account added</span>`}
        <span class="chip">${p.clip.language === "en" ? "English" : "Hinglish"}</span>${state}</div>
      ${p.error ? `<p class="error">${esc(p.error)} - post it by hand.</p>` : ""}
      <div class="textbox"><header><strong>Caption</strong><button class="secondary" data-copy="${esc(full)}">Copy</button></header>
        <pre>${esc(full)}</pre>${t.pinned_comment ? `<small class="why">Pinned comment: ${esc(t.pinned_comment)}</small>` : ""}</div>
      <div class="actions">${p.clip.has_export ? `<a class="button" href="/api/clips/${p.clip.id}/export">Download pack</a>` : ""}
        <button class="secondary" data-act="skip">Skip</button></div>
      <form class="actions" data-role="posted">
        <input name="url" placeholder="Paste the ${PLATFORM_NAMES[p.platform]} post link" aria-label="Post link" required>
        <button class="primary" type="submit">Mark posted</button>
      </form>
    </div>
  </article>`;
}

async function loadQueue() {
  const [queue, done] = await Promise.all([api("/api/posts?status=queue"), api("/api/posts?status=done&limit=20")]);
  const list = $("#queue-list");
  list.innerHTML = queue.length ? queue.map(queueCard).join("") : `<p class="empty">Nothing to post. Approved clips are scheduled here.</p>`;
  setupVideos(list);
  $("#posted-list").innerHTML = done.length ? `<table><thead><tr><th>When</th><th>Platform</th><th>Account</th><th>Link</th></tr></thead><tbody>` +
    done.map((p) => `<tr><td>${esc(when(p.posted_at || p.scheduled_at))}</td><td>${PLATFORM_NAMES[p.platform]}</td>
      <td>${p.account ? "@" + esc(p.account) : "—"}</td><td>${p.status === "skipped" ? "skipped" : `<a href="${esc(p.url)}" target="_blank" rel="noopener">open</a>`}</td></tr>`).join("") +
    `</tbody></table>` : `<p class="why">No posts yet.</p>`;
}

$("#queue-list").addEventListener("click", async (e) => {
  const copy = e.target.closest("[data-copy]");
  if (copy) {
    try { await navigator.clipboard.writeText(copy.dataset.copy); toast("Caption copied"); }
    catch { toast("Copy failed - select the text and copy it by hand"); }
    return;
  }
  if (e.target.closest("[data-act]")?.dataset.act === "skip") {
    const card = e.target.closest("[data-post]");
    try { await post(`/api/posts/${card.dataset.post}/skip`, {}); toast("Skipped"); loadQueue(); loadSummary(); }
    catch (err) { toast(err.message, 6000); }
  }
});
$("#queue-list").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const card = form.closest("[data-post]");
  try {
    await post(`/api/posts/${card.dataset.post}/posted`, { url: form.url.value.trim() });
    toast("Marked as posted");
    loadQueue();
    loadSummary();
  } catch (err) { toast(err.message, 6000); }
});

// ---- insights -----------------------------------------------------------------------------
const STAT_INPUTS = [["views", "Views", 1], ["viewed_vs_swiped", "Viewed vs swiped %", 0.1], ["avg_pct_viewed", "Avg % viewed", 0.1],
  ["hold_3s", "3-sec hold %", 0.1], ["completion", "Completion %", 0.1], ["likes", "Likes", 1], ["comments", "Comments", 1],
  ["shares", "Shares", 1], ["earnings", "Earnings $", 0.01]];
const DIM_NAMES = { platform: "Platform", language: "Account set", streamer: "Streamer", moment_type: "Moment type",
  archetype: "Hook type", voice: "Voice", memes: "Meme edits", length: "Clip length", hour: "Posting time" };

async function loadInsights() {
  const [data, posts] = await Promise.all([api("/api/insights"), api("/api/stats/posts")]);
  const r = data.report, a = r.approval;
  $("#insight-summary").innerHTML = [
    `${r.posts} posts (${r.posts_with_stats} with stats)`, `${r.total_views.toLocaleString()} views`,
    r.avg_retention != null ? `retention ${r.avg_retention}` : "retention —", `$${r.total_earnings} earned`,
    a.approval_rate != null ? `you approve ${a.approval_rate}%` : "approval —",
  ].map((t) => `<span class="chip">${esc(t)}</span>`).join("");
  $("#suggestions").innerHTML = `<h2>Suggestions from your results</h2>` + (data.suggestions.length
    ? `<ul>${data.suggestions.map((s) => `<li>${esc(s.reason)}${s.key ? ` <span class="why">→ ${esc(s.key)}</span>` : ""}</li>`).join("")}</ul>
       ${data.suggestions.some((s) => s.key) ? `<button class="primary" data-act="apply">Apply the setting changes</button>
       <p class="why">Saved to data/learned.yaml; used the next time you start the studio. Delete that file to undo.</p>` : ""}`
    : `<p class="why">Not enough results yet. Enter stats for at least 3 posts per hook type to start learning.</p>`);
  $("#stats-list").innerHTML = posts.length ? posts.map((p) => `
    <form class="card" data-post="${p.id}"><div class="body">
      <div class="chips"><span class="chip warn">${PLATFORM_NAMES[p.platform]}</span><span class="chip">${esc(when(p.posted_at))}</span>
        ${p.stats_at ? `<span class="chip good">saved</span>` : ""}${p.url ? `<a class="chip" href="${esc(p.url)}" target="_blank" rel="noopener">open post</a>` : ""}</div>
      <p class="why">${esc(p.hook || "")}</p>
      <div class="fixgrid">${STAT_INPUTS.map(([k, label, step]) => `<label>${label}<input type="number" min="0" step="${step}" name="${k}" value="${p[k] ?? ""}"></label>`).join("")}</div>
      <p class="form-error" role="alert"></p>
      <div class="actions"><button class="secondary" type="submit">Save numbers</button></div>
    </div></form>`).join("") : `<p class="empty">Posted clips show up here so you can add their numbers.</p>`;
  $("#reports").innerHTML = Object.entries(r.by).filter(([, rows]) => rows.length).map(([dim, rows]) => `
    <div class="card"><div class="body"><h2>${DIM_NAMES[dim] || dim}</h2>
      <table><thead><tr><th></th><th>Posts</th><th>Avg views</th><th>Retention</th></tr></thead><tbody>
      ${rows.slice(0, 6).map((g) => `<tr><td>${esc(g.key.replaceAll("_", " "))}</td><td>${g.posts}</td>
        <td>${g.avg_views != null ? g.avg_views.toLocaleString() : "—"}</td><td>${g.retention ?? "—"}</td></tr>`).join("")}
      </tbody></table></div></div>`).join("") || `<p class="empty">Reports appear once posts have numbers.</p>`;
}

$("#tab-insights").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const err = form.querySelector(".form-error");
  const body = {};
  for (const [k] of STAT_INPUTS) {
    const v = form[k].value.trim();
    if (v === "") { body[k] = null; continue; }
    const n = Number(v);
    if (!Number.isFinite(n) || n < 0) { err.textContent = "Numbers only, no negatives."; return; }
    if (k.includes("pct") || ["viewed_vs_swiped", "hold_3s", "completion"].includes(k)) {
      if (n > 100) { err.textContent = "Percentages go from 0 to 100."; return; }
    }
    body[k] = ["views", "likes", "comments", "shares"].includes(k) ? Math.round(n) : n;
  }
  err.textContent = "";
  try { await post(`/api/stats/posts/${form.dataset.post}`, body); toast("Numbers saved"); loadInsights(); }
  catch (e2) { err.textContent = e2.message; }
});
$("#tab-insights").addEventListener("input", (e) => {
  const err = e.target.closest("form")?.querySelector(".form-error");
  if (err) err.textContent = "";
});
$("#tab-insights").addEventListener("click", async (e) => {
  if (e.target.closest("[data-act]")?.dataset.act !== "apply") return;
  try { const res = await post("/api/insights/apply", {}); toast(`Applied ${res.applied} change(s) - restart the studio to use them`, 6000); }
  catch (err) { toast(err.message, 6000); }
});

// ---- accounts ----------------------------------------------------------------------------
async function loadAccounts() {
  const accounts = await api("/api/accounts");
  $("#account-list").innerHTML = accounts.length ? `<table><thead><tr><th>Account</th><th>Set</th><th>Cap / day</th><th>Status</th><th>Waiting</th><th></th></tr></thead><tbody>` +
    accounts.map((a) => `<tr data-account="${a.id}"><td>${PLATFORM_NAMES[a.platform]} @${esc(a.handle)}</td>
      <td>${a.language === "en" ? "English" : "Hinglish"}</td>
      <td>${a.daily_cap}${a.warming_up ? ` (warm-up until ${esc(new Date(a.warmup_until * 1000).toLocaleDateString())})` : ""}</td>
      <td>${a.paused ? `<span class="chip bad">paused</span> <span class="why">${esc(a.pause_reason)}</span>` : `<span class="chip good">active</span>`}</td>
      <td>${a.waiting_posts}</td>
      <td>${a.paused ? `<button class="secondary" data-act="resume">Resume</button>`
        : `<button class="danger" data-act="pause">Pause</button>`}</td></tr>`).join("") + `</tbody></table>`
    : `<p class="why">No accounts yet. Clips are still scheduled per platform, but add your accounts to get warm-up limits and pausing.</p>`;
}

$("#account-list").addEventListener("click", async (e) => {
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (!act) return;
  const id = e.target.closest("[data-account]").dataset.account;
  try {
    if (act === "pause") {
      const reason = prompt("Why are you pausing this account? (e.g. 'TikTok warning: unoriginal content')");
      if (reason === null) return;
      await post(`/api/accounts/${id}/pause`, { reason });
      toast("Paused - its scheduled posts are on hold");
    } else {
      await post(`/api/accounts/${id}/resume`, {});
      toast("Resumed - held posts got new times");
    }
    loadAccounts();
    loadSummary();
  } catch (err) { toast(err.message, 6000); }
});

$("#account-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const error = $("#account-error");
  const handle = f.handle.value.trim().replace(/^@/, "");
  if (!/^[A-Za-z0-9._]{2,40}$/.test(handle)) { error.textContent = "Handles use letters, numbers, dots and underscores."; return; }
  error.textContent = "";
  try {
    await post("/api/accounts", { platform: f.platform.value, language: f.language.value, handle, new_account: f.new_account.checked });
    toast("Account added");
    f.reset();
    loadAccounts();
  } catch (err) { error.textContent = err.message; }
});
$("#account-form").addEventListener("input", () => ($("#account-error").textContent = ""));

// ---- dropped ----------------------------------------------------------------------------
async function loadDropped() {
  const clips = await api("/api/clips?status=dropped");
  const box = $("#dropped-list");
  box.innerHTML = clips.length ? clips.map((clip) => `
    <article class="card" data-id="${clip.id}">
      <div class="videobox"><video src="/api/clips/${clip.id}/video?v=${clip.version}" muted loop playsinline preload="metadata" controls></video></div>
      <div class="body">
        <div class="chips">${chipsFor(clip)}<span class="chip ${clip.status === "blocked" ? "bad" : "warn"}">${clip.status}</span></div>
        <p class="why">${esc(clip.reject_reason || "")}</p>
        ${clip.status === "dropped" ? `<div class="actions"><button class="secondary" data-act="restore">Send to review anyway</button></div>` : ""}
      </div>
    </article>`).join("") : `<p class="empty">Nothing dropped. Clips the AI critic rejects show up here.</p>`;
  setupVideos(box);
}

$("#dropped-list").addEventListener("click", async (e) => {
  if (e.target.closest("[data-act]")?.dataset.act !== "restore") return;
  const card = cardOf(e.target);
  try { await post(`/api/clips/${card.dataset.id}/restore`, {}); toast("Back in the review queue"); loadDropped(); loadSummary(); }
  catch (err) { toast(err.message, 6000); }
});

// ---- campaigns ----------------------------------------------------------------------
const list = (value) => value.split(",").map((s) => s.trim()).filter(Boolean);

async function loadCampaigns() {
  $("#campaign-platforms").innerHTML = state.summary.all_platforms
    .map((p) => `<label><input type="checkbox" name="allowed_platforms" value="${p}"> ${PLATFORM_NAMES[p]}</label>`).join("");
  const campaigns = await api("/api/campaigns");
  $("#campaign-list").innerHTML = campaigns.length ? campaigns.map((c) => `
    <article class="card"><div class="body">
      <h2>${esc(c.name)}</h2>
      <div class="chips">
        ${c.marketplace ? `<span class="chip">${esc(c.marketplace)}</span>` : ""}
        ${c.rate_per_1k ? `<span class="chip good">$${c.rate_per_1k}/1k views</span>` : ""}
        ${c.deadline ? `<span class="chip warn">until ${esc(c.deadline)}</span>` : ""}
        ${c.min_seconds || c.max_seconds ? `<span class="chip">${c.min_seconds || 0}-${c.max_seconds || "∞"}s</span>` : ""}
      </div>
      <p class="why">Streamers: ${esc(c.streamers.join(", "))}</p>
      ${c.required_tags.length ? `<p class="why">Tags: ${esc(c.required_tags.join(" "))}</p>` : ""}
      ${c.required_text ? `<p class="why">Text: ${esc(c.required_text)}</p>` : ""}
      <p class="why">Platforms: ${esc(c.allowed_platforms.join(", ") || "any")}</p>
    </div></article>`).join("") : `<p class="empty">No campaigns yet.</p>`;
}

$("#campaign-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const num = (name) => parseFloat(f[name].value) || 0;
  const checked = (name) => [...f.querySelectorAll(`input[name="${name}"]:checked`)].map((i) => i.value);
  const body = {
    name: f.name.value.trim(), marketplace: f.marketplace.value.trim(), rate_per_1k: num("rate_per_1k"),
    min_payout: num("min_payout"), max_payout: num("max_payout"), budget: num("budget"),
    streamers: list(f.streamers.value), required_tags: list(f.required_tags.value),
    required_text: f.required_text.value.trim(), required_mentions: list(f.required_mentions.value),
    min_seconds: num("min_seconds"), max_seconds: num("max_seconds"), deadline: f.deadline.value,
    allowed_platforms: checked("allowed_platforms"), languages: checked("languages"),
  };
  const error = $("#campaign-error");
  if (!body.name) { error.textContent = "Give the campaign a name."; return; }
  if (!body.streamers.length) { error.textContent = "Add at least one streamer."; return; }
  if (body.max_seconds && body.min_seconds > body.max_seconds) { error.textContent = "Min seconds is more than max seconds."; return; }
  error.textContent = "";
  try { await post("/api/campaigns", body); f.reset(); toast("Campaign saved"); loadCampaigns(); }
  catch (err) { error.textContent = err.message; }
});
$("#campaign-form").addEventListener("input", () => ($("#campaign-error").textContent = ""));

// ---- streams ------------------------------------------------------------------------------
async function loadStreams() {
  const h = await api("/api/health");
  const rows = (h.streams || []).map((s) => `<tr><td>${esc(s.platform)}/${esc(s.channel)}</td><td>${esc(s.status)}</td>
    <td>${s.language === "en" ? "EN" : "Hinglish"}</td><td>${Math.round(s.buffer_seconds / 60)} min</td>
    <td>${s.chat_connected === null ? "—" : s.chat_per_min + "/min"}</td><td>${s.moments}</td><td>${esc(s.last_error || "")}</td></tr>`).join("");
  const inputs = (h.inputs || []).map((i) => `<tr><td class="why">${esc(i.url)}</td><td>${esc(i.kind)}</td><td>${esc(i.status)}</td><td class="why">${esc(i.note || "")}</td></tr>`).join("");
  $("#streams").innerHTML = `
    <div class="actions" style="justify-content:space-between"><h2>Watcher ${h.running ? "running" : "not running"}</h2>
      <button class="secondary" data-act="doctor">Run setup check</button></div><div id="doctor"></div>
    ${h.running ? `<p class="why">Worker: ${esc(h.worker || "idle")} · ${h.queued_jobs || 0} queued · discovery ${h.discovery ? "on" : "off"}${h.disk_ok === false ? " · <strong>disk almost full</strong>" : ""}</p>`
      : `<p class="why">Start it with <code>python -m clipstudio run</code> (or <code>watch</code>). Links you add wait until it runs.</p>`}
    <div class="tablewrap"><table><thead><tr><th>Stream</th><th>Status</th><th>Set</th><th>Buffer</th><th>Chat</th><th>Moments</th><th>Problem</th></tr></thead>
    <tbody>${rows || `<tr><td colspan="7" class="why">No streams being watched.</td></tr>`}</tbody></table></div>
    <h2 style="margin-top:16px">Recent links</h2>
    <div class="tablewrap"><table><thead><tr><th>Link</th><th>Kind</th><th>Status</th><th>Note</th></tr></thead>
    <tbody>${inputs || `<tr><td colspan="4" class="why">None yet.</td></tr>`}</tbody></table></div>`;
}

$("#streams").addEventListener("click", async (e) => {
  if (e.target.closest("[data-act]")?.dataset.act !== "doctor") return;
  const box = $("#doctor");
  box.innerHTML = `<p class="why">Checking keys, tools and settings…</p>`;
  try {
    const rows = await api("/api/doctor");
    const badge = { ok: "good", warn: "warn", fail: "bad" };
    box.innerHTML = `<div class="tablewrap"><table><tbody>${rows.map((r) => `<tr><td><span class="chip ${badge[r.status]}">${r.status}</span></td>
      <td>${esc(r.check)}</td><td>${esc(r.detail)}${r.fix ? `<br><span class="why">→ ${esc(r.fix)}</span>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
  } catch (err) { box.innerHTML = `<p class="error">${esc(err.message)}</p>`; }
});

$("#input-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const error = $("#input-error");
  const clock = /^(\d+:){0,2}\d+(\.\d+)?$/;
  for (const name of ["start", "end"]) {
    if (f[name].value && !clock.test(f[name].value.trim())) { error.textContent = `${name === "start" ? "Start" : "End"} time should look like 1:02:03.`; return; }
  }
  error.textContent = "";
  try {
    const res = await post("/api/inputs", { url: f.url.value.trim(), language: f.language.value,
      start: f.start.value.trim() || null, end: f.end.value.trim() || null });
    toast(res.watcher_running ? `Added ${res.platform} ${res.kind} link` : "Added - it starts when the watcher runs", 4000);
    f.reset();
    loadStreams();
  } catch (err) { error.textContent = err.message; }
});
$("#input-form").addEventListener("input", () => ($("#input-error").textContent = ""));


// ---- create: upload a video or paste a link, the studio does the rest ------------------------
const STAGE_NAMES = { queued: "Waiting", starting: "Starting", selecting: "Picking the best", downloading: "Downloading", transcribing: "Listening", finding: "Finding moments",
  editing: "Editing clips", watching: "Watching live", done: "Done", failed: "Failed" };

function createOptions() {
  return { language: $("#create-language").value, finder: $("#create-finder").value,
           max_clips: Number($("#create-count").value) };
}

function jobCard(job) {
  const stage = STAGE_NAMES[job.stage] || STAGE_NAMES[job.status] || job.stage || job.status;
  const pct = Math.round(job.progress || 0);
  const running = job.status === "queued" || job.status === "running";
  const clips = job.clips.filter((c) => c.status !== "rendering");
  const ready = clips.filter((c) => !["blocked", "rejected"].includes(c.status));
  const grid = clips.length ? `<div class="cards">${clips.map((c) => `
      <div class="card" data-id="${c.id}">
        <div class="videobox"><video src="/api/clips/${c.id}/video?v=${c.version}" muted loop playsinline preload="metadata" controls></video></div>
        <div class="body">
          <div class="chips"><span class="chip">${c.duration}s</span>${c.status === "review" ? "" : `<span class="chip ${c.status === "blocked" ? "bad" : ""}">${esc(c.status)}</span>`}</div>
          ${c.hook ? `<p class="why">${esc(c.hook)}</p>` : ""}
          <div class="actions"><a class="button" href="/api/clips/${c.id}/download" download>Download</a>
            <button class="secondary" data-open-review>Edit in Review</button></div>
        </div>
      </div>`).join("")}</div>` : "";
  return `<article class="panel job" data-job="${job.id}">
    <header class="jobhead">
      <div><strong>${esc(job.title || "Video")}</strong>
        <div class="chips"><span class="chip ${job.status === "failed" ? "bad" : job.status === "done" ? "good" : ""}">${esc(stage)}</span>
          <span class="chip">${job.language === "hinglish" ? "Hinglish" : "English"}</span>
          ${job.status === "done" ? `<span class="chip">${ready.length} clip${ready.length === 1 ? "" : "s"}</span>` : ""}</div></div>
      ${ready.length > 1 ? `<a class="button primary" href="/api/jobs/${job.id}/zip" download>Download all</a>` : ""}
    </header>
    ${running ? `<div class="progress"><div class="bar" style="width:${Math.max(pct, 3)}%"></div><span>${pct}%</span></div>` : ""}
    ${job.message ? `<p class="${job.status === "failed" ? "error" : "why"}">${esc(job.message)}</p>` : ""}
    ${grid}
  </article>`;
}

async function loadJobs() {
  $("#max-upload").textContent = state.summary?.max_upload_gb ?? 4;
  const jobs = await api("/api/jobs");
  const list = $("#job-list");
  // Keep videos that are playing: only redraw jobs whose content changed.
  const html = jobs.map(jobCard);
  if (!jobs.length) { list.innerHTML = `<p class="empty">Your clips will show up here.</p>`; return jobs; }
  if (list.dataset.ids !== jobs.map((j) => j.id).join(",")) {
    list.innerHTML = html.join("");
    list.dataset.ids = jobs.map((j) => j.id).join(",");
  } else {
    jobs.forEach((job, i) => {
      const el = list.querySelector(`[data-job="${job.id}"]`);
      if (el && el.dataset.sig !== html[i]) { el.outerHTML = html[i]; }
    });
  }
  jobs.forEach((job, i) => { const el = list.querySelector(`[data-job="${job.id}"]`); if (el) el.dataset.sig = html[i]; });
  state.jobsRunning = jobs.some((j) => j.status === "queued" || j.status === "running");
  return jobs;
}

function uploadFile(file) {
  const error = $("#create-error");
  error.textContent = "";
  const maxGb = state.summary?.max_upload_gb ?? 4;
  if (file.size > maxGb * 1e9) { error.textContent = `That file is bigger than ${maxGb} GB.`; return; }
  const form = new FormData();
  form.append("file", file);
  Object.entries(createOptions()).forEach(([k, v]) => form.append(k, v));
  const box = $("#upload-progress");
  box.hidden = false;
  const bar = $(".bar", box), label = $("span", box);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/jobs/upload");
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    const pct = Math.round((e.loaded / e.total) * 100);
    bar.style.width = `${pct}%`;
    label.textContent = `Uploading ${file.name}: ${pct}%`;
  };
  xhr.onload = async () => {
    box.hidden = true;
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
    if (xhr.status >= 400) { error.textContent = body.error || `Upload failed (${xhr.status})`; return; }
    toast("Uploaded. Finding the best moments...");
    await loadJobs();
  };
  xhr.onerror = () => { box.hidden = true; error.textContent = "Upload failed - is the dashboard still running?"; };
  xhr.send(form);
}

$("#create-file").addEventListener("change", (e) => {
  if (e.target.files[0]) uploadFile(e.target.files[0]);
  e.target.value = "";
});
const dropzone = $("#dropzone");
["dragenter", "dragover"].forEach((t) => dropzone.addEventListener(t, (e) => { e.preventDefault(); dropzone.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => dropzone.addEventListener(t, () => dropzone.classList.remove("over")));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  const file = e.dataTransfer.files[0];
  if (file) uploadFile(file);
});

$("#create-link").addEventListener("submit", async (e) => {
  e.preventDefault();
  const error = $("#create-error");
  error.textContent = "";
  const button = $("button", e.target);
  button.disabled = true;
  try {
    const r = await post("/api/jobs/link", { url: e.target.url.value.trim(), ...createOptions(),
      start: $("#create-start").value.trim(), end: $("#create-end").value.trim() });
    e.target.reset();
    if (r.live && !r.watcher_running) toast("Live stream added. Start the watcher (python -m clipstudio watch) to clip it.", 6000);
    else toast(r.live ? "Live stream added - clips arrive as moments happen." : "Got it. Downloading and finding moments...");
    await loadJobs();
  } catch (err) { error.textContent = err.message; }
  finally { button.disabled = false; }
});
$("#tab-create").addEventListener("input", () => ($("#create-error").textContent = ""));
$("#job-list").addEventListener("click", (e) => {
  if (e.target.closest("[data-open-review]")) showTab("review");
});

// ---- start -----------------------------------------------------------------------------------
document.querySelector(".tabs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-tab]");
  if (b) showTab(b.dataset.tab);
});

// While a job is running on the Create tab, refresh its progress every 2 seconds.
setInterval(() => {
  if (!document.hidden && state.tab === "create" && state.jobsRunning) loadJobs().catch(() => {});
}, 2000);

(async function start() {
  try {
    await loadSummary();
    // First visit, or nothing waiting in Review: open Create, the quickest way to start.
    const c = state.summary.counts || {};
    showTab((c.review || 0) + (c.rendering || 0) ? "review" : "create");
  } catch (e) { document.querySelector("main").innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  // Refresh counters, and pick up new clips while you are on the review tab.
  setInterval(async () => {
    if (document.hidden) return;
    await loadSummary().catch(() => {});
    if (state.tab === "streams") loadStreams().catch(() => {});
    if (state.tab === "create" && !state.jobsRunning) loadJobs().catch(() => {});
    if (state.tab === "review") {
      const fresh = await api("/api/clips?status=review").catch(() => null);
      if (fresh && fresh.some((c) => !state.clips.find((o) => o.id === c.id))) {
        const added = fresh.length - state.clips.length;
        if (!state.polling.size) { await loadReview(); if (added > 0) toast(`${added} new clip${added > 1 ? "s" : ""}`); }
      }
    }
  }, 8000);
})();
