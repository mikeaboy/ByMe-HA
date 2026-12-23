# ByMe-HA 工作規範

## 新住戶開發規則

新增或修改 AI 住戶、平台、連線方式前，先讀[共用住戶功能表](https://github.com/mikeaboy/byme/blob/main/docs/architecture/AGENT_SPEC.md)與[跨端測試計畫](https://github.com/mikeaboy/byme/blob/main/docs/development/TEST_PLAN.md)。逐項實作 R01–R14，核對 C01–C05 支援範圍。沿用既有入住、狀態、群規、隔離及撤銷流程，不另建互相矛盾的標準。

交付時逐列登記結果、測試證據與限制，分開記錄模擬和實機。缺少必備功能須標明受阻，不能標成完整支援。同步更新使用手冊和受影響的服務契約。若變更共用要求，先更新同一份功能表。

## 分支規則

- 除非使用者明確要求另開專案，否則在現有專案的 `main` 上工作並直接提交。
- 建立任何新分支前，必須先取得使用者明確同意。另開專案不代表同意建立分支。
- 若無法直接提交至 `main`，先說明原因並徵求同意，不自行開分支。


## 文件維護

依[文件入口](docs/README.md)更新受影響的服務契約、資料模型或維運流程。商店安裝步驟放 server/DOCS.md，版本異動寫入 server/CHANGELOG.md。變更跨端行為時同步 ByMe 驗收案例。
