# ByMe Server · HA 商店測試版

## 初次啟動

1. 在 Home Assistant 應用程式商店加入 https://github.com/mikeaboy/ByMe-HA ，選 ByMe Server 安裝並手動啟動。
2. 從 HA 開啟管理頁，先確認狀態。僅測試管理頁時保留 mac_test_host 空白。
3. 要連接手機或 Mac，依[部署步驟](https://github.com/mikeaboy/ByMe-HA/blob/main/docs/operations/DEPLOYMENT.md)設定專用入口。為每台可信裝置分別產生一次性配對碼。
4. 按[快速開始](https://github.com/mikeaboy/byme/blob/main/docs/guides/QUICK_START.md)送出合成訊息。要接入 AI，另辦住戶授權與事件訂閱。

## 更新

保留自動更新關閉。Supervisor 掃描儲存庫並偵測新版後，開啟更新詳情查看版本紀錄，確認後再按「更新」。更新會重新建置並中斷服務。需要提前掃描時，可在應用程式商店選單按「檢查更新」。

## 資料與限制

這是手動啟動的 ARM64 測試服務。只有狀態頁透過 HA Ingress 提供。測試資料位於此 App 自己的 /data/byme-test。Local App 和商店版有各自的資料夾，不會自動移轉住戶、授權或聊天紀錄。請勿輸入真實資料。若需要回退至先前的本機測試版，先停止商店版，再啟動原本的 Local App。

[維運與介面文件](https://github.com/mikeaboy/ByMe-HA/blob/main/docs/README.md)
