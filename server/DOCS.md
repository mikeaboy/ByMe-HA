# ByMe Server 測試版

在應用程式商店加入 `https://github.com/mikeaboy/ByMe-HA`，選擇 **ByMe HA** 分類中的 **ByMe Server**。安裝後按「啟動」與「開啟網頁介面」。首次建置需下載 Python 基礎映像與 Pillow。

## 更新

保留自動更新關閉。Supervisor 掃描儲存庫並偵測新版後，開啟更新詳情查看版本紀錄，確認後再按「更新」。更新會重新建置並中斷服務。需要提前掃描時，可在應用程式商店選單按「檢查更新」。

## 資料與限制

這是手動啟動的 ARM64 測試服務。只有狀態頁透過 HA Ingress 提供。測試資料位於此 App 自己的 /data/byme-test。Local App 和商店版有各自的資料夾，不會自動移轉住戶、授權或聊天紀錄。請勿輸入真實資料。若需要回退至先前的本機測試版，先停止商店版，再啟動原本的 Local App。

## 加密副本驗證

首次啟動會在 App 的 `/data/resident-vault/recipient.pem` 建立本機 RSA 接收金鑰。Ingress 頁只提供公鑰下載。Mac 使用公鑰加密副本後，把預期 SHA-256 填入 HA 的 `import_sha256` 選項，並將密文放入設定資料夾的 `incoming/<sha256>.sealed`。App 只做完整性與資料格式檢查，不會啟用正式 MCP 路由或接收舊訊息。HA 的 `/data` 由 Supervisor 管理且不經公開 Ingress。

## 隔離住戶路由預覽

`isolated_import_preview` 預設關閉。開啟後，App 會從已核准副本建立兩戶各自的 OAuth/MCP 路由和歷史資料。此模式只綁定 App 內部 loopback，外送傳輸會停用，不會改 Cloudflare Tunnel。每戶授權檔與歷史資料會複製到 App `/data` 私有目錄，目錄權限為 `0700`、檔案權限為 `0600`。停用選項不會刪除已匯入資料；重新匯入必須使用新的空白資料目錄，避免覆寫執行中資料。
