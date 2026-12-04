# 标签体系调优

## 标签怎么工作

每个标签对应一组英文提示词。同一标签的多条提示各算一次相似度，**取最高分**；然后所有标签之间做 softmax 得到概率。

```python
"瀑布": ["a photo of a waterfall", "water falling down a cliff"]
```

一条标签写 2-4 条提示是合理的。太少容易受表述影响，太多收益递减还会拖慢速度。

提示词还会套三个模板：

```python
PROMPT_TPL = ["a photo of {}.", "a close-up photo of {}.", "{}"]
```

所以一条 `a photo of a waterfall` 实际会展开成 `a photo of a photo of a waterfall.` 等三种变体，同样取最高分。这是 CLIP 社区的标准做法，能提升鲁棒性。

## 「人像」前缀的特殊作用

**任何以「人像」开头的标签，都会在 step2b 里被排除。**

原因见 SKILL.md：人像标签会吃掉 95%+ 的概率，导致背景判断失真。所以：

- 新增人像类必须带 `人像_` 前缀，否则它会被当成场景标签，污染背景判断
- 反过来，如果你希望某个标签参与背景判断，就不要用这个前缀

当前的人像类：

```
人像_自拍特写    人像_全身    人像_多人合影    人像_背影剪影
```

## 常见调优场景

### 场景 1：某类照片总被分错

先确认这类照片在标签体系里有对应项。如果没有，加一个：

```python
"婚礼": ["a wedding ceremony", "a bride and groom",
        "a wedding photo with flowers and decoration"],
```

注意用词要具体。`a wedding` 太宽泛，`a bride and groom standing under a flower arch` 更准。

### 场景 2：两个近义标签互相抢

典型例子：`观光车` 和 `交通工具`。

最初只写了「交通工具」，结果观光车里的合影全被判成交通工具（因为画面里确实有车）。加上专门的「观光车」标签后，分数立刻分开。

处理办法：给更具体的类别加标签，同时把宽泛类别的提示词**收窄**到它的独有特征：

```python
"交通工具": ["a car or bus as the main subject of the photo",
          "the exterior of a vehicle on the road",
          "a parked car or bus, no people"],
```

`as the main subject` 和 `no people` 这类限定词很关键，能把「背景里有车的人像」排除掉。

### 场景 3：中文标签效果差

`laion2b` 系列是在英文语料上训练的，中文提示的理解很弱。**提示词一律用英文**，只有内部标签名（key）可以用中文，因为那只是给报告显示用的。

### 场景 4：想区分很细的子类

CLIP 对细粒度子类的分辨能力有限。比如「自拍」和「全身照」经常互相干扰（都是人，构图接近）。

如果确实需要细分，两个方向：
1. 提示词里加入区分性描述（`close-up of a face` vs `full body from head to toe`）
2. 接受它的模糊性，靠 top3 让用户自己判断

不建议为了拉开分数而堆砌提示词，收益很小。

## 自定义标签的正确做法

不要直接改 `config.py`（升级 skill 时会丢）。在**输出目录**放一个 `labels.json`：

```
<out>/labels.json
```

格式和 `DEFAULT_LABELS` 完全一致：

```json
{
  "人像_自拍特写": ["a selfie of a person", "a close-up portrait of a person's face"],
  "瀑布": ["a photo of a waterfall"],
  "我的自定义类别": ["a photo of something specific"]
}
```

脚本启动时会打印 `[config] 使用自定义标签 N 类`，确认它生效了。

改完只需重跑：

```bash
python scripts/step2_clip.py   --src <src> --out <out>
python scripts/step2b_scene.py --src <src> --out <out>
python scripts/step4_build.py  --src <src> --out <out>
```

不需要重跑 step1（缩略图）和 step3（人脸），那两步跟标签无关。

## 验证改动是否有效

改完标签后，别只看总体分布，要抽查具体样本：

```python
import csv, collections
rows = list(csv.DictReader(open("分类清单.csv", encoding="utf-8-sig")))

# 看某个场景下都有什么，判断有没有混入不该有的
for r in rows:
    if r["主场景"] == "瀑布":
        print(r["新文件名"], r["场景置信度"], r["标签Top3"][:50])
```

如果「瀑布」类别里混进了大量室内照，说明提示词不够专指，或者该类别分数被其他标签挤压。

## 当前默认标签一览

| 分组 | 标签 | 说明 |
|---|---|---|
| 人像 | 人像_自拍特写 / 人像_全身 / 人像_多人合影 / 人像_背影剪影 | 被 step2b 排除 |
| 动物 | 猫 / 狗 / 动物_其他 | 猫狗单列，其他动物合并 |
| 自然 | 草原草地 / 山景峡谷 / 溪流 / 瀑布 / 湖泊 / 海边沙滩 / 森林树木 / 花海 / 雪景 / 日落日出 / 天空云彩 | 近义类别容易混 |
| 城市 | 城市街景 / 建筑 / 桥梁 / 观光车 / 夜景灯光 / 室内 | |
| 其他 | 美食 / 交通工具 / 文字标牌 / 文件截图 | 标牌和文档用于筛掉非风景照 |

合计 29 类。默认值针对「旅行照片」优化，其他场景（如商品图、证件照、宠物日常）需要重新设计标签。
