# 规范模型与审计语义

## 顶层结构

运行时 `case.json` 是包含 `case_id`、`output_contract`、`schematic` 和可选 `edits` 的对象。`output_contract` 不解析成另一套字段，也不在结果中删改；其原始 JSON 值完整复制到 `result.json.output_contract`。`schematic_path` 可指向输入根目录内的独立模型文件。直接调用 `schematic.py build` 时也可只传 `schematic` 对象。

```json
{
  "case_id": "case-001",
  "output_contract": {"formats": ["svg", "png", "pdf"]},
  "schematic": {
    "schema_version": 1,
    "title": "图题",
    "orientation": "LR",
    "sources": [],
    "entities": [],
    "relationships": [],
    "legend": []
  },
  "edits": []
}
```

## 来源

`sources` 至少一项，每项字段如下：

| 字段 | 必填 | 含义 |
|---|---|---|
| `id` | 是 | 稳定来源 ID，匹配字母开头的 `[A-Za-z0-9_.-]+` |
| `type` | 是 | `text`、`table`、`sketch` 或材料实际类型 |
| `path` | 是 | 相对 `/input` 的材料路径；运行时要求文件存在且不能越出输入根目录 |
| `description` | 否 | 材料说明，不代替定位信息 |

实体和关系的 `source_refs` 均不能为空。引用格式为 `来源ID#定位符`，例如 `src_results#page-4-paragraph-2`、`src_table#sheet1-row-8`、`src_sketch#upper-left-arrow`。`#` 后内容原样保留；脚本只核验来源 ID 和文件存在性，定位是否支持该语义由模型作者复核。

## 实体

| 字段 | 必填 | 含义 |
|---|---|---|
| `id` | 是 | 跨原稿、表格、SVG 和修改报告保持不变的实体 ID |
| `kind` | 否 | `entity`（默认）、`group` 或 `panel` |
| `label` | 是 | 图中标签，保持原始术语；不做无依据扩写 |
| `panel_label` | panel 必填 | 子图编号，如 `a`、`B`；不由列表顺序重排 |
| `relative_ratio` | 否 | 有限正数；相同 `unit` 字符串内以比例条线性编码 |
| `unit` | 否 | 原单位字符串；不会隐式换算或把不同单位放在同一比例尺度 |
| `source_refs` | 是 | 来源定位数组 |
| `note` | 否 | 限定、冲突或人工确认事项，写入实体表 |

`group` 和 `panel` 只作为包含边界；`panel` 必须位于顶层。非包含关系目前只能连接 `entity`，不支持以整个分组为端点或自环。遇到这些材料应保留关系并人工调整模型，不得擅自改成其他关系。

## 关系

| 字段 | 必填 | 含义 |
|---|---|---|
| `id` | 是 | 稳定关系 ID |
| `type` | 是 | `contains`、`parallel`、`sequence`、`upstream_downstream`、`causal` |
| `source` / `target` | 是 | 语义起点和终点 ID；`contains` 为容器到成员 |
| `direction` | 否 | `forward`、`reverse`、`both`、`none`；默认包含/并列无箭头，其余为 forward |
| `label` | 否 | 边标签 |
| `relative_ratio` / `unit` | 否 | 原样写入关系表和差异审计；不以不可比较的线宽替代数值 |
| `source_refs` | 是 | 支持该关系及方向的来源定位数组 |
| `note` | 否 | 冲突、不确定性或限制 |

`reverse` 表示图形箭头由语义 `target` 指向 `source`，但 `source` 和 `target` 字段不交换；`both` 保留双箭头，`none` 不绘制箭头。包含关系形成单一父级的无环层级，不能给同一对象指定多个容器。无方向并列边不参与层级排序。

## 图例与布局

`legend` 每项含稳定 `id`、唯一 `relation_type` 和 `label`。未列出的已用非包含关系会生成 `legend_<type>`。边和图例通过 `data-legend-id` 使用同一映射，不以颜色作为唯一语义载体：并列边同时使用虚线，其余边使用不同颜色和标签。

`orientation=LR` 时主方向从左到右，`TB` 时从上到下。标签尺寸采用东亚宽字符与西文字符的确定性近似，并非平台字体测量；导出后仍须观察 PNG。实体比例条在相同单位范围内以该范围最大值为满刻度，SVG 的 `data-ratio-scale` 记录满刻度值。节点尺寸由可读性决定，不宣称节点面积表示比例。

## 修改与回退

- `set_label`：修改一个 `entity` 或 `relationship` 的标签。
- `set_relationship`：按关系 ID 修改白名单字段，不重建整个模型。
- 原模型保存为 `original/schematic.json`，原几何保存为 `original/layout.json`。
- 包含层级不变时，未改实体位置和尺寸从原几何复制；被改实体标签在原宽内换行，只有高度不足才扩展该实体及祖先边界。
- 包含层级改变时需要重新布局，`layout.json.geometry_policy` 会标为 `automatic_layered`；此时必须人工复核全局几何。
- `changes.json.edge_set` 比较修改前后全部关系字段，并报告新增、删除、修改和端点反转。`unchanged_object_audit` 报告非目标实体的内容或几何变化。

## 检查解释

`validation.json` 将节点脱框、实体或分组标签溢出、节点重叠、边标签重叠或压住节点、分组逃逸、箭头标记不符、边穿第三节点和 SVG 结构错误记为错误；边交叉与 600 px 缩略图等效字号不足记为警告。错误使最终状态为 `failed`，警告为 `completed_with_warnings`。这些确定性检查不证明抽取和关系语义正确。
