# ByMe-HA · ByMe Server

<img src="server/icon.png" width="128" alt="ByMe">

**Made by me, to stand by me.**

[品牌識別](https://github.com/mikeaboy/byme/blob/main/docs/product/BRAND.md)

Home Assistant 上的 ByMe 服務負責裝置同步、住戶通道與訊息派送，並提供手機網頁。商店發布單位為 `server/`。Supervisor 負責建置與更新。updater 與 codex_worker 是獨立開發範例。

[安裝與啟動](server/DOCS.md) · [技術文件](docs/README.md) · [版本紀錄](server/CHANGELOG.md) · [產品文件](https://github.com/mikeaboy/byme/blob/main/docs/README.md)

## 接入 AI

- [桌面 CLI 通訊](docs/api/ANTIGRAVITY.md)涵蓋 Antigravity、Codex 與 Claude Code。原 Mac 需保持 ByMe 執行。
- [雲端事件](docs/api/EVENTS.md)與 [MCP 工具](docs/api/MCP.md)分開驗證。能使用工具不代表平台會接收事件。
- [跨端架構圖](https://github.com/mikeaboy/byme/blob/main/docs/architecture/ARCHITECTURE.md) · [版本與驗收進度](https://github.com/mikeaboy/byme/blob/main/docs/development/STATUS.md)

## 開發驗證

使用 Python 3.12。在根目錄執行 `python3 -B -m unittest discover -s tests`。加密還原測試另需 `migration/requirements.txt` 中的套件，再執行 `python3 -B -m unittest migration.test_restore`。

```sh
docker build --platform linux/arm64 -t byme-server:stage2 server
```

