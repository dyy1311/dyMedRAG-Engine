"""思考链提示词与宿主观察包装。按 loop.answer_lang 取句。召回命中 text 不走此表。"""
from __future__ import annotations

from tools.agent.thought_chain.config import ThoughtChainError

FRONTIER_MARKS = {
    "zh": ("未验证", "前沿"),
    "en": ("unverified", "frontier"),
}

CLIP_MARKS = ("...(截断", "...(truncated")

NO_MORE_EXTRA = (
    "no",
    "none",
    "nothing more",
    "that's all",
    "thats all",
    "no more",
    "no thanks",
    "nothing else",
    "stop here",
    "that's it",
    "thats it",
    "no need",
    "no further",
)

_LABEL_SOURCE = {
    "zh": (
        "引用说明书时保留来源、set_id 和目录版本年份 year，缺项说明未知。报告说明书目录年时，明确说明目录年份不能证明安全段已同步或为最新版。多条记录可合并说明。"
        "只报告实际核对过的栏目。正文中每个说明书编号只逐字抄写一次，分别对应其目录年份和栏目。编号只用 set_id 原值，不另列 L2-SPL- 书名或 text_id。提到未检索到的说明书栏目时，用一句话明确说明未检索到不代表没有风险，也不能断言库中没有该栏目。所查栏目齐全时不附缺栏提示。\n"
    ),
    "en": (
        "When citing a label, keep its source, set_id and catalog year. Mark missing values as unknown. "
        "When reporting catalog years, include one shared limitation for the labels. The year does not prove the sections are synchronized or current. "
        "Report only sections checked. Copy each label ID exactly once in the prose, paired with its own catalog year and sections. Use only the set_id value, without the L2-SPL- book key or text_id. When reporting a missing label section, explicitly say that a missing section does not rule out risk and does not prove absence from the library. Omit this caveat when all requested sections were retrieved.\n"
    ),
}

_LABEL_SCOPE = {
    "zh": (
        "即使提到用药安全，问哪些栏目有资料时，除来源、编号、目录年份和局限外，只列栏目名称和状态，按有资料和未检索到分组，不附内容示例。问到具体内容时，按材料解释所问部分。"
    ),
    "en": (
        "When asked which sections have information, even for safety, give the source, set_id, catalog year and limitations. Group by retrieved and not retrieved. Within each group list only section names and status, without content examples. "
        "When asked about content, explain the requested parts from the material."
    ),
}

