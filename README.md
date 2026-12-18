# ByMe-HA · HA 應用程式商店測試版

ByMe-HA 是 ByMe 的伺服器子專案，負責 HA 服務、商店安裝與更新。

[專案總進度](https://github.com/mikeaboy/byme/blob/main/docs/STATUS.md) · [安裝及更新](server/DOCS.md) · [版本紀錄](server/CHANGELOG.md)

對外僅發布 ByMe Server。HA Supervisor 負責從本儲存庫取得版本資訊並建置映像，無需額外的更新器或 GitHub Token。Codex 與舊版更新器目錄只保留開發範例，不會出現在商店。

`main` 目前只提供隔離測試與狀態檢查，尚未接入正式對外服務。`0.8.0-dev.7` 新增預設關閉的隔離匯入預覽；更新不會載入住戶資料或切換 Tunnel。請勿上傳私鑰。

| 目錄 | 已實作 | 尚未啟用 |
|---|---|---|
| `server` | 容器內本機 MCP、OAuth、裝置配對、SQLite、手機 PWA、測試私聊轉送 | 對外 TLS、正式授權、群組 AI、正式附件與通知 |
| `updater` | 每日檢查穩定版，記錄待確認版本與日誌 | 真實私人版本查詢、介面通知、下載、簽章及安裝 |
| `codex_worker` | 單次 ARM64 CLI 參數檢查、HA 優先的選擇規則 | 模型登入、隔離驗證、正式派送與 Mac 備援串接 |
| `migration` | 已準備檔案的 AES-GCM 封裝、獨立還原測試及隔離匯入預覽 | 正式資料通道切換及對外派送 |

測試服務只監聽容器內隨機 loopback 連接埠，狀態頁另由 HA Ingress 提供。正式網站與 HA 不會因此開放。Server 不取得 HA 管理權限。設備白名單、敏感操作單次核准、指定事件過濾與 REST 轉接器僅接受測試注入。正式啟用前須綁定已驗證的住戶和擁有者身分，完成 WebSocket 訂閱及核准介面。

## 驗證

使用 Python 3.12。在根目錄執行 `python3 -B -m unittest discover -s tests`。加密還原測試另需 `migration/requirements.txt` 中的套件，再執行 `python3 -B -m unittest migration.test_restore`。

```sh
docker build --platform linux/arm64 -t byme-server:stage2 server
docker build --platform linux/arm64 -t byme-updater:stage2 updater
docker build --platform linux/arm64 -t byme-codex:stage2 codex_worker
docker run --platform linux/arm64 --rm --network none --read-only --tmpfs /tmp --tmpfs /home/node:uid=1000,gid=1000,mode=0700 --cap-drop ALL --security-opt no-new-privileges byme-codex:stage2
```

## 正式切換條件

- 不在 Git 網址放權杖。使用限此 Repo 的唯讀授權，更新器遇到 HTTP 錯誤即停。沒有版本或權杖時不發請求。確認指定版本及簽章、備份並驗證回退後才可安裝。
- 先保留目前 Mac 原始資料。逐戶核對身分、通道、群組成員、訊息與附件、工作日誌及授權。舊版已消失的群組暫存內容無法復原。還原工具只接受新目錄，失敗時不得採用沒有 VERIFIED 標記的結果。封裝金鑰需透過獨立安全通道保管。測試快取與解包目錄尚未提供靜態加密。
- 驗證 TLS、裝置撤銷、備份復原、OAuth 更新與訂閱期限。禁止兩個正式寫入端同時上線。切換後需保存增量資料，回退前先核對差異。
- 確認 ARM64 實機資源、CLI 登入及隔離能力。禁止將模型輸出直接當作管理指令，禁止在結果不明時重送到備援端。

加密副本驗證器的說明見 `migration/README.md`。伺服器的 HA 環境變數選項經 Supervisor 設定頁管理，資料留在 App 私有 `/data`。
