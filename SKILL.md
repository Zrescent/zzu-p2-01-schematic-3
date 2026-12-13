---
name: editable-relationship-schematic
description: 将带出处的中文或英文文字、草图、表格整理为实体表和关系表，生成可局部修改的分层科研关系示意图，并交付可编辑 SVG、真实 PNG、PDF 与审计记录。适用于包含、并列、时序、上下游、因果关系，嵌套分组、分支、子图编号、共用图例、方向/比例/单位保留，以及指定关系或标签修改后的边集合与几何复核。普通统计图、纯位图润色、无关系语义的幻灯片排版不触发。
---

# 可编辑科研关系示意图

## 输入发现与边界

安装后，以本 Skill 所在目录为唯一资源根目录，不依赖开发机路径。运行入口：

```bash
python /skills/weekly-skill/scripts/run.py \
  --case /input/case.json --task /input/task.md \
  --input-root /input --work /app/work --output /app/output
```

逐个读取 `/input/case.json`、`task.md` 和实际材料；若存在 `environment/resources.yaml`，先据此核对可用工具和资源，不假定开发机配置。保留 `case_id` 与原始 `output_contract` 全字段。先列材料、来源定位、编辑范围、禁止改动项和目标格式；不得按题名或领域标签补造实体、关系、数值或单位。文字须定位到页/段/句，表格须定位到工作表、行列，草图须定位到区域或对象。冲突证据与不确定解释都写入规范模型，不能静默消解。

规范模型格式见 `references/schema.md`，最小完整输入见 `examples/minimal.case.json`。若材料尚未变成规范模型，在 `/app/work/schematic.json` 编写后加 `--spec /app/work/schematic.json`。`case.json` 也可直接含 `schematic` 对象或相对输入目录的 `schematic_path`。没有可核验模型时，`run.py` 输出材料清单、明确缺口和非零退出，不绘制猜测图。

## 执行顺序

1. 将原稿和实际引用材料复制到输出目录的 `original/`，记录路径、来源定位与 SHA-256；原始文件只读使用。
2. 校验稳定 ID、来源引用、包含层级、关系端点、方向、相对比例和单位。关系类型仅含 `contains`、`parallel`、`sequence`、`upstream_downstream`、`causal`。`contains` 形成嵌套边界，其余关系进入边层。
3. 先构建未修改模型与首版，尽早保存 `result.json`。布局按标签实际字符宽度估算、节点尺寸、分组内边距和层级间隔分配空间；实体相对比例用同单位范围内的比例条表示，原数值与单位同时保留，不隐式换算。
4. 生成 `entities.csv`、`relationships.csv`、`sources.csv`，再以独立 `<g>` 图层生成 `schematic.svg`。实体、关系、分组、子图编号和图例共享稳定 ID；文本保持为 SVG 文本，不把整图栅格化。
5. 有 `edits` 时仅执行白名单内的 `set_label` 或 `set_relationship`。以首版几何为基线，复用所有未改实体的位置和尺寸；被改标签可按原宽换行，必要时仅扩展该实体及其祖先边界。保存修改前后模型、`changes.json` 和边集合差异，未请求的重排、重编号或全局美化均禁止。
6. 调用 CairoSVG 导出真实 `schematic.png` 和 `schematic.pdf`。复核 XML、唯一 ID、图层、PNG 签名与 IHDR 尺寸、PDF 文件头/结束标记和文件哈希。
7. 检查反向箭头、非预期边反转、边交叉、边穿节点、标签/节点脱框、分组越界、重叠和小尺寸字号。失败时先修复确定性布局或输入问题，再重跑；不能确认的语义问题列入人工确认，不伪称通过。
8. `result.json` 保留原始契约，记录主结果、实际文件、来源、状态、局限、版本、修改和检查。状态使用 `completed`、`completed_with_warnings`、`needs_input` 或 `failed`；缺材料、无法判定、执行失败不得混写为成功。

## 局部修改

在 `case.json` 的 `edits` 数组中按对象 ID 指定修改：

```json
{"op": "set_label", "target_kind": "entity", "id": "n_assay", "value": "活性测定"}
{"op": "set_relationship", "id": "r_assay_readout", "set": {"label": "产生", "direction": "forward"}}
```

`set_relationship` 仅允许修改 `source`、`target`、`type`、`direction`、`label`、`relative_ratio`、`unit`、`source_refs`。删除或新增关系须由模型作者在新版规范模型中明确进行，并在 `changes.json` 审计；脚本不根据自然语言猜测删增。

## 输出与复核

正常交付包括分层 SVG、PNG、PDF、三张来源表、前后规范模型、布局快照、验证与导出报告、变更报告和 `result.json`。打开 SVG 检查图层和文本可编辑性，观察 PNG 的箭头、分支、嵌套边界和标签，重开 PDF 检查单页矢量内容。缩略检查采用 600 px 宽等比缩放，最小等效字号低于 7 px 时给出警告。几何检查是启发式验证，不能替代关系语义和出处的人工复核。

## 依赖与最小调用

Python 3.10+；生成 SVG 和表格只用标准库。PNG/PDF 导出需 `CairoSVG==2.9.1` 及其 Cairo 运行库，安装说明和许可证见 `requirements.txt`。中文渲染还需已安装的 CJK 字体；Windows 默认 `Microsoft YaHei`，其他系统默认 `Noto Sans CJK SC`，可用环境变量 `SCHEMATIC_FONT_FAMILY` 覆盖。字体不存在或回退为方框时须更换字体并重导出，不能仅凭文件签名判定可读。可直接构建规范模型：

```bash
python scripts/schematic.py build --spec examples/minimal.case.json --output /app/output
```

开发自测、异常路径和模拟安装调用位于包外 `checks/`，不属于运行时依赖。
