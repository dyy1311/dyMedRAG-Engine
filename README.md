# dyMediRAG

[English](README.en.md) · [完整指南](guides/zh/README.md) · [Skills](.medrag/README.md)

MediRAG 是本机运行的医学资料解释工具。你选定可用资料，外部 Agent 按四个 Skill 建库。网页 dyMed 从本机检索段落和章节，结合追问生成解释。普通用户看到回答和检索计数，专业用户还能展开摘录，逐句核对原文。

**首次运行只有引擎。** 不附带教材、说明书、术语表、索引或已建 Wiki。网页可先注册和浏览。完成单篇建库、配置云端服务和本机 Qdrant 后才能验证问答。

**仅供学习与解释。** 模型可能漏掉限定条件、误引或混淆版本。不要据此诊断、开药或分诊。默认云端调用可能计费并发送对话、健康信息及资料片段，字段检查默认关闭。先使用合成资料。仅在可信个人电脑上通过回环地址运行。

[首次运行](guides/zh/01-quick-start.md) · [配置与隐私](guides/zh/03-configuration.md) · [空库与建库技能](guides/zh/06-library-setup.md) · [账号、问答与像素诊疗室](guides/zh/04-accounts-and-chat.md) · [健康档案、槽位与本地存储图解](guides/zh/05-health-records.md) · [排错与诊断](guides/zh/13-troubleshooting.md)

### 像素诊疗室

登录后选中会话，进入像素诊疗室。两位医师的动画和气泡随阶段更新。放行后逐段显示回答。返回对话可查同一轮，档案变更仍须确认。

![系统架构](guides/zh/assets/architecture.svg)

[一次查询流程图](guides/zh/11-agent-and-modes.md)

[系统架构](guides/zh/02-architecture.md) · [项目词典](guides/zh/14-glossary.md) · [字段与接口](guides/zh/15-field-reference.md) · [工具与命令](guides/zh/16-tool-reference.md)

在完整克隆的根目录执行 `python .github/check_release.py`，检查当前提交及祖先中的文件路径、空模板和常见凭据模式。推送前还需人工复核内容和目标分支。可查看 [CI 配置](.github/workflows/ci.yml)，了解空库首装与网页构建检查。

[Apache-2.0](LICENSE) · [Notices](NOTICE.md)
