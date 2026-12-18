# 问题追踪器：GitHub

本仓库的 Issue 与规格说明（Spec）统一托管在 GitHub Issues（`atengk/langchain-learning`），所有操作均通过 `gh` CLI 执行。

## 操作约定

- **创建 Issue**：`gh issue create --title "..." --body "..."`。多行正文请使用 Heredoc 或 `--body-file`。
- **读取 Issue**：`gh issue view <number> --json number,title,body,labels,comments`。
- **列出 Issue**：`gh issue list --state open --json number,title,body,labels,comments --jq '[.[] | {number, title, body, labels: [.labels[].name], comments: [.comments[].body]}]'`，按需配合 `--label` 与 `--state` 过滤条件。
- **挂载子 Issue（Sub-issue）**：优先使用 `gh issue create --parent <parent> ...`，或在创建后执行 `gh issue edit <parent> --add-sub-issue <child>`（需 `gh` 2.94+）。较旧版本 `gh` 可调用：`gh api --method POST repos/<owner>/<repo>/issues/<parent>/sub_issues -F sub_issue_id=<child-db-id>`（此处使用数据库 ID，获取方式见下方**阻塞依赖**）。若仓库未启用 sub-issues，则在子 Issue 正文顶部添加 `Part of #<parent>`。
- **阻塞依赖（Blocking）**：优先使用 GitHub 原生 Issue 依赖关系（界面直接可见）。可通过 `gh issue create --blocked-by <n>,<n> ...` 或 `gh issue edit <child> --add-blocked-by <blocker>`（需 `gh` 2.94+）建立依赖边。较旧版本 `gh` 可调用：`gh api --method POST repos/<owner>/<repo>/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-db-id>`，其中 `<blocker-db-id>` 为阻塞方的数字**数据库 ID**（通过 `gh api repos/<owner>/<repo>/issues/<n> --jq .id` 获取，注意**不是** `#number` 或 `node_id`）。若原生依赖不可用，则退化为在子 Issue 正文顶部写入 `Blocked by: #<n>, #<n>`。当所有阻塞方均已关闭时，该任务票（Ticket）即解除阻塞。
- **统计未关闭的阻塞项**：`gh api repos/<owner>/<repo>/issues/<n> --jq .issue_dependencies_summary.blocked_by`（仅统计开启中的阻塞项；返回 `0` 表示可立即开工）。注意 `gh issue view <n> --json blockedBy` 也会包含已关闭的阻塞项，需配合过滤：`--jq '[.blockedBy.nodes[] | select(.state == "OPEN")] | length'`。
- **评论 Issue**：`gh issue comment <number> --body "..."`。
- **添加 / 移除标签**：`gh issue edit <number> --add-label "..."` / `--remove-label "..."`。
- **关闭 Issue**：先通过 `gh issue comment <number> --body "..."` 补充关闭说明，再执行 `gh issue close <number>`（对已关闭的 Issue 执行 `gh issue close --comment` 会忽略评论但仍以 0 退出，因此应先显式发表评论）。

在本地克隆目录中运行 `gh` 时会自动从 `git remote -v` 推断目标仓库。

仅允许向当前用户的自有仓库提交 Issue，严禁误提交到技能来源仓库 `mattpocock/skills`（除非用户本人拥有该仓库）。若当前仓库为 Fork，执行本会话首次 `gh issue create` 前，请先通过 `gh repo view --json nameWithOwner` 校验目标仓库；若并非预期仓库，务必先向用户确认。

## 将 Pull Request 作为分诊入口

**PRs as a request surface: no.** _（若本仓库将外部 PR 视为功能请求并纳入 `/triage` 队列，请将其改为 `yes`；`/triage` 会读取该标记。）_

当设置为 `yes` 时，PR 将与 Issue 共用同一套分诊标签与状态机，并改用对应 `gh pr` 命令操作：

- **读取 PR**：先执行 `gh pr view <number>`，再执行 `gh pr view <number> --comments`（非 TTY 环境下 `--comments` 仅输出评论而不含正文），必要时通过 `gh pr diff <number>` 查看变更差异。
- **列出待分诊的外部 PR**：`gh api --paginate 'repos/{owner}/{repo}/pulls?state=open' --jq '.[] | select(.author_association | IN("OWNER","MEMBER","COLLABORATOR") | not) | {number, title, author: .user.login, author_association, labels: [.labels[].name]}'`。
- **评论 / 打标 / 关闭**：使用 `gh pr comment`、`gh pr edit --add-label`/`--remove-label`、`gh pr close`。

GitHub 的 Issue 与 PR 共用同一套编号空间，单独出现的 `#42` 可能是其中任意一种：可先尝试 `gh pr view 42`，失败后再回退至 `gh issue view 42`。

## 当技能要求“发布到问题追踪器（publish to the issue tracker）”时

在目标 GitHub 仓库创建一个新的 GitHub Issue。

## 当技能要求“拉取相关任务票（fetch the relevant ticket）”时

按上方**读取 Issue**约定读取对应的 GitHub Issue 详情。

## 寻路协作操作（Wayfinding）

供 `/wayfinder` 技能使用。**探索地图（Map）**为单个父级 Issue，**子任务票（Child Ticket）**为其下属子 Issue。

- **地图（Map）**：带有 `wayfinder:map` 标签的单个 Issue，正文维护 `Notes` / `Decisions-so-far` / `Fog` 等探索记录。创建命令：`gh issue create --label wayfinder:map`。
- **子任务票（Child ticket）**：作为 GitHub 子 Issue 关联至地图（参见**挂载子 Issue**）。若未启用 sub-issues，则在地图正文的任务列表中引用该子 Issue，并在子 Issue 正文顶部标注 `Part of #<map>`。类型标签使用 `wayfinder:<type>`（`research` / `prototype` / `grilling` / `task`）。认领后将子 Issue 指派给当前推进的开发者。
- **阻塞依赖（Blocking）**：遵循上方操作约定中的**阻塞依赖**规则。
- **前沿任务查询（Frontier query）**：列出地图下处于开启状态的子 Issue（`gh issue list --state open`，按地图的子 Issue 或任务列表范围过滤），排除存在未关闭阻塞项（参见**统计未关闭的阻塞项**，或 `Blocked by` 行中仍有未关闭 Issue）以及已被指派负责人（Assignee）的条目；按地图中的先后顺序取第一个可用任务。
- **认领（Claim）**：在开始任何实质工作前，先执行 `gh issue edit <n> --add-assignee @me`。
- **解决（Resolve）**：先执行 `gh issue comment <n> --body "<answer>"` 记录结论，再执行 `gh issue close <n>` 关闭子 Issue，最后将精简结论与链接指针追加回地图正文的 `Decisions-so-far` 部分。
