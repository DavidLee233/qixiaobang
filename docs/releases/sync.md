# 版本日志维护与同步

七端的展示共用 `infra/config/release-notes.json`。服务端按端提供
`GET /api/v1/releases/notes/{platform}`，其中 platform 为 android、ios、web、
wechat、windows、macos、linux。接口返回该端版本数组，每个版本含 version、date、
status 和 entries；每条记录含 date、level、title、front、back。日期使用
YYYY-MM-DD，级别为系统级、模块级、功能级、优化级。日志记录与安装包发行清单独立。

客户端打开或刷新页面时读取服务端记录，支持按标题、日期和前后端内容搜索，并跳转到
对应版本和日期。新版本记录不代表已经发布安装包。安装包检查仍使用原有发行清单。

## 日常更新

每完成一项工作就核对七端，按实际影响登记，交接给同步窗口。系统级指跨模块基础规则，模块级指完整业务模块或处理流程，功能级指可独立使用的操作，优化级指已有行为的修复、性能或可靠性改善。每条取最贴切的一级，不为凑齐四级复制记录。无法归类的过程工作不进公开日志。

日期用完成日，版本用该端对应的源码版本，构建号与未发布状态另记；同日同版本保留各任务，修订原条目时避免重复。共享服务按实际影响映射，前端无改动须写清沿用的入口或边界，微信在线与离线分开，不把共享后端写成新增页面。禁止写入凭据、个人标识或内部访问地址。

以 `infra/config/release-notes.json` 为客户端依据。若本机有 `outputs/github-release-preview`，还要维护该目录的条目来源、七端审阅 Markdown 和 screens 预览，核对新增记录与目录中的 release-draft.json 一致。重建前比较旧条目，不得用旧预览覆盖其他窗口新写的日志。提交说明按本次差异生成，同一共享代码只提交一次。无 Git 工作树的开发目录只交接变更与候选正文，实际提交在同步窗口核对暂存区后执行。

先按实际变更选择端、版本和日期，按当天同一级别归并说明。共享服务变化应列出实际受影响
的各端；没有变化的端不要填虚构内容。例如：

    python scripts/release_notes.py add --platform android --platform ios --version 0.3.0 --date 2026-12-30 --level 功能级 --title "经营指标" --front "展示目标与实绩" --back "保存指标记录"
    python scripts/release_notes.py check
    python scripts/release_notes.py message --base HEAD

检查日志差异和提交说明后，将相关源码与日志一起提交：

    git add <本次源码路径> infra/config/release-notes.json
    python scripts/release_notes.py commit
    git push

提交工具按已暂存的日志生成各端级别、标题和前后端说明，并提交已暂存文件；不会自动
暂存或推送。提交前用 git diff --cached 核对范围。多条记录可以重复执行 add；需要修改
已有记录时直接编辑 JSON，再执行 check 和 message。未指定实际版本日期时使用整理日并
在 date_note 说明来源。工具不会自动推送。

## 服务端更新

首次使用需要部署包含日志接口的新服务端和支持该接口的客户端。之后将经确认的
`release-notes.json` 随服务端配置同步到实际运行环境的挂载目录；建议在同一目录写入
临时文件后原子替换。接口每次读取文件，用户刷新即可看到日志，不需要重新构建客户端。
GitHub 推送本身不会更新 NAS；按部署流程同步配置后生效。若变更代码、接口结构或客户端
展示逻辑，仍需正常构建并发布相应版本。配置不可用时页面提供重试。
