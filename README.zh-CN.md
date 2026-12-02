<p align="center"><img src="docs/assets/banner.png" alt="piko-crm-mcp" width="100%"></p>

<p align="center"><a href="https://doi.org/10.5281/zenodo.24729210"><img alt="论文 DOI" src="https://zenodo.org/badge/DOI/10.5281/zenodo.24729210.svg"></a> <a href="LICENSE"><img alt="Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a> · <a href="README.md">English</a></p>

**CRM + MCP + 自动值守：让 AI Agent 替你回复私信、顺手把客户整理进 CRM，但它永远不能背着你行动。**

三部分构成一个闭环：

* **CRM**：一个精简的 SQLite 参考实现，包括工作区、角色、带渠道账号的联系人、组织、分阶段的商机、任务和备注（可设为私有，或标记为「值守可读」）。
* **MCP**：标准的 Model Context Protocol 服务端（stdio，零依赖）。每个接入的 Agent 各有一条授权；每次写入都先试跑、用看得懂的话说明，再由人批准（显式开启的全权模式除外，见下文）。
* **自动值守**：与渠道、与模型都无关的参考流程。它读取新消息，去 CRM 查这个人，严格按主人写下的规则起草回复，再把这个人整理回 CRM。

<p align="center"><img src="docs/assets/loop.png" alt="闭环示意" width="100%"></p>

它抽取自 [Piko](https://piko.prysai.com)，也是论文[《无需审批的委托》](paper/)（DOI [10.5281/zenodo.24729210](https://doi.org/10.5281/zenodo.24729210)）的参考实现。在 Piko 里，同一套机制把各端的自动值守和共享 CRM 连在一起。本仓库包含这套机制和参考实现，不包含 Piko 的 App、账户和托管服务。

## 安全底线

这个项目的重点是 Agent **不能**做什么：

* **授权**：每个连接单独授权（只读／读写，以及值守用的「查询」「整理」两个开关）。实际权限取授权和角色中较小的一个，每次调用都重新检查。
* **写入要人批准**：写工具从不直接写。先在 SAVEPOINT 里真实执行再回滚（会失败的现在就失败），逐字段说明，只给这个会话保留 10 分钟，人接受后再查一次权限、最多执行一次。没有任何「确认」工具。
* **审批走客户端弹窗**：通过 MCP 的 elicitation 问人。不支持的客户端根本看不到写工具（除非你主动开启终端批准）。
* **值守查询**：工作区开启并且连接有「查询」开关才可用。依次按账号、电话、邮箱匹配；按名字匹配要工作区和规则都允许；多个匹配就当没找到，不猜。只返回事实，不含私有备注，日志里不记账号、号码和名字。
* **值守整理**：工作区开启并且连接有「整理」开关才可用。只能新建联系人或咨询、补空着的账号／电话／邮箱、加一条备注；从不修改、删除，从不按名字合并。拿不准的留给人处理。每次整理都能撤销；你删掉的人不会被重新建出来。
* **提示词顺序固定**：依次是安全底线、主人的规则、加了边界的「数据」（知识库、CRM 事实、当前这一条来信）。数据不能闭合自己的边界，也不能伪造规则块。每次回复只看最新一条消息，不带历史。
* **不碰敏感信息**：来信含卡号、身份证号、验证码就转人工，不自动回复；草稿里出现这些内容或提到密码、验证码、卡号就不发送；这类内容从不入库。
* **限频**：每个连接每分钟 60 次工具调用；值守每条规则每小时最多 30 条回复（可调，上限 120），同一会话两次回复之间有最小间隔。超出的消息排队，不丢弃。
* **转人工按条处理**，下一条照常回复；人可以让某个会话永久停止自动回复。
* **发送缓冲窗**：可选 `--hold-seconds 180`，回复先进发件队列，到点前再查一次敏感内容和知识库里没有的价格，期间人可以用 `piko-crm cancel` 撤回。
* **默认只起草**：不加 `--send` 就只打印草稿，也不写 CRM。

## 全权模式（显式开启）

默认每次写入都要人批准。信任某个 Agent 之后，可以只给这一条连接开启全权模式（`connect --mode delegated`），论文附录 A 的四道兜底随之生效：

1. **错了能撤回**：每次写入同一事务留存前后快照，`piko-crm undo-op` 按字段还原，你后来亲手改过的字段原样保留。
2. **错了影响小**：一次只改一条，每小时最多 15 次写入，120 秒内超过 4 次就冻结会话 15 分钟。
3. **拿不准就不做**：推进商机阶段、金额变动超过 20% 或 1,000、涉密内容、注入特征，一律留给人确认。
4. **事后看得见**：`piko-crm digest` 每日摘要，列出自动做了什么（附撤销命令）、什么在等你。

`piko-crm disconnect` 会立即停止委托并取消所有挂起项。全权模式默认 90 天后自动失效、回到逐条确认（`--expires-days` 可调），重新 `connect` 即可续期；撤销用的快照保留 90 天后清理。

威胁模型见 [SECURITY.md](SECURITY.md)。

## 快速开始

```bash
git clone https://github.com/Prysai/piko-crm-mcp && cd piko-crm-mcp
pip install .
piko-crm demo --db ~/piko-crm-demo.db
```

请在克隆下来的目录里运行，值守演示要读取 `examples/` 里的收件箱和规则。`demo` 会建一个示例工作区，打开值守开关，并建两条连接：`demo`（需要人批准写入的 Agent）和 `watcher`（自动值守，可查询和整理），然后打印要运行的命令。

* **接 MCP 客户端**：把打印出的 `serve` 命令填进客户端的服务器列表（参见 [`examples/mcp_client_config.json`](examples/mcp_client_config.json)）。
* **试自动值守**：运行打印出的 `watch` 命令，它读取 [`examples/inbox.jsonl`](examples/inbox.jsonl)，按 [`examples/rule.json`](examples/rule.json) 起草回复（默认只起草）。加 `--send` 才会发送并写入 CRM，之后用 `piko-crm captures`、`resolve`、`undo` 查看、处理和撤销。
* **接自己的渠道和模型**：实现 `Adapter`（收消息、发消息）和 `Responder`（起草回复）两个小接口；或者用 `--responder "你的命令"`，用任意程序通过标准输入输出起草，本项目不依赖任何模型厂商。

工具清单、库的用法和开发说明见英文 [README](README.md)。

## 许可

代码采用 [Apache License 2.0](LICENSE)。「Piko」「Prysai」名称和 Piko 标志不在该许可范围内。
