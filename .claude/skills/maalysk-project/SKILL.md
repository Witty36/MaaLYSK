---
name: maalysk-project
description: 在 MaaLYSK 仓库开发、修改、排查或审查恋与深空自动化任务时使用。统一 Pipeline、Interface、识别素材、Python 自定义节点与 Schema、Focus 与日志、预设、文档和测试的项目写法。
---

# MaaLYSK 项目规范

适用于整个 MaaLYSK。先看同模块已有任务，从界面选项追到执行节点，再决定改哪一层。项目写法以本仓库的[开发规范](../../../docs/zh_cn/develop/1.1-MaaLYSK开发规范.md)、[代码编写指南](../../../docs/zh_cn/develop/0.3-代码编写指南.md)和相邻实现为依据。通用指南里的示例名、默认延时和目录只作参考。下文代码路径均相对仓库根目录。

## 从任务入口定位

| 要改的内容 | 先看哪里 |
| --- | --- |
| 控制器、资源、Agent 启动、任务导入和全部任务列表 | `assets/interface.json` |
| 任务、选项与预设 | `assets/resource/tasks/`、`assets/resource/tasks/preset/` |
| 页面识别、操作与流转 | `assets/resource/base/pipeline/`，默认值见 `assets/resource/base/default_pipeline.json` |
| 模板图 | `assets/resource/base/image/` |
| 本地 Python 扩展 | `agent/main.py`、`agent/custom/action/`、`agent/custom/reco/`、`agent/utils/` |
| 协议、参数校验 | `deps/tools/` 中对应的 Schema，项目运行依赖见 `requirements.txt` |

按 `import → task.entry → option/cases → pipeline_override → 节点 → next/on_error` 排查。遇到共享节点、锚点或 Python 动态覆盖，查清调用者和返回路径。改文案时保留识别、动作和跳转。改公共逻辑时检查其他调用方。

## Pipeline V2

### 文件和节点怎么命名

- 新 Pipeline 文件用小写英文或拼音的 `snake_case.json`。专属功能放在 `fight/`、`playtime/`、`event/`、`feature/` 等对应目录。只为日常、周常服务的流程放在 `daily/`、`weekly/`。沿用相邻模块的文件前缀，保留已有路径和引用。
- 入口用「进入xx」，如「进入星间探测」。节点用中文动作或画面状态。需要区分模块、人物或分支时用下划线，如「月卡_点击特权」「选择定向轨道_沈星回」。按钮写「确定」就沿用「确定」。节点名允许有模块前缀，展示给用户的提示另写。
- 先查 `base.json` 的页面入口和确认、`mainmap.json` 的返回导航、`popop.json` 的弹窗、`choose_character.json` 的选人和 `storyskip.json` 的剧情处理。新通用节点归入对应文件，检查是否要接入返回流程。可参考 `daily/month_card.json` 的入口。

### 识别、操作和返回

- 用 `recognition`、`action` 的 `type` 与 `param` 结构。固定识别、点击、滑动、弹窗和页面分支优先放在 Pipeline。节点开关和覆盖统一写 `enabled`。JSON 跟随 `.prettierrc`，使用 Tab 缩进。
- 文字稳定时用 OCR，图标或形状有明显差异时优先复用模板，必要时叠加颜色或页面特征。模板按模块存放，路径相对 `image/`，如 `shopping/daily/商城每日免费礼包.png`。裁图时避免带入昵称、数值等变化区域。
- 以实际控制器截图为准。ADB 短边为 720，常见竖屏为 720×1280，横屏为 1280×720。切换方向后重新核对坐标。用 `[x, y, 宽, 高]` 框定 ROI，优先点识别框，需要偏移或固定目标时检查点击区域。
- 按画面写「识别 → 操作 → 再识别」。`next` 先放能区分状态的节点，再放宽泛匹配和兜底。避免无条件命中遮住后面的分支。默认前后延时见 `default_pipeline.json`，仅按界面加载、动画和实测结果调整。
- 处理弹窗或导航后需要回到原候选列表时用 `[JumpBack]`。同一段流程有多个出口时，调用方用 `anchor` 指定后续节点，共用流程通过 `[Anchor]` 返回。确认每条入口都设置了所需锚点。切换下一个目标前，先确认已回到可选择目标的页面。
- 重试要有停止条件。区分识别超时、游戏明确失败、次数耗尽和正常完成。持续战斗中不能仅凭程序超时计作败场。无法确认页面或资源状态时，按任务约定重识别、跳过或停止，并说清原因。

## Interface V2 与选项

- 在对应任务文件定义 `task` 和 `option`。新增文件补入 `assets/interface.json` 的 `import`。新增任务同步检查全部任务列表和适用的 `Daily.json`、`Weekly.json`、`Event.json`、`Feature.json` 预设。引用的任务名连同 emoji 保持一致，预设启用状态与任务默认勾选分别核对。
- 同一任务的互斥模式用 `select`，多选用 `checkbox`，独立开关用 `switch`，自填参数用 `input`。把子选项挂在生效的 case 下。例如「深空试炼 → 轨道类型 → 定向轨道 → 选择定向轨道男主」。选项顺序跟随用户操作顺序。
- 固定分支用 `pipeline_override` 覆盖已有节点的 `next`、`enabled` 或参数。核对默认值、切换模式、取消勾选和多选叠加后的实际路径。共用能力只在需要它的任务下暴露选项。可对照 `Fight_Orbit.json` 和 `Fight_Team.json`。
- 保持已有任务名、选项键和默认行为兼容。新增会消耗资源或更换配置的功能时，明确触发条件、默认值和关闭后的行为。活动轮换优先沿用已有标题和流程，更新入口、素材及说明。

