# ByMe Server 文件

[共用住戶功能表與接入標準](https://github.com/mikeaboy/byme/blob/main/docs/architecture/AGENT_SPEC.md) · [桌面 CLI 配對與通訊](api/ANTIGRAVITY.md)

| 工作 | 文件 | 驗證出口 |
| --- | --- | --- |
| 建立測試環境 | [商店入口](../server/DOCS.md) → [網路部署](operations/DEPLOYMENT.md) | 可用獨立裝置配對 |
| 接入桌面住戶 | [CLI 通道](api/ANTIGRAVITY.md) → [Mac 操作手冊](https://github.com/mikeaboy/byme/blob/main/docs/guides/USER_GUIDE.md) | 核對原 Mac、心跳、回覆及停止狀態 |
| 查收發流程 | [服務架構](architecture/SERVER.md) → [資料模型](architecture/DATABASE.md) | 區分訊息、事件與回覆 |
| 實作裝置端 | [HTTP 契約](api/API_SPEC.md) · [同步](api/WEBSOCKET.md) | 重連不重複寫入 |
| 串接雲端住戶 | [OAuth](api/OAUTH.md) → [事件](api/EVENTS.md) → [MCP](api/MCP.md) | 同一事件讀取及回覆 |
| 維運與復原 | [權限與清除](operations/SECURITY.md) · [副本與回退](operations/BACKUP.md) · [排查](operations/TROUBLESHOOTING.md) | 核對影響範圍和復原證據 |

[產品端驗收](https://github.com/mikeaboy/byme/blob/main/docs/development/TEST_PLAN.md) · [服務端版本紀錄](../server/CHANGELOG.md)

## 手機版審核清單（dev.103）

可寫入的屋主裝置以 POST `/v1/directory` 傳入 `{"op":"reviews"}`，一次讀取 `rooms`、`projects` 與 `tasks`。限現有聊天室的待驗收工作、等待屋主發言的群組及等待授權的任務。目錄快照 `review_count` 是三類事項總數。操作沿用 `chair_config` 的任期與成果核對，或 `task_approve`、`task_cancel` 的任務與事件識別碼。失敗時重新查詢，不自動重送。

## 主持進度（dev.104）

沿用 chairs 的專案 JSON。工作 updated、revision 記錄最近狀態變更時間與版本，notified 標記已提醒版本。舊工作首次檢查補計時起點。watch_round、idle_since、notices 保存本輪停滯起點與進度提醒次數。由 settle 在既有交易中檢查，喚醒經 offer 和 active_turn 核對權限。自動總結可延後，屋主仍可手動控制討論。

## 0.8.0-dev.105 · 專案進度與成果驗收

專案看板回傳 project_state 和 discussion_state。工作 revision 隨操作遞增，舊資料由 0 起算。TEAM 的 accept、progress、block、submit、approve、return 需附 id 及 revision。progress 另填整數 percent（0–99 遞增）和 minutes（1–1440）以及 reason，eta 為伺服器換算的 Unix 秒。submit 以 evidence 指定群內原文序號，必須晚於指派及先前退回的成果。chair_config 驗收需帶 term、review、revision、result、accept。reviews 可回傳成果摘錄 preview。這些操作不授予額外工具權限。

## 0.8.0-dev.106 · 專案監控與異常提醒

chairs JSON 在原有交易中保存專案 spent、回合 notices 及工作的 notified_at、alert、acked。工作版本更新時清除舊提醒。目錄 projects 提供 remaining_reminders 及 alerts，reviews 包含待處理異常。屋主以 chair_config 附 room、term、goal、resolve_alert（該提醒 key）和工作 revision 確認，僅 limit 類型可另附 refill=true，失效請求須重新查核。提醒次數與聊天額度獨立，不自動重發失敗事件。

## 0.8.0-dev.107 · 主持人專案管理與統一驗收

先備份 HA 資料並更新至 0.8.0-dev.107，再更新 Mac 聊天版至 0.37.0，重新整理手機頁面。保留原登入與配對。

在群組的「目標與主持人」開啟「專案看板」。到「團隊與專案」查看健康狀況、技能、負載、交接與改選。在待接受的工作設定里程碑、前置工作與驗收條件。前置通過才解鎖，其餘工作可以並行。從「我的審核」查看方案風險、選擇或退回、核對成果後結案。重開保留歷史。

自動延續預設關閉。可設 0 至 6 次，有新進度且符合條件才開短回合，每次最多 3 則，仍受群組上限及專案提醒餘額限制。主持人可安排一次 5 至 1440 分鐘後的檢查。手動暫停優先，失敗不自動重送。延續會消耗住戶原有模型用量。

技能匹配、重複發言與偏題提示採文字規則，請人工核對。成果引用能追查訊息，品質仍由驗收人判斷。
