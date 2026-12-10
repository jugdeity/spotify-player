"""用已安装的 Playwright Chromium 打开真实首页，接口全由本地样例提供。"""
import json
import unittest
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import sync_playwright


class PanelTests(unittest.TestCase):
    @contextmanager
    def open_panel(self, cards):
        data = {"quota": cards, "card": {"card": 55}, "haze": {"haze": 45}, "theme": {"light": False},
                "volume": {"level": 0}, "clash": {"up": 1, "down": 2, "percent": 12}, "v2ray": {}}
        assets = Path(__file__).resolve().parents[1] / "static"
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 440, "height": 1000})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith("file:") else route.abort())
            page.add_init_script("window.fixtures = " + json.dumps(data) + """;
                window.EventSource = class { addEventListener() {} };
                window.fetch = async (url, opts) => {
                  if (opts?.method === 'POST') throw Error('只读测试');
                  const source = url.slice(5), status = fixtures[source + 'Status'] ?? 200;
                  if (status === 0) throw new TypeError('连接已重置');
                  return new Response(JSON.stringify(fixtures[source] ?? null), {status});
                };
            """)
            page.goto((assets / "index.html").as_uri())
            page.evaluate("""async () => {
                await togglePanel();
                await Promise.all(document.querySelector('#panel').getAnimations().map(animation => animation.finished));
            }""")
            yield page
            self.assertEqual(errors, [])
            browser.close()

    def test_panel_waits_for_window_size_and_reverses_a_close(self):
        with self.open_panel([]) as page:
            page.evaluate("togglePanel()")
            result = page.evaluate("""async () => {
                const panel = document.querySelector('#panel');
                const requests = [];
                let ready;
                window.pywebview = {api: {set_extra: size => {
                    requests.push(size);
                    if (!size) return Promise.resolve();
                    return new Promise(resolve => { ready = resolve; });
                }}};
                const opening = togglePanel();
                await new Promise(requestAnimationFrame);
                const waitsForSize = requests[0] > 0 && !panel.classList.contains('show');
                ready();
                await opening;
                await Promise.all(panel.getAnimations().map(animation => animation.finished));
                const closing = togglePanel();
                const animatesWhileFullSize = panel.getAnimations().length > 0 && !panel.classList.contains('hidden');
                const reopening = togglePanel();
                await Promise.all([closing, reopening]);
                const staysOpen = panel.classList.contains('show') && !requests.includes(0);
                await collapsePanel();
                return [waitsForSize, animatesWhileFullSize, staysOpen, panel.classList.contains('hidden'), requests.at(-1)];
            }""")
            self.assertEqual(result, [True, True, True, True, 0])

    def test_media_reads_share_pending_request_but_control_reads_fresh_state(self):
        with self.open_panel([]) as page:
            result = page.evaluate("""async () => {
                await pendingMedia;
                const fetchFixture = window.fetch;
                let release, reads = 0;
                window.fetch = (url, options) => {
                    if (url === '/api/media/toggle') return Promise.resolve(Response.json({ok: true}));
                    if (url !== '/api/media') return fetchFixture(url, options);
                    reads++;
                    if (reads === 1) return new Promise(resolve => { release = resolve; });
                    return Promise.resolve(Response.json({app: 'Spotify', title: 'Fresh', playing: true}));
                };
                try {
                    const first = refreshMedia();
                    const shared = first === refreshMedia();
                    const button = document.querySelector('[data-act="toggle"]');
                    button.click();
                    await new Promise(resolve => setTimeout(resolve, 0));
                    const readsWhilePending = reads;
                    release(Response.json({app: 'Spotify', title: 'Before', playing: false}));
                    await first;
                    const deadline = performance.now() + 2000;
                    while (button.hasAttribute('aria-disabled') && performance.now() < deadline) {
                        await new Promise(resolve => setTimeout(resolve, 0));
                    }
                    if (button.hasAttribute('aria-disabled')) throw Error('播放控件未恢复');
                    return [shared, readsWhilePending, reads, activeTrack.media.title, activeTrack.media.playing];
                } finally {
                    window.fetch = fetchFixture;
                }
            }""")
            self.assertEqual(result, [True, 1, 2, "Fresh", True])

    def test_expanded_panel_has_an_even_tint_with_transparent_cards(self):
        with self.open_panel([]) as page:
            page.add_style_tag(content="html {background:#535760} #panel {transition:none}")
            page.locator("#panel.show").wait_for()
            page.evaluate("setCard(0)")
            panel = page.locator("#panel")
            rect = panel.bounding_box()

            def sample(height, x=8):
                # 左边留白处避开圆角、文字和卡片，只比较面板材质。
                return page.screenshot(clip={"x": rect["x"] + x, "y": round(rect["y"] + rect["height"] * height),
                                             "width": 1, "height": 1})

            for light in (False, True):
                with self.subTest(light=light):
                    page.evaluate("async light => {fixtures.theme.light = light; await refreshTheme()}", light)
                    page.evaluate("setHaze(35)")
                    self.assertEqual(sample(.12), sample(.7))
                    self.assertNotEqual(sample(.7), sample(.7, 415))
                    page.evaluate("setHaze(0)")
                    self.assertEqual(sample(.12), sample(.12, 415))

    def test_quota_errors_still_refresh_both_traffic_cards(self):
        cards = [{"key": "claude", "name": "Claude", "windows": [{"label": "5小时", "used": 20}]},
                 {"key": "antigravity", "groups": []}]
        cases = [(503, {"detail": "unavailable"}), (200, {"detail": "bad response"}), (500, cards)]
        with self.open_panel(cards) as page:
            self.assertTrue(page.locator("#antigravity").is_visible())
            for i, (status, body) in enumerate(cases, start=1):
                with self.subTest(status=status):
                    page.evaluate("""async ([status, body, i]) => {
                        fixtures.quotaStatus = status;
                        fixtures.quota = body;
                        fixtures.clash.percent = 50 + i;
                        fixtures.v2ray.kiwivm = {used_gb: i, total_gb: 20, status: 'ok'};
                        await refreshPanel();
                    }""", [status, body, i])
                    quota = page.locator("#agent-cards .card").inner_text()
                    self.assertIn("上次读数", quota)
                    self.assertIn("剩余 80%", quota)
                    self.assertIn("额度服务未连接", page.locator("#antigravity").inner_text())
                    traffic = page.locator("#traffic-cards .card")
                    self.assertIn(f"已用 {50 + i}%", traffic.first.inner_text())
                    self.assertIn(f"{i:.2f} GB", traffic.last.inner_text())

    def test_groups_themes_and_empty_state(self):
        short = {"label": "5小时", "used": 25, "resets_at": 1924992000, "left": "15分后重置"}
        week = {**short, "label": "周额度", "used": 90}
        groups = [{"name": "Gemini Models", "windows": [short, week]},
                  {"name": "Claude and GPT models", "windows": [{**short, "used": 89}]}]
        cards = [{"key": name.lower(), "name": name, "windows": [short]} for name in ("Claude", "Codex")]
        cards.append({"key": "antigravity", "groups": groups, "status": "ok", "source": "cli",
                      "updated_at": 1924992000})
        with self.open_panel(cards) as page:
            card = page.locator("#antigravity")
            self.assertEqual(card.locator(".bar > span:last-child").all_text_contents(), ["剩余 75%", "剩余 10%"])
            self.assertEqual(card.locator(".bar, .ring").evaluate_all(
                "els => els.map(el => el.style.getPropertyValue('--p'))"), ["10", "75", "10"])
            self.assertIn("北京时间 01/01 08:00:00", card.inner_text())
            self.assertIn("CLI 读于", card.inner_text())
            self.assertIn("剩余15分", card.inner_text())
            self.assertEqual(page.locator("#cards b").all_text_contents()[:3], ["Claude", "Codex", "Antigravity"])
            self.assertIn("Clash 流量", page.locator("#traffic-cards").inner_text())
            self.assertIn("V2Ray 流量", page.locator("#traffic-cards").inner_text())
            for light, warning in [(False, "rgb(255, 171, 113)"), (True, "rgb(180, 74, 19)")]:
                page.evaluate("async light => { fixtures.theme.light = light; await refreshTheme(); }", light)
                self.assertEqual(card.locator(".bar u").last.evaluate("el => getComputedStyle(el).backgroundColor"), warning)
                self.assertIn("rgb(79, 140, 255)", card.locator(".ring").evaluate("el => getComputedStyle(el).backgroundImage"))
                self.assertEqual(card.locator(".ring").evaluate("el => getComputedStyle(el).boxShadow"), "none")
                self.assertIn("linear-gradient", card.locator(".bar u").first.evaluate("el => getComputedStyle(el).backgroundImage"))
                self.assertEqual(card.evaluate("el => getComputedStyle(el).borderRadius"), "16px")
                self.assertEqual(card.locator(".ring").bounding_box()["width"], 38)
                self.assertEqual(card.locator(".bar i").first.bounding_box()["height"], 6)
            card.get_by_role("combobox").select_option("Claude and GPT models")
            page.evaluate("refreshPanel()")
            self.assertEqual(card.locator(".bar").count(), 1)
            self.assertIn("剩余 11%", card.inner_text())
            self.assertIn("linear-gradient", card.locator(".bar u").evaluate("el => getComputedStyle(el).backgroundImage"))
            self.assertIn("rgb(180, 74, 19)", card.locator(".ring").evaluate("el => getComputedStyle(el).backgroundImage"))
            self.assertEqual(card.locator(".ring").evaluate("el => getComputedStyle(el).boxShadow"), "none")
            page.evaluate("async () => { Object.assign(fixtures.quota[2], {groups: [], status: 'timeout'}); await refreshPanel(); }")
            self.assertIn("暂无额度数据 · 查询超时", card.inner_text())
            self.assertEqual(card.locator(".bar").count(), 0)
            page.evaluate("async () => { fixtures.quota.pop(); await refreshPanel(); }")
            self.assertTrue(card.is_hidden())

    def test_claude_and_codex_remaining_endpoints(self):
        cards = [{"key": key, "name": key.title(), "windows": [{"label": "周额度", "used": used}]}
                 for key, used in [("claude", 0), ("codex", 100)]]
        with self.open_panel(cards) as page:
            for index, remaining in enumerate([100, 0]):
                card = page.locator("#agent-cards .card").nth(index)
                self.assertEqual(card.locator(".bar > span:last-child").inner_text(), f"剩余 {remaining}%")
                self.assertEqual(card.locator(".bar, .ring").evaluate_all(
                    "els => els.map(el => el.style.getPropertyValue('--p'))"), [str(remaining)] * 2)

    def test_counts_and_missing_readings_do_not_invent_percentages(self):
        windows = [{"label": "每日", "used": None, "remaining_amount": 3},
                   {"label": "周额度", "used": None, "remaining_amount": 0}, {"label": "其他", "used": None}]
        with self.open_panel([{"key": "antigravity", "groups": [{"name": "Gemini", "windows": windows}]}]) as page:
            card = page.locator("#antigravity")
            self.assertEqual(card.get_by_text("剩余 3 次", exact=True).count(), 1)
            self.assertEqual(card.get_by_text("剩余 0 次", exact=True).count(), 1)
            self.assertNotIn("NaN", card.inner_text())
            self.assertNotIn("%", card.inner_text())
            self.assertEqual(card.locator(".bar").count(), 0)
            self.assertNotEqual(card.locator(".ring").evaluate("el => el.style.getPropertyValue('--p')"), "100")

    def test_refresh_keeps_unchanged_cards_and_open_group(self):
        window = {"label": "5小时", "used": 25, "resets_at": None}
        cards = [{"key": "codex", "name": "Codex", "windows": [window]},
                 {"key": "antigravity", "groups": [{"name": "A", "windows": [window]},
                                                   {"name": "B", "windows": [window]}]}]
        with self.open_panel(cards) as page:
            page.locator("#antigravity select").select_option("B")
            self.assertTrue(page.evaluate("""async () => {
                const selectors = ['#agent-cards .card', '#antigravity .bar', '#traffic-cards .card'];
                const nodes = selectors.map(s => document.querySelector(s));
                fixtures.v2ray.kiwivm = {used_gb: 1, total_gb: 20, status: 'ok'};
                await refreshPanel();
                return selectors.every((s, i) => document.querySelector(s) === nodes[i]);
            }"""))
            self.assertEqual(page.locator("#antigravity select").input_value(), "B")

    def test_last_good_quota_stays_visible_after_failure(self):
        group = {"name": "Gemini", "windows": [{"label": "5小时", "used": 94},
                                                 {"label": "周额度", "used": 15}]}
        cards = [{"key": "antigravity", "groups": [group], "status": "ok", "updated_at": 1924992000}]
        with self.open_panel(cards) as page:
            card = page.locator("#antigravity")
            self.assertEqual(card.locator(".ring").evaluate("el => el.style.getPropertyValue('--p')"), "6")
            for status in ["timeout", "unavailable"]:
                page.evaluate("async s => { fixtures.quota[0].status = s; await refreshPanel(); }", status)
                self.assertIn("上次成功", card.inner_text())
                self.assertIn("01/01 08:00:00", card.inner_text())
                self.assertIn("剩余 6%", card.inner_text())
            page.evaluate("async () => { fixtures.quotaStatus = 503; await refreshPanel(); }")
            self.assertTrue(card.is_visible())
            self.assertIn("上次成功", card.inner_text())
            self.assertIn("剩余 6%", card.inner_text())
            page.evaluate("async () => { fixtures.quotaStatus = 200; fixtures.quota = []; await refreshPanel(); }")
            self.assertTrue(card.is_hidden())

    def test_network_and_local_speed_failures_keep_the_panel_height(self):
        window = {"label": "5小时", "used": 35}
        cards = [{"key": "codex", "name": "Codex", "windows": [window]},
                 {"key": "antigravity", "status": "ok", "updated_at": 1924992000,
                  "groups": [{"name": "Gemini", "windows": [window]}]}]
        with self.open_panel(cards) as page:
            page.evaluate("""async () => {
                Object.assign(fixtures.v2ray, {today: 100, up: 5, down: 10, up_speed: 500, down_speed: 600,
                    kiwivm: {used_gb: 5, total_gb: 20, status: 'ok'}});
                await refreshPanel();
            }""")
            def geometry():
                return page.locator("#root, #cards .card").evaluate_all(
                    "els => els.map(el => [el.offsetHeight, el.getBoundingClientRect().top])")
            live = geometry()
            for status, local in [(0, True), (503, False), (200, False), (200, True)]:
                with self.subTest(status=status, local=local):
                    page.evaluate("""async ([status, local]) => {
                        for (const s of ['quota','clash','v2ray']) fixtures[s + 'Status'] = status;
                        fixtures.v2ray.local_available = local;
                        await refreshPanel();
                    }""", [status, local])
                    self.assertEqual(geometry(), live)
                    speed = page.locator("#v2ray-card .spd").inner_text()
                    self.assertIn("600 B/s" if status == 200 and local else "↓ —", speed)
            page.evaluate("async () => { fixtures.clash = null; await refreshPanel(); }")
            self.assertEqual(page.locator("#clash-card .card").count(), 0)

    def test_overlapping_ticks_share_one_read(self):
        with self.open_panel([]) as page:
            self.assertEqual(page.evaluate("""async () => {
                const read = fetch;
                let reads = 0, finish;
                const gate = new Promise(resolve => { finish = resolve; });
                window.fetch = async (...args) => {
                    if (args[0] === '/api/quota') { reads++; await gate; }
                    return read(...args);
                };
                const first = refreshPanel(), second = refreshPanel();
                finish(); await Promise.all([first, second]);
                return reads;
            }"""), 1)
