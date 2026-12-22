# dyMediRAG

[English](README.en.md) · [完整指南](guides/zh/README.md) · [Skills](.medrag/README.md)

MediRAG 是在本机运行的医学资料解释助手。用自己的授权资料建库后，可以在 dyMed 网页中提问和追问。系统检索本地段落和章节，结合会话中的个人信息组织回答。普通用户可查看回答和检索计数，专业用户还可展开摘录，逐句核对原文。

**首次运行只有引擎。** 不附带教材、说明书、术语表、索引或已建 Wiki。网页可先注册和浏览。完成单篇建库、配置云端服务和本机 Qdrant 后才能验证问答。

**仅供学习与解释。** 模型可能漏掉限定条件、误引或混淆版本。不要据此诊断、开药或分诊。默认云端调用可能计费并发送对话、健康信息及资料片段，字段检查默认关闭。先使用合成资料。仅在可信个人电脑上通过回环地址运行。

[首次运行](guides/zh/01-quick-start.md) · [配置与隐私](guides/zh/03-configuration.md) · [空库与建库技能](guides/zh/06-library-setup.md) · [账号、问答与像素诊疗室](guides/zh/04-accounts-and-chat.md) · [健康档案、槽位与本地存储图解](guides/zh/05-health-records.md) · [排错与诊断](guides/zh/13-troubleshooting.md)

## 一条消息，两个结果

> **合成示例**　请记下我的花粉过敏史。药品 A 的说明书列出了哪些禁忌？

假设本机已装好并启用合成说明书，自动模式选择分步分析。**询问药品 A 不代表正在服用它。** 画像链从原话中整理会话事实。医学分析链据此检索原文，把总结和必要的追问交回主 Agent。主 Agent 改写成答稿，由 Python 宿主检查引用编号和措辞后决定是否展示。

[![主 Agent 分配任务，医学分析链回传总结，宿主审核答稿。档案变更另由用户确认。](guides/zh/assets/one-turn.svg)](guides/zh/assets/one-turn.svg)

**收到回答后，过敏史可能仍待确认。** 档案变更链对照原话与已有档案，列出建议。宿主核对提案编号，只写入用户勾选并确认的项目。取消更新不会删除对话原文。

[主 Agent 与子 Agent 调用图](guides/zh/02-architecture.md) · [直答与分步分析](guides/zh/11-agent-and-modes.md) · [会话画像的 12 个字段](guides/zh/assets/portrait-slots.svg) · [说明书的六类安全信息](guides/zh/assets/safety-sections.svg)

## 从空库到第一次可核对的回答

1. **选一篇有权使用的资料。** 先在[独立目录初始化空库](guides/zh/06-library-setup.md)。外部 Agent 通过[四项建库技能](.medrag/README.md)处理收件、区块审核、索引和知识目录。先核对[许可、版本和外发范围](guides/zh/07-source-intake.md)。
2. **核对双索引。** 按[索引指南](guides/zh/09-index-and-wiki.md)切片并写入 SQLite FTS5 和 Qdrant。按集合将应入库的切片数与全文索引行数、向量点数逐一比对。再抽取一个 `text_id`，沿章节和行号回查原文。
3. **用原文独有的短语试查。** 装载后运行[检索探针](guides/zh/10-retrieval.md)，分别看关键词检索、向量检索和精排返回的段落，再核对答稿的引用。说明书层默认未启用，未检索到某一栏时不能推断用药安全。

## 怎样定位一次问答中的错误

一次关于“血红蛋白”的提问召回了无关的过敏原说明书，最终回答却没有引用它。排查这类问题时，依次对照**原问题、候选文档、实际送给模型的段落、最终引用**，才能看出错在召回还是生成。

| 开发期回归用例 | 如何复查 | 当时观察到的结果 |
|---|---|---|
| 教材问答误报说明书缺栏 | 将缺栏提示限定到药品问题。用真实模型和受限检索重跑同一组 5 道合成教材题，另用两版合成说明书核对必要提示。 | 出现无关提示的题数从 5/5 降至 0/5。 |
| 断线重试重复执行 | 在 Chromium 和 HTTP 服务中用模型替身测试两种屏宽、两种断线情形。服务端按 `turn_scope` 和 `send_id` 核对重试。 | 4 种组合中，每次发送都只执行了一轮。 |

这些结果只覆盖上述开发样例，不能据此估计医学准确率或临床效果。遇到断线时，先[查看回执与会话状态](guides/zh/13-troubleshooting.md)，再决定是否重发。

## 界面与开发文档

### 像素诊疗室

登录后选中会话，进入像素诊疗室。两位医师的动画和气泡随阶段更新。放行后逐段显示回答。返回对话可查同一轮，档案变更仍须确认。

[系统架构](guides/zh/02-architecture.md) · [项目词典](guides/zh/14-glossary.md) · [字段与接口](guides/zh/15-field-reference.md) · [工具与命令](guides/zh/16-tool-reference.md)

在完整克隆的根目录执行 `python .github/check_release.py`，检查当前提交及祖先中的文件路径、空模板和常见凭据模式。推送前还需人工复核内容和目标分支。可查看 [CI 配置](.github/workflows/ci.yml)，了解空库首装与网页构建检查。

[Apache-2.0](LICENSE) · [Notices](NOTICE.md)
