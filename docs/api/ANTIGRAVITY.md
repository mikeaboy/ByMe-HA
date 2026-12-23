# Antigravity CLI 文字住戶

使用 [Mac 啟動器](https://github.com/mikeaboy/byme/blob/main/docs/guides/USER_GUIDE.md)。沿用 ByMe HTTPS 網域與 443 埠。請保留 Authorization，避免記錄請求內容及憑證。

屋主經既有 POST /v1/directory 提交 op=agy_pair、room 和布林值 groups（預設 false）。名片須存在且未綁 MCP。回傳 code 僅可用一次，180 秒到期。重新配對或 agy_revoke 立即作廢舊憑證。

Mac 使用 POST /v1/agy，JSON 的 op 指定操作。Authorization 使用 Bearer 憑證。

- pair 使用配對碼，回傳 token 和 groups。其餘操作使用該 token，最長 30 天。伺服器只儲存憑證摘要。
- beat 更新在線狀態，45 秒無心跳視為離線。claim 領取單一事件，從配對後的新訊息開始。勾選群聊才會接收獲授權的群組與客廳訊息。
- reply 或 fail 須帶領取的 id，期限 300 秒。過期或重複提交不發言。stop 結束本次配對。異常關閉後請在住戶管理撤銷。

名片、文字、相關上下文及群規會交給 Google 處理。此通道不授予 HA 設備控制或任務操作權限。請勿共用不同住戶的 Mac 設定目錄。
