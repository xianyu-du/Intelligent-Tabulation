# wiki_engine.py — LLM Wiki 引擎
# 实现 Karpathy 范式的个人画像知识库：
# 原始文件摄入 → LLM 编译 → 结构化 Markdown wiki
import os
import json
import shutil
from datetime import datetime
import ai_core
import utils
import wiki_schema

# 复用 config 中的目录定义
RAW_DIR = wiki_schema.RAW_DIR
WIKI_DIR = wiki_schema.WIKI_DIR
WIKI_SECTIONS = wiki_schema.WIKI_SECTIONS


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _append_log(message):
    """向 wiki/log.md 追加一行日志"""
    log_path = os.path.join(WIKI_DIR, "log.md")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"- [{_now()}] {message}\n")


def _update_index(page_title, page_path, page_type, dimension=None):
    """在 wiki/index.md 中注册或更新一个页面条目"""
    index_path = os.path.join(WIKI_DIR, "index.md")
    entry_line = f"- [[{page_title}]] | type: {page_type}"
    if dimension:
        entry_line += f" | dimension: {dimension}"

    # 如果 index.md 不存在，初始化
    if not os.path.exists(index_path):
        with open(index_path, "w", encoding="utf-8") as f:
            f.write(f"# 个人画像 Wiki\n\n_最后更新: {_now()}_\n\n## 页面目录\n\n{entry_line}\n")
        return

    # 已有的 index.md，检查是否已注册
    with open(index_path, "r", encoding="utf-8") as f:
        content = f.read()

    if f"[[{page_title}]]" in content:
        # 已存在，不做重复添加（实际生产环境可做更智能的更新）
        return

    # 追加到目录末尾
    with open(index_path, "a", encoding="utf-8") as f:
        f.write(f"{entry_line}\n")


def _ensure_wiki_dir():
    """确保 wiki 目录结构存在"""
    wiki_schema.ensure_dirs()


# ===================== 页面生成 =====================

def _make_frontmatter(page_type, title, **kwargs):
    """生成 YAML frontmatter 字符串"""
    fields = {
        "type": page_type,
        "title": title,
        "created": _today(),
        "updated": _today(),
    }
    # 合并额外字段
    for k, v in kwargs.items():
        if v is not None:
            fields[k] = v

    # 构造 YAML 字符串
    lines = ["---"]
    for k, v in fields.items():
        if isinstance(v, list):
            if v:
                lines.append(f"{k}:")
                for item in v:
                    lines.append(f"  - \"{item}\"")
            else:
                lines.append(f"{k}: []")
        elif isinstance(v, bool):
            lines.append(f"{k}: {'true' if v else 'false'}")
        else:
            lines.append(f"{k}: \"{v}\"")
    lines.append("---")
    return "\n".join(lines)


def _make_wiki_content(profile_section_key, section_data, source_file):
    """
    将一个 profile section（如 教育经历、工作经历）转换为
    结构化 Markdown wiki 页面
    """
    # 推断 dimension 名称
    dimension_map = {
        "姓名": "basic-info",
        "电话": "basic-info",
        "邮箱": "basic-info",
        "职位": "basic-info",
        "基本资料": "basic-info",
    }
    dimension = dimension_map.get(profile_section_key, profile_section_key)

    # 如果是基本资料，合并为一个 basic-info 页面
    if profile_section_key == "基本资料":
        return _make_basic_info_page(section_data, source_file)

    # 推断页面类型
    page_type = "profile-section"

    # 生成页面标题
    title_map = {
        "教育经历": "教育经历",
        "工作经历": "工作经历",
        "项目经验": "项目经验",
        "技能": "技能",
        "论文": "论文成果",
        "项目": "项目经验",
    }
    title = title_map.get(profile_section_key, profile_section_key)
    safe_filename = "".join(c if c.isalnum() or c in "-_" else "-" for c in title)
    filename = f"{safe_filename}.md".lower()

    # 构建 frontmatter
    related = _infer_related(profile_section_key)
    frontmatter = _make_frontmatter(
        page_type,
        title=title,
        dimension=dimension,
        source_raw=source_file,
        confidence="high",
        related=related,
    )

    # 构建正文
    body_parts = [f"# {title}\n"]

    if isinstance(section_data, dict):
        body_parts.append("| 字段 | 值 |")
        body_parts.append("|------|-----|")
        for k, v in section_data.items():
            body_parts.append(f"| {k} | {v} |")
    elif isinstance(section_data, list):
        for i, item in enumerate(section_data, 1):
            if isinstance(item, dict):
                body_parts.append(f"\n## 条目 {i}\n")
                for k, v in item.items():
                    body_parts.append(f"- **{k}**: {v}")
            else:
                body_parts.append(f"- {item}")
    else:
        body_parts.append(f"\n{section_data}")

    body_parts.append(f"\n---\n_来源: `{source_file}`_")

    full_content = frontmatter + "\n\n" + "\n".join(body_parts)

    return filename, full_content