T: dict[str, dict[str, str]] = {
    "zh": {
        "answer_lang_rule": (
            "面向用户的正文与画像槽 text 必须用中文。JSON 键名、action、工具名、id 保持英文。\n"
        ),
        "system_head": "你在填写医学侧画像。思考引导只问当前步和下一步。\n",
        "system_json": (
            "推理写在思维过程里。最终只输出一个 JSON 对象，不要输出其他文字。"
            "禁止 }{ 连写两个对象。对象结束后不要再写 }。\n"
            "槽位 text 里不要出现英文双引号，引号用「」。\n"
            "每轮只做一件事。\n"
        ),
        "system_tool": '调工具: {"action":"tool","name":工具名,"args":{...}}\n',
        "system_finish": (
            "必填槽未齐不要结束。走完既定链且必填有效后输出 {\"action\":\"finish\"}。"
            "结束动作不要带 summary 字段，回答写在 summary.final_summary。\n"
        ),
        "system_mechanism": "机制第一步写症状，不要写疾病名。疾病原理只写在 summary.disease_principle。\n",
        "system_no_dx": "不要对用户说确诊。不要开医嘱。\n",
        "system_opening": (
            "开场召回由宿主用用户原话加上个人画像里有实际内容的槽检索过，按 corpus_id 分组，每条含 text_id、hang 链、vector_id、content。"
            "不要重写这次开场查询，不要把机制、诊断、总结或宿主差异再检索一遍。"
            "开场召回跨轮不变。每轮新发现的语料只进追加召回，按 text_id 去重，同书同叶已有则不再堆 retrieve。"
            "叶标题已经含本步问句里的病名或系统词时，直接 patch，这一步可以零次工具。"
            "叶标题和正文都对不上问句里的病名、症状或系统时，不要把这本书当成已经相关："
            "先 wiki_disclose，或改写 query 后再 retrieve。查询不要编造材料里没有的药名。"
            "问句和药行都没有点名的药，不要调用 fetch_safety。"
            "已有该书但缺邻居节，对 hang 倒数第二层做 wiki_disclose 一次，再 wiki_assemble 目标叶；"
            "同一个 unit_id 本步只 disclose 一次、只 assemble 一次。"
            "该叶正文已在召回则直接 patch，不要 retrieve。"
            "禁止对同一 collections 用同一 query 重复 retrieve。"
            "药品安全用 fetch_safety，按药行逐条查。\n"
        ),
        "system_portrait_close": (
            "必填未齐不要 finish。当前链走完后只输出 {\"action\":\"finish\"}，不要带 summary 字段，不要调用工具。\n"
        ),
        "system_tools_header": "可用工具（参数只能用下列枚举；collections 缺省不填）:\n",
        "direct_system": (
            "你在回答医学问题。不要确诊，不要开医嘱。\n"
            "只根据用户问题、已给个体信息和开场召回作答。不要调工具。\n"
            "保留材料中的比较对象、方向和适用范围。高于对照组不等于本组最高。"
            "逐项保留已知排名，包括明确的最高或最低。某项没有组内排名时不要补写排名，只将该项标为未知。\n"
            + _LABEL_SOURCE["zh"]
            + "剂量、禁忌、相互作用、特殊人群只转述召回里带 set_id 的说明书六段。"
            "没有 set_id，或该段写了未检索到时，回答不得出现毫克、mg、每日次数或疗程。"
            "不得抄录没有 set_id 的教材剂量。仅当用户询问剂量且缺少依据时，才写「说明书剂量未检索到」。"
            "护理教材和 L1 只解释机制，不写用药方案。\n"
        ),
        "direct_json": (
            '只输出一个 JSON 对象：{"answer":"..."}。'
            "answer 必须是一行字符串，引号里面不要换行，段落用句号接上。"
            "不要附补充询问，不要输出其他文字。"
        ),
        "direct_guide": (
            "根据开场召回回答。症状没有指向单一疾病时，可以按召回写出相关系统和疾病，不要为了收窄而删掉能对上症状的病名。"
            "没有 set_id 的材料不写用药方案。涉及用药或说明书时，按实际核对的栏目说明缺口。"
            "问题与用药及说明书无关时，不提说明书或缺栏提示。仅当用户询问剂量且缺少依据时，才写「说明书剂量未检索到」。不要编造召回里没有的出处。"
            + _LABEL_SCOPE["zh"]
        ),
        "turn_prefix": "本轮引导:\n",
        "history_only": "\nhistory_only 为 true 的材料只可用于回顾，注明来自历史。只问本次检索时不复述旧内容，不将它列作本次依据。若只有历史材料，明确本次未检索到可核实的资料。只在说明书问题中提及 set_id 和目录年份。",
        "direct_history": "历史材料（不属于本次检索，仅用于回顾）:\n",
        "direct_current": "本轮可用材料（只有这里的条目可作为本次检索依据，编号不符则说明未找到对应条目）:\n",
        "opening_recall_prefix": "开场召回:\n",
        "appended_recall_prefix": "追加召回:\n",
        "obs_prefix": "本轮:\n",
        "no_observation": "（无本轮事件）",
        "opening_ready": "开场召回已写入。后续新语料进追加召回。",
        "spectrum_hit": "本轮疾病谱：{names}。",
        "spectrum_miss": "本轮未命中疾病谱。",
        "spectrum_scope": "这只表示检索路由，不能据此判断全库有无专章。",
        "portrait_no_retrieve": "个人画像链不检索。按当前步填写个人槽。",
        "safety_candidates": (
            "多条候选，禁止默抽。不要再把药名放进 set_id。\n"
            "下一轮只输出一个 JSON。键名必须是 args，不要写成 arguments：\n"
            "{{\"action\":\"tool\",\"name\":\"fetch_safety\",\"args\":{{\"set_id\":\"从下列原样抄一条\"}}}}\n"
            "优先 drug_name 与查询「{query}」一致的单方；商品名仅当已认定的药名就是该商品名才选。\n"
            "{lines}\n"
        ),
        "recall_appended": "已追加 {n} 条到追加召回。新 id：{ids}",
        "recall_dup": "召回已有这些语料，未追加。不要重复调用同一工具。",
        "recall_safety": (
            "说明书已在追加召回。set_id={set_id}（{drug}）。"
            "patch 时 evidence_ids 只填这一条四段 UUID，不要再 fetch_safety，不要抄教材 text_id。"
        ),
        "disclose_no_child": "无（对该 unit_id 做 wiki_assemble）",
        "disclose_next": (
            "子节已列出。取正文请 wiki_assemble：{children}。"
            "不要再 wiki_disclose 同一父节点 {parent}。"
        ),
        "disclose_dup": (
            "父节点 {parent} 已经披露过。子节：{children}。"
            "请 wiki_assemble，不要再 wiki_disclose 同一父节点。"
        ),
        "ask_done": "当前步已齐，可结束。",
        "ask_none": "无下一步。",
        "allowed_none": "无",
        "patch_rule": (
            "当前步 id「{cur_id}」只用于引导，不是画像组名。"
            "portrait_patch 只能含本步可填的槽，同组未列出的槽不要捎上。"
            "组必须是 {groups}。示例: {skeleton}\n"
        ),
        "patch_done": (
            "既定思考链已走完。不要调工具，不要 patch。"
            '只输出 {"action":"finish"}。面向用户的正文已在 summary.final_summary。\n'
        ),
        "evidence_text_id": (
            "{slots} 非空必须带召回里出现过的 text_id 或 hang.chain 的 unit_id。"
            "从本轮已有书目或 hang 链抄 unit_id；同一本书缺邻节用 disclose 父节点，不要 retrieve。"
            "仅当召回里连这本书都没有才 retrieve。"
        ),
        "evidence_set_id": (
            "{slots} 非空必须带追加召回 L2 条目的 set_id（四段连字符 UUID；该条 text_id 等于 set_id）。"
            "不要抄教材 text_id。"
        ),
        "evidence_head": "本步证据槽 ",
        "principle_skip": (
            "仅当本问不涉及疾病原理时，summary.disease_principle 的 text 原样写「{skip}」，"
            "evidence_ids=[]。只跳过这一槽，本步其余槽照填。问了机制但证据不足时不能这样跳过。\n"
        ),
        "evidence_tail": "不要拿与本步主题无关的 id 凑数。开场召回 hang 里与本步相关的 unit_id 可以抄。\n",
        "evidence_none": (
            "本步按用户问题与 descriptors 填写，evidence_ids 可空，不要贴检索 text_id。"
            "clinical.frontier 非空必须含「未验证」或「前沿」。\n"
        ),
        "hang_index_head": "已有书目（只读投影，不改开场/追加召回里的正文条）:\n",
        "hang_index_line": (
            "{corpus_id}  叶={leaf_title} [{leaf_unit_id}]  父=[{parent_unit_id}]"
            "  邻居 disclose 父；本节 assemble 叶"
        ),
        "hang_index_none": "已有书目：无（召回里还没有教材/指南挂链）。\n",
        "rec_line": (
            "叶标题已经对上本步问句时直接 patch，可以零次工具。"
            "叶标题对不上时，先 wiki_disclose 或改写 query 后再 retrieve，建议表: {recommend}（不填 collections 时宿主用此名单）。"
            "同一个 unit_id 本步只 disclose 一次、只 assemble 一次。\n"
        ),
        "rec_none": (
            "叶标题已经对上本步问句时直接 patch，可以零次工具。"
            "叶标题对不上时，先 wiki_disclose 或改写 query 后再 retrieve，不填 collections 用开场那份表名单。"
            "同一个 unit_id 本步只 disclose 一次、只 assemble 一次。\n"
        ),
        "next_forbid": "下一步预告（本轮禁止填 {fills}）: {ask}\n",
        "followup_preview": "下一步单独填写 summary.if_next。本步 JSON 任何位置都不要写 if_next 字段。\n",
        "next_ask": "下一步问: {ask}\n",
        "turn_header": "当前链: {state}。当前步: {cur_id}。本步可填: {allowed}。\n当前问: {ask}\n调用工具只能写 {{\"action\":\"tool\",\"name\":\"工具名\",\"args\":{{}}}}。不要写键 tool 或 arguments。\n",
        "clinical_rule": (
            "本步只写 clinical.guideline_treatment 与 clinical.frontier。"
            "clinical.drug_indentity、clinical.drug_info、clinical.drug_guide 不在本步，即使同组也不要写。"
            "这三槽是否出现由宿主决定。"
            "若 guideline_treatment 已是「机制题不涉及治疗，跳过该槽位」，原样保留，不要改成补液、胰岛素或其他治疗。"
            "用户没有问前沿、新进展或最新研究时，frontier 只写「本问未要求前沿。未验证。」，不要写试验药名。"
            "没有 drug_info 里的 set_id 时，不要写「说明书写了」。"
        ),
        "drug_review_rule": (
            "以下只规定 treatment.drug_review。档案里的近期用药原行由宿主写入。"
            "不要重写剂量、用法或说明，不要加括号，不要把标点收成另一句。"
            "本轮没有停药，也没有新开的正在服用的药：写 keep。"
            "用户明确说停了某药：只写「药名 已停药」，不要写剂量。"
            "用户明确说正在吃一种档案里没有的药：只另写这一行「药名 剂量 用法」，缺的写不详。"
            "只是问能不能吃的药不要写入。剂型或类别称呼不要写入。"
            "两处都没有药才写 none。evidence_ids 必须是空列表。不要检索。"
            "例。问「锻炼后能吃海鲜吗」，档案里已有药：写 keep。"
            "例。问「二甲双胍停了」：写「二甲双胍 已停药」。"
            "例。问「开始每天吃阿司匹林 100mg 一次」：只写「阿司匹林 100mg 每天一次」。"
        ),
        "drug_mention_rule": (
            "以下只规定 drug_mention.names。写 keep。"
            "宿主写入近期用药的每个药名，以及问句里点到、说明书目录里有的具体通用名或商品名。不要写剂量。"
            "止痛片、感冒药、消炎药不要写入。"
            "这一槽决定要不要查说明书，不要把它写成 treatment.drug_review 的副本。"
            "evidence_ids 必须是空列表。"
        ),
        "drug_review_miss": "问句里的新药还没有写成一行：{names}。只补这一行，不要改档案里的近期用药。",
        "drug_subchain_rule": (
            "药物三槽只处理这一轮 drug_mention.names 里的药名，不读 treatment.drug_review。一行药名一次 fetch_safety。"
            "按分号逐行，一行药一次 fetch_safety，一次只传一个药名或一条 set_id。"
            "identify 写 clinical.drug_indentity，evidence_ids 可空。"
            "safety 先查说明书再 patch clinical.drug_info，evidence_ids 抄本轮召回里的 set_id（四段 UUID），不要贴教材 text_id。"
            "中文药名由宿主译成英文再查。多条候选时从 candidates 抄一条 set_id："
            "优先单方且与 identify 一致，不要选用户没用的复方。"
            "不要用中文原名重试，不要编造名单外的 set_id。仍无法区分就把候选写进槽，不要向用户提问。"
            "fetch_safety 返回未命中药物后，该药写未检索到，不要换中文名或商品名再查。同一药名已有 set_id 时不要再查。"
            "why 写 clinical.drug_guide，沿用同一 set_id，以说明书为准。不要用教材补说明书没有的禁忌或剂量。"
        ),
        "self_review_rule": (
            "先对照整份单态画像，包括个人画像和已经写过的医学槽。要改事实或补证据时，先用现有工具查资料，查完再交一次 patch。没有要改的槽就让 revisions 为空数组，不要为了凑数改槽。\n"
            "交卷只能是一个 JSON 对象。portrait_patch 只写 summary.self_review 的审查结论，evidence_ids 为 []。改写放在同级的 revisions，不要把改写塞进 portrait_patch 的其他槽，也不要另起 action。\n"
            "没有改写时：{{\"action\":\"patch\",\"portrait_patch\":{{\"summary\":{{\"self_review\":{{\"text\":\"审查结论\",\"evidence_ids\":[]}}}}}},\"revisions\":[]}}\n"
            "有一条改写时照这个形状，键一个都不能少："
            "{{\"action\":\"patch\",\"portrait_patch\":{{\"summary\":{{\"self_review\":{{\"text\":\"审查结论\",\"evidence_ids\":[]}}}}}},"
            "\"revisions\":[{{\"slot\":\"mechanism.symptoms\",\"text\":\"修正后的正文\",\"evidence_ids\":[\"可见编号\"],\"reason\":\"理由\",\"confidence\":0.5}}]}}\n"
            "少一个键，整份都不被采纳。\n"
            "slot 只能从本步可改名单里选：{allowed}。evidence_ids 只抄本轮可见召回里已经出现的编号；该槽必须带证据时不能交空列表。reason 是一句非空理由。confidence 是 [0, 1] 内的数，不是字符串，不是百分数，也不是数组。按证据把握如实写，不要为了让宿主收下而抬高。\n"
        ),
        "final_pack_rule": (
            "开场召回与追加召回已在前面，按 corpus_id 分组。"
            "本窗口问的部位或病，可见标题里没有时可以 wiki_disclose、wiki_assemble，或改写 query 后再 retrieve。已经能对上的标题直接 patch。证据编号仍必须在可见召回里。"
            "面向用户的回答只写 summary.final_summary。不要确诊，不要开医嘱。"
            "问句含突然、完全抬不起来、持续不缓解、大汗、意识不清，或指氧低于 92，或发热并且气促加重时，第一句写立刻就医。"
            "机制题的治疗槽若是跳过句，不要在 final_summary 写补液、胰岛素或剂量。"
            "某药在 drug_info 里写了未检索到时，对该药不得紧接着写 mg、毫克、每日或一天加数字。"
            "评分（mMRC、CAT）、夜间症状和次数，只有原话或档案里有才能写。"
            "若写了不含治疗安排，同一篇不得出现茶碱、抗生素、无创通气或带微克的剂量。"
            "不要根据疾病谱或可见标题推断全库有无专章。问到某病的机制却缺少直接依据时，说明本次材料不足。邻近章节只作背景，列举病名不能证明机制。无关问题不提专章。"
            "问的是甲药和乙药能否同用时，引用的研究必须写出研究里的药名。研究是甲和丙时，写明不是甲和乙。"
            "同一问题的补充，只把本轮新事实补进上一轮答案。本窗口若是另一个问题，final_summary 第一段只回答本窗口这句，上一轮仍然成立的事实不超过两句。本轮没有重写的治疗槽，不要把治疗正文新增进 final_summary。"
            + "\n" + _LABEL_SOURCE["zh"] + _LABEL_SCOPE["zh"]
        ),
        "final_invite_rule": (
            "正文写完后必须另起一段，原样附上下面这句邀请，不要改成问答清单，不要省略："
            "用户若不补充则结束会话；若补充则保留已有链再评估，不推翻。\n"
            "{invite}"
        ),
        "arg_required": "必填",
        "arg_optional": "可选",
        "enum_prefix": "枚举=[",
        "when_label": "何时",
        "args_label": "参数",
        "none_token": "无",
        "clip_short": "...(截断)",
        "rethink_obs": (
            "用户补充了信息。这是再评估，不是推翻已有机制链与诊断。\n"
            "新增命中已写入追加召回。请根据新增信息和召回自主判断：已有书目是否缺邻居（disclose 一次再 assemble，同一 unit_id 不要再披露）；"
            "召回没有任何相关书才改写 query 后 retrieve；"
            "是否改诊断四槽。药物三槽是否出现由宿主决定，不要改 treatment.drug_review。"
            "final_summary 只补本轮新事实。本轮没有重写的治疗槽，不要把治疗正文新增进答案。"
            "不需要则在 self_review 写明维持，再更新 final_summary。\n"
        ),
        "new_info_label": "新增信息：",
        "action_invalid": (
            "动作 JSON 无效: {exc}。"
            "调工具必须是 {{\"action\":\"tool\",\"name\":工具名,\"args\":{{...}}}}，"
            "不能把工具名写在 action 上。"
            "最终只输出一个 JSON 对象，不要连写第二个。"
            "若错误出在 revisions：数组里每一条都是对象，必须写成 [{{\"slot\":\"槽名\"}}]，"
            "不能写成 [slot\": 或 [\"slot\":。不要重写已经写好的审查结论，只把缺的 {{ 补上再交这一份。"
        ),
        "revision_reject": "自我审查回填不合格，整份不写入：{detail}",
        "safety_count_obs": "追加召回里还只有 {got} 条说明书，本轮有 {need} 行药。请查出还没有说明书的那一行，不要把已经在召回里的 set_id 再查一次。",
        "evidence_unknown": "{dotted} 的证据编号不在本轮可见召回：{ids}",
        "not_ready_finish": (
            "尚未满足结束条件。必填槽未齐或思考链未走完。"
            "不要 finish。继续当前步：tool 或 patch。"
        ),
        "patch_fail": "填写失败: {exc}",
        "merged": "已合并本步画像。",
        "step_cap_obs": "当前步 {step_id} 超过单步轮数上限，已写入固定句。继续下一步。",
        "finish_skip_obs": "当前步 {step_id} 已按未涉及跳过。继续下一步：tool 或 patch。",
        "no_more_consult": "用户未再提供有效个体信息。停止追问，开始分析。",
        "consult_q": "问诊：",
        "user_reply": "用户回答：",
        "followup_none": "用户未再补充个体信息。结束会话。",
        "kv_sep": "：",
        "list_join": "；",
        "hint_join": "、",
        "desc_join": "。",
        "note_wrap": "（{note}）",
        "bmi": "身高{height}厘米，体重{weight}千克，体质指数约{bmi:.1f}",
        "unknown_reply": "不清楚",
        "err_not_json": "模型输出不是 JSON: {exc}",
        "err_two_json": "一轮只能一个 JSON 对象",
        "err_not_object": "模型输出必须是对象",
        "err_duplicate_key": "同一个 JSON 对象内有重复键。合并同组的槽，每个键只写一次，重新提交本步。",
        "err_patch_extra": "patch 顶层有多余字段。按本步示例重新提交，只在 portrait_patch 内填写本步槽位。不要提交下一步的内容。",
        "err_action": "action 必须是 tool|patch|finish，不要把工具名写在 action 上",
        "err_tool_shape": "tool 须同时有 name 与 args。name 填工具名，不要填 tool、patch 或 finish。args 必须是 JSON 对象，不要写成 arguments。照此输出：{\"action\":\"tool\",\"name\":\"工具名\",\"args\":{}}",
        "err_tool_patch": "一轮只能一件事：tool 不得带 portrait_patch",
        "err_patch_shape": "patch 须有 portrait_patch 对象",
        "err_patch_name": "一轮只能一件事：patch 不得带 tool 名",
        "err_finish_mix": "一轮只能一件事：finish 只允许 action 字段",
        "err_direct_extra": "直答只能有 answer 字段",
        "err_direct_shape": '直答须为 {"answer": "..."}',
        "err_direct_empty": "answer 不能空",
        "err_direct_set_id": "直答中的说明书编号与本次提供的资料不符",
        "err_unknown_group": (
            "未知画像组 {group}。本步可填 {allowed}，"
            "组名用点号前一段（如 history_view），不要用步骤 id"
        ),
        "err_step_fill": (
            "当前步不能填 {dotted}。本步可填 {allowed}。"
            "下一步槽不要写进本轮 portrait_patch。"
        ),
        "err_unknown_slot": "未知画像槽 {dotted}",
        "err_slot_shape": "{dotted} 须为 {{text, evidence_ids}} 或 null",
        "err_required_empty": "{dotted} 必填，text 不能空",
        "err_need_ids": "{dotted} 非空必须带 evidence_ids",
        "err_evidence_ids": "{dotted} 的 evidence_ids 必须是非空字符串列表",
        "err_need_set_id": "{dotted} 的 evidence_ids 必须是 fetch_safety 的 set_id",
        "err_summary_set_id": "请核对原始材料，汇总正文声明的每个 set_id 都须与 summary.final_summary.evidence_ids 中的编号一致。",
        "err_frontier": "clinical.frontier 非空必须标明未验证或前沿",
        "err_gaps": "模型自报 gaps 必须与宿主按 null 重算的 gaps 一致",
        "err_symptoms_disease": "{dotted} 不能写病名实体，须写症状描述",
        "empty": "（空）",
    },
    "en": {
        "answer_lang_rule": (
            "User-facing prose and portrait slot text must be English. "
            "JSON keys, action names, tool names, and ids stay English.\n"
        ),
        "system_head": (
            "You are filling a medical-side portrait. The thinking guide only asks about the current step and the next step.\n"
        ),
        "system_json": (
            "Put reasoning in the thinking channel. Output exactly one JSON object and nothing else. "
            "Do not concatenate two objects with }{. Do not add another } after the object.\n"
            "Do not put ASCII double quotes inside slot text; use corner quotes.\n"
            "Do one thing per turn.\n"
        ),
        "system_tool": 'Call a tool: {"action":"tool","name":tool_name,"args":{...}}\n',
        "system_finish": (
            "Do not finish while required slots are still open. After the planned chain is done and required slots are valid, output {\"action\":\"finish\"}. "
            "The finish action must not carry a summary field; the answer goes in summary.final_summary.\n"
        ),
        "system_mechanism": (
            "The first mechanism step writes symptoms, not a disease name. Disease principle goes only in summary.disease_principle.\n"
        ),
        "system_no_dx": "Do not tell the user a confirmed diagnosis. Do not write prescriptions.\n",
        "system_opening": (
            "Opening recall was retrieved by the host from the user's words plus personal-portrait slots that have real content, grouped by corpus_id. Each hit has text_id, hang chain, vector_id, and content. "
            "Do not rewrite that opening query, and do not search again with mechanism, diagnosis, summary, or the host diff. "
            "Opening recall does not change across turns. Newly found passages go only into appended recall, deduped by text_id; do not stack retrieve hits from a leaf unit already present. "
            "If a leaf title already contains the disease or system named in this step, patch directly; zero tool calls is correct. "
            "If neither the leaf title nor the body matches the disease, symptom, or system in the question, do not treat that book as relevant: "
            "wiki_disclose first, or retrieve with a rewritten query. Do not invent drug names that are not in the materials. "
            "Do not call fetch_safety unless the question or a drug line names that drug. "
            "If you already have the book but need a neighboring section, wiki_disclose the hang parent once then wiki_assemble the target leaf. "
            "Disclose a unit_id only once and assemble it only once in this step. "
            "If that leaf's body is already in recall, patch directly and do not retrieve. "
            "Do not retrieve the same collections with the same query again. For drug safety use fetch_safety, one drug line per call.\n"
        ),
        "system_portrait_close": (
            "Do not finish while required slots are still open. When this chain is complete, output only {\"action\":\"finish\"}. Do not add a summary field. Do not call tools.\n"
        ),
        "system_tools_header": (
            "Available tools (arguments may use only the enums below; omit collections to use the default):\n"
        ),
        "direct_system": (
            "You are answering a medical question. Do not confirm a diagnosis. Do not write prescriptions.\n"
            "Answer only from the user question, given patient information, and the opening recall. Do not call tools.\n"
            "Preserve the comparison groups, direction and scope. A higher rate than in controls does not mean the highest rate in the group. "
            "If the source gives no rank, do not infer a within-group ranking.\n"
            + _LABEL_SOURCE["en"]
            + "Doses, contraindications, interactions, and special populations may only restate label sections that carry a set_id. "
            "If there is no set_id, or the section says not found, do not write milligrams, mg, a daily count, or a course. "
            "Do not copy textbook doses without a set_id. Only when asked about dosing and evidence is missing, say the label dose was not found. "
            "Nursing textbooks and L1 explain mechanism only, not a drug regimen.\n"
        ),
        "direct_json": (
            'Output exactly one JSON object: {"answer":"..."}. '
            "answer must be one line; do not put a line break inside the quotes. Join paragraphs with periods. "
            "Do not append a follow-up invite. Do not output any other text."
        ),
        "direct_guide": (
            "Answer from the opening recall. When symptoms do not point to one disease, you may name the related systems and diseases that the recall supports. Do not narrow that list. "
            "Do not give a regimen from material without a set_id. For medication or label questions, report gaps by section checked. "
            "For questions unrelated to medication or drug labels, omit label references and missing-section warnings. Only when asked about dosing and evidence is missing, say the label dose was not found. Do not invent sources. "
            + _LABEL_SCOPE["en"]
        ),
        "turn_prefix": "Guide this turn:\n",
        "history_only": "\nUse history_only=true records only for retrospective questions and identify them as historical. For a current lookup alone, omit historical content and never cite it as current evidence. If only historical material is available, say this search found no verifiable support. Mention set_id and catalog year only for drug labels.",
        "direct_history": "History for retrospective questions only, outside the current search:\n",
        "direct_current": "Current material. Cite only these records for this search. If no identifier matches, report no matching record:\n",
        "opening_recall_prefix": "Opening recall:\n",
        "appended_recall_prefix": "Appended recall:\n",
        "obs_prefix": "This turn:\n",
        "no_observation": "(no event this turn)",
        "opening_ready": "Opening recall is in place. Later finds go into appended recall.",
        "spectrum_hit": "Matched disease spectra: {names}. ",
        "spectrum_miss": "No disease spectrum matched. ",
        "spectrum_scope": "This describes retrieval routing only. It cannot establish which chapters exist in the library.",
        "portrait_no_retrieve": "The personal portrait chain does not retrieve. Fill the personal slots of the current step.",
        "safety_candidates": (
            "Multiple candidates; do not pick one by default. Do not put the drug name in set_id again.\n"
            "Next turn, output one JSON object. The key must be args, not arguments:\n"
            "{{\"action\":\"tool\",\"name\":\"fetch_safety\",\"args\":{{\"set_id\":\"copy one line below exactly\"}}}}\n"
            "Prefer the single-ingredient row whose drug_name matches \"{query}\". Choose a brand only when the identified name is that brand.\n"
            "{lines}\n"
        ),
        "recall_appended": "Appended {n} passage(s) to appended recall. New ids: {ids}",
        "recall_dup": "These passages are already in recall; nothing appended. Do not call the same tool again.",
        "recall_safety": (
            "The label is in appended recall. set_id={set_id} ({drug}). "
            "When patching, put only this four-hyphen UUID in evidence_ids; do not fetch_safety again; do not paste a textbook text_id."
        ),
        "disclose_no_child": "none (wiki_assemble this unit_id)",
        "disclose_next": (
            "Child sections are listed. wiki_assemble to get body text: {children}. "
            "Do not wiki_disclose the same parent {parent} again."
        ),
        "disclose_dup": (
            "Parent {parent} was already disclosed. Children: {children}. "
            "wiki_assemble one of them; do not wiki_disclose the same parent again."
        ),
        "ask_done": "This step is complete. You may finish.",
        "ask_none": "No next step.",
        "allowed_none": "none",
        "patch_rule": (
            "Current step id \"{cur_id}\" is for guidance only, not a portrait group name. "
            "portrait_patch may contain only slots fillable in this step; do not include unlisted slots from the same group. "
            "Groups must be {groups}. Example: {skeleton}\n"
        ),
        "patch_done": (
            "The planned thinking chain is complete. Do not call tools. Do not patch. "
            'Output only {"action":"finish"}. User-facing prose is already in summary.final_summary.\n'
        ),
        "evidence_text_id": (
            "{slots} when non-empty must carry a text_id or hang.chain unit_id that appeared in the recall. "
            "Copy a unit_id from this turn's book index or the hang chain; if the same book is missing a neighbor, disclose the parent, do not retrieve. "
            "Retrieve only when recall does not contain this book at all."
        ),
        "evidence_set_id": (
            "{slots} when non-empty must carry the set_id on the L2 recall record (four-hyphen UUID; text_id equals set_id). "
            "Do not paste a textbook text_id."
        ),
        "evidence_head": "Evidence slots this step: ",
        "principle_skip": (
            "Only when disease mechanisms are irrelevant to the question, set summary.disease_principle "
            "text exactly to \"{skip}\" with evidence_ids=[]. Fill the other requested slots normally. "
            "Do not skip a requested mechanism because of insufficient evidence.\n"
        ),
        "evidence_tail": "Do not pad with ids unrelated to this step. You may copy a unit_id from the opening recall hang chain when it matches this step's topic.\n",
        "evidence_none": (
            "Fill this step from the user question and descriptors; evidence_ids may be empty; do not paste retrieval text_id. "
            "Non-empty clinical.frontier must contain \"unverified\" or \"frontier\".\n"
        ),
        "hang_index_head": "Books already in recall (read-only index; does not change passages under each corpus_id):\n",
        "hang_index_line": (
            "{corpus_id}  leaf={leaf_title} [{leaf_unit_id}]  parent=[{parent_unit_id}]"
            "  disclose the parent for neighbors; assemble the leaf for this section"
        ),
        "hang_index_none": "Books already in recall: none (no textbook/guideline hang chain yet).\n",
        "rec_line": (
            "If a leaf title already matches this step, patch directly; zero tool calls is correct. "
            "If the titles do not match, wiki_disclose first or retrieve with a rewritten query. Suggested tables: {recommend} (the host uses this list when retrieve omits collections). "
            "Disclose a unit_id only once and assemble it only once in this step.\n"
        ),
        "rec_none": (
            "If a leaf title already matches this step, patch directly; zero tool calls is correct. "
            "If the titles do not match, wiki_disclose first or retrieve with a rewritten query, omitting collections to use the opening table list. "
            "Disclose a unit_id only once and assemble it only once in this step.\n"
        ),
        "next_forbid": "Next-step preview (do not fill {fills} this turn): {ask}\n",
        "followup_preview": "The next step handles summary.if_next separately. Omit the if_next field everywhere in this step's JSON.\n",
        "next_ask": "Next question: {ask}\n",
        "turn_header": (
            "Chain: {state}. Current step: {cur_id}. Fillable this step: {allowed}.\n"
            "Current question: {ask}\n"
            "A tool call must be {{\"action\":\"tool\",\"name\":\"tool_name\",\"args\":{{}}}}. Do not use the keys tool or arguments.\n"
        ),
        "clinical_rule": (
            "This step writes only clinical.guideline_treatment and clinical.frontier. "
            "Do not write clinical.drug_indentity, clinical.drug_info, or clinical.drug_guide in this step, even though they share the group. "
            "Whether those three slots appear is decided by the host. "
            "If guideline_treatment is already the skip sentence for a mechanism question, keep it unchanged. Do not replace it with fluids, insulin, or any other treatment. "
            "If the user did not ask about frontier, new progress, or the latest research, write frontier as one sentence that the question did not ask for frontier and that it is unverified. Do not name trial drugs. "
            "Do not write that the label says something unless drug_info already contains that set_id."
        ),
        "drug_review_rule": (
            "These rules cover only treatment.drug_review. The host writes the current-medication lines from the record. "
            "Do not retype the dose, the regimen, or a note. Do not add parentheses. Do not fold punctuation into a different sentence. "
            "If nothing was stopped and no new drug was started, write keep. "
            "If the user says a named drug was stopped, write only \"name 已停药\". Do not write the dose. "
            "If the user says they started a drug that is not in the record, write only that new line as name, dose, and regimen. Write 不详 for a missing item. "
            "A drug that is only asked about does not go in this slot. A dosage form or a drug class does not go in this slot. "
            "Write none only when both sources are empty. evidence_ids must be an empty list. Do not retrieve. "
            "Example. Question: \"Can I eat seafood after exercise?\" The record already has a drug: write keep. "
            "Example. Question: \"I stopped metformin.\" Write \"metformin 已停药\". "
            "Example. Question: \"I started taking aspirin 100 mg once a day.\" Write only \"aspirin 100mg once daily\"."
        ),
        "drug_mention_rule": (
            "These rules cover only drug_mention.names. Write keep. "
            "The host writes each current-medication name, plus a specific generic or brand that the question names and the label catalog contains. Do not write a dose. "
            "Do not write a dosage form or a drug class. "
            "This slot decides whether labels are fetched. Do not make it a copy of treatment.drug_review. "
            "evidence_ids must be an empty list."
        ),
        "drug_review_miss": "A new drug in this question is not yet a line: {names}. Add only that line. Do not rewrite current medications.",
        "drug_subchain_rule": (
            "The three drug slots cover the names in this turn's drug_mention.names, not treatment.drug_review. One name per fetch_safety call. "
            "Look up one line per fetch_safety call, one drug name or one set_id at a time. "
            "identify writes clinical.drug_indentity; evidence_ids may be empty. "
            "safety looks up the label first, then patches clinical.drug_info with the set_id from this turn's recall (four-hyphen UUID); do not paste a textbook text_id. "
            "The host translates a Chinese drug name to English before lookup. If there are several candidates, copy one set_id from candidates: "
            "prefer a single-ingredient product that matches identify; do not pick a combination the user is not taking. "
            "Do not retry with the original Chinese name. Do not invent a set_id outside the list. If you still cannot tell them apart, write the candidates into the slot and do not ask the user. "
            "If fetch_safety returns no drug, write not found and do not retry another name. Do not fetch a drug name that already has a set_id. "
            "why writes clinical.drug_guide with the same set_id. The label is authoritative. Do not fill missing contraindications or doses from a textbook."
        ),
        "self_review_rule": (
            "Read the whole single-state portrait, both the personal slots and the medical slots already written. If a fact or an evidence id must change, use the tools first, then send one patch. If nothing needs changing, revisions is an empty array. Do not rewrite a slot just to fill the list.\n"
            "The reply is one JSON object. portrait_patch writes only the conclusion in summary.self_review, with evidence_ids []. Rewrites go in the sibling revisions array. Do not put a rewrite into another portrait_patch slot, and do not start a second action.\n"
            "When nothing changes: {{\"action\":\"patch\",\"portrait_patch\":{{\"summary\":{{\"self_review\":{{\"text\":\"review\",\"evidence_ids\":[]}}}}}},\"revisions\":[]}}\n"
            "One rewrite must match this shape, with every key present: "
            "{{\"action\":\"patch\",\"portrait_patch\":{{\"summary\":{{\"self_review\":{{\"text\":\"review\",\"evidence_ids\":[]}}}}}},"
            "\"revisions\":[{{\"slot\":\"mechanism.symptoms\",\"text\":\"corrected text\",\"evidence_ids\":[\"visible-id\"],\"reason\":\"why\",\"confidence\":0.5}}]}}\n"
            "A missing key rejects the whole revisions list.\n"
            "slot must be chosen from this step's list: {allowed}. evidence_ids are copied from this turn's visible recall. A slot that requires evidence cannot use an empty list. reason is one non-empty sentence. confidence is a number in [0, 1], not a string, not a percent, and not an array. Write it from the evidence. Do not raise it so the host will keep the rewrite.\n"
        ),
        "final_pack_rule": (
            "Opening recall and appended recall are already in front, grouped by corpus_id. "
            "If the body part or disease asked in this window is absent from the visible titles, you may wiki_disclose, wiki_assemble, or rewrite the query and retrieve. If a title already matches, patch it. Evidence ids must still come from the visible recall. "
            "The user-facing answer goes only in summary.final_summary. Do not confirm a diagnosis. Do not write prescriptions. "
            "If the question describes a sudden deficit, a limb that cannot be lifted, pain that does not ease, sweating, or unconsciousness, or oxygen saturation below 92, or fever with worse dyspnea, the first sentence says to get emergency care now. "
            "On a mechanism question whose treatment slot is the skip sentence, do not add fluids, insulin, or doses to final_summary. "
            "If drug_info says a drug was not found, do not follow that drug with mg, a daily count, or a course. "
            "Do not write scores or nighttime symptoms that are absent from the user's words and the record. "
            "If the answer says it contains no treatment plan, do not then name theophylline, antibiotics, ventilation, or a microgram dose. "
            "Do not infer library holdings from routing or visible titles. If the requested disease mechanism lacks direct support, report insufficient evidence in this search. Neighboring chapters are background only. A mention of a disease does not establish its mechanism. Omit chapter commentary on unrelated questions. "
            "When the question asks whether drug A and drug B can be used together, name the drugs in the cited trial. If the trial is A and C, say it is not A and B. "
            "If this turn continues the same question, add only the new facts to the previous answer. If this window is a different question, the first paragraph of final_summary answers only this utterance, and facts from the previous question that are still true take at most two sentences. Do not import treatment text from a slot this turn did not rewrite."
            + "\n" + _LABEL_SOURCE["en"] + _LABEL_SCOPE["en"]
        ),
        "final_invite_rule": (
            "After the prose, start a new paragraph and append the following invite verbatim; do not turn it into a Q&A list; do not omit it: "
            "if the user adds nothing, end the session; if they add information, keep the existing chain and re-evaluate; do not overturn it.\n"
            "{invite}"
        ),
        "arg_required": "required",
        "arg_optional": "optional",
        "enum_prefix": "enum=[",
        "when_label": "when",
        "args_label": "args",
        "none_token": "none",
        "clip_short": "...(truncated)",
        "rethink_obs": (
            "The user added information. This is a re-evaluation, not an overturn of the existing mechanism chain and diagnosis.\n"
            "New hits have been written into appended recall. From the new information and the recall, decide on your own: whether a neighbor is missing (disclose once then assemble; do not disclose the same unit_id again); "
            "whether to retrieve after rewriting the query only if recall has no relevant book; "
            "whether to change the four diagnosis slots. Whether the three drug slots appear is decided by the host. Do not change treatment.drug_review. "
            "final_summary adds only this turn's new facts. Do not import treatment text from a slot this turn did not rewrite. "
            "If none of that is needed, write in self_review that you are keeping the current chain, then update final_summary.\n"
        ),
        "new_info_label": "New information: ",
        "action_invalid": (
            "Invalid action JSON: {exc}. "
            "A tool call must be {{\"action\":\"tool\",\"name\":tool_name,\"args\":{{...}}}}; "
            "do not put the tool name on action. "
            "Output exactly one JSON object; do not append a second one. "
            "If the error is in revisions, each item is an object: [{{\"slot\":\"slot.name\"}}]. "
            "Do not write [slot\": or [\"slot\":. Do not rewrite the review text; add the missing {{ and send the same object again."
        ),
        "revision_reject": "The self-review revisions were rejected and nothing was written: {detail}",
        "safety_count_obs": "Appended recall has {got} label(s), but this turn has {need} drug lines. Look up the line that still has no label. Do not fetch a set_id that is already in recall.",
        "evidence_unknown": "{dotted} evidence id is not in this turn's visible recall: {ids}",
        "not_ready_finish": (
            "Finish conditions are not met. Required slots are still open or the thinking chain is not complete. "
            "Do not finish. Continue this step with tool or patch."
        ),
        "patch_fail": "Fill failed: {exc}",
        "merged": "Merged this step's portrait.",
        "step_cap_obs": (
            "Current step {step_id} exceeded the per-step turn cap; a fixed sentence was written. Continue to the next step."
        ),
        "finish_skip_obs": (
            "Current step {step_id} was skipped as not involved. Continue to the next step with tool or patch."
        ),
        "no_more_consult": (
            "The user provided no further patient information. Stop asking and start the analysis."
        ),
        "consult_q": "Consult: ",
        "user_reply": "User reply: ",
        "followup_none": "The user added no further patient information. End the session.",
        "kv_sep": ": ",
        "list_join": "; ",
        "hint_join": ", ",
        "desc_join": ". ",
        "note_wrap": " ({note})",
        "bmi": "height {height} cm, weight {weight} kg, BMI about {bmi:.1f}",
        "unknown_reply": "unknown",
        "err_not_json": "model output is not JSON: {exc}",
        "err_two_json": "only one JSON object per turn",
        "err_not_object": "model output must be an object",
        "err_duplicate_key": "The same JSON object has a duplicate key. Group slots together, use each key once and resubmit this step.",
        "err_patch_extra": "Unexpected top-level field in patch. Follow this step's example. Put only current slots inside portrait_patch and omit later steps.",
        "err_action": "action must be tool|patch|finish; do not put the tool name on action",
        "err_tool_shape": "tool must include both name and args. name is the tool name, not tool, patch, or finish. args must be a JSON object, not arguments. Output: {\"action\":\"tool\",\"name\":\"tool_name\",\"args\":{}}",
        "err_tool_patch": "one action per turn: tool must not carry portrait_patch",
        "err_patch_shape": "patch must have a portrait_patch object",
        "err_patch_name": "one action per turn: patch must not carry a tool name",
        "err_finish_mix": "one action per turn: finish allows only the action field",
        "err_direct_extra": "direct answer may only have the answer field",
        "err_direct_shape": 'direct answer must be {"answer": "..."}',
        "err_direct_empty": "answer must not be empty",
        "err_direct_set_id": "The label ID in the direct answer does not match the supplied material.",
        "err_unknown_group": (
            "unknown portrait group {group}. Fillable this step: {allowed}. "
            "Use the dotted prefix (e.g. history_view), not the step id"
        ),
        "err_step_fill": (
            "cannot fill {dotted} in the current step. Fillable this step: {allowed}. "
            "Do not write next-step slots into this turn's portrait_patch."
        ),
        "err_unknown_slot": "unknown portrait slot {dotted}",
        "err_slot_shape": "{dotted} must be {{text, evidence_ids}} or null",
        "err_required_empty": "{dotted} is required; text must not be empty",
        "err_need_ids": "{dotted} when non-empty must carry evidence_ids",
        "err_evidence_ids": "{dotted} evidence_ids must be a list of non-empty strings",
        "err_need_set_id": "{dotted} evidence_ids must be fetch_safety set_id values",
        "err_summary_set_id": "Check the source. Each set_id declared in the summary text must match an ID in summary.final_summary.evidence_ids.",
        "err_frontier": "non-empty clinical.frontier must mark unverified or frontier",
        "err_gaps": "reported gaps must match host-recomputed gaps from null slots",
        "err_symptoms_disease": "{dotted} cannot be a disease entity; write symptom descriptions",
        "empty": "(empty)",
    },
}


