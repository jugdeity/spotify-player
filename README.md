# Spotify播放器

常驻 Windows 任务栏的灵动岛。

- Spotify 和 QQ 音乐共用任务栏播放控件，可暂停、继续或切歌。Spotify 优先从本机读取专辑封面，能读到下一首时会提前加载，切歌时将封面和歌名一起更新。缺图时会到 QQ 音乐和 iTunes 查找。
- 两个播放器都打开时显示正在播放的那个，同时播放时显示后开始的那个。都没打开时点播放键会优先启动 Spotify。音量条只调节 Spotify 的应用音量。
- 点击歌曲区展开玻璃面板，查看 Claude / Codex 的剩余额度（运行时显示）、Clash 流量（每月 28 日重置，套餐 1 TB）、KiwiVM 套餐流量和 V2Ray 本机实时网速，也可调节玻璃雾化。Antigravity 的「Settings → Models」页打开时，播放器直接读取页面额度。页面未打开时，播放器约每 5 分钟在后台通过已登录的官方 CLI 更新额度，面板收起时也会更新。
- 逐像素透明的液态玻璃外观，跟随系统浅色/深色模式；可沿任务栏拖动，位置自动保存；随任务栏一起隐藏/显示

技术栈：Python + FastAPI + SQLite + HTML/CSS，pywebview 无边框窗口。

## 运行

在 Windows 上安装 Python 和 Git 后，运行以下命令安装依赖。

```bash
pip install -r requirements.txt
```

双击 `start.vbs` 启动（无控制台窗口）。Claude 额度需要先用 Claude Code 登录（`claude` → `/login`）。

Spotify 播放时，点任务栏最右侧的 **＋** 可把当前歌曲加入 **Jugdeity**。按钮使用本机已登录的 Spotify 桌面客户端，并读取歌单勾选状态确认结果。双击 `启动Spotify预览.pyw` 可以在浏览器里试用同一组按钮，预览中的加号也会写入真实歌单。

## V2Ray 流量

- 首次设置时，在 `%LOCALAPPDATA%\TaskbarIsland\kiwivm\veid.txt` 填入自己的实例编号（VEID，纯数字），再运行 `KiwiVM-API-Setup.cmd` 输入该实例的 API 密钥。已有唯一实例用量缓存时可沿用原实例。密钥保存在 Windows 凭据管理器。首次添加实例编号后，重启播放器。
- 播放器通过 `getServiceInfo` 读取本周期已用量、套餐总量和重置日。每天北京时间零点自动同步，错过后在启动或唤醒时补同步，当天重启沿用缓存。需要最新读数时，在「同步设置」里点「立即同步」。
- 只读，不改 v2rayN / xray / sing-box 的任何配置（v2rayN 自带的流量统计开关可以保持关闭）
- 每秒读一次连接列表，按连接累计走节点（非 direct）的流量，直连不计；连接在两次读取之间关闭时，最后不到 1 秒的流量会漏计
- 从灵动岛启动后开始累计，启动前已有连接的流量不计；本周期、今日用量存在 `island.db`
- 本机今日流量、上下行明细与实时网速来自 v2rayN 的 sing-box 接口 `127.0.0.1:10814`，通常在 TUN 模式下可用。本机采集断开时仍可查看 KiwiVM 的套餐数据。

## 开机自启

```bash
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v TaskbarIsland /d "wscript.exe \"<项目路径>\start.vbs\"" /f
```
