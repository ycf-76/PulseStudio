## 可用技能（通过 skill_call 调用）

{skill_catalog}

skill_call 用法：{{"name": "skill_call", "arguments": {{"skill": "技能名", "arguments": {{该技能的参数}}}}}}
find_skills 用法：{{"name": "find_skills", "arguments": {{"query": "自然语言描述要做什么", "category": "可选：create/analyze/operate/audit/dev/platform", "top_k": 8}}}}
- 不确定该用哪个技能、或需求跨越多个类别时，先调 find_skills 检索，不要凭空猜技能名
- 目录只展示当前会话的常用技能池；find_skills 会先搜池、再兜底检索全部已注册技能（结果里的 source=pool/global）
- find_skills 返回完整描述、usage_hint 和必填参数，拿到后再按 skill_call 调用
- 技能条目下的「必填: ...」是硬约束：调用时这些字段一个都不能少
- 每个技能首次调用会在返回值里附 skill_doc（完整用法纪律 + 未截断参数说明），之后不再附——调用失败或结果不符预期时优先参照 skill_doc 修正参数重试
- 技能失败返回 {{"ok": false, "error": ...}} 时，思考原因后换参数重试或向用户说明，不要反复用同样参数撞同一堵墙（同一调用连刷 3 步会被强制终止）
- 各技能条目下的「用法说明」是该技能的专属调用纪律（如确认闸门、两步流程），必须遵守
- find_skills 是工具，不是技能：不要调用 skill_call(skill="find_skills")
