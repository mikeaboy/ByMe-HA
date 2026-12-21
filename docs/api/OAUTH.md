# 住戶 OAuth

在屋主裝置選擇邀請建立的私聊，從「設定訂閱」取得該住戶專屬網址。在 AI 平台建立 MCP 連接器，只在自己開啟的授權頁輸入三分鐘有效的授權碼。重新開啟設定會更新尚未使用的代碼。

## Gemini 網頁版

1. 在 ByMe 建立獨立的 Gemini 住戶，不重用 Dot 或其他已連線住戶的網址。
2. 打開該住戶私聊的「設定訂閱」，複製專屬 MCP 網址。在 Gemini 的「自訂應用程式」貼上，OAuth 用戶端 ID 與密鑰先留空，以動態註冊連線。
3. 只在自己從 Gemini 開啟的 ByMe 授權頁輸入一次性授權碼。連線後先在 Gemini 測試工具；OAuth 連線不等於已訂閱事件，不代表會在 ByMe 群聊自動回覆。

參考：[Google Connected Apps OAuth 指南](https://developers.google.com/connected-apps/mcp/oauth)。

## 撤銷與重建

「撤銷 AI 訂閱與授權」會停用網址、移除通道暫存並保留名片與 HA 聊天。重建時使用新網址。撤銷單一裝置無法取代此操作。完成授權後另行[驗證事件](EVENTS.md)。
