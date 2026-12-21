const form = document.getElementById("job-form");
const statusSection = document.getElementById("status");
const statusText = document.getElementById("status-text");
const statusSpinner = document.getElementById("status-spinner");
const videoPreview = document.getElementById("video-preview");
const previewVersionPicker = document.getElementById("preview-version-picker");
const downloads = document.getElementById("downloads");

// croonify-style "listen to all three versions" (explicit user request,
// 2026-08-15) - one button per variant that actually exists in this job's
// outputs, switching the same <video> element's src. Always prefers the
// 720p file for the picker (fast to load/seek over LAN); falls back to the
// best-quality one if a variant only has that.
const PREVIEW_VARIANTS = [
  { key: "with_vocals", label: "With Vocals" },
  { key: "backing_vocals", label: "Backing Vocals Only" },
  { key: "no_vocals", label: "No Vocals" },
  { key: "vocals_only", label: "Vocals Only" },
  { key: "lead_vocals_only", label: "Lead Vocals Only" },
  { key: "backing_vocals_no_music", label: "Backing Vocals Only, No Music" },
];

function buildPreviewPicker(jobId, outputs) {
  previewVersionPicker.innerHTML = "";
  const available = PREVIEW_VARIANTS.filter(
    ({ key }) => outputs.includes(`video_${key}_720p`) || outputs.includes(`video_${key}`)
  );
  if (available.length === 0) {
    previewVersionPicker.hidden = true;
    videoPreview.hidden = true;
    videoPreview.removeAttribute("src");
    return;
  }

  // Single Download button whose target follows the toggle selection,
  // croonify-style (explicit user request, 2026-08-16, after watching
  // croonify's editor live - it has one Download button that just downloads
  // whichever of its 3 vocal-mix icons is currently active, rather than a
  // separate always-visible link per variant).
  const downloadBtn = document.createElement("a");
  downloadBtn.id = "preview-download-btn";
  downloadBtn.download = "";
  downloadBtn.className = "rounded-md bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-100 hover:bg-slate-700";
  downloadBtn.textContent = "Download";

  const buttons = [];
  const selectVariant = (key) => {
    const previewKind = outputs.includes(`video_${key}_720p`) ? `video_${key}_720p` : `video_${key}`;
    videoPreview.src = `/api/jobs/${jobId}/download/${previewKind}`;
    videoPreview.hidden = false;
    // Download always targets the best-quality file for the selected
    // variant, even if the preview itself plays the 720p one.
    const downloadKind = outputs.includes(`video_${key}`) ? `video_${key}` : previewKind;
    downloadBtn.href = `/api/jobs/${jobId}/download/${downloadKind}`;
    for (const btn of buttons) {
      const isActive = btn.dataset.key === key;
      btn.classList.toggle("bg-sky-500", isActive);
      btn.classList.toggle("text-slate-950", isActive);
      btn.classList.toggle("bg-slate-800", !isActive);
      btn.classList.toggle("text-slate-200", !isActive);
    }
  };

  for (const { key, label } of available) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.dataset.key = key;
    btn.textContent = label;
    btn.className = "rounded-md px-3 py-1.5 text-sm font-medium bg-slate-800 text-slate-200 hover:bg-slate-700";
    btn.addEventListener("click", () => selectVariant(key));
    buttons.push(btn);
    previewVersionPicker.appendChild(btn);
  }
  previewVersionPicker.appendChild(downloadBtn);
  previewVersionPicker.hidden = false;

  // Default to "with vocals" (easiest to sanity-check timing against) if
  // available, otherwise whichever variant this job actually produced first.
  selectVariant(available.find((v) => v.key === "with_vocals")?.key || available[0].key);
}

// Only one job runs at a time (single worker - see app/core/jobs.py).
// Explicit user request, 2026-08-15: a visible "busy" state (spinner) and a
// hard lock on submitting a second job while one's in progress, not just a
// courtesy - the backend enforces this too (409 on /api/jobs and
// /api/reprocess/{name} while job_manager.get_active_job() is set), this is
// what makes that visible instead of a silent queue-behind-the-scenes.
function setJobLock(active) {
  statusSpinner.hidden = !active;
  document.querySelectorAll(".job-action-btn").forEach((btn) => {
    btn.disabled = active;
  });
}

// Resume tracking an in-progress job after a page reload - the job itself
// keeps running server-side even though a fresh page load has no memory of
// its id.
(async function resumeActiveJobIfAny() {
  const res = await fetch("/api/jobs/current");
  const { job_id } = await res.json();
  if (job_id) {
    statusSection.hidden = false;
    statusText.textContent = "Resuming...";
    watchJob(job_id);
  }
})();


