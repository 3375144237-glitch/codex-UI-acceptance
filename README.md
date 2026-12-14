# codex -UI验收

统一入口为 [codex-UI-acceptance](https://github.com/3375144237-glitch/codex-UI-acceptance)，默认分支 `main` 是完整版本，后续规则与工具在此持续迭代。仓库只保存可复用规则、代码和测试；设计稿、设备截图、对比证据、验收报告及 `work/` 临时文件仅保存在本机，不提交到 Git。

本项目用 Figma 设计稿与可访问的研发页面或设备截图做 UI 验收。完整流程与判定规则见 [`ui-design-review` Skill](.agents/skills/ui-design-review/SKILL.md)，文案分类见 [`COPY-CLASSIFICATION.md`](.agents/skills/ui-design-review/COPY-CLASSIFICATION.md)。创建新文件或验收目录前，先读 workspace 根目录的《问题与报错日志.md》。

## 输入与输出

- 能直接访问研发页面时，由 Codex 自行采集实际渲染截图并验收，无需用户另传设备截图，也不在 Figma 新建或写入对比页；直接输出含问题证据的验收文档。没有指定在线表格时默认交付一份可编辑 `.xlsx`，只含「验收问题」工作表。页面访问或目标状态受阻时仅补齐受影响范围的必要输入，详细规则见 Skill 的“研发页面直验”。
- 设计图可放 `screenshots/design/`，设备图可放 `screenshots/device/`，也可向命令传入其他本机路径；原图保持不变。
- 每轮输出放 `outputs/design-review/<日期>/<页面-设备>/`，包含输入副本、归一图、叠图、`review.json` 和报告。`work/` 存临时分析与草稿。
- 本项目设计稿以 720px 宽为 @2x 基准。REM 等比缩放设备图到 720px；PX 使用用户确认或直验采集时已核实的 @2x 目标宽度和截图倍率。缺少这些信息时按 Skill 记录未验收范围。

## 使用命令

安装依赖：`.venv/bin/python -m pip install -r requirements.txt`。

```bash
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode rem --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode px --target-width 720 --already-2x --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py align --session outputs/design-review/YYYY-MM-DD/首页-设备 --alignment left --offset-y 0
.venv/bin/python scripts/ui_review.py report --session outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py batch-report --root outputs/design-review/YYYY-MM-DD/批次名称
```

PX 截图不是设备自身 @2x 时，以用户确认或直验采集时已核实的倍率替换 `--already-2x` 为 `--screenshot-scale <倍率>`。直验页面先自行采集并保存截图，再传给 `compare`；此命令自身不访问 URL。长设计稿可给 `compare` 增加 `--design-y <设计稿@2x纵坐标>`。`compare` 每次只处理一组已配对图片；工具先按图片的 ICC 配置转换到 sRGB。像素差异候选保留在 `review.json`。逐元素复核后，为确认的问题更新描述与证据、移除该条的候选 `kind` 标记，再运行 `report` 或 `batch-report`。同一问题在多张截图、状态或设备中重现时，复用同一个 `shared_issue_id`。

## 可选辅助脚本

`label_evidence_header.py` 给证据图添加上方标题条；`add_review_note.py` 是工作簿副本的通用补图工具。正式验收表的备注仅嵌入间距问题对应的 Figma 研发模式真实截图，其他问题备注留空；文字、URL、节点 ID 和普通设计导出图不能替代。两脚本都需显式输出新文件，不覆盖来源；正式表格的创建与编辑仍使用当前电子表格 Skill。

```bash
.venv/bin/python scripts/label_evidence_header.py --input evidence/problem.png --output evidence/problem-labeled.png --label "问题说明"
.venv/bin/python scripts/add_review_note.py --workbook report.xlsx --sheet 验收问题 --image evidence/figma-dev-spacing.png --image-cell F6 --output report-with-note.xlsx
```

运行测试：`.venv/bin/python -m unittest discover -s tests -v`。
