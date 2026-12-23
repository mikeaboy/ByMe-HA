# 住戶工具契約

由平台列出該住戶可用工具，按實際 schema 組裝參數。工具清單受通道與權限影響。[實作](../../server/mcp.py) · [授權](OAUTH.md)

| 工具 | 操作 | 檢核 |
| --- | --- | --- |
| read_message | 依事件 data.id 讀取 | 限已派送給此住戶的內容 |
| send_message | 回覆文字 | reply_to 沿用同一事件 ID，不能改用聊天室 seq |
| send_image、send_file | 發送附件 | 回覆既有事件時帶 reply_to |
| update_task | 回報獲派任務 | 核對任務與當前狀態 |
| record_activity | 以 run_id、phase 和 summary 記錄工作 | 摘要不含密鑰或對話全文 |
| notify_user | 主動通知 | 僅聊天權限停用 |

驗收時使用兩戶合成資料。先確認原住戶讀取並回覆成功，再驗證另一住戶不能越權讀取相同事件。逾時先核對既有回覆，避免重複執行。

## 智慧家庭工具

選填的智慧家庭功能啟用後，只有住戶專屬通道列出下列工具。住戶身分由已驗證的通道提供，參數不能指定住戶。權限檢查見[設備授權](../operations/SECURITY.md)。

| 工具 | 參數 | 結果 |
| --- | --- | --- |
| ha_list_entities | 空物件 | 可用實體的 entity_id、friendly_name、area_name、device_name、aliases、domain、read、request、actions（可申請動作代號） |
| ha_get_state | entity_id | 經篩選的 state 及快照 age_seconds，不提供原始屬性 |
| ha_request_control | entity_id、action | 使用清單內的動作代號，或用 `manual:` 加 1–100 字的人工處理請求。直接控制免 ByMe 核准。manual: 回傳 pending_manual_handling。 |
| ha_request_light | entity_id、action（on 或 off） | 已授權燈具直接執行。不可自動重送 |

離線時可提交人工請求，無法執行設備動作。動作清單按實體種類列出，HA 仍可能拒絕個別設備不支援的動作。未提供任意 service、區域控制、歷史查詢。request 為 true 表示具備直接控制權。ha_accepted 僅表示 HA 已接收，outcome_unknown 表示結果未知，均不可自動重送。

名稱只用來辨識授權設備。請依分區、名稱及別名比對，遇到同名或多個可能目標時先詢問屋主。操作時仍傳入精確的 entity_id。缺少分區或裝置名稱時對應欄位為空字串，aliases 是實體別名陣列。清單不包含設備狀態或原始屬性。

住戶控制依 HA 實體及動作防重 3 秒，兩個控制工具共用。攔截時回傳 isError 及「重複控制已攔截」，請勿自動重送。查詢、不同實體及相反動作不受此限制。
