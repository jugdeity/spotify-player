const $ = id => document.getElementById(id);
const api = () => window.pywebview && window.pywebview.api;
const GB = 1024 ** 3;
const fmt = b => b >= 1024 ** 4 ? (b / 1024 ** 4).toFixed(2) + " TB" : b >= GB * 100 ? Math.round(b / GB) + " GB" : b >= GB ? (b / GB).toFixed(1) + " GB" : Math.round(b / 1024 ** 2) + " MB";
const spd = b => b >= 1024 ** 2 ? (b / 1024 ** 2).toFixed(1) + " MB/s" : b >= 1024 ? Math.round(b / 1024) + " KB/s" : b + " B/s";
const IC = {
  claude: `<img src="claude.svg" class="ic-claude">`,
  codex: `<svg viewBox="0 0 24 24" fill="none" stroke="#e5e7eb" stroke-width="2.6" stroke-linecap="round"><path d="M4 7l5 5-5 5M12 18h8"/></svg>`,
};
const COLOR = { claude: "#d97757", codex: "#e5e7eb" };

// 歌名：最多显示约三个中文字宽（42px），多余的用小号省略号
let shownTitle = null;
function setTitle(text) {
  if (text === shownTitle) return;
  shownTitle = text;
  const el = $("title"), MAX = 42;
  el.innerHTML = "<span></span>";
  const s = el.firstChild;
  s.textContent = text;
  if (s.offsetWidth > MAX) {
    const ch = Array.from(text);
    let n = ch.length;
    while (n > 1) { s.textContent = ch.slice(0, n).join(""); if (s.offsetWidth <= MAX) break; n--; }
    s.insertAdjacentHTML("beforeend", "<small>…</small>");
  }
}

// 歌手：放不下时无缝循环滚动；只在变化时重建
let shownArtist = null;
function setArtist(text) {
  if (text === shownArtist) return;
  shownArtist = text;
  const el = $("artist");
  el.classList.remove("roll");
  el.innerHTML = "<span></span>";
  el.firstChild.textContent = text;
  const w = el.firstChild.offsetWidth;
  if (w > el.clientWidth) {
    el.firstChild.textContent = text + "　　" + text + "　　";
    el.style.setProperty("--ad", ((w + 28) / 22) + "s");
    el.classList.add("roll");
  }
}

// 歌词：只在句子变化时重建；超出框宽则在框内来回滚动
let shownLrc = null;
function setLyric(text) {
  text = text || "";
  if (text === shownLrc) return;
  shownLrc = text;
  const el = $("lrc");
  el.querySelectorAll("span").forEach(o => { o.className = "out"; setTimeout(() => o.remove(), 320); });  // 旧句淡出
  if (!text) return;
  const s = document.createElement("span");
  s.textContent = text;
  el.appendChild(s);
}

const coverBox = $("cover"), idleCover = coverBox.firstElementChild;
const missingCover = document.createElement("span");
missingCover.setAttribute("aria-hidden", "true");
const coverCache = new Map();
function decodeCover(url) {
  let decoded = coverCache.get(url);
  if (decoded) coverCache.delete(url);
  else {
    const image = new Image();
    image.alt = "";
    image.src = url;
    decoded = image.decode().then(() => image, () => {
      setTimeout(() => { if (coverCache.get(url) === decoded) coverCache.delete(url); }, 10000);
      return null;
    });
  }
  coverCache.set(url, decoded);
  if (coverCache.size > 8) coverCache.delete(coverCache.keys().next().value);
  return decoded;
}

let activeTrack, coverTimer;
function presentTrack(track, image) {
  if (track !== activeTrack) return;
  clearTimeout(coverTimer);
  const art = image || (track.media ? missingCover : idleCover);
  if (art === missingCover) missingCover.textContent = Array.from(track.media.title?.trim() || "♪")[0];
  if (coverBox.firstElementChild !== art) coverBox.replaceChildren(art);
  coverBox.classList.toggle("has", art !== idleCover);
  if (!track.visible) {
    track.visible = true;
    paintMedia(track.media);
  }
}

