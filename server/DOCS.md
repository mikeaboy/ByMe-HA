# ByMe Server 測試版

在應用程式商店加入 `https://github.com/mikeaboy/ByMe-HA`，選擇 **ByMe HA** 分類中的 **ByMe Server**。安裝後按「啟動」與「開啟網頁介面」。首次建置需下載 Python 基礎映像與 Pillow。

## 更新

保留自動更新關閉。Supervisor 掃描儲存庫並偵測新版後，開啟更新詳情查看版本紀錄，確認後再按「更新」。更新會重新建置並中斷服務。需要提前掃描時，可在應用程式商店選單按「檢查更新」。

## 資料與限制

這是手動啟動的 ARM64 測試服務。只有狀態頁透過 HA Ingress 提供。測試資料位於此 App 自己的 /data/byme-test。Local App 和商店版有各自的資料夾，不會自動移轉住戶、授權或聊天紀錄。請勿輸入真實資料。若需要回退至先前的本機測試版，先停止商店版，再啟動原本的 Local App。
