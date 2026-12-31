# UI 验收仓库协作规则

每次使用本仓库进行 Figma 设计还原、UI 修复或验收，先读取 [ui-design-review](.agents/skills/ui-design-review/SKILL.md) 和[切图核对说明](docs/切图核对.md)。按节点类型 `SLICE` 和非空 `exportSettings` 分别清点切片与导出设置，包含折叠子层及画板外覆盖画板的 Slice。复用旧记录前必须对照本轮设计。

网页验收统一从 `scripts/ui_review.py compare-web` 开始。整页有 Figma 链接时由入口读 REST，同版复验可复用快照。局部组件、变量和变体直接用 MCP，所需字段缺失时再补查。评论单独读取，注释或测量缺失时补查 Figma 界面。以实际取证和覆盖决定验收结果。

用户明确指定实机截图时，按[设备截图验收](docs/设备截图验收.md)逐组使用 `scripts/device_review.py`。有研发链接时仍保留用户指定的实机核查范围。

有任一标记就按照原设置或区域整块导出，优先用 PNG。标记内所有图层和字体保留在同一张图片中，直接使用原文件。保持源稿原样，禁止拆分、重画、拼接或用页面文字替换图内字形。图层名称和视觉相似度不能替代此检查。

交付实现或修复前运行 `scripts/ui_review.py check-assets --review …`。正式验收表统一由 `scripts/ui_review.py export --review …` 校验并生成。缺少证据须记录为未验收，发现拆分须登记问题。校验失败先补核，禁止用内部候选表、手工空表或自填零标记跳过校验。

提交仅限可复用规则、代码和合成测试。设计稿、验收产物和业务项目资料留在本地。
