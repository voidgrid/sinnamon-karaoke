// Lyric timing editor: play the song, watch the lyrics light up word by word
// exactly as the video will show them, and drag the word edges on a waveform
// to fix the timing. Changes are saved to the job's cached .ass file; the
// "Regenerate video" button renders them.
//
// Data comes from GET /api/reprocess/<name>/timing. Each line has `words`,
// each with its own start and end in absolute seconds. Words normally touch
// (one word's end is the next one's start), but there can be a gap between
// them: that only changes the colouring while the line is sung. A line's own
// start is when it appears on screen, before its first word is sung.
function buildTimingEditor(job, onRegenerate) {
  const base = `/api/reprocess/${encodeURIComponent(job.name)}`;
  const panel = document.createElement("div");
  panel.className = "mt-3 border-t border-slate-800 pt-3";

  const toggleBtn = document.createElement("button");
  toggleBtn.type = "button";
  toggleBtn.textContent = "Edit lyric timing ▾";
  toggleBtn.className = "text-sm font-medium text-sky-400 hover:text-sky-300";

  const body = document.createElement("div");
  body.hidden = true;
  // The editor fills the screen: lyrics list on top, vocal waveform below.
  body.className = "bg-slate-950";
  body.style.cssText =
    "position:fixed;inset:0;z-index:50;display:flex;flex-direction:column;gap:8px;padding:12px;overflow:hidden";

  const btn = (label, primary) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.className = primary
      ? "rounded-md bg-sky-500 px-3 py-1.5 text-sm font-semibold text-slate-950 hover:bg-sky-400 disabled:cursor-not-allowed disabled:opacity-50"
      : "rounded-md bg-slate-800 px-3 py-1.5 text-sm font-medium text-slate-100 hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50";
    return b;
  };

  // Lyrics as the singer sees them, with the highlight following the audio.
  const preview = document.createElement("div");
  preview.className = "rounded-md border border-slate-800 bg-black px-4 py-3 text-center";
  const currentEl = document.createElement("div");
  currentEl.style.cssText = "font-size:1.5rem;font-weight:700;min-height:2rem;line-height:2rem";
  const nextEl = document.createElement("div");
  nextEl.className = "mt-2 text-slate-500";
  nextEl.style.cssText = "font-size:1rem;min-height:1.4rem";
  preview.append(currentEl, nextEl);

  const canvas = document.createElement("canvas");
  canvas.className = "w-full rounded-md border border-slate-800 bg-slate-950";
  canvas.style.height = "340px";
  canvas.style.cursor = "pointer";
  canvas.style.flex = "none";
  const scroll = document.createElement("input");
  scroll.type = "range";
  scroll.min = "0";
  scroll.step = "0.01";
  scroll.value = "0";
  scroll.className = "w-full";
  scroll.style.flex = "none";

  const audio = new Audio();
  audio.preload = "auto";

  const trackSelect = document.createElement("select");
  trackSelect.className = "rounded-md border border-slate-700 bg-slate-950 px-2 py-1.5 text-sm text-slate-100";
  const trackNames = {
    mix: "Full song",
    vocals: "Vocals only",
    lead: "Lead vocals",
    backing: "Backing vocals",
    instrumental: "Instrumental",
  };

  // Playback speed, to make fast passages easier to time. Only the player is
  // slowed (pitch is kept); the audio itself and the saved times are unchanged.
  const speedSelect = document.createElement("select");
  speedSelect.className = trackSelect.className;
  speedSelect.title = "Playback speed";
  for (const [value, label] of [["1", "Full speed"], ["0.5", "½ speed"], ["0.25", "¼ speed"]]) {
    const o = document.createElement("option");
    o.value = value;
    o.textContent = label;
    speedSelect.appendChild(o);
  }
  // defaultPlaybackRate too: loading another track resets playbackRate to it.
  speedSelect.addEventListener("change", () => {
    audio.defaultPlaybackRate = audio.playbackRate = Number(speedSelect.value);
    speedSelect.blur(); // keep Space and S / E for the editor
  });

  const playBtn = btn("Play");
  const timeEl = document.createElement("span");
  timeEl.className = "text-sm tabular-nums text-slate-300";
  const zoomOut = btn("−");
  const zoomIn = btn("+");
  const closeBtn = btn("Close");
  const startNow = btn("Word starts now (S)");
  const endNow = btn("Word ends now (E)");
  const saveBtn = btn("Save changes");
  const regenBtn = btn("Regenerate video", true);
  const controls = document.createElement("div");
  controls.className = "flex flex-wrap items-center gap-2";
  controls.append(trackSelect, speedSelect, playBtn, timeEl, zoomOut, zoomIn, startNow, endNow, saveBtn, regenBtn, closeBtn);

  const info = document.createElement("span");
  info.className = "text-sm tabular-nums text-sky-300";
  controls.append(info);
  const status = document.createElement("p");
  status.className = "text-xs text-slate-400";
  status.textContent = "Drag a word edge to set it on its own (that opens a gap); Shift-drag moves the shared edge of two touching words together. Or play and press S / E.";

  const lineList = document.createElement("div");
  lineList.className = "overflow-y-auto rounded-md border border-slate-800 bg-slate-900 text-center";
  lineList.style.cssText = "flex:1 1 0;min-height:0;font-size:1rem";

  body.append(lineList, preview, canvas, scroll, controls, status);
  panel.append(toggleBtn, body);

  let lines = [];
  const dirty = new Set();
  let peaks = null; // max |sample| per 10 ms
  let viewStart = 0;
  let viewSpan = 6;
  let selected = null; // {line, word}
  let drag = null; // {line, k}
  let stopAt = null; // where to pause when playing a single word
  let loaded = false;
  let previewLine = -2;
  let wordEls = [];
  let rowEls = [];
  const PPS = 200; // waveform peaks per second
  let peakMax = 1;
  let pcm = null; // the decoded samples, drawn directly when zoomed in
  let pcmRate = 44100;

  // ---------- helpers
  const touching = (l, i) => i > 0 && Math.abs(l.words[i].start - l.words[i - 1].end) < 0.005;
  const lastEnd = (l) => l.words[l.words.length - 1].end;
  const now = () => audio.currentTime || 0;
  const fmt = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(2).padStart(5, "0")}`;
  const cssWidth = () => canvas.getBoundingClientRect().width;
  const xOf = (t) => ((t - viewStart) / viewSpan) * cssWidth();
  const tOf = (x) => viewStart + (x / cssWidth()) * viewSpan;

  function markDirty(li) {
    dirty.add(li);
    saveBtn.textContent = `Save changes (${dirty.size})`;
  }

  // Moves one edge of a word ("start" or "end"), keeping words in order and
  // not overlapping. When `joint` is set and the edge touches its neighbour's
  // edge, both move together (the usual case); otherwise only this edge moves,
  // which leaves or changes a gap. The first word's start may pass the line's
  // appear time (the line then appears earlier); the last end may pass the
  // line's end (the line stays longer).
  function setEdge(li, wi, edge, t, joint) {
    const l = lines[li];
    const w = l.words;
    const MIN = 0.02;
    t = Math.max(0, t);
    if (edge === "start") {
      const prev = wi > 0 ? w[wi - 1] : null;
      const pull = joint && touching(l, wi);
      t = Math.min(t, w[wi].end - MIN);
      if (prev) t = Math.max(t, pull ? prev.start + MIN : prev.end);
      if (pull) prev.end = t;
      w[wi].start = t;
      if (wi === 0 && t < l.start) l.start = t;
    } else {
      const next = wi < w.length - 1 ? w[wi + 1] : null;
      const pull = joint && next && touching(l, wi + 1);
      t = Math.max(t, w[wi].start + MIN);
      if (next) t = Math.min(t, pull ? next.end - MIN : next.start);
      if (pull) next.start = t;
      w[wi].end = t;
      if (wi === w.length - 1) l.end = Math.max(l.end, t);
    }
    markDirty(li);
  }

  // ---------- waveform
  async function loadAudio() {
    status.textContent = "Loading audio...";
    peaks = null;
    audio.src = `${base}/audio?track=${trackSelect.value}`;
    const res = await fetch(audio.src);
    if (!res.ok) {
      status.textContent = `Could not load audio: ${await res.text()}`;
      return;
    }
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const buffer = await ctx.decodeAudioData(await res.arrayBuffer());
    ctx.close();
    const data = buffer.getChannelData(0);
    pcm = data;
    pcmRate = buffer.sampleRate;
    const per = Math.max(1, Math.floor(buffer.sampleRate / PPS));
    peaks = new Float32Array(Math.ceil(data.length / per));
    for (let i = 0; i < peaks.length; i++) {
      let m = 0;
      const end = Math.min(data.length, (i + 1) * per);
      for (let j = i * per; j < end; j++) m = Math.max(m, Math.abs(data[j]));
      peaks[i] = m;
    }
    peakMax = Math.max(0.01, peaks.reduce((a, b) => (b > a ? b : a), 0));
    scroll.max = String(Math.max(0, buffer.duration - viewSpan));
    status.textContent = "Drag a word edge to set it on its own (that opens a gap); Shift-drag moves the shared edge of two touching words together. Or play and press S / E.";
    draw();
  }

  function draw() {
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (canvas.width !== Math.round(rect.width * dpr) || canvas.height !== Math.round(rect.height * dpr)) {
      canvas.width = Math.round(rect.width * dpr);
      canvas.height = Math.round(rect.height * dpr);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const W = rect.width;
    const H = rect.height;
    ctx.fillStyle = "#0f172a";
    ctx.fillRect(0, 0, W, H);

    const laneTop = 4;
    const laneH = 18;
    const pillTop = laneTop + laneH + 4;
    const pillH = 34;
    const waveTop = pillTop + pillH + 8;
    const waveBottom = H - 22;
    const mid = (waveTop + waveBottom) / 2;
    const half = (waveBottom - waveTop) / 2;
    const vis = (l) => lastEnd(l) >= viewStart && l.words[0].start <= viewStart + viewSpan;

    // Line lane: each lyric line as a bar with its text, so you can see which
    // words belong together and where one line ends and the next begins.
    ctx.font = "12px sans-serif";
    ctx.textBaseline = "middle";
    lines.forEach((l, li) => {
      if (!vis(l)) return;
      const x0 = xOf(l.words[0].start);
      const x1 = xOf(lastEnd(l));
      ctx.fillStyle = li === previewLine ? "#0369a1" : "#334155";
      ctx.beginPath();
      ctx.roundRect(x0, laneTop, Math.max(2, x1 - x0 - 2), laneH, 4);
      ctx.fill();
      ctx.save();
      ctx.beginPath();
      ctx.rect(x0, laneTop, Math.max(0, x1 - x0 - 2), laneH);
      ctx.clip();
      ctx.fillStyle = "#e2e8f0";
      ctx.fillText(`${li + 1}  ${l.text}`, Math.max(x0, 0) + 6, laneTop + laneH / 2);
      ctx.restore();
    });

    // Each word's span is tinted behind the waveform; gaps stay dark.
    lines.forEach((l, li) => {
      if (!vis(l)) return;
      l.words.forEach((w, i) => {
        const isSel = selected && selected.line === li && selected.word === i;
        ctx.fillStyle = isSel ? "rgba(56,189,248,0.38)" : "rgba(134,239,172,0.28)";
        ctx.fillRect(xOf(w.start), waveTop, Math.max(1, xOf(w.end) - xOf(w.start) - 1), waveBottom - waveTop);
      });
    });

    if (peaks && pcm) {
      // The real waveform: for each pixel, the lowest and highest sample in
      // its slice of time. Zoomed in past one sample per pixel, the samples
      // themselves are joined by a line, so it never turns into blocks.
      const scale = half / peakMax;
      const perPx = (viewSpan / W) * pcmRate;
      ctx.fillStyle = "#22c55e";
      ctx.strokeStyle = "#22c55e";
      ctx.lineWidth = 1.5;
      if (perPx < 1.5) {
        ctx.beginPath();
        const first = Math.max(0, Math.floor(viewStart * pcmRate) - 1);
        const last = Math.min(pcm.length - 1, Math.ceil((viewStart + viewSpan) * pcmRate) + 1);
        for (let i = first; i <= last; i++) {
          const x = xOf(i / pcmRate);
          const y = mid - pcm[i] * scale;
          if (i === first) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      } else if (viewSpan <= 30) {
        for (let x = 0; x < W; x++) {
          const i0 = Math.max(0, Math.floor(tOf(x) * pcmRate));
          const i1 = Math.min(pcm.length, Math.max(i0 + 1, Math.floor(tOf(x + 1) * pcmRate)));
          let lo = 0;
          let hi = 0;
          for (let i = i0; i < i1; i++) {
            const v = pcm[i];
            if (v < lo) lo = v;
            if (v > hi) hi = v;
          }
          const top = mid - hi * scale;
          ctx.fillRect(x, top, 1, Math.max(1, mid - lo * scale - top));
        }
      } else {
        for (let x = 0; x < W; x++) {
          const i0 = Math.floor(tOf(x) * PPS);
          const i1 = Math.max(i0 + 1, Math.floor(tOf(x + 1) * PPS));
          let m = 0;
          for (let i = Math.max(0, i0); i < Math.min(peaks.length, i1); i++) m = Math.max(m, peaks[i]);
          const h = Math.max(1, m * scale);
          ctx.fillRect(x, mid - h, 1, h * 2);
        }
      }
      // The zero line.
      ctx.fillStyle = "rgba(34,197,94,0.35)";
      ctx.fillRect(0, mid, W, 1);
    }

    // Time ruler: a tick every step seconds, at least 70 px apart.
    const steps = [0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60];
    const step = steps.find((s) => (s / viewSpan) * W >= 70) || 60;
    ctx.fillStyle = "#94a3b8";
    ctx.font = "10px sans-serif";
    ctx.textBaseline = "top";
    for (let s = Math.ceil(viewStart / step) * step; s < viewStart + viewSpan; s += step) {
      const x = xOf(s);
      ctx.fillRect(x, waveBottom, 1, 5);
      ctx.fillText(fmt(s), x + 3, waveBottom + 6);
    }

    // Word pills above the waveform.
    ctx.font = "15px sans-serif";
    ctx.textBaseline = "middle";
    const tNow = now();
    lines.forEach((l, li) => {
      if (!vis(l)) return;
      l.words.forEach((w, i) => {
        const x0 = xOf(w.start);
        const x1 = xOf(w.end);
        const wd = Math.max(2, x1 - x0 - 2);
        const isSel = selected && selected.line === li && selected.word === i;
        const live = tNow >= w.start && tNow < w.end;
        ctx.fillStyle = isSel ? "#38bdf8" : live ? "#4ade80" : "#f8fafc";
        ctx.beginPath();
        ctx.roundRect(x0, pillTop, wd, pillH, 12);
        ctx.fill();
        ctx.save();
        ctx.beginPath();
        ctx.rect(x0 + 6, pillTop, Math.max(0, wd - 12), pillH);
        ctx.clip();
        ctx.fillStyle = "#0f172a";
        ctx.textAlign = wd - 12 > ctx.measureText(w.text).width ? "center" : "left";
        ctx.fillText(w.text, ctx.textAlign === "center" ? x0 + wd / 2 : x0 + 6, pillTop + pillH / 2);
        ctx.restore();
      });
      // Handles: amber = a word's start (or an edge shared with its
      // neighbour), teal = a word's end that stands alone (a gap follows).
      ctx.lineWidth = 2;
      l.words.forEach((w, i) => {
        ctx.strokeStyle = "#f59e0b";
        let x = xOf(w.start);
        ctx.beginPath();
        ctx.moveTo(x, pillTop);
        ctx.lineTo(x, waveBottom);
        ctx.stroke();
        if (i === l.words.length - 1 || !touching(l, i + 1)) {
          ctx.strokeStyle = "#2dd4bf";
          x = xOf(w.end);
          ctx.beginPath();
          ctx.moveTo(x, pillTop);
          ctx.lineTo(x, waveBottom);
          ctx.stroke();
        }
      });
    });
    ctx.textAlign = "left";

    // Playhead.
    const px = xOf(now());
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(px, 0);
    ctx.lineTo(px, H);
    ctx.stroke();
  }

  // ---------- lyrics preview
  function renderPreviewLine(el, l, big) {
    el.innerHTML = "";
    if (!l) return [];
    const els = [];
    l.words.forEach((w, wi) => {
      const s = document.createElement("span");
      s.textContent = w.text + " ";
      s.style.whiteSpace = "pre-wrap";
      if (big) {
        s.style.color = "transparent";
        s.style.webkitBackgroundClip = "text";
        s.style.backgroundClip = "text";
      }
      el.appendChild(s);
      els.push({ el: s, i: wi });
    });
    return els;
  }

  function updatePreview() {
    const t = now();
    // The line being sung; between lines, the one coming up.
    let show = lines.findIndex((l) => l.words[0].start <= t && t <= lastEnd(l));
    if (show < 0) show = lines.findIndex((l) => l.words[0].start > t);
    if (show !== previewLine) {
      previewLine = show;
      wordEls = renderPreviewLine(currentEl, lines[show], true);
      renderPreviewLine(nextEl, lines[show + 1], false);
      rowEls.forEach((r, i) => {
        r.style.background = i === show ? "#0c4a6e" : "";
        if (i !== show) r.children[1].querySelectorAll("span").forEach((x) => (x.style.cssText = "padding:0 2px;border-radius:3px"));
      });
      if (rowEls[show]) rowEls[show].scrollIntoView({ block: "center" });
      Array.from(nextEl.children).forEach((s) => (s.style.color = "inherit"));
    }
    const l = lines[show];
    if (!l) return;
    wordEls.forEach(({ el, i }) => {
      const a = l.words[i].start;
      const b = l.words[i].end;
      const p = Math.min(1, Math.max(0, (t - a) / Math.max(0.01, b - a)));
      el.style.backgroundImage = `linear-gradient(90deg, #38bdf8 ${p * 100}%, #e2e8f0 ${p * 100}%)`;
    });
  }

  // In the lyrics list: the word being sung is green, sung words fade.
  function highlightRowWords() {
    const t = now();
    const li = previewLine;
    if (li < 0 || !rowEls[li]) return;
    const spans = rowEls[li].children[1].querySelectorAll("span");
    lines[li].words.forEach((w, i) => {
      const live = t >= w.start && t < w.end;
      spans[i].style.background = live ? "#4ade80" : "";
      spans[i].style.color = live ? "#022c22" : t >= w.end ? "#64748b" : "";
    });
  }

  function refresh() {
    timeEl.textContent = fmt(now());
    if (!audio.paused) {
      const t = now();
      if (t > viewStart + viewSpan * 0.85 || t < viewStart) viewStart = Math.max(0, t - viewSpan * 0.2);
    }
    scroll.value = String(viewStart);
    highlightRowWords();
    if (selected && lines[selected.line]) {
      const w = lines[selected.line].words[selected.word];
      info.textContent = `"${w.text}"  ${fmt(w.start)} – ${fmt(w.end)}  (${(w.end - w.start).toFixed(2)} s)`;
    }
    updatePreview();
    draw();
  }

  function loop() {
    if (stopAt !== null && now() >= stopAt) {
      stopAt = null;
      audio.pause();
    }
    refresh();
    if (!audio.paused) requestAnimationFrame(loop);
  }

  // ---------- interaction
  // Plays one word, from its start to its end, then pauses. A word too short to
  // hear gets a tenth of a second.
  function playWord(li, wi) {
    const w = lines[li].words[wi];
    const wasPaused = audio.paused;
    selected = { line: li, word: wi };
    audio.currentTime = w.start;
    stopAt = Math.max(w.end, w.start + 0.1);
    if (wasPaused) {
      audio.play();
      loop();
    }
  }

  function hit(x) {
    const t = tOf(x);
    // Edges first (within 6 px, the nearest wins), then the word under the cursor.
    let best = null;
    lines.forEach((l, li) => {
      l.words.forEach((w, wi) => {
        for (const edge of ["start", "end"]) {
          if (edge === "end" && wi < l.words.length - 1 && touching(l, wi + 1)) continue; // shared: the next start
          const d = Math.abs(xOf(w[edge]) - x);
          if (d <= 6 && (!best || d < best.d)) {
            best = { d, line: li, word: wi, edge };
            // Two words share this point: it can be either one's edge.
            if (edge === "start" && touching(l, wi)) best.alt = { line: li, word: wi - 1, edge: "end" };
          }
        }
      });
    });
    if (best) return { handle: best };
    for (let li = 0; li < lines.length; li++) {
      const l = lines[li];
      for (let wi = 0; wi < l.words.length; wi++) {
        if (t >= l.words[wi].start && t < l.words[wi].end) return { word: { line: li, word: wi } };
      }
    }
    return {};
  }

  canvas.addEventListener("mousedown", (e) => {
    const x = e.clientX - canvas.getBoundingClientRect().left;
    const h = hit(x);
    if (h.handle) {
      drag = { ...h.handle, x0: x, decided: !h.handle.alt };
      selected = { line: drag.line, word: drag.word };
    } else if (h.word) {
      playWord(h.word.line, h.word.word);
    } else {
      audio.currentTime = Math.max(0, tOf(x));
    }
    refresh();
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    const x = e.clientX - canvas.getBoundingClientRect().left;
    // On a shared edge, the direction you pull picks the word: pulling left
    // moves the earlier word's end, pulling right the later word's start, so
    // either way a gap opens between them. Shift moves both together.
    if (!drag.decided && Math.abs(x - drag.x0) >= 2) {
      drag.decided = true;
      if (x < drag.x0 && !e.shiftKey) Object.assign(drag, drag.alt);
      selected = { line: drag.line, word: drag.word };
    }
    if (!drag.decided) return;
    setEdge(drag.line, drag.word, drag.edge, tOf(x), e.shiftKey);
    refresh();
  });
  window.addEventListener("mouseup", () => {
    drag = null;
  });
  const duration = () => (peaks ? peaks.length / PPS : 600);
  function setView(start, span) {
    viewSpan = Math.min(120, Math.max(0.5, span));
    viewStart = Math.max(0, Math.min(start, Math.max(0, duration() - viewSpan)));
    scroll.max = String(Math.max(0, duration() - viewSpan));
    refresh();
  }
  function zoomAt(factor, t) {
    const span = Math.min(120, Math.max(0.5, viewSpan * factor));
    setView(t - ((t - viewStart) * span) / viewSpan, span);
  }
  // Wheel zooms around the pointer; Shift-wheel scrolls along the song.
  canvas.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      if (e.shiftKey) setView(viewStart + (e.deltaY / 100) * viewSpan * 0.2, viewSpan);
      else zoomAt(e.deltaY > 0 ? 1.25 : 0.8, tOf(e.clientX - canvas.getBoundingClientRect().left));
    },
    { passive: false },
  );
  scroll.addEventListener("input", () => setView(parseFloat(scroll.value), viewSpan));
  window.addEventListener("resize", () => !body.hidden && refresh());

  function setSelectedStart() {
    if (!selected) return;
    setEdge(selected.line, selected.word, "start", now(), false);
    refresh();
  }
  function setSelectedEnd() {
    if (!selected) return;
    setEdge(selected.line, selected.word, "end", now(), false);
    refresh();
  }
  startNow.addEventListener("click", setSelectedStart);
  endNow.addEventListener("click", setSelectedEnd);

  document.addEventListener("keydown", (e) => {
    if (body.hidden || /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName)) return;
    if (e.code === "Space") {
      e.preventDefault();
      togglePlay();
    } else if (e.key === "Escape") closeEditor();
    else if (e.key === "+" || e.key === "=") zoomAt(1 / 1.5, now());
    else if (e.key === "-") zoomAt(1.5, now());
    else if (e.key === "s" || e.key === "S") setSelectedStart();
    else if (e.key === "e" || e.key === "E") setSelectedEnd();
  });

  function togglePlay() {
    stopAt = null;
    if (audio.paused) {
      audio.play();
      loop();
    } else {
      audio.pause();
    }
  }
  playBtn.addEventListener("click", togglePlay);
  audio.addEventListener("play", () => (playBtn.textContent = "Pause"));
  audio.addEventListener("pause", () => {
    stopAt = null;
    playBtn.textContent = "Play";
    refresh();
  });
  audio.addEventListener("seeked", refresh);
  zoomIn.addEventListener("click", () => zoomAt(1 / 1.5, now()));
  zoomOut.addEventListener("click", () => zoomAt(1.5, now()));
  function closeEditor() {
    audio.pause();
    body.hidden = true;
    toggleBtn.textContent = "Edit lyric timing ▾";
  }
  closeBtn.addEventListener("click", closeEditor);
  trackSelect.addEventListener("change", () => {
    trackSelect.blur();
    const t = now();
    const wasPlaying = !audio.paused;
    loadAudio().then(() => {
      audio.currentTime = t;
      if (wasPlaying) togglePlay();
    });
  });

  saveBtn.addEventListener("click", async () => {
    if (dirty.size === 0) return;
    saveBtn.disabled = true;
    const edits = Array.from(dirty).map((li) => {
      const l = lines[li];
      return {
        index: l.index,
        start: l.start,
        end: l.end,
        words: l.words.map((w) => ({ start: w.start, end: w.end })),
      };
    });
    const res = await fetch(`${base}/timing`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ lines: edits }),
    });
    saveBtn.disabled = false;
    if (!res.ok) {
      status.textContent = `Save failed: ${await res.text()}`;
      return;
    }
    dirty.clear();
    saveBtn.textContent = "Save changes";
    status.textContent = "Saved. Press Regenerate video to render it.";
  });

  regenBtn.addEventListener("click", async () => {
    if (dirty.size > 0) {
      status.textContent = "Save your changes first.";
      return;
    }
    audio.pause();
    onRegenerate();
  });

  // ---------- load
  async function load() {
    status.textContent = "Loading...";
    const res = await fetch(`${base}/timing`);
    if (!res.ok) {
      status.textContent = `Error loading timing: ${await res.text()}`;
      return;
    }
    const data = await res.json();
    lines = data.lines;
    trackSelect.innerHTML = "";
    data.tracks.forEach((key) => {
      const o = document.createElement("option");
      o.value = key;
      o.textContent = trackNames[key] || key;
      trackSelect.appendChild(o);
    });
    if (data.tracks.includes("vocals")) trackSelect.value = "vocals";
    lines.forEach((l, li) => {
      // A long silence between lines (an instrumental break) gets a blank row.
      if (li > 0 && l.words[0].start - lastEnd(lines[li - 1]) > 5) {
        const gap = document.createElement("div");
        gap.style.height = "2.2rem";
        gap.className = "border-b border-slate-800 text-xs text-slate-600";
        gap.textContent = `· · ·  ${(l.words[0].start - lastEnd(lines[li - 1])).toFixed(0)} s instrumental  · · ·`;
        lineList.appendChild(gap);
      }
      const row = document.createElement("div");
      row.className = "flex cursor-pointer items-center border-b border-slate-800 px-2 py-1.5 text-slate-200 hover:bg-slate-800";
      const num = document.createElement("span");
      num.textContent = li + 1;
      num.className = "rounded bg-slate-700 px-1.5 text-xs text-slate-300";
      num.style.cssText = "min-width:2rem;text-align:center";
      const txt = document.createElement("span");
      txt.style.cssText = "flex:1;text-align:center";
      l.words.forEach((w, wi) => {
        const sp = document.createElement("span");
        sp.textContent = w.text;
        sp.style.cssText = "padding:0 2px;border-radius:3px";
        sp.title = "Play this word";
        sp.addEventListener("click", (e) => {
          e.stopPropagation(); // not the row's "jump to this line"
          setView(w.start - viewSpan * 0.2, viewSpan);
          playWord(li, wi);
        });
        txt.append(sp, wi < l.words.length - 1 ? " " : "");
      });
      const tm = document.createElement("span");
      tm.textContent = fmt(l.words[0].start);
      tm.className = "text-xs tabular-nums text-slate-500";
      row.append(num, txt, tm);
      row.addEventListener("click", () => {
        selected = { line: li, word: 0 };
        audio.currentTime = Math.max(0, l.words[0].start - 1);
        setView(l.words[0].start - viewSpan * 0.2, viewSpan);
      });
      lineList.appendChild(row);
      rowEls.push(row);
    });
    loaded = true;
    await loadAudio();
    // Start at the first word, not in the silence before it.
    if (lines.length) {
      audio.currentTime = Math.max(0, lines[0].words[0].start - 1);
      setView(lines[0].words[0].start - viewSpan * 0.2, viewSpan);
    }
    refresh();
  }

  toggleBtn.addEventListener("click", async () => {
    body.hidden = !body.hidden;
    toggleBtn.textContent = `Edit lyric timing ${body.hidden ? "▾" : "▴"}`;
    if (body.hidden) audio.pause();
    else if (!loaded) await load();
    else refresh();
  });

  return panel;
}
