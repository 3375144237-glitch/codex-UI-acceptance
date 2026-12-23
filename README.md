# codex -UI验收

统一入口为 [codex-UI-acceptance](https://github.com/3375144237-glitch/codex-UI-acceptance)，默认分支 `main` 是完整版本，后续规则与工具在此持续迭代。仓库只保存可复用规则、代码和测试；设计稿、设备截图、对比证据、验收报告及 `work/` 临时文件仅保存在本机，不提交到 Git。

本项目用 Figma 设计稿与可访问的研发页面或设备截图做 UI 验收。完整流程与判定规则见 [`ui-design-review` Skill](.agents/skills/ui-design-review/SKILL.md)，文案分类见 [`COPY-CLASSIFICATION.md`](.agents/skills/ui-design-review/COPY-CLASSIFICATION.md)。创建新文件或验收目录前，先读 workspace 根目录的《问题与报错日志.md》。

## 输入与输出

- 能直接访问研发页面时，由 Codex 自行采集实际渲染截图并验收。页面访问或目标状态受阻时，补齐受影响范围的必要输入。详细规则见 Skill 的「研发页面直验」。
- 设计图可放 `screenshots/design/`，设备图可放 `screenshots/device/`，也可向命令传入其他本机路径；原图保持不变。
- 默认交付 `验收问题.xlsx`，内含「验收问题」一张表。输入副本、归一图、叠图、`review.json`、覆盖进度和待确认文案归档在本地 `outputs/design-review/<日期>/<页面-设备>/`。`work/` 存临时分析与草稿。
- 每轮按节点类型 `SLICE` 识别切片，按非空 `exportSettings` 识别 Export。任一标记都按原设置或原范围整块导出，优先使用 PNG，保留子层和文字。实现交付前运行 `check-assets`，正式出表的 `export` 自动核对。参见[切图核对说明](docs/切图核对.md)。
- Figma 数据采集默认使用 `scripts/figma_source.py` 的 REST API 入口，完整页面树、版本和参考渲染图保存后由本地工具重复使用。REST 不替代 Figma 评论脚本、必要的 Dev Mode 间距截图或疑难局部的 MCP 设计上下文。详见下方「Figma 输入与缓存」。
- 同状态、同尺度下已确认的视觉差异和字体差异全部写入验收文档。像素差和几何重合度用于定位和测量，精确差值未知时按可见表现登记。字体核对实际渲染字形和字体属性，卡片分别核对可见外框、描边对齐和内容区。详见 Skill 的「逐元素验收」和「字体与描边核验」。
- 首次交付前，由 Codex 按页面、状态和设备逐项检查，并从实际截图反查设计稿。通过项保留在内部覆盖记录，正式问题表只列实际发现的视觉差异。首轮零问题时再做一遍独立复核；未完成逐项检查或仍有未处理候选时，不得以空表作为已验收结论。详见 Skill 的「首轮验收覆盖」。
- 原因暂不明确的已确认差异，只描述截图中可见的差异，不猜测根因，问题状态标为「待修复」。最终回复用一句话概述检查范围、完成情况、问题数量和未验收范围，不另建验收结论文件。
- 先核实本轮设计导出为约定的 @2x 基准。REM 将设备图等比缩放至该设计图的实际宽度。PX 使用已核实的设备 @2x 目标宽度及截图倍率。缺少依据时按 Skill 记录未验收范围。

## 研发环境与正式交付

- 在 Codex 中打开仓库，读取 `.agents/skills/ui-design-review/SKILL.md` 和同目录的 `COPY-CLASSIFICATION.md`，按规则完成首轮验收。解压分享包时保留隐藏目录 `.agents`。单独运行 Python 命令可准备对比图、整理记录和导出表格。
- 截图处理和 Excel 导出使用 Python 3.9 或更新版本，以及 `requirements.txt` 中的 Pillow 和 openpyxl。macOS/Linux 用 `python3 -m venv .venv`，Windows 用 `py -3 -m venv .venv`。创建后执行 `.venv/bin/python -m pip install -r requirements.txt`，Windows 以 `.venv\Scripts\python.exe` 替换 `.venv/bin/python`。中文证据标注需要系统中文字体。
- 用 Figma 链接验收时，接收方账号需要文件访问权限，需读取评论、注释和测量。原环境的 `~/.codex/bin/figma-comments` 及凭据在仓库外，可用有权限的 Figma 界面或评论工具。间距问题的备注证据来自 Figma Dev Mode。直验研发链接还需要可以访问目标页面并采集截图的浏览器，以及该页面要求的内网或登录权限。已有设计图和设备截图时可直接用于本地对比。

## Figma 输入与缓存

REST 获取版本固定的完整页面树、Export/Slice 清单、参考渲染图和指定素材。评论通过 `figma-comments` 或 Figma 界面读取。MCP 保留给组件/变量语义、实现映射和疑难局部上下文。Annotation、Measurement 未返回或范围不明时补查界面。命令、令牌保护、缓存校验与原生导出回退见[操作说明](docs/Figma输入与缓存.md)。

## 正式验收文档

首轮逐项核验及零问题时的二次复核均完成后，将已确认且已合并的问题保存到 `review.json` 的 `issues` 列表。每项填写 `id`、`device`、`description`、`priority` 和局部对位证据图片路径 `evidence`。`status` 省略时为「待修复」。间距问题使用 `"category": "间距"`，有 Dev Mode 备注截图时填 `spacing_evidence`。图片相对路径以 JSON 所在目录为基准。只有覆盖项全部闭合、候选逐项处理且复核仍无差异时，才填写 `"issues": []`。

`findings` 中的每个自动差异候选都要在 `candidate_review` 填 `candidate_id`、`result` 和 `note`。`result` 为「登记问题」时关联 `issue_id` 或 `issue_ids`，为「确认无差异」时写明排除依据。`export` 会拦截缺失或重复的候选核验记录。

```bash
.venv/bin/python scripts/ui_review.py export --review outputs/design-review/YYYY-MM-DD/批次名称/review.json
```

输出为 JSON 同目录的 `验收问题.xlsx`，其中只有「验收问题」一张表。可用 `--out` 指定新路径。交付前回读页签、六列表头、问题 ID 和证据。
导出同时校验切图和逐项覆盖。「待逐项验收」或部分验收且没有确认问题时停止出表。已有记录再次出表前也须补核。完整复核后确认为零问题时，在最终回复中说明完成状态和零差异结论。

## 出表与修复校验

沿用内部 `review.json`，对外交付仍是同一份单页签 Excel。下列原图引用均为 `{"image":"inputs/example.png","bbox":[0,0,100,40]}`，路径相对当前 JSON，坐标以引用图片的实际像素为准。多个元素可以引用同一张原图的不同区域。

- **出表**。在 `asset_review.scopes` 保留本轮约定的全部页面、状态和设备。每个 `coverage` 对象填写 `scope`、`node_id`、`result` 和 `note`。结果为「通过」或「差异」时填写 `design`、`actual` 两个原图引用，备注内部记录具体核对结果。差异另填 `issue_id`，同一节点有多个差异时改用 `issue_ids` 数组，均指向正式 `issues`。研发多出的元素用 `actual:` 加稳定标识，缺失元素在实际截图引用应出现的区域。不可替代实际对照，也不能默认为通过。
- **部分及零问题**。未验收或不适用写明依据。有漏项时只能选择「部分验收」，按「范围：原因」写入 `unverified`，已有确认问题可照常出表。完全复核且确认为零时，用 `zero_review` 记录独立复核的范围、方向和结果。
- **修复清单**。保留原表与修前 `review.json`。先用 `fix-plan` 从原表状态和修前覆盖记录生成逐问题、逐实例内部复验记录，不把额外文件作为交付物。修后 `review.json` 的 `fix` 用 `baseline_report`、`baseline_review` 引用锁定的基线记录。
- **逐项关闭**。`fix.checks` 每项填 `issue_id`、`scope`、`node_id`、`result` 和 `note`。结果为「通过」或「仍有差异」时填 `design`、`after` 原图引用，取同状态、同尺度的新运行截图。拿不到修后证据时写「未复验」。仍有差异或未复验的问题不能标「已修复」。
- **回归**。`fix.regressions` 覆盖每个修复范围及受影响的相邻元素、共用组件和其他使用场景。每项填 `scope`、`region`、`result` 和 `note`。结果为「无新增或加重」或「新增或加重」时填 `design`、`before`、`after` 原图引用。有新增或加重时填 `issue_id` 关联仍待修的问题，无法检查写「未复验」。

修复前列出待办，不生成额外文件：

```bash
.venv/bin/python scripts/ui_review.py fix-plan --report outputs/design-review/YYYY-MM-DD/验收问题.xlsx --baseline-review outputs/design-review/YYYY-MM-DD/修前/review.json --out outputs/design-review/YYYY-MM-DD/修复轮次-01/review.json
```

完成修复并保存修后 `review.json` 后运行 `check-fix`：

```bash
.venv/bin/python scripts/ui_review.py check-fix --review outputs/design-review/YYYY-MM-DD/修后/review.json
```

`check-fix` 核对实例、修后截图和回归记录，然后直接更新 `baseline_report` 指向的同一份验收问题表。复验通过的问题标为「已修复」，未修好或未复验的问题保持原状态，新差异追加为新行。部分复验须把 `review_status` 设为「部分验收」，不能据此宣称全部修复完成。截图的实际视觉差异仍由执行者逐项对照确认。

## 本地核查命令

```bash
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode rem --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode px --target-width 780 --already-2x --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py align --session outputs/design-review/YYYY-MM-DD/首页-设备 --alignment left --offset-y 0
.venv/bin/python scripts/ui_review.py report --session outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py batch-report --root outputs/design-review/YYYY-MM-DD/批次名称
```

命令里的 780 是示例，请换成本轮已核实的设备 @2x 宽度。PX 截图不是设备自身 @2x 时，将 `--already-2x` 换为 `--screenshot-scale <已核实的倍率>`。直验页面先自行采集并保存截图，再传给 `compare`。此命令自身不访问 URL。长设计稿可用 `--design-y <设计稿@2x纵坐标>`。`compare` 每次处理一组已配对图片。像素差异和整屏叠图仅作定位线索，结论须按 Skill 逐元素复核。

`compare` 和 `report` 生成三表核查底稿 `report.xlsx`。`batch-report` 生成内部的 `问题验收汇总.xlsx`，页签为「验收记录」「问题详情」「截图清单」。即使像素候选为零，仍须逐项核验。

## 可选辅助脚本

`label_evidence_header.py` 给证据图添加上方标题条。`add_review_note.py` 给工作簿副本补图。正式验收表的备注仅放间距问题对应的 Figma 研发模式真实截图，其他备注留空。

```bash
.venv/bin/python scripts/label_evidence_header.py --input evidence/problem.png --output evidence/problem-labeled.png --label "问题说明"
.venv/bin/python scripts/add_review_note.py --workbook 验收问题.xlsx --sheet 验收问题 --image evidence/figma-dev-spacing.png --image-cell F2 --output 验收问题-补图.xlsx
```

运行测试：`.venv/bin/python -m unittest discover -s tests -v`。
