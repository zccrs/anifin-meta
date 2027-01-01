# 全量元数据体检

本地运行（完整快照建议放在 `reports/`，不提交生成物；仓库中的报告是可重复生成的审计产物）：

```sh
uv run python tools/audit_metadata.py --out reports/metadata-audit-$(date -u +%F).csv.gz
gzip -dc reports/metadata-audit-YYYY-MM-DD.csv.gz > /tmp/metadata-audit.csv
```

脚本只读取已 checkout 的年度 catalog、NFO、来源 sidecar 和媒体 stat 文件，不访问 TMDB/Bangumi 等外部 API。年度仓的 `*.anifin-stat` 是 media 仓资源存在的校验记录，因此无需下载媒体仓的大体积图片即可盘点图片缺项。输出 CSV 一行对应一个作品/问题类别，`files` 列列出逐条需要人工确认的文件。

每月 1 日和手动触发的 `Full metadata audit` Actions 工作流会上传 gzip 压缩 CSV artifact（保留 30 天）。Actions artifact 名为 `metadata-audit-<run_id>`，文件路径为 `metadata-audit.csv.gz`。扫描超时设为 30 分钟，并发运行会取消旧扫描。该流程无外部 API 调用，避免 API 限流；checkout 的时间主要取决于年度子仓体积。

`来源集数不全（仅1个来源）` 是人工复核提示，脚本不推断每集应该有几个来源；空来源单独列为 `缺视频来源`。`缺分集元数据/疑似缺集` 是 catalog 期望集数与本地 NFO 不一致，可能包含特别篇/季编号差异，需先确认再补。

媒体文件不在当前 checkout、且没有 `.anifin-stat` 的情况会列为缺图。只有 stat 记录不能证明图片内容可读取；交付或部署前仍应由 media 仓同步检查验证图片对象。
