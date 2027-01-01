# hulibuld-AutoCheck-in

macOS 本地无人值守自动签到与点赞工具，基于 Python + `launchd` 双定时任务，支持从本地 Chrome 自动读取登录态（也可手动配置 `cookies.json` 兜底），零第三方服务器中转，所有凭据仅留存在本机。

## 功能特性

1. **B站每日登录结算（`bili.py`）**
   - 携带登录态访问首页触发当日登录结算，并通过 `/x/member/web/exp/reward` 校验当日登录奖励是否入账。
   - 仅做免费每日登录，不投币、不开会员、不刷播放。
2. **百度贴吧每日免费签到（`tieba.py`）**
   - 先执行一次一键签到，防御性跳过已明确签成功的贴吧，再对剩余关注吧逐个免费签到。
   - 绝不调用任何付费补签接口。
3. **百度贴吧每吧最新帖点主楼赞（`tieba_like.py`）**
   - 纯 HTTP 客户端协议实现，无需安装贴吧 App；自动过滤置顶、公告、广告、投票、直播及已赞帖。
   - 内置随机延迟、同轮关注列表复用、每 5 吧增量原子落盘断点续传、全局 2 次限流熔断止损，以及不可赞贴吧 7 天冷却。
4. **ikuuu 每日签到（`ikuuu.py`）**
   - 面向 SSPanel-UIM，使用 macOS 系统 `/usr/bin/curl --noproxy *` 直连（Cookie 通过 stdin `-K -` 传入，不暴露在进程命令行中）。
   - 记忆上次可用域名并支持惰性多域名故障回退。
5. **macOS `launchd` 工程化调度（`checkin.py` + `install.command`）**
   - **主跑 + 补跑双任务**：开机自启 + 每日 `07:00` 主跑，每日 `13:20` / `21:30` 自动补跑失败项（自动跳过鉴权失效任务）。
   - **智能抖动与避峰**：先预判有无待跑任务（已完成则毫秒级退出），随机抖动后重算日期防跨天错乱；默认 `00:00–00:59` 避开贴吧高峰限流。
   - **实时日志与精简通知**：每完成一个任务立即写入日志，自动仅保留最近 3 天并截断 `launchd.*.log`；macOS 通知支持单行摘要与同日失败去重。

## 环境要求

- **操作系统**：macOS（依赖 `launchd`、`osascript` 与 `/usr/bin/curl`）
- **Python**：Python 3.9+
- **浏览器**：Google Chrome（可选，用于自动读取并刷新登录 Cookie；也可手动填写 `cookies.json`）

## 快速开始

```bash
git clone https://github.com/hulibuld/hulibuld-AutoCheck-in
cd hulibuld-AutoCheck-in
./install.command
```

`install.command` 会自动完成：
1. 创建 `.venv` 虚拟环境并安装 `requirements.txt` 依赖（`requests`、`pycookiecheat`）。
2. 自动从模板生成本地 `config.json` 与 `cookies.json`（并将 `cookies.json` 权限收紧为 `600`）。
3. 在 `~/Library/LaunchAgents/` 安装并加载 `com.checkin.daily`（主跑）与 `com.checkin.retry`（补跑）。
4. 自动执行一次 `checkin.py check` 校验各站登录态与 Cookie 来源。

> 首次自动读取 Chrome Cookie 时，macOS 可能会弹出「访问钥匙串」授权窗口，点击 **始终允许** 即可。如果不想读取 Chrome，可将对应站点的 Cookie 填入本地 `cookies.json`。

如需卸载定时任务：

```bash
./uninstall.command
```

## 常用 CLI 命令

```bash
# 查看今日各任务完成状态、点赞统计与 ikuuu 上次成功域名
./.venv/bin/python checkin.py status

# 仅校验各站登录态与 Cookie 来源（dry 模式，不发写请求）
./.venv/bin/python checkin.py check

# 预览各吧待点赞候选帖（不发点赞请求）
./.venv/bin/python checkin.py like --dry

# 手动立即执行全部启用任务（无随机抖动）
./run_checkin.sh

# 仅运行指定任务 / 忽略今日完成标记强制重跑
./.venv/bin/python checkin.py run --only ikuuu
./.venv/bin/python checkin.py run --only tieba_like --force
```

## 配置说明（`config.json`）

首次运行 `./install.command` 会从 `config.sample.json` 复制生成 `config.json`（已在 `.gitignore` 中忽略，不会影响后续拉取更新）：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `tasks.<name>.enabled` | `true` | 单独启用或禁用 `bilibili` / `tieba_sign` / `ikuuu` / `tieba_like` |
| `tasks.ikuuu.domains` | `["ikuuu.top", ...]` | ikuuu 候选域名优先级列表 |
| `tasks.tieba_like.max_forums` | `0` | 最多处理的贴吧数，`0` 表示全部 |
| `tasks.tieba_like.blacklist` | `[]` | 跳过点赞的贴吧名列表 |
| `tasks.tieba_like.cooldown_days` | `7` | 不可赞/被屏蔽贴吧的冷却天数 |
| `jitter_minutes` | `20` | `launchd` 启动时的最大随机抖动分钟数 |
| `log_keep_days` | `3` | 每日日志保留天数 |
| `avoid_tieba_midnight` | `true` | `00:00–00:59` 自动暂缓贴吧任务，避开高峰限流 |
| `notify_on_success` | `true` | 全部成功时是否弹出 macOS 完成通知（设为 `false` 仅失败提醒） |

## 离线测试

```bash
./.venv/bin/python -m unittest discover -s tests -v
```

## 隐私与安全说明

- `cookies.json`、`config.json`、`state.json`、`logs/` 均已加入 `.gitignore`，所有 Cookie 与账号状态仅保存在本地磁盘。
- `ikuuu.py` 通过 `curl -K -` 标准输入传递 Cookie，避免在 `ps` 进程列表中泄露。
- 请勿将个人 `cookies.json` 或 `state.json` 上传到任何公开仓库。

## 免责声明

本项目仅供个人学习与日常自动化效率研究使用，请遵守各目标网站的用户协议，合理控制请求频率。

## License

[MIT-NC](./LICENSE)（仅限非商业用途）
