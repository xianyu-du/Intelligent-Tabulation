# sync_to_sqlite.py — Wiki → SQLite 同步器
# 将 wiki/ 下的结构化 Markdown 数据同步到 SQLite 的 dynamic_profile 表
# 这样你的 Qt UI 代码（app.py）一行都不用改，db.get_full_profile() 依然能拿到数据
import os
import json
import config
import db
import wiki_schema
import wiki_engine


def sync():
    """
    读取 wiki/sections/ 下所有 Markdown 文件，
    解析 YAML frontmatter 和正文，
    合并为与原来一致的 profile dict，写入 SQLite。

    这保证了现有代码（app.py 的 load_profile / refresh_profile_tree / build_chat_system_prompt）
    完全无需修改也能正常工作。
    """
    pages = wiki_engine.get_all_wiki_pages()
    if not pages:
        # wiki 为空，说明没有数据需要同步
        return

    # 构建 profile dict（与原来 db.save_full_profile 接受的格式一致）
    profile = {}

    for fname, info in pages.items():
        fm = info["frontmatter"]
        page_type = fm.get("type", "")
        title = fm.get("title", "")

        if page_type == "basic-info":
            # 基本资料：解析表格内容还原为 dict
            body = info["body"]
            basic_info = _parse_table_body(body)
            if basic_info:
                profile["基本资料"] = basic_info
                # 同时也保留顶层字段
                for k, v in basic_info.items():
                    profile[k] = v

        elif page_type == "profile-section":
            # 画像维度：如教育经历、工作经历等
            dimension = fm.get("dimension", title)
            body = info["body"]
            parsed = _parse_section_body(body, dimension)
            if parsed is not None:
                profile[dimension] = parsed

    # 写入 SQLite（保留 chat 等已有数据）
    existing = db.get_full_profile() or {}
    # 只覆盖 wiki 管理的 key，不覆盖 chat 相关数据
    for k, v in profile.items():
        existing[k] = v
    db.save_full_profile(existing)


def _parse_table_body(body):
    """解析 Markdown 表格还原为 dict"""
    result = {}
    lines = body.strip().split("\n")
    in_table = False
    for line in lines:
        line = line.strip()
        if line.startswith("|") and "---" not in line:
            # 解析表格行: | 字段 | 值 |
            cells = [c.strip() for c in line.split("|") if c.strip()]
            if len(cells) >= 2:
                result[cells[0]] = cells[1]
    return result


def _parse_section_body(body, dimension):
    """解析 profile-section 类型的 wiki 页面
        
    教育/工作经历等结构化内容，尝试还原为 list[dict] 或 dict
    """
    # 跳过 frontmatter（已在 get_all_wiki_pages 中剥离）
    lines = body.strip().split("\n")
    
    # 检测是否有表格
    table_data = []
    in_table = False
    headers = []
    
    # 检测是否有列表（条目式）
    items = []
    current_item = {}
    in_item = False
    item_key = ""

    for line in lines:
        line = line.strip()
        
        if not line:
            continue
        
        # 表格行
        if line.startswith("|") and "---" not in line:
            cells = [c.strip() for c in line.split("|") if c.strip()]
            if cells:
                if not in_table:
                    # 表头
                    headers = cells
                    in_table = True
                else:
                    # 数据行
                    row = {}
                    for i, cell in enumerate(cells):
                        if i < len(headers):
                            row[headers[i]] = cell
                    if row:
                        table_data.append(row)
            continue
        else:
            in_table = False

        # ## 条目 N 标题
        if line.startswith("##"):
            if current_item:
                items.append(current_item)
                current_item = {}
            in_item = True
            continue

        # - **key**: value 格式
        if line.startswith("- **") and "**: " in line:
            _, rest = line.split("**", 1)
            if rest.startswith(": "):
                k, v = rest[2:].split(":", 1) if ": " in rest[2:] else (rest[2:], "")
                current_item[k.strip()] = v.strip()
            continue

        # - value 简单列表
        if line.startswith("- ") and not line.startswith("- **"):
            items.append(line[2:])

    # 收集最后一个 item
    if current_item:
        items.append(current_item)

    # 决定返回格式
    if table_data:
        return table_data
    elif items:
        # 判断是 list[str] 还是 list[dict]
        if items and isinstance(items[0], dict):
            return [item for item in items if isinstance(item, dict)]
        else:
            return [item for item in items if isinstance(item, str)]
    
    # 兜底：返回纯文本
    return body[:500]


def sync_and_get_profile():
    """同步 wiki 到 SQLite，然后返回完整 profile dict"""
    sync()
    return db.get_full_profile()
