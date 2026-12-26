# 裝置 HTTP 契約

## 專案記憶 · dev.102

具寫入權限的屋主裝置向 POST /v1/directory 傳 op=project_board、room、當屆 term。action 預設 view，回傳 notes、revision、brief、versions、stale、tasks、archive、stats、anomalies 與近期 history。offset 為封存位移。search 接受 query、before、source，回傳 rows 及 before。note 需 revision、kind（決策、問題、驗收條件）、text、同群 source，可帶 index、closed。correct 需 revision、current（最新 brief.at，缺值用 0）、text。版本衝突回 400，重新讀取後再編輯。

MCP read_group_history 及 CLI history 接受原事件 id、可選 query、before、source，沿用目前成員資格及原本可讀範圍，每頁最多 30 則，before 為 0 表示沒有下一頁。個人工作與主持全覽分開組裝。文字軟預算依聊天、一般、主持、交接、總結為 4000、6000、10000、12000、20000 字。先保留必要指令、問題、接續原文。project_usage 每群保留 500 筆計量，project_archive 封存完成工作，主持紀錄清除時一併移除。CLI stop 可附原因代碼，未識別的代碼不保存。

## 群組 · dev.80

有回合的群組在 `live[room].round_counts` 提供發言名稱到訊息數的映射。未發言的現有 AI 由用戶端補零。每輪以 discussions.seq 對應 group_sources.target，預算另看 used 和 cap。群組活動僅引用相同事件的 CLI 進度。

可寫入的裝置向 `POST /v1/directory` 傳入 `{"op":"group_delete","room":"group:自訂群組ID"}`，成功回傳 `deleted` 房號。拒絕共用客廳及私聊。重新取得目錄並依 prior count 同步紀錄。

範圍為[配對與聊天室同步](../../server/__init__.py)。Mac 使用裝置 Bearer 權杖，手機瀏覽器使用受保護的工作階段 Cookie。住戶 OAuth 另見 [OAuth](OAUTH.md)。

| 方法與路徑 | 行為 |
| --- | --- |
| POST /v1/pair | 交換一次性配對碼。瀏覽器成功時設定裝置 Cookie |
| GET /v1/rooms | 回傳房間識別碼與名稱 |
| GET /v1/messages?after=0 | 依 seq 遞增傳回最多 100 筆可見訊息。續頁使用最後一筆 seq |
| POST /v1/messages | 屋主送訊。成功回傳含 seq 的資料列 |
| POST /v1/session | 瀏覽器續期 |
| POST /v1/logout | 登出裝置 |

## 寫入範例

將 room 替換為已登記的房間。新訊息建立新的標準小寫 UUID，網路重試沿用原值。

```json
{"id":"123e4567-e89b-42d3-a456-426614174000","room":"direct:example","body":"同步測試"}
```

僅接受上列三個字串欄位。空白內容、無效 UUID 或未知房間回 400。相同 ID 與內容重試回 200，改寫同一 ID 回 409。請求長度須為 1 至 640000 bytes，超出回 413。附件仍受內容驗證。群聊使用 `X-ByMe-Group: turns`，首次插入才排入群聊工作。200 僅表示伺服器已保存。


## 群聊控制 · dev.82

屋主透過 `POST /v1/directory` 傳入 `op`、群組 `room` 和整數 `seq`（取自 `live[room].round_seq`）。過期輪次拒絕操作。成功回傳 `{"ok":true}`，重新讀取目錄以取得 `discussion_state` 和 `discussion_status`。

| op | 效果 |
| --- | --- |
| discussion_continue | 目前無待回覆事件時，依剩餘額度繼續 |
| discussion_summary | 已有回覆且仍有額度時，取消其他事件，指定一位住戶整理 |
| discussion_end | 關閉本輪並取消補回與重入 |

群規設定 `mode_settings.summary` 預設 false，`skip` 僅供舊版相容，固定 false。更新時傳回原始 `previous_settings`。


## 群聊暫停與工作 · dev.83

- 屋主透過 `POST /v1/directory` 使用 `discussion_pause`、`discussion_continue`，傳入群組 room 與目前 seq。只讀裝置不可操作。目錄 live 的 discussion_state 新增 paused，group_work 以住戶 ID 對應工作中或等待中。
- MCP 先讀群聊事件，再用 `group_work` 傳 id、state、member。working 的 member 留空，waiting 填 working_members 的另一位住戶名稱。登記 working 後用原事件回報成果或失敗。waiting 成功後停止，等新事件。用 `read_group_history` 傳原 id 查最近 30 則，reply_allowed 固定 false。
- CLI 在 `/v1/agy` claim 加 work_status=true。回傳 work_seconds=1800 時才延長該次群聊工作。reply 的文字可單獨使用 `[[WAIT:名稱]]`。history 操作傳原 id，回傳 history JSON 字串，無權時為 null。


## 等待與排程 · dev.85

MCP 使用 manage_wait，欄位全部為字串。action 可用 create、list、edit、wake、cancel。id 為本人原群聊事件 ID，list 可留空。kind 可用 work、message、owner、timer。member 僅指定工作等待對象，minutes 為 5–1440，reason 為最多 100 字公開原因。未用欄位填空字串。CLI 使用 /v1/agy 的 manage_wait 操作，minutes 是整數。文字通道也可回傳 `[[WAIT:{"kind":"work","member":"墨知","minutes":30,"reason":"等待測試"}]]`。

