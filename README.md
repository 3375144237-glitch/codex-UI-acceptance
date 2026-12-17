# codex -UI验收

统一入口为 [codex-UI-acceptance](https://github.com/3375144237-glitch/codex-UI-acceptance)，默认分支 `main` 是完整版本，后续规则与工具在此持续迭代。仓库只保存可复用规则、代码和测试；设计稿、设备截图、对比证据、验收报告及 `work/` 临时文件仅保存在本机，不提交到 Git。

本项目用 Figma 设计稿与可访问的研发页面或设备截图做 UI 验收。完整流程与判定规则见 [`ui-design-review` Skill](.agents/skills/ui-design-review/SKILL.md)，文案分类见 [`COPY-CLASSIFICATION.md`](.agents/skills/ui-design-review/COPY-CLASSIFICATION.md)。创建新文件或验收目录前，先读 workspace 根目录的《问题与报错日志.md》。

## 输入与输出

- 能直接访问研发页面时，由 Codex 自行采集实际渲染截图并验收。页面访问或目标状态受阻时，补齐受影响范围的必要输入。详细规则见 Skill 的「研发页面直验」。
- 设计图可放 `screenshots/design/`，设备图可放 `screenshots/device/`，也可向命令传入其他本机路径；原图保持不变。
- 默认交付 `验收问题.xlsx`，内含「验收问题」一张表。输入副本、归一图、叠图、`review.json`、覆盖进度和待确认文案归档在本地 `outputs/design-review/<日期>/<页面-设备>/`。`work/` 存临时分析与草稿。
- Figma 中带 `Export` 导出设置或 `Slice` 切片范围的素材，按原设置或范围直接导出，不修改源稿或拆分图层。详见 Skill 的「设计稿中的图片素材」。
- 同状态、同尺度下已确认的视觉差异和字体差异全部写入验收文档。像素差和几何重合度用于定位和测量，精确差值未知时按可见表现登记。字体核对实际渲染字形和字体属性，卡片分别核对可见外框、描边对齐和内容区。详见 Skill 的「逐元素验收」和「字体与描边核验」。
- 首次交付前，由 Codex 按页面、状态和设备逐项检查，并从实际截图反查设计稿。核对覆盖清单、问题和证据，确认的差异全部进入第一份正式验收表。详见 Skill 的「首轮验收覆盖」。
- 本项目设计稿以 720px 宽为 @2x 基准。REM 等比缩放设备图到 720px；PX 使用用户确认或直验采集时已核实的 @2x 目标宽度和截图倍率。缺少这些信息时按 Skill 记录未验收范围。

## 安卓 REM 复核示例

复核 9 张截图后补录 6 项，给原有的双按钮布局问题补充了间距数据，合并重复项后共 11 项。将设备图转换到 sRGB 后，原先疑似偏色的主按钮填色与设计一致。同底色取样确认弹窗黑色遮罩约为 60%，设计为 70%。以面板顶边对位后，确认标题、说明和换算卡偏下，卡内两列向外偏。证书称呼通过对照相同字形确认偏小。

固定底栏、证书底图和捐出记录时间线在已覆盖截图里的可见叠放顺序与设计一致。键盘展开态缺少同状态设备截图，实际组件父子关系需要结合实现核对。

## 使用命令

安装依赖：`.venv/bin/python -m pip install -r requirements.txt`。

```bash
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode rem --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py compare --design screenshots/design/page.png --device screenshots/device/page.png --mode px --target-width 720 --already-2x --device-name "设备名" --page "首页/默认态" --out outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py align --session outputs/design-review/YYYY-MM-DD/首页-设备 --alignment left --offset-y 0
.venv/bin/python scripts/ui_review.py report --session outputs/design-review/YYYY-MM-DD/首页-设备
.venv/bin/python scripts/ui_review.py batch-report --root outputs/design-review/YYYY-MM-DD/批次名称
```

PX 截图不是设备自身 @2x 时，以用户确认或直验采集时已核实的倍率替换 `--already-2x` 为 `--screenshot-scale <倍率>`。直验页面先自行采集并保存截图，再传给 `compare`；此命令自身不访问 URL。长设计稿可给 `compare` 增加 `--design-y <设计稿@2x纵坐标>`。`compare` 每次只处理一组已配对图片；像素差异和整屏叠图仅作定位线索，结论须按 Skill 逐元素复核。

命令生成的 `report.xlsx` 和批次汇总供本地核查。像素候选为零时仍逐元素核验。正式交付工作簿按 Skill 的「首轮验收覆盖」和「证据与交付」整理。

## 可选辅助脚本

`label_evidence_header.py` 给证据图添加上方标题条；`add_review_note.py` 是工作簿副本的通用补图工具。正式验收表的备注仅嵌入间距问题对应的 Figma 研发模式真实截图，其他问题备注留空；文字、URL、节点 ID 和普通设计导出图不能替代。两脚本都需显式输出新文件，不覆盖来源；正式表格的创建与编辑仍使用当前电子表格 Skill。

```bash
.venv/bin/python scripts/label_evidence_header.py --input evidence/problem.png --output evidence/problem-labeled.png --label "问题说明"
.venv/bin/python scripts/add_review_note.py --workbook 验收问题.xlsx --sheet 验收问题 --image evidence/figma-dev-spacing.png --image-cell G6 --output 验收问题-补图.xlsx
```

运行测试：`.venv/bin/python -m unittest discover -s tests -v`。