const trackKey = m => m && JSON.stringify([m.app, m.title, m.artist]);
function updateTrack(m, read) {
  const key = trackKey(m);
  if (!activeTrack || activeTrack.key !== key) {
    clearTimeout(coverTimer);
    const track = activeTrack = {key, media: m, coverAfterRead: 0};
    paintSave();
    if (!m && coverBox.firstElementChild === idleCover) presentTrack(track, null);
    else coverTimer = setTimeout(() => presentTrack(track, null), m ? 250 : 1000);
  } else {
    // 查询开始后事件可能已带来更新的封面，只补齐这次查到的其他字段。
    if (m && activeTrack.media.cover && (!m.cover || read <= activeTrack.coverAfterRead)) {
      m.cover = activeTrack.media.cover;
      m.cover_pending = false;
    }
    activeTrack.media = m;
    if (activeTrack.visible) paintMedia(m);
  }
  updateCover(activeTrack);
  for (const url of (m?.preload_covers || []).slice(0, 3)) {
    if (url) decodeCover(url);
  }
}

function updateCover(track) {
  const m = track.media;
  if (m?.cover) {
    const decoded = decodeCover(m.cover);
    if (track.decoding !== decoded) {
      track.decoding = decoded;
      decoded.then(image => {
        if (track.decoding === decoded) presentTrack(track, image);
      });
    }
  } else if (m?.cover_pending === false && track.decoding !== null) {
    track.decoding = null;
    presentTrack(track, null);
  }
}

const transport = createSpotifyButtons();
transport.setAttribute("aria-label", "播放控件");
$("pill").append(transport);
const saveButton = transport.querySelector('[data-act="save"]');
const playButton = transport.querySelector('[data-act="toggle"]');
let spotifySong = null, playlistMember = null, saving = false, noticeUntil = 0, noticeSong = null;
let mediaRead = 0, appliedMediaRead = 0, pendingMedia;

function paintSave() {
  const saved = !!spotifySong && playlistMember === true;
  transport.classList.toggle("saved", saved);
  saveButton.disabled = !activeTrack?.visible || !spotifySong || saving || saved;
  saveButton.setAttribute("aria-busy", String(saving));
  saveButton.setAttribute("aria-pressed", spotifySong && playlistMember === null ? "mixed" : String(saved));
  saveButton.title = !spotifySong ? "请先在 Spotify 播放一首歌" : saved ? "已加入 Jugdeity" :
    playlistMember === false ? "加入我的 Spotify 歌单 Jugdeity" : "核对并加入 Jugdeity";
  saveButton.setAttribute("aria-label", saveButton.title);
}
function paintPlaying(playing) {
  transport.classList.toggle("playing", playing);
  playButton.title = playing ? "暂停" : "播放";
  playButton.setAttribute("aria-label", playButton.title);
}
function paintMedia(m) {
  const previousKey = spotifySong?.key;
  spotifySong = m && /spotify/i.test(m.app || "") && m.title && m.artist
    ? { title: m.title, artist: m.artist, key: JSON.stringify([m.title, m.artist]) } : null;
  if (!saving || previousKey !== spotifySong?.key)
    playlistMember = spotifySong && typeof m.playlist_member === "boolean" ? m.playlist_member : null;
  if (noticeSong && noticeSong !== spotifySong?.key) { noticeSong = null; noticeUntil = 0; }
  paintSave();
  if (Date.now() >= noticeUntil) setLyric(m?.lyric || "");
  if (!m) { setTitle("未在播放"); $("artist").style.display = ""; setArtist("打开 Spotify"); paintPlaying(false); return; }
  setTitle(m.title || "未知歌曲");
  $("artist").style.display = m.artist ? "" : "none";
  setArtist(m.artist || "");
  paintPlaying(!!m.playing);
}

function refreshMedia() {
  pendingMedia ??= readMedia().finally(() => { pendingMedia = null; });
  return pendingMedia;
}

async function refreshMediaAfterCurrent() {
  await pendingMedia;
  return refreshMedia();
}

async function readMedia() {
  const read = ++mediaRead;
  let m;
  try {
    const response = await fetch("/api/media", {signal: AbortSignal.timeout(6000)});
    if (!response.ok) return;
    m = await response.json();
  } catch { return; }
  if (read < appliedMediaRead) return;
  appliedMediaRead = read;
  updateTrack(m, read);
}

function onMediaChange(event) {
  let snapshot;
  try { snapshot = JSON.parse(event.data); } catch {}
  if (typeof snapshot?.title === "string" && snapshot.title && typeof snapshot.app === "string") {
    if (trackKey(snapshot) !== activeTrack?.key) {
      appliedMediaRead = ++mediaRead;
      updateTrack(snapshot, appliedMediaRead);
      refreshMediaAfterCurrent();
      return;
    } else if (snapshot.cover && snapshot.cover !== activeTrack.media.cover) {
      activeTrack.media = {...activeTrack.media, cover: snapshot.cover, cover_pending: false};
      activeTrack.coverAfterRead = mediaRead;
      updateCover(activeTrack);
    }
  }
  refreshMedia();
}

