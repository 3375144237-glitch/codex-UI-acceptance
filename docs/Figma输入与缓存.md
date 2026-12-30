# Figma 设计输入与缓存

常规获取 Figma 文件树、节点属性、版本和画板参考图时优先使用 REST API。这样可以一次保存完整页面树和标记清单，后续验收、修复与复验用本地数据，不必重复读取节点。REST 和 MCP 各自计量与限流，REST 也会消耗其 API 配额。

网页统一用 [`compare-web`](网页差异候选.md)。整页首验传 Figma 链接获取同版基准，复验可复用快照。下列独立命令适用于单独获取设计输入、批量画板或切图。

先读取工作区根目录的 `workspace/问题与报错日志.md`。将快照放在项目的 `outputs/design-review/<日期>/<页面>/figma-input/`。设计数据和截图只留本地，不提交到 Git。

```bash
# 查看文件内可访问页面及页面节点 ID
.venv/bin/python scripts/figma_source.py pages \
  --file "https://www.figma.com/design/FILE_KEY/file-name"

# 获取页面树、目标画板和参考渲染图
.venv/bin/python scripts/figma_source.py fetch \
  --file "https://www.figma.com/design/FILE_KEY/file-name" \
  --page-id "0:1" --frame-id "12:34" \
  --out outputs/design-review/YYYY-MM-DD/页面/figma-input

# 可以同时重复指定多个画板，也可指定已清点的导出素材
.venv/bin/python scripts/figma_source.py fetch \
  --file FILE_KEY --page-id "0:1" \
  --frame-id "12:34" --frame-id "12:80" \
  --asset-id "12:56" --asset-setting "12:56=1" \
  --out outputs/design-review/YYYY-MM-DD/页面/figma-input

# 验证并复用既有缓存，不访问网络
.venv/bin/python scripts/figma_source.py fetch \
  --file FILE_KEY --page-id "0:1" --frame-id "12:34" \
  --out outputs/design-review/YYYY-MM-DD/页面/figma-input --offline
```

命令行令牌由环境变量 `FIGMA_TOKEN` 提供，或通过 `--keychain-service` 从 macOS 钥匙串读取指定 service。同一 service 下有多个条目时，再用 `--keychain-account` 指定账号。不要把令牌粘贴进命令、写入仓库或保存到快照。用户可在终端中先安全设置环境变量，再运行命令。

首次读取时保存 Figma 返回的版本，并将页面树、参考图和资源绑定到同一版本。`manifest.json` 记录版本、快照哈希、画板范围、注释与测量的读取状态、标记素材和渲染结果。复用目录时脚本校验页面树 SHA-256，图层快照变化或版本不匹配会停止，需用新目录重新读取。图片缺失或哈希不匹配时，离线模式标为未就绪，在线模式重新下载对应文件。`figma-page.json` 是 `list-assets` 和 `check-assets` 所需的完整 CANVAS 图层树。

命令返回 `ready: true` 只表示所选画板参考图及本次指定的素材已下载，不包括评论读取、切图内容核实或逐元素验收。`review_status` 始终为 `not_reviewed`。未请求的素材不会自动下载。渲染被接口缩小或所选设置不能复现时应核对原生导出。请求失败会保留已完成的同版本快照和文件，再次使用同一目录只续取缺少的内容。429 时遵从返回的等待提示，避免循环重试。普通评论独立读取，不能保证与历史设计版本对应，应另记读取时间和适用范围。

先从树中核对全部 `SLICE`、非空 `exportSettings`、折叠子层和与画板相交的画布外 Slice。`--asset-id` 只对清单里的节点生效。多个导出设置时用 `--asset-setting "NODE_ID=INDEX"` 明确选项，序号按 `exportSettings` 从 0 开始。未指定时优先选择首个 PNG 设置。REST 图片只作为候选，必须核对导出格式和倍率、原始区域、图内内容及尺寸。API 无法忠实复现设置时，manifest 标为 `needs_native_export`，应在 Figma 中原生导出并用原文件。不能直接将 REST 候选当作通过 `check-assets` 的设计原件。

## REST、MCP 与界面分工

| 工作 | 首选来源 | 备注 |
| --- | --- | --- |
| 完整页面树、节点 ID、属性和 Export/Slice 清单 | Figma REST API | 保存一次版本固定的页面快照，验收工具可本地重用。 |
| 画板视觉参考图和可批量获取的标记素材 | Figma REST API | 逐项检查是否与原设置及范围一致。无法确认时使用 Figma 原生导出。 |
| Comment 评论与回复 | `~/.codex/bin/figma-comments` 或 Figma 界面 | MCP 没有评论读取工具。读取失败需记录为未核实，不能当作无评论。 |
| Annotation 和 Measurement | REST 响应与 Figma 界面 | 只有明确返回并能绑定目标范围的项目才记录为已读取。缺失时补查界面。 |
| 组件变体、变量语义和局部布局上下文 | Figma MCP | 对目标节点直接查询。已有可靠证据时省去重复读取。 |
| 间距问题的真实 Dev Mode 证据截图 | Figma Dev Mode | REST 或 MCP 读数都不能代替仓库要求的界面截图。 |

获取可见设计结果后，仍按 Skill 逐页、逐状态逐元素核对。自动差异只帮助定位，不证明全页已验收。页面树和 REST 渲染图也不能证明字形、平台字体、所有交互状态或设备兼容性正确。将未核实的视口、状态、评论、注释和测量范围明确留在 `review.json`。

接口参数和 Measurement 数据结构参考 [Figma 官方 REST OpenAPI 规范](https://github.com/figma/rest-api-spec/blob/main/openapi/openapi.yaml)。
