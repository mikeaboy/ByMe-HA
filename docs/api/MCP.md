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
