# 伺服器模組與責任

| 入口 | 職責 | 何時查它 |
| --- | --- | --- |
| [啟動程序](../../server/__main__.py) | 建立服務、載入設定與住戶 | 服務無法啟動或入口未啟用 |
| [裝置服務](../../server/__init__.py) | 配對、裝置授權、房間同步與群聊入列 | 寫入失敗或裝置不同步 |
| [住戶管理](../../server/residents.py) | 綁定住戶與通道、驅動轉送 | 訊息已保存但未派送 |
| [轉送](../../server/bridge.py) | 將住戶回覆帶回聊天室 | AI 已回覆但裝置看不到 |
| [MCP](../../server/mcp.py) | 訂閱、事件、工具與回覆驗證 | 住戶未讀或回覆遭拒 |

管理面由 HA Ingress 提供。裝置端透過 [HTTP](../api/API_SPEC.md) 讀寫，住戶端透過 [事件](../api/EVENTS.md) 接收通知。資料如何對應見[核心資料模型](DATABASE.md)。
管理頁由 [admin_view](../../server/admin_view.py) 組合。分頁及搜尋程式由 Ingress 以每次回應獨立的 CSP nonce 載入，不使用外部資源。切換分頁只改變顯示，伺服器仍檢查每次操作的權限。

## 智慧家庭

[Home](../../server/home.py) 在同一個 ByMe Server 程序內處理設備同步、授權與稽核。私有 MCP 能讀取授權狀態及提出設備控制申請。只有 Ingress 的單次核准流程能呼叫[設備動作表](../../server/appliance_actions.py)內的服務。[操作限制](../operations/SECURITY.md)

[憑證儲存](../../server/home_secrets.py)與 Home 共用程序。Ingress 僅負責建立或清除憑證。每次 WSS 連線前自動解密，核准操作限指定 HA 屋主經 Ingress 送出，仍須逐次核准。

### Core 連線

每次 WSS 工作階段由呼叫端執行緒透過 asyncio.Runner 管理獨立事件迴圈。同步流程依序執行握手、驗證、查詢與關閉。禁止跟隨轉址，連線異常不自動重送控制指令。這項調整只影響 App 到 HA Core 的連線。

從 repo 根目錄執行 `python -m unittest discover -s tests -p test_home_wss.py` 重跑本機 TLS 測試。需安裝 OpenSSL 命令列工具，僅使用臨時憑證與回送位址。

### 智慧家庭同步診斷（dev.51）

Ingress 管理頁透過 POST ha-refresh 觸發既有同步流程，沿用擁有者、CSRF 與版本檢查，手動請求間隔至少 10 秒。手動和定期同步共用互斥鎖。進度與 UTC 時間只保存在記憶體，診斷使用固定訊息，不回傳例外原文或 HA 回應內容。重新整理結果只執行 GET。