transport.addEventListener("click", async event => {
  const button = event.target.closest("[data-act]");
  if (!button) return;
  const action = button.dataset.act;
  if (action === "save") {
    if (!spotifySong || saving || button.disabled) return;
    const song = spotifySong;
    saving = true; paintSave();
    let notice;
    try {
      const result = await spotifyRequest("add", {title: song.title, artist: song.artist});
      if (["exists", "added"].includes(result.state)) {
        if (activeTrack?.visible && spotifySong?.key === song.key) {
          appliedMediaRead = ++mediaRead;
          playlistMember = true;
        }
        notice = "已在歌单 " + result.playlist;
      } else notice = "已提交，请在 Spotify 核对";
    } catch (error) { notice = error.message; }
    finally { saving = false; paintSave(); }
    if (activeTrack?.visible && spotifySong?.key === song.key) {
      noticeSong = song.key;
      noticeUntil = Date.now() + 4500;
      setLyric(notice); saveButton.title = notice;
    }
    return;
  }
  if (action === "toggle" || action === "next") {
    if (button.getAttribute("aria-disabled") === "true") return;
    button.setAttribute("aria-disabled", "true");
    try {
      const response = await fetch("/api/media/" + action, {method: "POST"});
      if (!response.ok || (await response.json())?.ok !== true) throw new Error();
    } catch {
      noticeSong = null;
      noticeUntil = Date.now() + 4500;
      setLyric(action === "next" ? "未确认切到下一首" : "播放控制失败，请重试");
    }
    // 丢弃指令结束前发起的查询，等新状态读回后再接受下一次点击。
    appliedMediaRead = mediaRead + 1;
    try { await refreshMediaAfterCurrent(); }
    finally { button.removeAttribute("aria-disabled"); }
    return;
  }
  fetch("/api/media/" + action, {method: "POST"}).then(refreshMedia);
});
paintSave();

// 展开面板中的订阅额度和网络流量。
const bar = (label, p, c, right) =>
  `<div class="bar" style="--p:${p};--c:${c}"><span>${label}</span><i><u></u></i><span>${right}</span></div>`;
