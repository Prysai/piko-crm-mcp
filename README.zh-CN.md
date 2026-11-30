# piko-crm-mcp

**让 AI Agent 在你的 CRM 里干活，但不让它背着你写数据。**

`piko-crm-mcp` 是一个小型 [MCP（Model Context Protocol）](https://modelcontextprotocol.io) 服务端和 Python 库，给 Agent
提供 CRM 的读写工具，并保证三件事：

1. **按会话授权。** 每个接入的 Agent 或设备各有一条授权，只读或读写。实际权限取「授权」和「成员角色」中较小的一个，每次调用都重新检查。只读成员根本申请不到写权限；收窄授权或降级角色，下一次调用立即生效。
2. **写入先试跑，再问人。** 写工具从不直接写。服务器把参数变成确切的数据库调用，在 `SAVEPOINT` 里真实执行一遍再回滚，然后才生成说明。所以会失败的请求（输单没写原因、ID 类型不对、版本过期）在人批准**之前**就失败，而不是批准之后。
3. **每次写入都由人用看得懂的话批准。** 审批内容是一句话加逐字段的「原值 → 新值」，显示名称而不是 ID，支持英文、简体和繁体中文。准备好的操作绑定成员、会话和授权，十分钟过期，确认时再查一次权限，最多执行一次。**没有 `confirm` 工具**：模型只能提议，永远不能自己批准。

它抽取自 [Piko](https://piko.prysai.com) 的 CRM 连接器。在 Piko 里，同一套机制让 iPhone、iPad、Mac、网页版和浏览器插件在共享的 CRM 工作区里工作。本仓库只包含这套机制，加一个用来演示的 SQLite 参考 CRM；Piko 的产品、账户和托管服务不在其中。

## 快速开始

```bash
pip install git+https://github.com/<owner>/piko-crm-mcp
piko-crm demo --db ~/piko-crm-demo.db       # 示例工作区 + 会话 "demo" 的写授权
```

`demo` 会打印工作区 ID 和完整的 `serve` 命令，把它填进 MCP 客户端配置即可（参见 [`examples/mcp_client_config.json`](examples/mcp_client_config.json)）。

### 审批怎么到你面前

* **支持 elicitation 的客户端**：审批说明以表单形式出现在客户端里，只有明确接受并勾选「确认这次修改」才会写入。
* **其他客户端**：工具返回 `status: "awaiting_approval"`、审批说明和操作 ID，什么都不写。需要人在十分钟内在终端里运行 `piko-crm pending` 查看、`piko-crm confirm … <operationID>` 批准。

## 工具、角色和库的用法

见英文 [README](README.md)。

## 许可

代码采用 [Apache License 2.0](LICENSE)。「Piko」「Prysai」名称和 Piko 标志不在该许可范围内。
