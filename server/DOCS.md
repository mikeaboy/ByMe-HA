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

## 智慧家庭權限 · 選用測試功能

1. 先設定 mac_test_host，關閉隔離匯入預覽。僅在可信內網和隔離測試設備使用。此版本固定連到 HA 內網 homeassistant:8123 的非 TLS WebSocket，不支援自訂連接埠或僅 TLS 的 Core。
2. 建立專用、非管理員 HA 使用者。用該帳號建立長期存取權杖，在 ByMe Server 設定填入 home_token。另設 home_password 作為獨立設備管理密碼（16–64 字，不得與清除密碼相同）。只在 HA 設定頁輸入，不要傳給 AI。保留空白則不啟用。儲存並重新啟動。
3. 在 HA 開啟 ByMe Server 管理頁的「智慧家庭權限」。清單每分鐘同步，重新整理頁面查看。若無法取得登錄或驗證帳號，請停用並排查，勿改用管理員權杖。
4. 核對設備與連動自動化，輸入設備管理密碼，選「加入開放清單」。再為已完成 OAuth 且非僅聊天的住戶選擇禁止、讀取、申請控制或兩者。溫濕度只提供讀取。高風險及未知設備獨立列出且不可授權。
5. 住戶提出燈具開關申請後，60 秒內重新整理管理頁，核對住戶識別碼及燈具實體，再輸入密碼允許一次或拒絕。管理頁可查最近 20 筆紀錄。核准後請在 HA 核對實際狀態。
6. 停用前先按「緊急撤銷全部授權」，再清空兩個選項、重啟並在 HA 撤銷專用權杖。請勿只關閉聊天視窗。

[權限邊界與驗收](https://github.com/mikeaboy/ByMe-HA/blob/main/docs/operations/SECURITY.md)