def _make_basic_info_page(section_data, source_file):
    """生成基本资料页面（合并姓名/电话/邮箱等字段）"""
    frontmatter = _make_frontmatter(
        "basic-info",
        title="基本资料",
        source_raw=source_file,
        confidence="high",
    )

    body = ["# 基本资料\n"]
    body.append("| 字段 | 值 |")
    body.append("|------|-----|")
    if isinstance(section_data, dict):
        for k, v in section_data.items():
            body.append(f"| {k} | {v} |")

    body.append(f"\n---\n_来源: `{source_file}`_")
    return "basic-info.md", frontmatter + "\n\n" + "\n".join(body)


def _infer_related(section_key):
    """根据 section 名称推断关联页面"""
    relation_map = {
        "教育经历": ["技能", "工作经历"],
        "工作经历": ["教育经历", "项目经验", "技能"],
        "项目经验": ["技能", "工作经历"],
        "技能": ["教育经历", "工作经历", "项目经验"],
        "论文": ["教育经历"],
        "基本资料": ["教育经历", "工作经历"],
    }
    return relation_map.get(section_key, [])


# ===================== 核心 API =====================

def ingest_file(file_path):
    """
    文件摄入：将原始文件复制到 raw/，然后自动生成 wiki 页面。
    这是整个 wiki 模式的入口。

    参数:
        file_path: 上传文件的绝对路径
    返回:
        bool: 是否成功
    """
    _ensure_wiki_dir()

    file_name = os.path.basename(file_path)

    # 1. 复制到 raw/ 目录（保留原始资料）
    raw_path = os.path.join(RAW_DIR, file_name)
    shutil.copy2(file_path, raw_path)
    rel_raw_path = f"raw/{file_name}"

    # 2. 读取文件内容（复用 utils 中的文件读取）
    with open(file_path, "rb") as f:
        data = f.read()
    content_type, content = utils.read_file(file_name, data)

    if not content:
        _append_log(f"⚠️ 文件 {file_name} 内容读取失败，跳过 wiki 生成")
        return False

    # 3. 调用 AI 提取结构化信息
    try:
        raw_json = ai_core.extract_raw_info(content)
        profile_data = utils.safe_json_load(raw_json)
    except Exception as e:
        _append_log(f"❌ AI 提取失败 ({file_name}): {str(e)}")
        # 即使 AI 提取失败，文件也已保存到 raw/，不影响后续重试
        return False

    if not isinstance(profile_data, dict):
        _append_log(f"⚠️ AI 返回格式异常 ({file_name})，跳过 wiki 生成")
        return False

    # 4. 为每个 section 生成独立的 wiki 页面
    generated_count = 0
    for section_key, section_value in profile_data.items():
        try:
            filename, content = _make_wiki_content(section_key, section_value, rel_raw_path)
            page_path = os.path.join(WIKI_SECTIONS, filename)

            # 如果文件已存在，读取旧内容做合并
            old_frontmatter = {}
            if os.path.exists(page_path):
                old_frontmatter = _read_frontmatter(page_path)

            with open(page_path, "w", encoding="utf-8") as f:
                f.write(content)

            # 从旧 frontmatter 保留 created 字段（首次创建时间不覆盖）
            page_title = section_key
            if old_frontmatter and "created" in old_frontmatter:
                content = content.replace(f'created: "{_today()}"', f'created: "{old_frontmatter["created"]}"')
                # 重写文件
                with open(page_path, "w", encoding="utf-8") as f:
                    f.write(content)

            # 更新 index.md
            _update_index(page_title, page_path, "profile-section", dimension=section_key)
            generated_count += 1
        except Exception as e:
            _append_log(f"⚠️ 生成页面失败 ({section_key}): {str(e)}")

    # 5. 记录日志
    _append_log(f"✅ 摄入文件 {file_name}，生成了 {generated_count} 个 wiki 页面")

    return True


def _read_frontmatter(file_path):
    """读取 Markdown 文件的 YAML frontmatter"""
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()

    if not content.startswith("---"):
        return {}

    # 解析 YAML frontmatter（简易版，不做完整 YAML 解析）
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}

    frontmatter = {}
    for line in parts[1].strip().split("\n"):
        if ":" in line:
            key, _, value = line.partition(":")
            k = key.strip()
            v = value.strip().strip('"').strip("'")
            frontmatter[k] = v

    return frontmatter


