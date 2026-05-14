# wiki_reader.py — 从 wiki Markdown 文件读取个人画像数据
# 返回格式与 db.get_full_profile() 完全相同，确保现有 UI 代码不改
import os
import json
import wiki_schema


def read_profile_from_wiki():
    """
    读取 wiki/sections/ 下所有 Markdown 文件，
    解析为与 db.get_full_profile() 完全相同的 dict 格式：
    
    {
        "基本资料": {"姓名": "张三", "电话": "138..."},
        "教育经历": [{"学校": "北大", ...}, ...],
        "工作经历": [...],
        "技能": ["Python", ...],
        ...
    }
    
    如果 wiki 目录为空或不存在，返回空 dict。
    """
    sections_dir = wiki_schema.WIKI_SECTIONS
    if not os.path.exists(sections_dir):
        return {}

    profile = {}

    for fname in sorted(os.listdir(sections_dir)):
        if not fname.endswith(".md"):
            continue

        filepath = os.path.join(sections_dir, fname)
        frontmatter, body = _split_frontmatter(filepath)
        if not frontmatter:
            continue

        page_type = frontmatter.get("type", "")
        title = frontmatter.get("title", "")

        if page_type == "basic-info":
            # 基本资料：解析表格 → dict
            basic = _parse_table_to_dict(body)
            if basic:
                profile["基本资料"] = basic
                # 顶层字段也加上（兼容旧代码）
                for k, v in basic.items():
                    profile[k] = v

        elif page_type == "profile-section":
            dimension = frontmatter.get("dimension", title)
            parsed = _parse_section_body(body, dimension)
            if parsed is not None:
                profile[dimension] = parsed

    return profile


def _split_frontmatter(filepath):
    """从 Markdown 文件拆分 frontmatter 和 body"""
    with open(filepath, "r", encoding="utf-8") as f:
        content = f.read()

    if not content.startswith("---"):
        return {}, content

    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content

    # 解析 YAML frontmatter（简易版）
    frontmatter = {}
    for line in parts[1].strip().split("\n"):
        line = line.strip()
        if ":" in line:
            key, _, value = line.partition(":")
            k = key.strip()
            v = value.strip().strip('"').strip("'")
            # 处理列表格式
            if v.startswith("["):
                try:
                    v = json.loads(v.replace("'", '"') if "'" in v else v)
                except Exception:
                    v = [x.strip().strip('"').strip("'") for x in v.strip("[]").split(",") if x.strip()]
            frontmatter[k] = v

    return frontmatter, parts[2].strip()


def _parse_table_to_dict(body):
    """解析 Markdown 表格还原为 dict
    
    输入:
    | 字段 | 值 |
    |------|-----|
    | 姓名 | 张三 |
    
    输出: {"姓名": "张三"}
    """
    result = {}
    lines = body.strip().split("\n")
    in_table = False
    for line in lines:
        line = line.strip()
        if line.startswith("|") and "---" not in line:
            cells = [c.strip() for c in line.split("|") if c.strip()]
            if len(cells) >= 2:
                result[cells[0]] = cells[1]
            in_table = True
        elif in_table and not line.startswith("|"):
            in_table = False
    return result


def _parse_section_body(body, dimension):
    """解析 profile-section 类型的 wiki 页面正文
    
    支持三种格式：
    1. 表格 → list[dict]
    2. ## 条目 N + 键值对 → list[dict]
    3. 纯列表 → list[str]
    """
    lines = body.strip().split("\n")
    
    # 格式1：检测 Markdown 表格
    table_data = _try_parse_table(lines)
    if table_data:
        return table_data

    # 格式2：检测 ## 条目标题格式（如教育经历的条目式结构）
    items = _try_parse_sections(lines)
    if items:
        return items

    # 格式3：纯列表 - 行首有 "- "
    list_items = _try_parse_list(lines)
    if list_items:
        return list_items

    # 兜底：返回纯文本前 500 字
    return body[:500]


def _try_parse_table(lines):
    """尝试从行中解析 Markdown 表格 → list[dict]"""
    headers = []
    table_data = []
    in_table = False

    for line in lines:
        line = line.strip()
        if not line:
            in_table = False
            continue
        if line.startswith("|") and "---" not in line:
            cells = [c.strip() for c in line.split("|") if c.strip()]
            if not cells:
                continue
            if not in_table:
                headers = cells
                in_table = True
            else:
                row = {}
                for i, cell in enumerate(cells):
                    if i < len(headers):
                        row[headers[i]] = cell
                if row:
                    table_data.append(row)
        else:
            in_table = False

    # 表格至少要有 2 行数据才认为是有效表格
    return table_data if len(table_data) >= 1 else None


def _try_parse_sections(lines):
    """尝试解析 ## 条目 N + 键值对格式 → list[dict]"""
    items = []
    current_item = {}

    for line in lines:
        line = line.strip()
        if not line:
            continue

        # ## 条目 N 标题
        if line.startswith("##"):
            if current_item:
                items.append(current_item)
                current_item = {}
            continue

        # - **key**: value
        if line.startswith("- **") and "**: " in line:
            rest = line.split("**", 1)[1]
            if ": " in rest:
                k, v = rest.split(": ", 1)
                current_item[k.strip()] = v.strip()
            continue

    if current_item:
        items.append(current_item)

    return items if len(items) >= 1 else None


def _try_parse_list(lines):
    """尝试解析纯列表格式 → list[str]"""
    items = []
    for line in lines:
        line = line.strip()
        if line.startswith("- ") and not line.startswith("- **"):
            items.append(line[2:])
    return items if len(items) >= 1 else None


def get_wiki_status():
    """返回 wiki 知识库的状态信息"""
    sections_dir = wiki_schema.WIKI_SECTIONS
    if not os.path.exists(sections_dir):
        return {"exists": False, "page_count": 0, "pages": []}

    pages = []
    for fname in sorted(os.listdir(sections_dir)):
        if not fname.endswith(".md"):
            continue
        path = os.path.join(sections_dir, fname)
        frontmatter, _ = _split_frontmatter(path)
        pages.append({
            "filename": fname,
            "title": frontmatter.get("title", fname),
            "type": frontmatter.get("type", "unknown"),
            "confidence": frontmatter.get("confidence", "unknown"),
            "dimension": frontmatter.get("dimension", ""),
            "updated": frontmatter.get("updated", ""),
        })

    return {
        "exists": True,
        "page_count": len(pages),
        "pages": pages,
    }