const resetClock = new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"});
const escapeText = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
const renderedCards = new WeakMap();
function updateCard(element, markup) {
  if (renderedCards.get(element) === markup) return;
  element.innerHTML = markup;
  renderedCards.set(element, markup);
}
const readStatus = '<small class="read-status">上次读数</small>';
const quotaLeft = used => Number.isFinite(used) ? Math.max(0, Math.min(100, 100 - used)) : null;
function quotaRows(windows, color) {
  return windows.map(w => {
    const reset = w.resets_at ? `${w.reset_estimated ? "预计" : ""}北京时间 ${resetClock.format(new Date(w.resets_at * 1000))} 重置` : "重置时间待公布";
    const countdown = w.resets_at && w.left ? " · 剩余" + w.left.replace(/后重置$/, "") : "";
    const label = escapeText(w.label);
    const left = quotaLeft(w.used);
    const count = Number.isFinite(w.remaining_amount) ? `剩余 ${w.remaining_amount} 次` : "暂无额度数据";
    const meter = left === null
      ? `<div class="quota-count"><span>${label}</span><span>${count}</span></div>`
      : bar(label, left, color(left), `剩余 ${left}%`);
    return `<div>${meter}<small class="quota-reset">${reset}${countdown}</small></div>`;
  }).join("");
}
function agentCard(q) {
  const c = COLOR[q.key], windows = q.windows || [];
  const rows = quotaRows(windows, () => c);
  return `<div class="card"><div class="top"><div class="ring" style="--p:${quotaLeft(windows.at(-1)?.used) ?? 0};--c:${c}"><span class="${q.key === "claude" ? "ic-white" : ""}">${IC[q.key]}</span></div>
    <div class="m"><b>${q.name}</b>${readStatus}</div></div>${rows ? `<div class="bars">${rows}</div>` : `<small style="color:var(--sub)">暂无额度数据</small>`}</div>`;
}
const agyCard = $("antigravity"), agySelect = agyCard.querySelector("select");
let agyQuota = null;
function renderAntigravity(q) {
  agyQuota = q;
  agyCard.hidden = !q;
  if (!q) return;
  const groups = q.groups || [];
  const names = groups.map(g => g.name);
  if (names.length !== agySelect.length || names.some((name, i) => name !== agySelect.options[i].value)) {
    const previous = agySelect.value;
    agySelect.replaceChildren(...names.map(name => new Option(name, name)));
    if (names.includes(previous)) agySelect.value = previous;
  }
  agySelect.hidden = !names.length;
  const windows = groups[agySelect.selectedIndex]?.windows || [];
  const rows = quotaRows(windows, left => left <= 10 ? "var(--agy-warning)" : "linear-gradient(90deg,#4f8cff,#8b5cf6)");
  const percentages = windows.map(w => quotaLeft(w.used)).filter(left => left !== null);
  const lowest = percentages.length ? Math.min(...percentages) : null;
  const low = lowest !== null && lowest <= 10;
  const ring = agyCard.querySelector(".ring");
  ring.style.setProperty("--p", lowest ?? 0);
  ring.classList.toggle("warm", agySelect.value === "Claude and GPT models" || (low && agySelect.value !== "Gemini Models"));
  const reason = {loading: "正在查询", timeout: "查询超时", unavailable: "额度暂不可用", empty: "未返回可用额度", offline: "额度服务未连接",
    desktop_closed: "Antigravity 未打开，请启动应用并保持设置 → Models 页打开",
    desktop_waiting: "请保持 Antigravity 设置 → Models 页打开以显示额度",
    desktop_error: "暂时读不到额度，请检查 Antigravity 设置 → Models"}[q.status];
  const at = q.updated_at ? "北京时间 " + resetClock.format(new Date(q.updated_at * 1000)) : "";
  const sourceLabel = {desktop: "桌面读于", cli: "CLI 读于"}[q.source] || "更新于";
  const updated = reason ? [reason, at && "上次成功 " + at].filter(Boolean).join(" · ")
    : at && sourceLabel + at;
  const note = agyCard.querySelector(".quota-updated");
  if (note.textContent !== updated) note.textContent = updated;
  note.hidden = !rows;
  updateCard(agyCard.querySelector(".quota-windows"), rows
    ? `<div class="bars">${rows}</div>`
    : `<small>暂无额度数据${reason ? " · " + reason : ""}</small>`);
}
agySelect.onchange = () => renderAntigravity(agyQuota);
function clashCard(s) {
  const tot = s.up + s.down;
  return `<div class="card"><div class="top"><div class="ring" style="--p:${s.percent};--c:#4cc9f0"><span class="ic-clash"><img src="clash.png"></span></div>
    <div class="m"><b>Clash 流量</b>${readStatus}</div><small>已用 ${s.percent}% · ${s.reset}</small></div>
    <div class="nums"><div><small>今日</small><b>${fmt(s.today)}</b></div><div><small>本周期已用</small><b>${fmt(s.used)}</b></div><div><small>套餐 ${fmt(s.total)}</small><b>剩 ${fmt(s.left)}</b></div></div>
    <div class="bars">${bar("↑ 上传", (tot ? Math.round(s.up / tot * 100) : 0), "#4cc9f0", fmt(s.up))}${bar("↓ 下载", (tot ? Math.round(s.down / tot * 100) : 0), "#7b8cff", fmt(s.down))}</div></div>`;
}
function v2rayCard(s, offline) {
  const {used_gb: used, total_gb: total, reset_date, updated_at, status} = s.kiwivm || {};
  const hasBill = ["ok", "stale", "error", "api_missing"].includes(status) && Number.isFinite(used) && used >= 0 && Number.isFinite(total) && total >= 0;
  const percent = hasBill && total > 0 ? Math.min(100, used / total * 100) : 0;
  const reset = hasBill && /^\d{4}-\d{2}-\d{2}$/.test(reset_date) ? " · " + reset_date + " 重置" : "";
  const at = new Date(typeof updated_at === "number" ? updated_at * 1000 : updated_at);
  const lastSync = updated_at && Number.isFinite(at.getTime()) ? " · 北京时间 " + resetClock.format(at) : "";
  const sync = hasBill ? (status === "ok" ? "已同步" : status === "api_missing" ? "未配置 API，上次同步" : status === "error" ? "API 同步失败，上次同步" : "上次同步") + lastSync :
    status === "missing_instance" ? "请先设置 KiwiVM 实例号" : status === "api_missing" ? "未配置 KiwiVM API" :
    status === "error" || status === "stale" ? "KiwiVM 同步失败" : status === "ok" ? "KiwiVM 套餐数据待同步" : "KiwiVM 待连接";
  const bill = hasBill ? `<div class="nums"><div><small>本周期已用</small><b>${used.toFixed(2)} GB</b></div>
    <div><small>套餐总量</small><b>${total} GB</b></div><div><small>剩余</small><b>${Math.max(0, total - used).toFixed(2)} GB</b></div></div>` : "";

  const local = s.local_available !== false && [s.today, s.up, s.down, s.up_speed, s.down_speed].every(Number.isFinite);
  const live = local && !offline;
  const speed = `<div class="spd" aria-label="本机实时网速"><small>${live ? "本机实时" : "暂无网速"}</small><span>↑ ${live ? spd(s.up_speed) : "—"}</span><span>↓ ${live ? spd(s.down_speed) : "—"}</span></div>`;
  const transferred = s.up + s.down;
  const localStats = `${local ? "本机统计 · 今日 " + fmt(s.today) : "本机统计待接入"}<div class="bars">
    ${bar("↑ 上传", local && transferred ? s.up / transferred * 100 : 0, "#a78bfa", local ? fmt(s.up) : "—")}
    ${bar("↓ 下载", local && transferred ? s.down / transferred * 100 : 0, "#7b8cff", local ? fmt(s.down) : "—")}</div>`;
  return `<div class="card"><div class="top"><div class="ring" style="--p:${percent};--c:#a78bfa"><span class="ic-v2ray"><img src="v2rayn.png"></span></div>
    <div class="m"><b>V2Ray 流量</b>${readStatus}<small class="sub">KiwiVM 套餐${reset}</small></div>${speed}</div>${bill}
    <div class="v2ray-sync"><span>${sync}</span><a href="http://127.0.0.1:8765/kiwivm-setup" target="_blank" rel="noopener" onclick="if(window.pywebview){event.preventDefault();window.pywebview.api?.open_kiwivm_setup?.()}">同步设置</a></div>
    <div class="v2ray-local">${localStats}</div></div>`;
}
let pendingPanel, lastQuotas, lastClash, lastV2ray;
function refreshPanel() {
  return pendingPanel ??= readPanel().finally(() => { pendingPanel = null; });
}
async function panelData(source) {
  try {
    const response = await fetch("/api/" + source, {signal: AbortSignal.timeout(5000)});
    if (response.ok) return await response.json();
  } catch {}
  // undefined 表示本次读取失败；接口明确返回 null 时才收起对应流量卡。
}
async function readPanel() {
  const [q, c, v] = await Promise.all(["quota", "clash", "v2ray"].map(panelData));
  const offline = !Array.isArray(q);
  if (!offline) lastQuotas = q.filter(item => item && typeof item === "object" && !Array.isArray(item));
  $("agent-cards").classList.toggle("retained", offline);
  updateCard($("agent-cards"), lastQuotas ? lastQuotas.filter(item => item.key !== "antigravity").map(agentCard).join("")
    : `<div class="sec"><span>暂无额度数据</span></div>`);
  let agy = lastQuotas?.find(item => item.key === "antigravity");
  if (offline && agy) {
    const now = Date.now() / 1000;
    const groups = (agy.groups || []).map(g => ({...g, windows: g.windows.filter(w => !w.resets_at || w.resets_at > now)}))
      .filter(g => g.windows.length);
    agy = {...agy, groups, status: "offline"};
  }
  renderAntigravity(agy);
  if (c !== undefined) lastClash = c;
  if (v !== undefined) lastV2ray = v;
  $("clash-card").classList.toggle("retained", c === undefined);
  $("v2ray-card").classList.toggle("retained", v === undefined);
  updateCard($("clash-card"), lastClash ? clashCard(lastClash) : "");
  updateCard($("v2ray-card"), lastV2ray ? v2rayCard(lastV2ray, v === undefined) : "");
  $("panel-empty").hidden = !(lastQuotas?.length === 0 && lastClash === null && lastV2ray === null);
}

