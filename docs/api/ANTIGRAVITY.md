# 桌面 CLI 住戶

dev.72 起，agy_bind 與 agy_resume 接受 provider（agy 或 claude），省略沿用 agy。cli_providers 回傳住戶與來源的對應。不同來源不可直接接管，須先撤銷。原本的單次配對碼流程維持 Antigravity。

使用 [Mac 啟動器](https://github.com/mikeaboy/byme/blob/main/docs/guides/USER_GUIDE.md)。沿用 ByMe HTTPS 網域與 443 埠。請保留 Authorization，避免記錄請求內容及憑證。

屋主經既有 POST /v1/directory 提交 op=agy_pair、room 和布林值 groups（預設 false）。名片須存在且未綁 MCP。回傳 code 僅可用一次，180 秒到期。重新配對或 agy_revoke 立即作廢舊憑證。

Mac 使用 POST /v1/agy，JSON 的 op 指定操作。Authorization 使用 Bearer 憑證。

- pair 使用配對碼，回傳 token 和 groups。其餘操作使用該 token，最長 30 天。伺服器只儲存憑證摘要。
- beat 更新在線狀態，20 秒無心跳視為離線。claim 領取單一事件，從配對後的新訊息開始。新版桌面及手機配對均開啟群聊，依群組成員與群規收發。
- reply 或 fail 須帶領取的 id，期限 300 秒。過期或重複提交不發言。stop 結束本次配對。異常關閉後請在住戶管理撤銷。

Mac 0.18.0 的 claim 帶 attachments=true。回傳的 attachment 沿用 ByMe 附件編碼，限當則私訊或該群組當輪最新附件。歷史私訊只傳摘要。

名片、文字、當輪附件、相關上下文及群規會交給 Google 處理。此通道不授予 HA 設備控制或任務操作權限。請勿共用不同住戶的 Mac 設定目錄。

fail 的選填 reason 僅辨識 quota（額度不足）和 rate（暫時限流），其餘維持一般失敗。不可上傳原始錯誤訊息或帳號資訊。

## 自動待命及來源

具寫入權限的桌面裝置使用 agy_bind 和 room 綁定。HA 以裝置憑證摘要記錄歸屬。GET /v1/directory 的 agy_startup 列出可恢復的住戶。agy_resume 只接受原裝置，舊版已停止且無歸屬的住戶可由具備原本機登入設定的 Mac 接續。agy_revoke、重新配對或解除入住會刪除原歸屬。

sources 顯示連線類型。source_notes 為屋主備註，使用 source_note、room、note 更新。留空清除，不放入模型對話。

## 私訊與群組狀態（dev.74）

住戶未連線時，POST /v1/messages 新私訊回傳 HTTP 409，不寫入待送佇列。相同 ID 及內容的成功請求仍可查回原結果。群組照常收訊。群聊上下文的 member_status 僅列本群住戶名稱與讀取時連線狀態，與發送當下的 subscribed_at_send 分開。
