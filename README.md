<p align="center">
  <img src="docs/assets/hero.svg" alt="企小帮企业经营决策工作台" width="100%">
</p>

<p align="center">
  <strong>经营决策 · 企业知识 · 行动复盘 · 全端协同</strong><br>
  <img alt="版本" src="https://img.shields.io/badge/版本-0.3.0%20候选-34383E">
  <img alt="客户端" src="https://img.shields.io/badge/客户端-7%20端-416E61">
</p>

## 企小帮是什么

企小帮面向企业老板、经营负责人和管理团队，将经营问题、资料核验、方案比较、
人工决策、行动执行、结果复盘与经验沉淀连接起来，按企业和成员权限组织工作区。

**经营问题 → 资料与数据核验 → 方案推演 → 老板确认 → 行动执行 → 结果复盘 → 经验沉淀**

| 工作区 | 能力 |
| --- | --- |
| 老板驾驶舱 | 健康度、待审批、逾期行动、重大风险、最新情报、待复盘 |
| 决策与行动 | 决策卡、方案对比、批准与退回、任务分派、凭证与验收 |
| 会议与报告 | 录音任务、转写、报告版本、导出与分享 |
| 企业知识 | 企业档案、确认记忆、知识库、文档解析与检索 |
| 情报与指标 | 目标与实绩、预警、外部资料关联与变化分析 |
| 运营与治理 | 多模型配置、用途路由、用量预算、订阅沙盒与验收 |

## 技术架构

```mermaid
flowchart LR
  A[Android / iOS / Web] --> G[统一业务 API]
  B[Windows / macOS / Linux] --> G
  C[微信小程序] --> G
  G --> S[FastAPI 分层业务模块]
  S --> D[(PostgreSQL)]
  S --> Q[Redis / Celery]
  S --> P[模型与资料服务适配]
  S --> F[文件与文档处理]
```

Flutter 提供手机、浏览器和桌面客户端，微信小程序使用原生页面。服务端使用
FastAPI、PostgreSQL、Redis/Celery 与 Nginx。模型和外部服务按配置启用；
开发环境默认关闭真实调用与支付。源码候选记录不代表各端已正式发行。

## 源码导航

| 路径 | 内容 |
| --- | --- |
| `apps/mobile` | Android、iOS、Web、Windows、macOS、Linux Flutter 客户端 |
| `apps/wechat` | 微信小程序 |
| `services/backend` | 业务接口、任务与数据库迁移 |
| `infra` | 服务编排、镜像构建与配置模板 |
| `infra/config/release-notes.json` | 七端版本日志 |

## 本地开发

准备 Docker Compose、Python 3.13 和 Flutter（版本见
`apps/mobile/flutter-sdk.json`）。在 `infra` 将 `.env.example` 复制为本地
`.env`，填写独立的数据库密码后，在仓库根目录运行：

```sh
docker compose --env-file infra/.env -f infra/compose.yml up -d --build
```

打开 `http://127.0.0.1:18082/health` 检查服务。客户端目录中执行
`flutter pub get`，再按目标平台运行 `flutter run`。iOS 和 macOS 构建需要
macOS/Xcode；Windows 和 Linux 桌面构建需要对应平台工具链。微信端使用微信
开发者工具打开 `apps/wechat`，由构建方在 `miniprogram/config.js` 配置服务地址。

## 版本与更新

各端在「我的 → 设置 → 版本与更新」查看按日期和级别整理的前后端记录，支持搜索和版本跳转。
日志由服务端读取，更新记录后刷新即可查看，无须重新构建客户端。
首次接入需要部署本版本接口和客户端。维护与同步方法见
[版本日志维护](docs/releases/sync.md)。