// 雾化滑块
const setHaze = v => { document.documentElement.style.setProperty("--h", v / 100); $("hv").textContent = v + "%"; };
fetch("/api/haze").then(r => r.json()).then(d => { $("haze").value = d.haze; setHaze(d.haze); });
$("haze").oninput = e => setHaze(e.target.value);
$("haze").onchange = e => fetch("/api/haze?v=" + e.target.value, { method: "POST" });

// 卡片背景透明度滑块（0 全透明，100 不透明）
const setCard = v => { document.documentElement.style.setProperty("--k", v / 100); $("cv").textContent = v + "%"; };
fetch("/api/card").then(r => r.json()).then(d => { $("card").value = d.card; setCard(d.card); });
$("card").oninput = e => setCard(e.target.value);
$("card").onchange = e => fetch("/api/card?v=" + e.target.value, { method: "POST" });

// 音量条：点或拖轨道调节 Spotify 的应用音量（不动系统音量）
const vol = $("vol"), vtr = vol.querySelector(".tr"), vf = vol.querySelector(".f");
let volDrag = false, volSent = 0;
function paintVol(level, muted) {
  const p = muted ? 0 : level;
  vol.style.setProperty("--p", p);
  vf.classList.toggle("full", p >= 99);
  vol.classList.toggle("mute", p === 0);
}
const refreshVol = () => { if (!volDrag) fetch("/api/volume").then(r => r.json()).then(d => paintVol(d.level, d.muted)).catch(() => {}); };
function dragVol(e) {
  const r = vtr.getBoundingClientRect();
  const p = Math.round(Math.max(0, Math.min(100, (e.clientX - r.left) / r.width * 100)));
  paintVol(p, false);
  if (Date.now() - volSent > 60) { volSent = Date.now(); fetch("/api/volume?level=" + p, { method: "POST" }); }
  return p;
}
vol.onpointerdown = e => {
  volDrag = true; vol.setPointerCapture(e.pointerId); dragVol(e);
  vol.onpointermove = dragVol;
};
vol.onpointerup = e => { volDrag = false; vol.onpointermove = null; fetch("/api/volume?level=" + dragVol(e), { method: "POST" }); };
refreshVol(); setInterval(refreshVol, 2000);