const lyricsText = document.getElementById("lyrics-text");
const lyricsFile = document.getElementById("lyrics-file");
const lyricsUrl = document.getElementById("lyrics-url");
const lyricsFetchBtn = document.getElementById("lyrics-fetch-btn");
const lyricsSearchBtn = document.getElementById("lyrics-search-btn");
const lyricsFetchStatus = document.getElementById("lyrics-fetch-status");

// All of these only ever populate the same editable textarea - the user
// always gets a chance to fix the result before it's submitted (see
// CLAUDE.md: lyrics sites/providers often don't fully spell out a repeated
// chorus, which no scraper, search, or file import can fix on its own).
lyricsFile.addEventListener("change", () => {
  const file = lyricsFile.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    lyricsText.value = reader.result;
  };
  reader.readAsText(file);
});

// Shared by "fetch from URL" and "search by artist/title" - same
// loading/error/success UI, different request.
function setLyricsFetchStatus(text, isError) {
  lyricsFetchStatus.hidden = false;
  lyricsFetchStatus.textContent = text;
  lyricsFetchStatus.classList.toggle("text-red-400", isError);
  lyricsFetchStatus.classList.toggle("text-slate-400", !isError);
}

async function runLyricsFetch(button, request) {
  setLyricsFetchStatus("Fetching...", false);
  button.disabled = true;
  try {
    const res = await fetch(request.url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request.body),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "fetch failed");
    }
    lyricsText.value = data.lyrics_text;
    setLyricsFetchStatus(request.successText(data), false);
  } catch (err) {
    setLyricsFetchStatus(`Error: ${err.message}`, true);
  } finally {
    button.disabled = false;
  }
}

lyricsFetchBtn.addEventListener("click", () => {
  const url = lyricsUrl.value.trim();
  if (!url) return;
  runLyricsFetch(lyricsFetchBtn, {
    url: "/api/lyrics/fetch-url",
    body: { url },
    successText: () => "Fetched - review it below, especially repeated sections.",
  });
});

lyricsSearchBtn.addEventListener("click", () => {
  const artist = form.artist.value.trim();
  const title = form.title.value.trim();
  if (!artist || !title) {
    setLyricsFetchStatus("Fill in artist and title above first.", true);
    return;
  }
  runLyricsFetch(lyricsSearchBtn, {
    url: "/api/lyrics/search",
    body: { artist, title },
    successText: (data) => `Found on ${data.source} - review it below, especially repeated sections.`,
  });
});

const OUTPUT_LABELS = {
  video_with_vocals: "Video - with vocals (4K)",
  video_with_vocals_720p: "Video - with vocals (720p)",
  video_backing_vocals: "Video - backing vocals only (4K)",
  video_backing_vocals_720p: "Video - backing vocals only (720p)",
  video_no_vocals: "Video - no vocals (4K)",
  video_no_vocals_720p: "Video - no vocals (720p)",
  video_vocals_only: "Video - vocals only (4K)",
  video_vocals_only_720p: "Video - vocals only (720p)",
  video_lead_vocals_only: "Video - lead vocals only (4K)",
  video_lead_vocals_only_720p: "Video - lead vocals only (720p)",
  video_backing_vocals_no_music: "Video - backing vocals only, no music (4K)",
  video_backing_vocals_no_music_720p: "Video - backing vocals only, no music (720p)",
  cdg_zip: "CDG + MP3 package",
  audio_with_vocals: "Audio - with vocals",
  audio_with_backing_vocals: "Audio - with backing vocals",
  audio_no_vocals: "Audio - no vocals",
  audio_vocals_only: "Audio - vocals only (lead + backing)",
  audio_lead_vocals_only: "Audio - lead vocals only",
  audio_backing_vocals_only: "Audio - backing vocals only",
};

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  statusSection.hidden = false;
  downloads.innerHTML = "";
  videoPreview.hidden = true;
  videoPreview.removeAttribute("src");
  previewVersionPicker.hidden = true;
  previewVersionPicker.innerHTML = "";
  statusText.textContent = "Uploading...";
  setJobLock(true);

  const formData = new FormData(form);
  // Checkboxes are absent from FormData entirely when unchecked, and send
  // "on" (not "true") when checked - set an explicit boolean string so the
  // backend's Form(bool) parsing doesn't have to guess either.
  // An untouched <input type="file"> still adds an (empty) entry to
  // FormData, and an empty text input adds an empty string - strip whichever
  // audio source wasn't used so the backend sees exactly one, not "both"
  // (with an empty file) or neither.
  if (form.audio.files.length === 0) {
    formData.delete("audio");
  }
  if (!form.youtube_url.value.trim()) {
    formData.delete("youtube_url");
  }
  const res = await fetch("/api/jobs", { method: "POST", body: formData });
  if (!res.ok) {
    statusText.textContent = `Error: ${await res.text()}`;
    setJobLock(false);
    return;
  }
  const { job_id } = await res.json();
  watchJob(job_id);
});

