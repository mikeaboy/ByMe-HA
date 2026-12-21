# SQLite 核心資料模型

範圍為裝置訊息庫和住戶事件庫。下圖以欄位值表示邏輯關係，未宣告跨庫外鍵。裝置訊息 id 與住戶事件 id 分屬不同流程。

```mermaid
erDiagram
  messages {
    INTEGER seq PK
    TEXT id UK
    TEXT room
    TEXT body
  }
  removed_rooms {
    TEXT room PK
  }
  subs {
    TEXT url PK
    TEXT sid
    BLOB key
    REAL expires
  }
  msg {
    TEXT id PK
    TEXT code
    TEXT answer
  }
  kinds {
    TEXT id PK
    TEXT kind
  }
  inbox {
    TEXT id PK
    TEXT kind
    TEXT body
  }
  msg ||--o| kinds : "事件分類"
  removed_rooms o|--o{ messages : "依 room 隱藏"
```

- [裝置庫](../../server/__init__.py)依 seq 增量讀取，id 用於冪等寫入。撤下房間後以 removed_rooms 排除紀錄，隱藏與刪除須分開驗證。
- [住戶庫](../../server/mcp.py)以 subs 判斷訂閱期限。msg 保存事件與回答，inbox 由轉送流程讀取。工作日誌以 run_id 和 phase 組合識別階段。
- 變更表結構前保留隔離副本。以重複寫入、舊游標續讀、移出群組及撤銷通道測試相容性。報告僅記錄筆數與去識別結果。