// 跟随 Windows 浅色/深色模式
const refreshTheme = () => fetch("/api/theme").then(r => r.json())
  .then(t => document.documentElement.classList.toggle("dark", !t.light)).catch(() => {});
refreshTheme(); setInterval(refreshTheme, 2000);

// 展开等窗口尺寸就绪，收起等过渡结束。中途反向时作废上一次操作。
let panelOpen = false, panelRequest = 0;
async function setPanelOpen(open) {
  const p = $("panel");
  panelOpen = open;
  const request = ++panelRequest;
  if (open) {
    p.classList.remove("hidden");
    await reportSize();
    await new Promise(requestAnimationFrame);
    if (request !== panelRequest) return;
    p.classList.add("show");
    refreshPanel();
  } else {
    p.classList.remove("show");
    await Promise.allSettled(p.getAnimations().map(animation => animation.finished));
    if (request !== panelRequest) return;
    p.classList.add("hidden");
    reportSize();
  }
}
function togglePanel() { return setPanelOpen(!panelOpen); }

// 窗口外点击（由 run.py 检测后调用）：面板已展开则收起
function collapsePanel() {
  if (panelOpen) return setPanelOpen(false);
}

// 点击歌曲区展开/收起面板；按住拖动则沿任务栏移动
let down = null;
document.querySelectorAll(".drag").forEach(el => {
  el.onmousedown = e => {
    if (e.button !== 0) return;
    e.preventDefault();
    down = e.screenX;
    if (api()) api().drag_start();
  };
});
document.addEventListener("mouseup", e => {
  if (down !== null && Math.abs(e.screenX - down) < 4) {
    togglePanel();
  }
  down = null;
});

// 窗口高度跟随内容（面板向上展开，药丸始终贴在任务栏位置）
let lastH = 0, pendingSize;
function reportSize() {
  const h = Math.ceil($("root").getBoundingClientRect().height);
  if (h !== lastH && api()) {
    lastH = h;
    pendingSize = api().set_extra(h - 40).catch(() => {
      if (lastH === h) lastH = 0;
    });
  }
  return pendingSize;
}
new ResizeObserver(reportSize).observe($("root"));
window.addEventListener("pywebviewready", reportSize);

refreshMedia(); refreshPanel();
const mediaEvents = new EventSource("/api/media/events");
mediaEvents.addEventListener("change", onMediaChange);
setInterval(refreshMedia, 1000);
setInterval(() => { if (!$("panel").classList.contains("hidden")) refreshPanel(); }, 1000);