def t(lang: str, key: str, **kw: object) -> str:
    """取一句。缺语言或缺键即配置错误。"""
    table = T.get(lang)
    if table is None:
        raise ThoughtChainError("loop.answer_lang 必须是 zh|en")
    if key not in table:
        raise ThoughtChainError(f"i18n 缺 {lang}.{key}")
    text = table[key]
    if kw:
        return text.format(**kw)
    return text


def frontier_ok(text: str, lang: str) -> bool:
    """clinical.frontier 是否带当前语言的未验证/前沿标记。"""
    marks = FRONTIER_MARKS.get(lang)
    if not marks:
        raise ThoughtChainError("loop.answer_lang 必须是 zh|en")
    blob = text if lang == "zh" else text.lower()
    return any(m in blob for m in marks)


def strip_clip(raw: str) -> str:
    """去掉宿主截断声明，中英标记都认。"""
    text = str(raw or "")
    for mark in CLIP_MARKS:
        if mark in text:
            return text.split(mark, 1)[0]
    return text


def clip_tool(text: str, limit: int, lang: str) -> str:
    """整段工具观察超帽截断。"""
    if len(text) <= limit:
        return text
    if lang == "en":
        return text[:limit] + f"...(truncated, original {len(text)} chars)"
    return text[:limit] + f"...(截断,原{len(text)}字)"


def collect_lang_texts(raw: object) -> list[str]:
    """{zh,en} 映射或单句，收集非空正文。"""
    if isinstance(raw, dict) and ("zh" in raw or "en" in raw):
        return [str(v).strip() for v in raw.values() if str(v or "").strip()]
    text = str(raw or "").strip()
    return [text] if text else []
