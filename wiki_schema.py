# wiki_schema.py — 个人画像 Wiki Schema 定义
# 遵循 Karpathy LLM Wiki 模式：raw/ 原始资料 → wiki/ 结构化知识库
import os
import config

# ===================== 目录配置 =====================
# 与 config.py 的 USER_DATA_DIR 保持一致
USER_DATA_DIR = config.USER_DATA_DIR

RAW_DIR = os.path.join(USER_DATA_DIR, "raw")
WIKI_DIR = os.path.join(USER_DATA_DIR, "wiki")
WIKI_SECTIONS = os.path.join(WIKI_DIR, "sections")  # 各画像维度的 Markdown 页面

# 需要 git 追踪的子目录
ALL_DIRS = [RAW_DIR, WIKI_DIR, WIKI_SECTIONS]


def ensure_dirs():
    """确保所有 wiki 目录存在"""
    for d in ALL_DIRS:
        os.makedirs(d, exist_ok=True)


# ===================== 页面类型定义 =====================
# 每种页面类型对应的 YAML frontmatter 字段和约束
PAGE_TYPE_SCHEMA = {
    "basic-info": {
        "description": "基本资料（姓名/电话/邮箱/职位等）",
        "yaml_fields": {
            "type": {"required": True, "default": "basic-info"},
            "title": {"required": True},
            "source_raw": {"required": False},
            "confidence": {"default": "high", "values": ["high", "medium", "low"]},
            "created": {"required": True},
            "updated": {"required": True},
        },
    },
    "profile-section": {
        "description": "画像维度（教育/工作/项目/技能等）",
        "yaml_fields": {
            "type": {"required": True, "default": "profile-section"},
            "title": {"required": True},
            "dimension": {"required": True},  # 例如: education, work, skill
            "source_raw": {"required": False},
            "confidence": {"default": "medium", "values": ["high", "medium", "low"]},
            "related": {"default": []},
            "created": {"required": True},
            "updated": {"required": True},
        },
    },
    "reflection": {
        "description": "自我反思 / 成长记录",
        "yaml_fields": {
            "type": {"required": True, "default": "reflection"},
            "title": {"required": True},
            "topic": {"required": True},
            "mood": {"required": False},
            "source_raw": {"required": False},
            "related": {"default": []},
            "created": {"required": True},
        },
    },
    "chat-summary": {
        "description": "聊天对话摘要",
        "yaml_fields": {
            "type": {"required": True, "default": "chat-summary"},
            "title": {"required": True},
            "session_id": {"required": False},
            "created": {"required": True},
        },
    },
}


# ===================== 默认 Schema 模板 =====================
# 写入 wiki/SCHEMA.md，作为 LLM Agent 的指导文件
SCHEMA_TEMPLATE = """# 个人画像 Wiki Schema

## 目录结构

- `raw/` — 不可变的原始资料。上传的简历、证书、测评报告等。LLM 只读不写。
- `wiki/` — LLM 生成并维护的 Markdown 知识库。
  - `wiki/index.md` — 主目录。每次操作后更新。
  - `wiki/log.md` — 仅追加的操作日志。
  - `wiki/sections/` — 各画像维度的独立页面。
- `outputs/` — lint 报告、导出文件等。

## 页面类型与约定

每个 wiki 页面**必须**包含 YAML 前置元数据：

```yaml
---
type: basic-info | profile-section | reflection | chat-summary
title: 页面标题
dimension: 维度名称（仅 profile-section）
source_raw: raw/文件名（如适用）
confidence: high | medium | low
related:
  - "[[相关页面标题]]"
created: YYYY-MM-DD
updated: YYYY-MM-DD
---
```

## 命名规范

- 文件名：使用 kebab-case（如 `work-experience.md`）
- 交叉引用：使用 `[[Wikilink]]` 进行内部链接
- 原始引用：每个声明尽量追溯回 `raw/` 中的原始文件

## lint 检查项

1. 矛盾声明：跨页面之间的冲突主张
2. 孤立页面：没有入链的页面
3. 陈旧声明：被新资料取代的主张
4. 缺失概念：被引用但没有独立页面的主题
"""


def get_page_types():
    """返回所有可用的页面类型列表"""
    return list(PAGE_TYPE_SCHEMA.keys())


def validate_frontmatter(page_type, yaml_data):
    """验证 YAML frontmatter 是否满足 Schema 要求"""
    schema = PAGE_TYPE_SCHEMA.get(page_type)
    if not schema:
        return False, f"未知页面类型: {page_type}"

    errors = []
    for field_name, rules in schema["yaml_fields"].items():
        if rules.get("required", False) and field_name not in yaml_data:
            # 如果有默认值，可以接受
            if "default" not in rules:
                errors.append(f"缺少必填字段: {field_name}")

        if "values" in rules:
            val = yaml_data.get(field_name)
            if val is not None and val not in rules["values"]:
                errors.append(f"字段 {field_name} 值 '{val}' 不在允许范围内: {rules['values']}")

    return (len(errors) == 0, "; ".join(errors) if errors else "OK")