// --- Reprocess tab: jobs that kept their cache (see app/core/pipeline.py)
// can be re-finalized (new images/output_format) without redoing
// transcription/separation. Shares the #status section below both tabs for
// progress/downloads/preview - it's a DOM sibling of both tab containers,
// not nested in either, so it's visible regardless of which tab is active.
const tabGenerateBtn = document.getElementById("tab-generate-btn");
const tabReprocessBtn = document.getElementById("tab-reprocess-btn");
const tabGenerate = document.getElementById("tab-generate");
const tabReprocess = document.getElementById("tab-reprocess");
const reprocessList = document.getElementById("reprocess-list");

function setActiveTab(tab) {
  const isGenerate = tab === "generate";
  tabGenerate.hidden = !isGenerate;
  tabReprocess.hidden = isGenerate;
  tabGenerateBtn.classList.toggle("border-sky-500", isGenerate);
  tabGenerateBtn.classList.toggle("text-slate-100", isGenerate);
  tabGenerateBtn.classList.toggle("border-transparent", !isGenerate);
  tabGenerateBtn.classList.toggle("text-slate-400", !isGenerate);
  tabReprocessBtn.classList.toggle("border-sky-500", !isGenerate);
  tabReprocessBtn.classList.toggle("text-slate-100", !isGenerate);
  tabReprocessBtn.classList.toggle("border-transparent", isGenerate);
  tabReprocessBtn.classList.toggle("text-slate-400", isGenerate);
  if (!isGenerate) loadReprocessList();
}

tabGenerateBtn.addEventListener("click", () => setActiveTab("generate"));
tabReprocessBtn.addEventListener("click", () => setActiveTab("reprocess"));

async function loadReprocessList() {
  reprocessList.innerHTML = "";
  const res = await fetch("/api/reprocess");
  const jobs = await res.json();
  if (jobs.length === 0) {
    const p = document.createElement("p");
    p.className = "text-sm text-slate-500";
    p.textContent = "No cached jobs yet.";
    reprocessList.appendChild(p);
    return;
  }
  for (const job of jobs) {
    reprocessList.appendChild(buildReprocessCard(job));
  }
}

// Re-renders the videos from the timing saved in the job's cache (after the
// timing editor, or any other saved edit).
async function startRegenerate(job, radioGroup, jobStatusP) {
  const selectedFormat = radioGroup.querySelector("input[type=radio]:checked");
  const formData = new FormData();
  formData.set("output_format", selectedFormat ? selectedFormat.value : "mp4");

  setJobLock(true);
  jobStatusP.hidden = false;
  jobStatusP.textContent = "Regenerating from saved line edits...";

  const res = await fetch(`/api/reprocess/${encodeURIComponent(job.name)}/regenerate`, { method: "POST", body: formData });
  if (!res.ok) {
    jobStatusP.textContent = `Error: ${await res.text()}`;
    setJobLock(false);
    return;
  }
  const { job_id } = await res.json();
  jobStatusP.textContent = "Started - see progress below.";
  statusSection.hidden = false;
  downloads.innerHTML = "";
  videoPreview.hidden = true;
  videoPreview.removeAttribute("src");
  previewVersionPicker.hidden = true;
  previewVersionPicker.innerHTML = "";
  statusText.textContent = "Regenerating...";
  watchJob(job_id);
}