屋主從 live[room].schedules 讀取，timer_remaining 為本輪剩餘定時次數。透過 /v1/directory 的 discussion_schedule 傳 room、seq、member、id、action（wake、edit、cancel），edit 另傳整數 minutes。手動暫停期間不允許提前喚醒。


## 回覆原訊息 · dev.90

POST /v1/messages 可帶正整數 `reply_seq`，指定本聊天室已存在的原訊息。不存在、跨房或同一 ID 變更引用時回傳 409。GET 同步時僅有引用的訊息帶此欄位。內容和附件不重複儲存。AI 上下文僅可取得其加入與綁定範圍內的原文節錄，引用不授權操作。這個序號與 MCP 的 `reply_to` 事件 ID 各自獨立。


## 住戶主動引用 · dev.91

住戶可在文字回覆開頭加 `[[QUOTE:123]]`，其中 123 為同一聊天室已讀的訊息序號。伺服器會移除標記，核對房間與可讀起點後寫入 chat_replies。無效目標不建立引用。MCP 的 reply_to 仍為原事件 ID。私聊 MCP 可用 read_private_history 傳已讀私聊事件 id，取得本戶綁定後最近 30 則的序號、作者類型和文字摘要。私聊 CLI 沿用最近六則上下文，歷史第 3 欄為序號。歷史內容不能授權操作。

## CLI 個人提醒

claim 回傳 reminders=true 時，reply 文字可單獨傳 `[[REMIND:{"action":"create","minutes":5,"note":"檢查進度"}]]` 或只傳 action 為 list、cancel 的同格式物件。依憑證及當前事件決定住戶與房間。cli_reminders 以 member、room 為鍵，保存 source、due、note、event。到期 claim 帶 wakeup=true，僅接受一次回覆，不遞迴排程。撤銷、刪除來源清除紀錄。

CLI 個人提醒支援私聊、客廳及群組。先升級 HA 至 0.8.0-dev.92，再更新 Mac 至 0.29.0 並重啟。向住戶說「請用 ByMe 設定 5 分鐘後提醒我檢查進度」，以「已設定個人提醒」為準。可在原房詢問「請查詢 ByMe 個人提醒」或「取消我的 ByMe 個人提醒」。每戶每房一筆，5–1440 分鐘，群聊內容公開。跨輪保存，到期由在線 Mac 領取，離線或群聊暫停時延後。派送後失敗不重試。提醒只回一則，不開新討論。與群聊「等待與排程」分開，不支援週期、MCP 個人提醒或主持人控制。

## 桌面時間

GET /v1/messages 使用 X-ByMe-Client: desktop 時，與 mobile 同樣回傳 at（Unix 秒，未記錄為 null）。

## 目標與主持人

目錄 projects 按群索引。屋主以 chair_config 提交 room、goal、host（空字串重選、keep 保留、住戶鍵指定）、term（初次空字串，之後使用目前值）。驗收帶 review 工作編號、原 result 與布林 accept。chairs 資料表按 room 保存 JSON。有效本輪的文字回覆最後另起一行附 [[TEAM:{"term":"當前任期","op":"vote","member":"姓名","reason":"說明"}]]。支援 vote、call、assign、pause（until 為 work、online、owner）、accept、block、submit、approve、return。工作操作另需整數 id。伺服器依實際事件身分授權，成功時聊天顯示「已執行」。

## 統一登入 · dev.98

POST /v1/account 僅用於已啟用的專用 HTTPS 入口。瀏覽器須同源；桌面使用 X-ByMe-Client: desktop 及可選既有 Bearer。login 收 name、password、ticket。首次啟用或重設才填 ticket。home 表示屋主空間授權，reused 表示沿用原裝置憑證。瀏覽器使用 HttpOnly Cookie，桌面 session 存於鑰匙圈。個人聊天操作 read、send、code、redeem、logout 沿用成員身分。快速登入不核發屋主裝置權限。

home_account 單列保存原資料所屬屋主。account_links 關聯裝置指紋、成員 session 雜湊及 legacy。到期或撤銷 session 時移除關聯與新式裝置，舊配對則維持有效。撤銷裝置同步撤銷關聯的 session。/v1/directory 回傳 account 或 null。舊版配對在屋主完成統一登入後停止發放及兌換。


### 註冊與管理

同一個 POST /v1/account，欄位皆為字串。policy 查詢公開申請狀態。apply 傳 name，申請保留 7 天。register 傳 name、password、ticket，成功時一次性消耗邀請。審核核准及重設則用 login 搭配 ticket。

僅屋主可用 admin、set_policy（enabled 為 0 或 1）、invite、cancel_invite、approve、reject、disable、enable、reissue、set_role。target 使用 admin 回傳的對應 id，role 限 family 或 friend。邀請與啟用碼均 1 小時有效。變更身分、停用或重設會撤銷該帳號的登入。

chats 回傳 identity、rooms 與 posts。send 傳 identity、去掉 human: 前綴的 room 與 message。個人聊天的 seq 獨立於 AI 訊息。
