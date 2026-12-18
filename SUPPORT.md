# 获取支持（Support）

## 先自查

1. 读 [FAQ](docs/user/faq.md) 与 [排障手册](docs/user/troubleshooting.md)；
2. 确认版本：`VERSION` / 界面左下角 / `docs/facts.json`；本仓库当前为 **v1.54.0**；
3. 看日志：`data/logs/server-*.log`、`data/diag-*.json`；任务错误在界面或 `/api/v1/jobs`；
4. 复现：从默认状态出发，记录步骤、论文 doc/page、截图（遮挡 Key/个人路径/未公开内容）。

## 提问渠道

- **Bug / 功能建议**：GitHub Issues（`.github/ISSUE_TEMPLATE/` 有模板）；请附版本、系统、步骤、期望/实际、日志片段。
- **使用问题/讨论**：GitHub Discussions（如已开启）或 Issues 的 question 标签。
- **安全问题**：**不要**公开开 Issue；按 [SECURITY.md](SECURITY.md) 私下报告。

## 不支持/请勿提交

- 不要提交 Key、`secrets.json`、个人库 `library/`、`data/`、未公开论文或截图中的敏感信息。
- 不对第三方模型服务质量/计费/数据政策提供支持；请查看对应提供商条款。
- macOS 未验证；不承诺支持。
- 不提供绕过许可/DRM/付费墙的帮助。

## 维护范围与响应

这是一个本地优先的开源项目，维护者会尽力在合理时间内响应，但不保证 SLA。发布前验收证据、已知残余与手动验收清单见 `docs/releases/` 与 `docs/internal/`；正式发布前请以 release 说明为准。