function buildReprocessCard(job) {
  const card = document.createElement("div");
  card.className = "rounded-lg border border-slate-800 bg-slate-900/50 p-4";

  const header = document.createElement("div");
  header.className = "flex items-start justify-between gap-3";

  const info = document.createElement("div");
  const nameP = document.createElement("p");
  nameP.className = "font-medium text-slate-100";
  nameP.textContent = job.artist && job.title ? `${job.artist} - ${job.title}` : job.name;
  const metaBits = [`last output: ${job.output_format || "none yet"}`, `output dir ${job.has_output ? "present" : "missing"}`];
  if (job.offset_seconds) metaBits.push(`timing offset: ${job.offset_seconds > 0 ? "+" : ""}${job.offset_seconds}s`);
  if (job.created_at) metaBits.push(`created ${new Date(job.created_at).toLocaleString()}`);
  const metaP = document.createElement("p");
  metaP.className = "text-xs text-slate-500";
  metaP.textContent = metaBits.join(" · ");
  info.append(nameP, metaP);

  const deleteBtn = document.createElement("button");
  deleteBtn.type = "button";
  deleteBtn.textContent = "Delete";
  deleteBtn.className =
    "job-action-btn shrink-0 rounded-md bg-red-950 px-3 py-1.5 text-sm font-medium text-red-300 hover:bg-red-900 disabled:cursor-not-allowed disabled:opacity-50";
  deleteBtn.addEventListener("click", async () => {
    if (!confirm(`Delete "${job.name}" permanently? This removes both the cache and the output directory.`)) return;
    deleteBtn.disabled = true;
    const res = await fetch(`/api/reprocess/${encodeURIComponent(job.name)}`, { method: "DELETE" });
    if (res.ok) {
      card.remove();
    } else {
      deleteBtn.disabled = false;
      alert(`Delete failed: ${await res.text()}`);
    }
  });

  header.append(info, deleteBtn);
  card.appendChild(header);

  if (job.files && job.files.length) {
    const links = document.createElement("div");
    links.className = "mt-2 flex flex-wrap gap-x-4 gap-y-1 text-sm";
    for (const file of job.files) {
      const a = document.createElement("a");
      a.href = `/api/reprocess/${encodeURIComponent(job.name)}/files/${encodeURIComponent(file)}`;
      // "Artist - Title (No Vocals 720p).mp4" shows as "No Vocals 720p".
      const variant = file.startsWith(`${job.name} (`) && file.endsWith(").mp4");
      a.textContent = `Download: ${variant ? file.slice(job.name.length + 2, -5) : file}`;
      a.className = "text-sky-400 hover:text-sky-300";
      links.appendChild(a);
    }
    card.appendChild(links);
  }

  const controls = document.createElement("div");
  controls.className = "mt-3 flex flex-wrap items-center gap-3";

  const radioGroup = document.createElement("div");
  radioGroup.className = "flex gap-3";
  for (const [value, label] of [["mp4", "MP4"], ["cdg", "CDG"], ["both", "Both"]]) {
    const radioLabel = document.createElement("label");
    radioLabel.className = "flex items-center gap-1 text-sm text-slate-200";
    const radio = document.createElement("input");
    radio.type = "radio";
    radio.name = `reprocess-format-${job.name}`;
    radio.value = value;
    radio.className = "accent-sky-500";
    if (value === (job.output_format || "mp4")) radio.checked = true;
    radioLabel.append(radio, document.createTextNode(label));
    radioGroup.appendChild(radioLabel);
  }

  const imageInputClass =
    "text-xs text-slate-400 file:mr-2 file:rounded file:border-0 file:bg-slate-800 file:px-2 file:py-1 file:text-xs file:text-slate-200";
  const startImageInput = document.createElement("input");
  startImageInput.type = "file";
  startImageInput.accept = "image/jpeg,image/png,image/webp";
  startImageInput.title = "New start image (optional)";
  startImageInput.className = imageInputClass;
  const endImageInput = document.createElement("input");
  endImageInput.type = "file";
  endImageInput.accept = "image/jpeg,image/png,image/webp";
  endImageInput.title = "New end image (optional)";
  endImageInput.className = imageInputClass;

  const reprocessBtn = document.createElement("button");
  reprocessBtn.type = "button";
  reprocessBtn.textContent = "Reprocess";
  reprocessBtn.className =
    "job-action-btn shrink-0 rounded-md bg-sky-500 px-3 py-1.5 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-50";

  controls.append(radioGroup, startImageInput, endImageInput, reprocessBtn);
  card.appendChild(controls);

  // Lyric timing alignment (explicit user request, 2026-08-15): whisper's
  // alignment sometimes has the lyrics start a beat before/after the vocals
  // actually do even when the rest of the song stays in sync - this shifts
  // the whole cached ASS by a fixed offset and regenerates the lyrics video
  // + finalized deliverables, without redoing transcription or separation.
  const alignRow = document.createElement("div");
  alignRow.className = "mt-3 flex flex-wrap items-center gap-2";

  const alignLabel = document.createElement("label");
  alignLabel.className = "flex items-center gap-2 text-sm text-slate-300";
  alignLabel.textContent = "Lyric timing offset (seconds, + = later, − = earlier):";
  const offsetInput = document.createElement("input");
  offsetInput.type = "number";
  offsetInput.step = "0.1";
  offsetInput.value = job.offset_seconds || 0;
  offsetInput.className =
    "w-24 rounded-md border border-slate-700 bg-slate-800 px-2 py-1 text-sm text-slate-100 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500";
  alignLabel.appendChild(offsetInput);

  const alignBtn = document.createElement("button");
  alignBtn.type = "button";
  alignBtn.textContent = "Apply alignment";
  alignBtn.className =
    "job-action-btn shrink-0 rounded-md bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-100 hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50";
  alignBtn.addEventListener("click", async () => {
    const selected = radioGroup.querySelector("input[type=radio]:checked");
    const formData = new FormData();
    formData.set("offset_seconds", offsetInput.value || "0");
    formData.set("output_format", selected ? selected.value : "mp4");

    setJobLock(true);
    statusP.hidden = false;
    statusP.textContent = "Shifting timing and re-rendering...";

    const res = await fetch(`/api/reprocess/${encodeURIComponent(job.name)}/realign`, { method: "POST", body: formData });
    if (!res.ok) {
      statusP.textContent = `Error: ${await res.text()}`;
      setJobLock(false);
      return;
    }
    const { job_id } = await res.json();
    statusP.textContent = "Started - see progress below.";
    statusSection.hidden = false;
    downloads.innerHTML = "";
    videoPreview.hidden = true;
    videoPreview.removeAttribute("src");
    previewVersionPicker.hidden = true;
    previewVersionPicker.innerHTML = "";
    statusText.textContent = "Realigning...";
    watchJob(job_id);
  });

  alignRow.append(alignLabel, alignBtn);
  card.appendChild(alignRow);

  const statusP = document.createElement("p");
  statusP.hidden = true;
  statusP.className = "mt-2 text-sm text-slate-400";
  card.appendChild(statusP);

  card.appendChild(buildTimingEditor(job, () => startRegenerate(job, radioGroup, statusP)));

  reprocessBtn.addEventListener("click", async () => {
    const selected = radioGroup.querySelector("input[type=radio]:checked");
    const formData = new FormData();
    formData.set("output_format", selected ? selected.value : "mp4");
    if (startImageInput.files.length > 0) formData.set("start_image", startImageInput.files[0]);
    if (endImageInput.files.length > 0) formData.set("end_image", endImageInput.files[0]);

    setJobLock(true);
    statusP.hidden = false;
    statusP.textContent = "Starting...";

    const res = await fetch(`/api/reprocess/${encodeURIComponent(job.name)}`, { method: "POST", body: formData });
    if (!res.ok) {
      statusP.textContent = `Error: ${await res.text()}`;
      setJobLock(false);
      return;
    }
    const { job_id } = await res.json();
    statusP.textContent = "Started - see progress below.";
    statusSection.hidden = false;
    downloads.innerHTML = "";
    videoPreview.hidden = true;
    videoPreview.removeAttribute("src");
    previewVersionPicker.hidden = true;
    previewVersionPicker.innerHTML = "";
    statusText.textContent = "Reprocessing...";
    watchJob(job_id);
  });

  return card;
}

function watchJob(jobId) {
  setJobLock(true);
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${window.location.host}/api/jobs/${jobId}/ws`);

  ws.onmessage = (event) => {
    const data = JSON.parse(event.data);
    statusText.textContent = `${data.status} - ${data.stage}`;

    if (data.status === "failed") {
      statusText.textContent = `Failed: ${data.error}`;
      setJobLock(false);
    }

    if (data.status === "completed") {
      setJobLock(false);
      downloads.innerHTML = "";
      // The MP4s (and the CDG zip) are what gets downloaded; the separated
      // audio is not listed (user, 2026-12-19).
      for (const kind of data.outputs) {
        if (kind.startsWith("audio_")) continue;
        const a = document.createElement("a");
        a.href = `/api/jobs/${jobId}/download/${kind}`;
        a.textContent = `Download: ${OUTPUT_LABELS[kind] || kind}`;
        a.className = "block text-sm text-sky-400 hover:text-sky-300";
        downloads.appendChild(a);
      }

      buildPreviewPicker(jobId, data.outputs);
    }
  };

  ws.onerror = () => {
    statusText.textContent = "Connection error - reload to check status";
  };
}