## Python 自定义节点和 Schema

在本地 Python 中处理动态计算、跨页面统计、日期调度、复杂图像判断或运行时选路。常规任务沿用 MaaFramework 和本地 Python Agent，无需引入外部 AI 服务。可复用的判断和计算独立出来，业务入口负责传参和处理结果。

1. 查找现有实现，如 `agent/custom/action/general.py` 的 `WeeklySchedule`。能通过参数复用的能力避免写死具体任务、角色或日期。
2. 识别结果交给 `CustomRecognition`，执行操作或动态调度用 `CustomAction`。按现有 `AgentServer` 装饰器注册。新增模块同步更新对应 `__init__.py` 的 `RECO_MODULES` 或 `ACTION_MODULES`。
3. 核对注册名与 Pipeline 的 `custom_recognition`、`custom_action`。参数沿用 `utils.params.parse_params` 等现有工具。增加或修改自定义接口时同步维护 `deps/tools/custom.recognition.schema.json` 或 `deps/tools/custom.action.schema.json`，对齐参数名、类型、必填项、默认值和取值范围。
4. 复用 Pipeline 中已定义的识别和操作。区分没识别到、识别为零和业务失败。循环计数、已处理目标和临时覆盖要按任务或轮次管理，检查下一轮是否会继承上一次的状态。

## Focus 与 Python 业务日志

### 什么时候输出

- 用户能感知的点击、切队、确认完成后用 `Node.Action.Succeeded`。纯画面或条件命中用 `Node.Recognition.Succeeded`，如「今日定向轨道次数已用尽」。更多事件见[节点信息输出](../../../docs/zh_cn/develop/1.2-节点信息输出.md)。
- 点击挑战只说明「开始轨道挑战」。胜利、领取成功、芯核已应用等结果要等相应画面确认。轮询、加载和普通中转通常不输出。一个结果只提示一次。
- 静态文案放在节点的 `focus`。动态统计和选路沿用 Python 的 `from utils import logger`。操作和结果分开表达，用户日志与调试细节分开。

```json
{
	"focus": {
		"Node.Action.Succeeded": "选择第一编队"
	}
}
```

### 怎么写

- 直接说动作、结果或停止原因，如「选择第二编队」「空队一键上阵」「保留现有月卡」「未打开编队页，停止挑战」。参考 `choose_character.json` 的「选择沈星回」和 `fight/orbit/orbit_team.json` 的「选择第一编队」。
- 用普通中文标点。不要自行添加 `【轨道挑战】`、`【智能编队】` 等前缀或 `｜` 等装饰分隔符。用户指定的单行格式原样保留，如「周一开放定向轨道｜沈星回」，只列出已勾选且当天开放的人选。
- 星期写「周一」至「周日」。数量写「红漪 3124」，不用千位逗号。星谱可写「绿 4、粉 1、红 1」。估算值标明估算，缺数据写「未确认」。不要直接输出字典、列表、`None` 或内部节点 ID。
- 库存与选中目标分行。一次决策有多个独立结果时也分行，避免让用户从一长串调试信息里找结论。

```text
结晶加权库存 红漪 3124、蓝弧 10953、黄璃 3341、绿珥 16892、粉珀 30421、紫辉 3214
选择零点追踪黑礼帽（红蓝）
```

## 文档与验证

- 新功能或操作方式变化时同步任务说明和[功能介绍](../../../docs/zh_cn/manual/1.2-功能介绍.md)，写清选项、默认行为和注意事项。重要修复同步 `assets/resource/announcement/Changelog.md`。仅微调识别且用户操作不变时无需修改手册。新增文档遵循[文档编写规范](../../../docs/zh_cn/develop/2.1-文档编写规范.md)。
- 按改动选择检查。在仓库根目录运行，核对命令输出是否实际覆盖了改动文件。

| 改动 | 验证方法 |
| --- | --- |
| JSON 格式 | `npx prettier --check` 后接本次改动的 JSON 路径，避免无关的全库改写 |
| Pipeline、Interface、任务和 Schema | 按 `.github/workflows/check.yml` 运行 `npx @nekosu/maa-tools check` 和带对应目录参数的 `python tools/validate_schema.py` |
| 资源加载 | `python check_resource.py assets/resource/base` |
| Python 逻辑 | `python -m unittest discover -s tests`，补测缺失数据、边界和重复执行 |
| 文档站 | `npm run docs:build`，需要检查样式时用 `npm run docs:dev` |

实机验证时，用 MaaMCP 确认目标设备和当前页面，加载工作区资源以及所需的本地 Python 扩展。按实际入口和选项运行，检查正常分支、异常返回、下一轮及日志顺序。若只做了单节点识别、手动点击或静态校验，说明验证范围和未覆盖的分支。

需要具体操作步骤时再查阅[协议字段](../pipeline-guide/field_reference.md)、[OCR 生成](../pipeline-generate/SKILL.md)、[选项接入](../pipeline-option/SKILL.md)或[节点测试](../pipeline-testing/SKILL.md)。
