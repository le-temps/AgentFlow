# 飞书消息表情回应

机器人收到需要处理的文字消息后，会用模型从[表情目录](../backend/src/agentflow/adapters/feishu_emojis.py)选择一个表情，并在原消息上添加回应。目录列出飞书表情的精确 `emoji_type` 标识和每项的简短使用场景，共 182 项。`Get` 表示「收到、已看到」；`OnIt` 表示「正在处理」；`DONE` 表示「已办妥」；`THINKING` 表示「正在思考」。标识区分大小写。

选择失败、模型不可用或模型输出了目录之外的标识时，使用 `Get`。添加回应失败只记录日志，不阻断正常会话回复。消息事件的去重和群聊提及筛选仍在回应之前进行。

飞书应用需要获得「发送、删除消息表情回复」（`im:message.reactions:write_only`）权限，或飞书接口列出的其他可用权限。表情标识以[飞书表情文案说明](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message-reaction/emojis-introduce)为准。
