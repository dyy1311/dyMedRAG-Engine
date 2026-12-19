# 范围和契约

[English](tools-and-contract.en.md)

教材与临床资料使用 tools.chunk.segment、qa、manifest，排除独立索引的 l4_statpearls、药品和术语。文献与前沿使用 tools.chunk.L5_6。显式指定一个范围，优先 --corpus。变更后勿仅选新增。不要为了修一篇强制重审全库。

区块文件（A11）按原始行覆盖，空行也保留。总账（A13）在 chunk/manifest.jsonl，每篇一行。核对层、路径、数量、输入、基线、放回后文件和四份审核账指纹。空账也保留。只有正文与 HTML 表格进入检索，编号列表保留正文，图题归版面。最终类型如下。

`body`, `table`, `cover`, `copyright`, `toc`, `heading`, `preface`, `acknowledgements`, `contributors`, `index`, `appendix`, `references`, `exercise`, `navigation`, `boilerplate`, `blank`, `off_topic`、`back_matter`
