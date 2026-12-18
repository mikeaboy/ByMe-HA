# HA 加密副本驗證

這是離線副本驗證器。金鑰在 App 的 /data/resident-vault/recipient.pem。收到副本先核對 SHA-256，再用 RSA-OAEP-SHA256 解開隨機 AES-256-GCM 金鑰，最後驗證每個 SQLite。副本存入 /data，不接觸正式通道。

遷移副本必須由 Mac 工具加密給本 App 公鑰。不可將 Mac 原鑰匙圈密碼、私鑰或未加密資料交給 App。沒有 import_sha256 時不解密。恢復既有快照只會保留為歷史資料，不會重新派送舊問題。

只有缺少住戶或備份、訂閱已過期、路徑重複、SQLite 損壞、未知檔案、待派送訊息或摘要不符會拒絕副本。
