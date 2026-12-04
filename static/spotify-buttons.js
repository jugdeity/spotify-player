// 任务栏与预览共用同一组按键轮廓、图标和指针高光。
const spotifyButtonTemplate = document.createElement("template");
spotifyButtonTemplate.innerHTML = `
<div class="transport" role="group">
    <button type="button" class="key prev" aria-label="上一首" data-act="prev" title="上一首"><svg viewBox="0 0 26 14"><path d="M1 1.8v10.4a1 1 0 0 0 1.6.8l7.2-5.2a1 1 0 0 0 0-1.6L2.6 1A1 1 0 0 0 1 1.8zM14 1.8v10.4a1 1 0 0 0 1.6.8l7.2-5.2a1 1 0 0 0 0-1.6L15.6 1A1 1 0 0 0 14 1.8z"/></svg></button>
    <button type="button" class="key play" aria-label="播放" data-act="toggle" title="播放/暂停">
      <svg class="i-play" viewBox="0 0 14 16"><path d="M2.3 1.1A1.2 1.2 0 0 0 .5 2.1v11.8a1.2 1.2 0 0 0 1.8 1L13.2 9a1.2 1.2 0 0 0 0-2.1z"/></svg>
      <svg class="i-pause" viewBox="0 0 14 16"><rect x="1" y="1" width="3.8" height="14" rx="1.3"/><rect x="9.2" y="1" width="3.8" height="14" rx="1.3"/></svg></button>
    <button type="button" class="key next" aria-label="下一首" data-act="next" title="下一首"><svg viewBox="0 0 26 14"><path d="M1 1.8v10.4a1 1 0 0 0 1.6.8l7.2-5.2a1 1 0 0 0 0-1.6L2.6 1A1 1 0 0 0 1 1.8zM14 1.8v10.4a1 1 0 0 0 1.6.8l7.2-5.2a1 1 0 0 0 0-1.6L15.6 1A1 1 0 0 0 14 1.8z"/></svg></button>
    <button type="button" class="key" data-act="save" aria-label="加入我的歌单" aria-pressed="false" title="加入我的歌单"><span class="cap"><svg class="glyph add" aria-hidden="true" viewBox="0 0 20 20"><path d="M10 3.7v12.6M3.7 10h12.6"/></svg><svg class="glyph done" aria-hidden="true" viewBox="0 0 20 20"><path d="m4 10 4 4 8-8"/></svg></span></button>
  </div>`;

function createSpotifyButtons() {
  const group = spotifyButtonTemplate.content.firstElementChild.cloneNode(true);
  group.dataset.addStyle = "ribbon";
  const key = group.querySelector('[data-act="save"]');
  key.addEventListener("pointermove", event => {
    const box = key.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height;
    key.style.setProperty("--hx", (15 + 70 * x) + "%");
    key.style.setProperty("--hy", (5 + 55 * y) + "%");
    key.style.setProperty("--light-angle", ((x - .5) * 100) + "deg");
  });
  key.addEventListener("pointerleave", () => {
    for (const name of ["--hx", "--hy", "--light-angle"]) key.style.removeProperty(name);
  });
  return group;
}

async function spotifyRequest(path, body) {
  const options = body === undefined ? {cache: "no-store"} : {
    method: "POST", headers: {"Content-Type": "application/json", "X-Island-Action": "1"}, body: JSON.stringify(body)
  };
  const response = await fetch("/api/spotify/" + path, options);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "本机 Spotify 服务暂时不可用。");
  }
  return response.json();
}
