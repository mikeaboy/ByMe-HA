# 部署測試入口

由[商店安裝](../../server/DOCS.md)完成後，依序核對下圖兩條路徑。管理入口僅供屋主操作。

```mermaid
flowchart TB
  Owner[HA 管理頁] -->|Ingress| Panel[管理介面]
  Device[Mac 或手機] -->|HTTPS 經 Cloudflare Tunnel| S[ByMe Server 8100]
  Agent[雲端住戶] -->|OAuth 與 MCP| S
```

## 設定與撤銷

1. 保持 isolated_import_preview 關閉。將 mac_test_host 設為專用測試主機名稱，例如 byme-test.example.com，只填小寫域名。儲存並重新啟動。選項空白或載入匯入副本時不開放測試入口。
2. 開啟 ByMe Server 網頁介面，查看「手機與 Mac 連線」。在現有 Tunnel 新增獨立的 HTTPS 主機名稱，服務填畫面所列的 HTTP 內部目的地（連接埠 8100）。保留原 Host 和 X-Forwarded-Proto，不要改正式 MCP 路由。若內部名稱無法解析，請確認 Tunnel 在 HA App 網路，並核對 App ID 將底線換成連字號後的 DNS 名稱。請勿公開 8099、HA 管理頁或在路由器開埠。
3. 已配對的 Mac 啟動後會自動重連。首次配對時，在 HA 按「產生一次性配對碼」，三分鐘內在 Mac 主畫面輸入頁面顯示的 HTTPS 網址及配對碼。新配對碼會使上一組失效。不要分享截圖或貼入對話。若遇登入網頁或轉址，Mac 無法交換權杖，請檢查測試入口的存取政策，保留正式入口的保護。
4. 分別在私聊與群組送出不同文字。重開測試視窗，保留網址、清空配對碼後重連，核對各房間。已授權訂閱的私聊會派送給 AI。
5. 重新整理 HA 頁面查看裝置，最新配對列在最上方。按「撤銷裝置」後，該裝置下一次同步會被拒。Mac 可再忘記本機授權。完成後撤銷所有測試裝置、移除測試路由並清空 mac_test_host，重新啟動。只關閉入口不會刪除裝置權杖。

測試住戶需將 /mcp/、/residents/ 與 /.well-known/ 轉送至同一服務。額外登入頁會阻斷探索。手機入口使用 /mobile/。

## 更新順序

先確認[副本與復原條件](BACKUP.md)，更新 HA，再完整重啟新版 Mac 並重新整理手機。核對裝置、住戶和兩個房間的同步後再測試事件。失敗時先[按症狀排查](TROUBLESHOOTING.md)。
