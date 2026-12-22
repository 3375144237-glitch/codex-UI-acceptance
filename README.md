# codex -UI验收

统一入口为 [codex-UI-acceptance](https://github.com/3375144237-glitch/codex-UI-acceptance)，默认分支 `main` 是完整版本，后续规则与工具在此持续迭代。仓库只保存可复用规则、代码和测试；设计稿、设备截图、对比证据、验收报告及 `work/` 临时文件仅保存在本机，不提交到 Git。

本项目用 Figma 设计稿与可访问的研发页面或设备截图做 UI 验收。完整流程与判定规则见 [`ui-design-review` Skill](.agents/skills/ui-design-review/SKILL.md)，文案分类见 [`COPY-CLASSIFICATION.md`](.agents/skills/ui-design-review/COPY-CLASSIFICATION.md)。创建新文件或验收目录前，先读 workspace 根目录的《问题与报错日志.md》。

## 输入与输出

- 能直接访问研发页面时，由 Codex 自行采集实际渲染截图并验收。页面访问或目标状态受阻时，补齐受影响范围的必要输入。详细规则见 Skill 的「研发页面直验」。
- 设计图可放 `screenshots/design/`，设备图可放 `screenshots/device/`，也可向命令传入其他本机路径；原图保持不变。
- 默认交付 `验收问题.xlsx`，内含「验收问题」一张表。输入副本、归一图、叠图、`review.json`、覆盖进度和待确认文案归档在本地 `outputs/design-review/<日期>/<页面-设备>/`。`work/` 存临时分析与草稿。
- 每轮按节点类型 `SLICE` 识别切片，按非空 `exportSettings` 识别 Export。任一标记都按原设置或原范围整块导出，优先使用 PNG，保留子层和文字。实现交付前运行 `check-assets`，正式出表的 `export` 自动核对。参见[切图核对说明](docs/切图核对.md)。
- 同状态、同尺度下已确认的视觉差异和字体差异全部写入验收文档。像素差和几何重合度用于定位和测量，精确差值未知时按可见表现登记。字体核对实际渲染字形和字体属性，卡片分别核对可见外框、描边对齐和内容区。详见 Skill 的「逐元素验收」和「字体与描边核验」。
- 首次交付前，由 Codex 按页面、状态和设备逐项检查，并从实际截图反查设计稿。通过项保留在内部覆盖记录，正式问题表只列实际发现的视觉差异。首轮零问题时再做一遍独立复核；未完成逐项检查或仍有未处理候选时，不得以空表作为已验收结论。详见 Skill 的「首轮验收覆盖」。
- 原因暂不明确的已确认差异，只描述截图中可见的差异，不猜测根因，问题状态标为「待修复」。最终回复用一句话概述检查范围、完成情况、问题数量和未验收范围，不另建验收结论文件。
- 本项目设计稿以 720px 宽为 @2x 基准。REM 等比缩放设备图到 720px；PX 使用用户确认或直验采集时已核实的 @2x 目标宽度和截图倍率。缺少这些信息时按 Skill 记录未验收范围。

## 安卓 REM 复核示例

复核 9 张截图后补录 6 项，给原有的双按钮布局问题补充了间距数据，合并重复项后共 11 项。将设备图转换到 sRGB 后，原先疑似偏色的主按钮填色与设计一致。同底色取样确认弹窗黑色遮罩约为 60%，设计为 70%。以面板顶边对位后，确认标题、说明和换算卡偏下，卡内两列向外偏。证书称呼通过对照相同字形确认偏小。

固定底栏、证书底图和捐出记录时间线在已覆盖截图里的可见叠放顺序与设计一致。键盘展开态缺少同状态设备截图，实际组件父子关系需要结合实现核对。

## 研发环境与正式交付

- 在 Codex 中打开仓库，读取 `.agents/skills/ui-design-review/SKILL.md` 和同目录的 `COPY-CLASSIFICATION.md`，按规则完成首轮验收。解压分享包时保留隐藏目录 `.agents`。单独运行 Python 命令可准备对比图、整理记录和导出表格。
- 截图处理和 Excel 导出使用 Python 3.9 或更新版本，以及 `requirements.txt` 中的 Pillow 和 openpyxl。macOS/Linux 用 `python3 -m venv .venv`，Windows 用 `py -3 -m venv .venv`。创建后执行 `.venv/bin/python -m pip install -r requirements.txt`，Windows 以 `.venv\Scripts\python.exe` 替换 `.venv/bin/python`。中文证据标注需要系统中文字体。
- 用 Figma 链接验收时，接收方账号需要文件访问权限，需读取评论、注释和测量。原环境的 `~/.codex/bin/figma-comments` 及凭据在仓库外，可用有权限的 Figma 界面或评论工具。间距问题的备注证据来自 Figma Dev Mode。直验研发链接还需要可以访问目标页面并采集截图的浏览器，以及该页面要求的内网或登录权限。已有设计图和设备截图时可直接用于本地对比。

首轮逐项核验及零问题时的二次复核均完成后，将已确认且已合并的问题保存到 `review.json` 的 `issues` 列表。每项填写 `id`、`device`、`description`、`priority` 和局部对位证据图片路径 `evidence`。`status` 省略时为「待修复」。间距问题使用 `"category": "间距"`，有 Dev Mode 备注截图时填 `spacing_evidence`。图片相对路径以 JSON 所在目录为基准。只有覆盖项全部闭合、候选逐项处理且复核仍无差异时，才填写 `"issues": []`。

```bash
.venv/bin/python scripts/ui_review.py export --review outputs/design-review/YYYY-MM-DD/批次名称/review.json
```

输出为 JSON 同目录的 `验收问题.xlsx`，其中只有「验收问题」一张表。可用 `--out` 指定新路径。交付前回读页签、六列表头、问题 ID 和证据。
导出会拦截缺少 `asset_review`、切图核对漏项、「待逐项验收」以及「部分验收」且 `issues` 为空的记录。现有记录在再次导出前也须补齐切图核对。完整复核后确认为零问题时，在最终回复中说明完成状态和零差异结论。

## 本地核查命令

```bash
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode rem --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode px --target-width 720 --already-2x --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py align --session outputs/design-review/YYYY-MM-DD/首页-设备 --alignment left --offset-y 0
.venv/bin/python scripts/ui_review.py report --session outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py batch-report --root outputs/design-review/YYYY-MM-DD/批次名称
```

PX 截图不是设备自身 @2x 时，以用户确认或直验采集时已核实的倍率替换 `--already-2x` 为 `--screenshot-scale <倍率>`。直验页面先自行采集并保存截图，再传给 `compare`；此命令自身不访问 URL。长设计稿可给 `compare` 增加 `--design-y <设计稿@2x纵坐标>`。`compare` 每次只处理一组已配对图片；像素差异和整屏叠图仅作定位线索，结论须按 Skill 逐元素复核。

`compare` 和 `report` 生成三表核查底稿 `report.xlsx`。`batch-report` 生成内部的 `问题验收汇总.xlsx`，页签为「验收记录」「问题详情」「截图清单」。即使像素候选为零，仍须逐项核验。

## 可选辅助脚本

`label_evidence_header.py` 给证据图添加上方标题条。`add_review_note.py` 给工作簿副本补图。正式验收表的备注仅放间距问题对应的 Figma 研发模式真实截图，其他备注留空。

```bash
.venv/bin/python scripts/label_evidence_header.py --input evidence/problem.png --output evidence/problem-labeled.png --label "问题说明"
.venv/bin/python scripts/add_review_note.py --workbook 验收问题.xlsx --sheet 验收问题 --image evidence/figma-dev-spacing.png --image-cell F2 --output 验收问题-补图.xlsx
```

运行测试：`.venv/bin/python -m unittest discover -s tests -v`。
