# Taskbar Island

常驻 Windows 任务栏的灵动岛。

- Spotify 和 QQ 音乐共用任务栏播放控件，可暂停、继续或切歌。Spotify 优先从本机读取专辑封面，能读到下一首时会提前加载，切歌时将封面和歌名一起更新。缺图时会到 QQ 音乐和 iTunes 查找。
- 两个播放器都打开时显示正在播放的那个，同时播放时显示后开始的那个。都没打开时点播放键会优先启动 Spotify。音量条只调节 Spotify 的应用音量。
- 点击歌曲区展开玻璃面板：Claude / Codex 的订阅额度（只显示正在运行的）、Clash 流量（每月 28 日重置，套餐 1 TB）、KiwiVM 套餐流量与 V2Ray 本机实时网速、玻璃雾化滑块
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

- Optional login-free sync: run `KiwiVM-API-Setup.cmd` once and enter the API key for the configured instance. The key stays in Windows Credential Manager. The player only calls `getServiceInfo` to read quota daily (Beijing time). Without a saved key, browser sync still works while its session is valid.
- 本周期已用量、套餐总量和重置日按北京时间每天同步一次。播放器跨零点运行时自动更新，关机或休眠时错过则在当天启动或唤醒后补同步。当天重启沿用缓存。首次使用时，在 `%LOCALAPPDATA%\TaskbarIsland\kiwivm` 文件夹中新建 `veid.txt`（文件夹不存在就先创建），只填入自己的 KiwiVM 实例编号（VEID，纯数字）。重启播放器，点「同步设置」，在专用 Google Chrome 窗口登录。已有唯一实例用量缓存的用户可继续沿用原配置。需要立即刷新时也可以手动连接。
- 只读，不改 v2rayN / xray / sing-box 的任何配置（v2rayN 自带的流量统计开关可以保持关闭）
- 每秒读一次连接列表，按连接累计走节点（非 direct）的流量，直连不计；连接在两次读取之间关闭时，最后不到 1 秒的流量会漏计
- 从灵动岛启动后开始累计，启动前已有连接的流量不计；本周期、今日用量存在 `island.db`
- 本机今日流量、上下行明细与实时网速来自 v2rayN 的 sing-box 接口 `127.0.0.1:10814`，通常在 TUN 模式下可用。本机采集断开时仍可查看 KiwiVM 的套餐数据。

## 开机自启

```bash
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v TaskbarIsland /d "wscript.exe \"<项目路径>\start.vbs\"" /f
```
