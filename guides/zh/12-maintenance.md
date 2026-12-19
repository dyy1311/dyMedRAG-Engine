# 12 · 更新、迁机与回退

[English](../en/12-maintenance.md) · [目录](README.md) · [MediRAG](../../README.md)

先停止副本写入。备份整套原件、登记、区块和审核记录、vector、词典、配置以及对应 Qdrant 快照。用户资料另行备份，密钥和口令分开保管。更新用完整独占副本与独立向量实例，保留现用服务。

同名修订按[首篇末节](../../.medrag/skills/medirag-ingest-to-wiki/references/first-book.md)提交到 _revision。原件或许可不符时停止。用新批次复核，按[替换顺序](../../.medrag/skills/medirag-ingest-to-wiki/references/workflow.md)更新双索引。授权迁机见[恢复手册](../../.medrag/skills/medirag-ingest-to-wiki/references/local-install.md)。

替换已有点用 --replace，禁止先删旧点。核验新旧关键词和未改篇，摘要写完后重建定位。切换时退出旧会话，停止旧写入进程，连同服务地址切换整个版本。回退同理。已付模型费和已提交档案不能随代码回滚。

---

[主循环与回答模式](11-agent-and-modes.md) · [排错与诊断](13-troubleshooting.md)
