# 裝置 HTTP 契約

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
