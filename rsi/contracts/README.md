**生成端契约 v1：结构草案**

旧工作流草案规范见 [PRODUCER_CONTRACT](../docs/PRODUCER_CONTRACT.md)。其中旧producer-run-result与终态事件schema仍为讨论稿。

当前新`ppt_agent`后端已接入独立的[native-agent-run-result v1](native-agent-run-result-v1.schema.json)：由optimizer适配器写出，eval消费并进行文件身份、任务、图片与状态的语义核验。字段与证据说明见[新Agent对齐记录](../docs/NATIVE_AGENT_ALIGNMENT_20261020.md)和[ppt-eval协议](../../ppt-eval/docs/PPT_AGENT_PROTOCOL.md)。该新格式没有宣称已实现旧草案的全部HTTP原始响应、逻辑重试或事件序列字段。

- [最终交付清单 schema](producer-run-result-v1.schema.json)
- [调用终态事件 schema](producer-terminal-event-v1.schema.json)
- [交付示例](examples/run-result.example.json)
- [overview 调用示例](examples/vlm-overview.example.json)

示例是结构夹具：全零 hash 和其他值不对应真实文件或模型调用。schema 校验只检查结构；文件存在、路径不能越界、hash 一致、page_count/覆盖页一致、调用去重、usage 来源、开始结束时序和交付终态需要消费端语义核验。这个事件 schema 仅约束终态调用记录，start/gate/repair 等事件仍按规范另行定义，不能把整份 trace 的每一行都按终态调用 schema 校验。