def get_all_wiki_pages():
    """读取所有 wiki 页面，返回 {filename: {frontmatter, body}}"""
    pages = {}
    if not os.path.exists(WIKI_SECTIONS):
        return pages

    for fname in os.listdir(WIKI_SECTIONS):
        if not fname.endswith(".md"):
            continue
        path = os.path.join(WIKI_SECTIONS, fname)
        frontmatter = _read_frontmatter(path)
        with open(path, "r", encoding="utf-8") as f:
            full = f.read()
        body = full
        if full.startswith("---"):
            parts = full.split("---", 2)
            if len(parts) >= 3:
                body = parts[2].strip()
        pages[fname] = {"frontmatter": frontmatter, "body": body, "path": path}

    return pages


def run_lint():
    """
    对 wiki 知识库执行健康检查。
    返回检查报告字符串。
    """
    report_parts = [f"# Lint 报告 ({_now()})\n"]
    issues = []

    pages = get_all_wiki_pages()

    # 1. 检查孤立页面（没有入链）
    all_links = set()
    for fname, info in pages.items():
        body = info["body"]
        import re
        links = re.findall(r'\[\[(.+?)\]\]', body)
        all_links.update(links)

    for fname, info in pages.items():
        # 从 frontmatter 中取 title
        title = info["frontmatter"].get("title", fname)
        if title not in all_links:
            issues.append(f"⚠️ 孤立页面: {title} ({fname})")

    # 2. 检查缺少必要字段
    for fname, info in pages.items():
        fm = info["frontmatter"]
        if "type" not in fm:
            issues.append(f"❌ 缺少 type 字段: {fname}")
        if "created" not in fm:
            issues.append(f"⚠️ 缺少 created 字段: {fname}")

    if not issues:
        report_parts.append("✅ 未发现问题，所有页面状态良好。\n")
    else:
        report_parts.append(f"发现 {len(issues)} 个问题：\n")
        for issue in issues:
            report_parts.append(f"- {issue}")

    # 3. 生成统计
    stats = []
    from collections import Counter
    type_counter = Counter()
    for info in pages.values():
        t = info["frontmatter"].get("type", "unknown")
        type_counter[t] += 1

    report_parts.append("\n## 统计\n")
    report_parts.append(f"- 总页面数: {len(pages)}")
    for t, count in type_counter.most_common():
        report_parts.append(f"- {t}: {count} 页")

    report = "\n".join(report_parts)
    return report


def build_wiki_context():
    """
    构建供 LLM 聊天使用的上下文。
    返回 wiki 内容摘要字符串，可注入到 chat system prompt 中。
    """
    # 优先尝试读取 index.md
    index_path = os.path.join(WIKI_DIR, "index.md")
    if os.path.exists(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            index_content = f.read()
    else:
        index_content = "（wiki 尚未初始化）"

    # 读取最新的几个 wiki 页面内容
    pages = get_all_wiki_pages()
    page_summaries = []
    for fname, info in list(pages.items())[:10]:  # 最多 10 页
        title = info["frontmatter"].get("title", fname)
        body_preview = info["body"][:200] if info["body"] else ""
        page_summaries.append(f"### {title}\n{body_preview}...")

    context = f"""
## 个人画像 Wiki

### 目录
{index_content}

### 各维度摘要
{chr(10).join(page_summaries)}
"""
    return context


def write_profile_to_wiki(profile_dict):
    """
    将 profile dict 写回 wiki Markdown 文件。
    用于 UI 编辑保存时的反向同步（SQLite → Wiki）。

    参数:
        profile_dict: 与 db.get_full_profile() 格式一致的 dict
    """
    _ensure_wiki_dir()
    written = 0

    for section_key, section_data in profile_dict.items():
        # 跳过临时字段（非结构化字段不生成独立页面）
        if section_key in ("姓名", "电话", "邮箱", "职位"):
            continue

        try:
            if section_key == "基本资料":
                filename, content = _make_basic_info_page(section_data, "wiki/sync")
            else:
                filename, content = _make_wiki_content(section_key, section_data, "wiki/sync")

            page_path = os.path.join(WIKI_SECTIONS, filename)

            # 如果已存在，保留 created 字段
            if os.path.exists(page_path):
                old_fm = _read_frontmatter(page_path)
                if old_fm and "created" in old_fm:
                    content = content.replace(f'created: "{_today()}"', f'created: "{old_fm["created"]}"')

            with open(page_path, "w", encoding="utf-8") as f:
                f.write(content)

            _update_index(section_key, page_path, "profile-section", dimension=section_key)
            written += 1
        except Exception:
            continue

    if written > 0:
        _append_log(f"🔄 从编辑 UI 同步，更新了 {written} 个 wiki 页面")

    return written
