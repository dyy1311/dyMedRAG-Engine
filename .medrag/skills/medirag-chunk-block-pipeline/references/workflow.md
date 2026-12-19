# 按篇审核

[English](workflow.en.md)

ID 取最终篇号，RID 为本次审核编号。核对停止文件、授权和版本。逐条检查，失败即停。两条管线串行使用同一本总账。

## 教材与临床资料

```bash
python -m tools.chunk.segment.detect_blocks --corpus "$ID"
python -m tools.chunk.segment.detect_blocks --corpus "$ID" --apply
python -m tools.chunk.qa.review_body --stage review_unknown --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage review_body --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage review_final --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage apply --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage review_guard --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID"
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID" --apply
python -m tools.chunk.qa.qa_chunk --corpus "$ID" --run-id "$RID" --apply
```

## 文献与前沿

```bash
python -m tools.chunk.L5_6.scope_L5_L6 --corpus "$ID"
python -m tools.chunk.L5_6.detect_blocks_L5_L6 --corpus "$ID"
python -m tools.chunk.L5_6.detect_blocks_L5_L6 --corpus "$ID" --apply
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_unknown --corpus "$ID" --apply
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_body --corpus "$ID" --apply
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_final --corpus "$ID" --apply
python -m tools.chunk.L5_6.apply_L5_L6 --corpus "$ID" --apply --ledger
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_guard --corpus "$ID" --apply
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID"
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID" --apply
python -m tools.chunk.L5_6.qa_L5_L6 --corpus "$ID" --run-id "$RID" --force --apply --ledger
```

## 出门分歧

逐条检查。文献 5% 为层报告线，不据此给单篇放行。教材及临床资料按同版抽样输出准备 FILE，每行 JSON 写 corpus_id、ledger_sha256、expected_type、reason（1 到 300 字，不含原文）。覆盖且只覆盖分歧。NEW_RID 为新报告编号。确认正文或表格误进误出一次即拒绝。重跑须指定同一有效复核文件。

```bash
python -m tools.chunk.qa.qa_chunk --corpus "$ID" --force --exit-review "$FILE"
python -m tools.chunk.qa.qa_chunk --corpus "$ID" --force --exit-review "$FILE" --run-id "$NEW_RID" --apply
```

## 终裁

报告篇号、运行号、原因、已填和空缺数量。询问用户自行裁决或授权补空。用户未答时暂停该篇，已有授权按其范围执行。

```bash
python -m tools.chunk.qa.finalize --run-id "$RID" --corpus "$ID" --export review.jsonl
```

逐行核对上下文，只填 final_human_decision，完整保留所有字段和行。人工决定优先，冲突交用户。明确授权才在另一份副本补空作为终裁。只有一份时省略另一选项。预演返回 1 表示仍有空缺，2 表示冲突或输入错误，0 才可应用。

```bash
python -m tools.chunk.qa.finalize --run-id "$RID" --corpus "$ID" --user user.jsonl --agent agent.jsonl
python -m tools.chunk.qa.finalize --run-id "$RID" --corpus "$ID" --user user.jsonl --agent agent.jsonl --apply
```

按输出以写前指纹执行 hashchain。版本改变重新导出。质检失败状态不会被终裁清除。核对零未决与哈希后预演严格切片。
