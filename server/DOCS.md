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

## 智慧家庭權限 · dev.50

從 dev.49 升級時保留原本的屋主 ID、TLS 主機與加密憑證。更新後重新整理管理頁，確認設備清單可同步，再用已授權住戶讀取測試狀態。Core 的 WSS 入口必須直接提供 /api/websocket，遇到 HTTP 轉址會停止連線。若操作結果不明，先在 HA 核對設備狀態，請勿直接重送。

**從 dev.48 升級**　若曾填過 home_token，請先在 HA 撤銷舊權杖，清空舊版 home_token、home_password 並儲存。已升級者也請撤銷並換發。舊設定、匯出檔和舊備份不會由新版抹除。新版不讀取舊值進行連線，勿重新使用舊密碼。

### 一次設定

1. 使用可信 HTTPS 進入 HA 管理頁。先設定 mac_test_host，關閉隔離匯入預覽。初次開啟 ByMe Server 管理頁時，確認登入的是屋主，複製「目前 HA 使用者 ID」。若無 ID，檢查 Ingress 是否傳入使用者身分。
2. App 設定的 home_owner_id 填上述 32 位 ID。這是核准操作的人。home_tls_host 填自己的 HA Core 主機名和選填埠，例如 ha.example.org:8123。不要填網址路徑、通訊協定或 ByMe MCP 位址。只用自己控制、App 能解析及驗證 TLS 憑證的入口。若只有明文 HTTP，先不要啟用。若使用反向代理，代理能接觸權杖。
3. 儲存並重新啟動。啟用後整個 ByMe Server Ingress 管理頁限指定帳號。若 403，從 HA App 設定核對或清空兩個選項再重啟。這不會清除憑證。
4. 另用專用的非管理員 HA 帳號建立長期存取權杖。回到屋主帳號，在 ByMe Server 管理頁「智慧家庭權限」核對目標主機，輸入新權杖與兩次獨立的設備管理密碼（16–64 字），按「加密儲存」。不要貼到聊天、App 設定或截圖。重新整理確認同步。儲存成功不代表 WSS 或帳號驗證成功。同步失敗時檢查憑證信任、連接埠、帳號及登錄權限，不要改用管理員。
5. 後續啟動自動解密。變更授權和核准燈具時仍需密碼。每輪同步後等待 60 秒，重新整理頁面查看。先核對設備及連動自動化，再加入開放清單並逐戶設定。溫濕度限讀取，高風險與未知設備封鎖。燈具申請須在 60 秒內核對住戶及燈具並允許一次或拒絕。核准後至 HA 確認實際狀態。

### 撤銷與復原

- 「緊急撤銷全部授權」取消設備開放和住戶授權。若懷疑權杖外洩，直接在 HA 撤銷。
- 換發或停用時，在「更換或移除權杖」輸入 DELETE 和設備管理密碼，清除憑證與授權。另至 HA 撤銷舊權杖。停用時再清空兩項設定並重啟。
- 主機或屋主 ID 改變時先還原原設定。若備份還原後金鑰缺失，先撤銷舊權杖，依管理頁提示輸入 RESET 清除無法解密的資料，再用新權杖設定並逐戶重新授權。
- 忘記管理密碼且憑證仍有效時，先在 HA 撤銷該權杖，停止 App，再由具備 App 私有資料維護權限的人移除這個 App 的 /data/byme-home.key。啟動後走上面的 RESET 流程。不要刪除聊天庫。

[權限邊界與驗收](https://github.com/mikeaboy/ByMe-HA/blob/main/docs/operations/SECURITY.md)
