import json
import os
import datetime
import time
import threading
import zipfile
import xml.etree.ElementTree as ET
from docx import Document
from tqdm import tqdm
from openai import OpenAI
import config

# =========================
# Runtime config
# =========================
AI_REQUEST_TIMEOUT = 120
AI_MAX_RETRIES = 2
MAX_WORKERS = 10

log_lock = threading.Lock()
LOG_FILE = "testword7.txt"

client = OpenAI(
    api_key=config.API_KEY,
    base_url=config.BASE_URL,
    timeout=AI_REQUEST_TIMEOUT,
)
MODEL = config.MODEL_NAME

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


# =========================
# Logging
# =========================
def log(msg):
    with log_lock:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now()} | {msg}\n")


def reset_log():
    if os.path.exists(LOG_FILE):
        os.remove(LOG_FILE)


# =========================
# API config (same style as word6)
# =========================
def set_api_config(api_key=None, base_url=None, model_name=None):
    global client, MODEL
    api = api_key.strip() if isinstance(api_key, str) and api_key.strip() else config.API_KEY
    url = base_url.strip() if isinstance(base_url, str) and base_url.strip() else config.BASE_URL
    MODEL = model_name.strip() if isinstance(model_name, str) and model_name.strip() else config.MODEL_NAME
    client = OpenAI(api_key=api, base_url=url, timeout=AI_REQUEST_TIMEOUT)
    return {"api_key": api, "base_url": url, "model_name": MODEL}


# =========================
# Basic helpers
# =========================
def clean(text):
    if text is None:
        return ""
    # 去除常见不可见空白，避免“看起来空，实际不空”
    text = str(text).replace("\u00A0", " ").replace("\u2007", " ").replace("\u202F", " ")
    return text.replace("\n", "").replace(" ", "").strip()


def is_empty_row(row):
    return all(not clean(c) for c in row)


def safe_cell_text_from_tc(tc):
    texts = []
    for t in tc.findall(".//w:t", NS):
        if t.text:
            texts.append(t.text)
    return "".join(texts).strip()


def get_gridspan(tc):
    tcpr = tc.find("./w:tcPr", NS)
    if tcpr is None:
        return 1
    gs = tcpr.find("./w:gridSpan", NS)
    if gs is None:
        return 1
    val = gs.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val") or gs.get("val")
    try:
        return int(val)
    except Exception:
        return 1


def get_vmerge_val(tc):
    tcpr = tc.find("./w:tcPr", NS)
    if tcpr is None:
        return None
    vm = tcpr.find("./w:vMerge", NS)
    if vm is None:
        return None
    return vm.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val") or vm.get("val") or "continue"


# =========================
# XML table extraction -> logical grid
# =========================
def extract_logical_tables_from_docx(docx_path):
    with zipfile.ZipFile(docx_path, "r") as zf:
        xml_data = zf.read("word/document.xml")

    xml_text = xml_data.decode("utf-8", errors="ignore")
    root = ET.fromstring(xml_text)
    tbls = root.findall(".//w:tbl", NS)

    logical_tables = []

    log(f"[XML] table count in document.xml: {len(tbls)}")
    log(f"[XML] marker count: <w:gridSpan>={xml_text.count('<w:gridSpan')} <w:vMerge>={xml_text.count('<w:vMerge')} <w:sdt>={xml_text.count('<w:sdt')}")

    for t_idx, tbl in enumerate(tbls):
        trs = tbl.findall("./w:tr", NS)
        # estimate logical columns from max sum(gridSpan)
        n_cols = 0
        row_tcs = []
        for tr in trs:
            tcs = tr.findall("./w:tc", NS)
            row_tcs.append(tcs)
            n_cols = max(n_cols, sum(get_gridspan(tc) for tc in tcs) if tcs else 0)
        if n_cols == 0:
            n_cols = max((len(tcs) for tcs in row_tcs), default=0)

        n_rows = len(trs)
        grid = [[None for _ in range(n_cols)] for __ in range(n_rows)]

        # Track restart points for vMerge continuation
        for r, tcs in enumerate(row_tcs):
            c = 0
            for tc in tcs:
                while c < n_cols and grid[r][c] is not None:
                    c += 1
                span = get_gridspan(tc)
                vm = get_vmerge_val(tc)
                text = safe_cell_text_from_tc(tc)

                for col in range(c, min(c + span, n_cols)):
                    if vm and vm != "restart":
                        # continuation: use nearest upper non-empty start cell
                        sr = r - 1
                        ref_text = text
                        while sr >= 0:
                            if grid[sr][col] is not None:
                                ref_text = grid[sr][col]
                                break
                            sr -= 1
                        grid[r][col] = ref_text
                    else:
                        grid[r][col] = text

                c += span

        # normalize to strings
        table_data = []
        for r in range(n_rows):
            row = []
            for c in range(n_cols):
                row.append((grid[r][c] or "").strip())
            table_data.append(row)

        tbl_xml = ET.tostring(tbl, encoding="utf-8", method="xml").decode("utf-8", errors="ignore")
        log(
            f"[XML] table={t_idx} rows={n_rows} cols={n_cols} gridSpan={tbl_xml.count('<w:gridSpan')} vMerge={tbl_xml.count('<w:vMerge')}"
        )

        logical_tables.append(table_data)

    return logical_tables


def extract_doc_tables_for_fallback(doc):
    fallback = []
    for table in doc.tables:
        table_data = []
        for row in table.rows:
            table_data.append([cell.text.strip() for cell in row.cells])
        fallback.append(table_data)
    return fallback


# =========================
# Detection logic (XML splitter style)
# =========================
def row_non_empty_ratio(row):
    if not row:
        return 0.0
    n = sum(1 for c in row if clean(c))
    return n / len(row)


def is_full_row(row):
    # 严格满行：只要有一个空格就不算满行
    return all(bool(clean(c)) for c in row)


def alternating_score(row):
    if len(row) < 2:
        return 0.0
    pairs = 0
    good = 0
    for i in range(len(row) - 1):
        a = bool(clean(row[i]))
        b = bool(clean(row[i + 1]))
        if a != b:
            good += 1
        pairs += 1
    return good / max(1, pairs)


def is_right_fill_row(row):
    non_empty = sum(1 for c in row if clean(c))
    empty = len(row) - non_empty
    if non_empty < 2 or empty < 1:
        return False
    return alternating_score(row) >= 0.45


def dedupe_preserve_order(items):
    seen = set()
    out = []
    for it in items:
        k = clean(it)
        if not k:
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(k)
    return out


def normalize_missing_value(value):
    if value is None:
        return "无"
    if not isinstance(value, str):
        return value
    v = clean(value)
    if not v:
        return "无"
    missing_tokens = {
        "未找到相关信息",
        "未找到",
        "未知",
        "none",
        "null",
        "na",
        "n/a",
        "未提供",
        "暂无",
        "不详",
    }
    if v.lower() in missing_tokens:
        return "无"
    return value


def normalize_missing_in_dict(data):
    out = {}
    for k, v in data.items():
        out[k] = normalize_missing_value(v)
    return out


def is_repeated_title_row(row):
    non_empty = [clean(x) for x in row if clean(x)]
    if not non_empty:
        return False
    first = non_empty[0]
    return all(x == first for x in non_empty)


def extract_unique_non_empty_fields(row):
    return dedupe_preserve_order([clean(x) for x in row if clean(x)])


def leading_non_empty_count(row):
    cnt = 0
    for c in row:
        if clean(c):
            cnt += 1
        else:
            break
    return cnt


def is_fixed_left_carrier_row(row, header_row, max_left_cols=3):
    lead = leading_non_empty_count(row)
    if lead < 1 or lead > max_left_cols:
        return False

    for c in range(lead):
        if clean(row[c]) != clean(header_row[c]):
            return False

    tail = row[lead:]
    if not tail:
        return False
    empty_tail = sum(1 for x in tail if not clean(x))
    return empty_tail / len(tail) >= 0.8


def extract_right_keywords(sub_rows):
    keys = []
    for row in sub_rows:
        for i in range(len(row) - 1):
            a = clean(row[i])
            b = clean(row[i + 1])
            if a and not b:
                keys.append(a)
    return dedupe_preserve_order(keys)


def find_fixed_left_prefix(header_row, follow_rows):
    if not follow_rows:
        return 0
    n_cols = len(header_row)
    prefix = 0
    for c in range(n_cols):
        head = clean(header_row[c])
        if not head:
            break
        ok = True
        for fr in follow_rows:
            if c >= len(fr) or clean(fr[c]) != head:
                ok = False
                break
        if ok:
            prefix += 1
        else:
            break
    return prefix


def build_down_keywords_and_map(header_row, follow_rows):
    prefix_len = find_fixed_left_prefix(header_row, follow_rows)
    prefix_tokens = dedupe_preserve_order([clean(x) for x in header_row[:prefix_len] if clean(x)])
    prefix = "".join(prefix_tokens)

    fill_fields = dedupe_preserve_order([clean(x) for x in header_row[prefix_len:] if clean(x)])
    if not fill_fields:
        fill_fields = dedupe_preserve_order([clean(x) for x in header_row if clean(x)])

    if prefix:
        ai_fields = [prefix + x for x in fill_fields]
        key_map = {clean(a): clean(f) for a, f in zip(ai_fields, fill_fields)}
    else:
        ai_fields = fill_fields[:]
        key_map = {clean(x): clean(x) for x in fill_fields}
    return ai_fields, fill_fields, key_map


def split_subtables(table_data):
    subtables = []
    n = len(table_data)
    i = 0

    while i < n:
        row = table_data[i]
        if not any(clean(c) for c in row):
            i += 1
            continue

        if is_right_fill_row(row) and not is_full_row(row):
            start = i
            j = i + 1
            while j < n and any(clean(c) for c in table_data[j]):
                if is_right_fill_row(table_data[j]) or row_non_empty_ratio(table_data[j]) <= 0.7:
                    j += 1
                else:
                    break
            sub_rows = table_data[start:j]
            keys = extract_right_keywords(sub_rows)
            subtables.append(
                {
                    "start_row": start,
                    "end_row": j,
                    "fill_type": "right",
                    "reason": "检测到行内空/非空交替模式",
                    "keywords": keys,
                    "fill_fields": keys,
                    "key_map": {clean(k): clean(k) for k in keys},
                }
            )
            i = j
            continue

        if is_full_row(row):
            start = i
            j = i + 1
            while j < n and is_full_row(table_data[j]):
                j += 1

            carrier_found = False
            while j < n:
                rj = table_data[j]
                if not any(clean(c) for c in rj):
                    carrier_found = True
                    j += 1
                    continue
                if is_fixed_left_carrier_row(rj, table_data[start], max_left_cols=3):
                    carrier_found = True
                    j += 1
                    continue
                break

            if not carrier_found:
                sub_rows = table_data[start : start + 1]
                keys = extract_right_keywords(sub_rows)
                subtables.append(
                    {
                        "start_row": start,
                        "end_row": start + 1,
                        "fill_type": "right",
                        "reason": "满行后未发现承载段，回退为右填",
                        "keywords": keys,
                        "fill_fields": keys,
                        "key_map": {clean(k): clean(k) for k in keys},
                    }
                )
                i = start + 1
                continue

            sub_rows = table_data[start:j]
            header_row = table_data[start]
            follow_rows = table_data[start + 1 : j]
            ai_keys, fill_fields, key_map = build_down_keywords_and_map(header_row, follow_rows)
            subtables.append(
                {
                    "start_row": start,
                    "end_row": j,
                    "fill_type": "down",
                    "reason": "检测到满行后进入空位承载段（含左侧固定列）",
                    "keywords": ai_keys,
                    "fill_fields": fill_fields,
                    "key_map": key_map,
                }
            )
            i = j
            continue

        # fallback -> right
        keys = extract_right_keywords([row])
        subtables.append(
            {
                "start_row": i,
                "end_row": i + 1,
                "fill_type": "right",
                "reason": "兜底规则",
                "keywords": keys,
                "fill_fields": keys,
                "key_map": {clean(k): clean(k) for k in keys},
            }
        )
        i += 1

    return subtables


# =========================
# LLM calls
# =========================
def clean_llm_output(content):
    if content.startswith("```"):
        content = content.split("```")[1]
        if content.startswith("json"):
            content = content[4:]
    return content.strip()


def get_llm_json_single(fields, resume_json):
    prompt = f"""
你是一个信息抽取助手。

字段列表：
{fields}

简历：
{json.dumps(resume_json, ensure_ascii=False)}

只返回JSON：
{{ "字段": "值" }}

规则：
1) 所有字段都必须返回，键名必须与字段列表一致；
2) 找不到内容时返回"无"，不要返回空字符串；
3) 不要输出解释文字，只输出JSON对象。
"""

    for attempt in range(AI_MAX_RETRIES + 1):
        try:
            log(f"[AI-single] fields={len(fields)} attempt={attempt+1}/{AI_MAX_RETRIES+1} model={MODEL}")
            start = time.time()
            resp = client.chat.completions.create(
                model=MODEL,
                temperature=0,
                messages=[{"role": "user", "content": prompt}],
                timeout=AI_REQUEST_TIMEOUT,
            )
            elapsed = time.time() - start
            raw = resp.choices[0].message.content.strip()
            log(f"[AI-single] elapsed={elapsed:.2f}s raw_len={len(raw)}")
            log("[AI-single] raw_begin")
            log(raw)
            log("[AI-single] raw_end")
            cleaned = clean_llm_output(raw)
            try:
                parsed = json.loads(cleaned)
                if isinstance(parsed, dict):
                    parsed = normalize_missing_in_dict(parsed)
                log(f"[AI-single] json_ok keys={len(parsed)}")
                return parsed
            except Exception as e:
                log(f"[AI-single] json_fail={e}")
                return {}
        except Exception as e:
            if attempt < AI_MAX_RETRIES:
                wait = 2 ** attempt
                log(f"[AI-single] error={e}, retry in {wait}s")
                time.sleep(wait)
            else:
                log(f"[AI-single] final_fail={e}")
                raise


def get_llm_json_multi(fields, resume_json, table_title=""):
    prompt = f"""
你是一个信息抽取助手。

需要填充的表格字段（表头）：
{fields}

表格标题（参考，可能为空）：{table_title}

请从以下简历数据中提取出所有与这些字段相关的记录，返回一个列表。
每个元素是一个字典，键为字段名，值为对应的内容。
如果某个字段在简历中没有对应内容，则值为空字符串。

简历：
{json.dumps(resume_json, ensure_ascii=False)}

只返回JSON数组，例如：
[
    {{"字段1": "值1", "字段2": "值2"}},
    {{"字段1": "无", "字段2": "值4"}}
]

规则：
1) 每条记录必须包含所有字段；
2) 找不到内容时字段值写"无"，不要空字符串；
3) 仅返回JSON数组，不要解释。
"""

    for attempt in range(AI_MAX_RETRIES + 1):
        try:
            log(f"[AI-multi] fields={len(fields)} title={table_title} attempt={attempt+1}/{AI_MAX_RETRIES+1} model={MODEL}")
            start = time.time()
            resp = client.chat.completions.create(
                model=MODEL,
                temperature=0,
                messages=[{"role": "user", "content": prompt}],
                timeout=AI_REQUEST_TIMEOUT,
            )
            elapsed = time.time() - start
            raw = resp.choices[0].message.content.strip()
            log(f"[AI-multi] elapsed={elapsed:.2f}s raw_len={len(raw)}")
            log("[AI-multi] raw_begin")
            log(raw)
            log("[AI-multi] raw_end")
            cleaned = clean_llm_output(raw)
            try:
                parsed = json.loads(cleaned)
                if isinstance(parsed, list):
                    parsed = [normalize_missing_in_dict(x) for x in parsed if isinstance(x, dict)]
                    log(f"[AI-multi] json_ok records={len(parsed)}")
                    return parsed
                log("[AI-multi] json_not_list")
                return []
            except Exception as e:
                log(f"[AI-multi] json_fail={e}")
                return []
        except Exception as e:
            if attempt < AI_MAX_RETRIES:
                wait = 2 ** attempt
                log(f"[AI-multi] error={e}, retry in {wait}s")
                time.sleep(wait)
            else:
                log(f"[AI-multi] final_fail={e}")
                raise


def get_llm_json_paragraph(field_name, resume_json):
    prompt = f"""
你是一个信息抽取助手。

根据以下简历内容，为标题"{field_name}"生成一段简洁、准确的文字描述（不超过400字）。直接输出纯文本，不要带引号或JSON。

简历：
{json.dumps(resume_json, ensure_ascii=False)}
"""

    for attempt in range(AI_MAX_RETRIES + 1):
        try:
            log(f"[AI-para] field={field_name} attempt={attempt+1}/{AI_MAX_RETRIES+1} model={MODEL}")
            start = time.time()
            resp = client.chat.completions.create(
                model=MODEL,
                temperature=0.3,
                messages=[{"role": "user", "content": prompt}],
                timeout=AI_REQUEST_TIMEOUT,
            )
            elapsed = time.time() - start
            raw = resp.choices[0].message.content.strip()
            log(f"[AI-para] elapsed={elapsed:.2f}s raw_len={len(raw)}")
            log("[AI-para] raw_begin")
            log(raw)
            log("[AI-para] raw_end")
            return raw
        except Exception as e:
            if attempt < AI_MAX_RETRIES:
                wait = 2 ** attempt
                log(f"[AI-para] error={e}, retry in {wait}s")
                time.sleep(wait)
            else:
                log(f"[AI-para] final_fail={e}")
                raise


# =========================
# Fill helpers (actual write on python-docx table)
# =========================
def fill_single_table_range(table, start_row, end_row, field_map, direction):
    log(f"[Fill-single] direction={direction} rows=[{start_row},{end_row}) fields={len(field_map)}")
    for i in range(start_row, min(end_row, len(table.rows))):
        row = table.rows[i]
        for j, cell in enumerate(row.cells):
            label = clean(cell.text)
            if label in field_map:
                value = field_map[label]
                if value is None or value == "":
                    log(f"[Fill-single] skip empty value for {label}")
                    continue
                if direction == "horizontal":
                    if j + 1 < len(row.cells):
                        target = row.cells[j + 1]
                        if not clean(target.text):
                            target.text = str(value)
                            log(f"[Fill-single] {label} -> ({i},{j+1}) = {value}")
                else:
                    if i + 1 < min(end_row, len(table.rows)) and j < len(table.rows[i + 1].cells):
                        target = table.rows[i + 1].cells[j]
                        if not clean(target.text):
                            target.text = str(value)
                            log(f"[Fill-single] {label} -> ({i+1},{j}) = {value}")


def fill_multi_table(table, records, header_row_index):
    if header_row_index >= len(table.rows):
        log(f"[Fill-multi] header_row_index overflow: {header_row_index}")
        return

    header_row = table.rows[header_row_index]
    col_index = {}
    for idx, cell in enumerate(header_row.cells):
        field = clean(cell.text)
        if field and field not in col_index:
            col_index[field] = idx
    log(f"[Fill-multi] header_row={header_row_index} col_index={col_index}")

    start_data_row = header_row_index + 1
    existing_data_rows = max(0, len(table.rows) - start_data_row)
    needed_rows = len(records)

    for _ in range(max(0, needed_rows - existing_data_rows)):
        table.add_row()
        log("[Fill-multi] add row")

    for ridx, rec in enumerate(records):
        row_idx = start_data_row + ridx
        if row_idx >= len(table.rows):
            break
        row = table.rows[row_idx]
        for field, value in rec.items():
            key = clean(field)
            if key in col_index and value is not None and value != "":
                cidx = col_index[key]
                if cidx < len(row.cells):
                    target = row.cells[cidx]
                    if not clean(target.text):
                        target.text = str(value)
                        log(f"[Fill-multi] row={row_idx} col={cidx} field={key} value={value}")


# =========================
# Core process
# =========================
def remap_records_by_key_map(records, key_map):
    mapped_records = []
    key_map_clean = {clean(k): clean(v) for k, v in key_map.items()}

    for rec in records:
        new_rec = {}
        for k, v in rec.items():
            ck = clean(k)
            mk = key_map_clean.get(ck, ck)
            if mk:
                new_rec[mk] = v
        mapped_records.append(new_rec)
    return mapped_records


def process_down_subtable(table, table_id, sub, logical_table_data, resume_json):
    start = sub["start_row"]
    end = sub["end_row"]
    sub_rows = logical_table_data[start:end]
    ai_fields = sub.get("keywords", [])
    fill_fields = sub.get("fill_fields", [])
    key_map = sub.get("key_map", {})

    if not sub_rows or not ai_fields:
        log(f"[Process] table={table_id} down range=[{start},{end}) no fields")
        return

    cols = len(sub_rows[0]) if sub_rows else 0
    non_empty_rows = [r for r in sub_rows if any(clean(c) for c in r)]

    # 单列表且标题型，按段落填充
    if cols == 1 and len(ai_fields) == 1 and len(non_empty_rows) <= 2:
        title = ai_fields[0]
        target_row_index = start + 1
        log(f"[Process] table={table_id} type=vertical_paragraph range=[{start},{end}) title={title}")
        if target_row_index < len(table.rows):
            target_row = table.rows[target_row_index]
            if len(target_row.cells) == 1 and not clean(target_row.cells[0].text):
                paragraph_text = get_llm_json_paragraph(title, resume_json)
                if paragraph_text:
                    target_row.cells[0].text = paragraph_text
                    log(f"[Process] table={table_id} paragraph filled len={len(paragraph_text)}")
        return

    # 若首行为重复标题，且下一行为真实表头（如“工作经历”标题 + “起止年月/单位部门/任何职务”）
    # 则切换到下一行作为header，避免 col_index 只有一个字段导致无法写入。
    header_row_index = start
    if len(sub_rows) >= 2 and is_repeated_title_row(sub_rows[0]):
        row2_fields = extract_unique_non_empty_fields(sub_rows[1])
        if len(row2_fields) >= 2:
            title_prefix = extract_unique_non_empty_fields(sub_rows[0])
            title_prefix = title_prefix[0] if title_prefix else ""
            if title_prefix:
                ai_fields = [title_prefix + f for f in row2_fields]
                key_map = {clean(a): clean(f) for a, f in zip(ai_fields, row2_fields)}
            else:
                ai_fields = row2_fields
                key_map = {clean(f): clean(f) for f in row2_fields}
            fill_fields = row2_fields
            header_row_index = start + 1
            log(
                f"[Process] table={table_id} down detect title-row header switch: header_row={header_row_index}, fields={fill_fields}"
            )

    log(
        f"[Process] table={table_id} type=down range=[{start},{end}) ai_fields={len(ai_fields)} fill_fields={len(fill_fields)} header_row={header_row_index}"
    )
    records = get_llm_json_multi(ai_fields, resume_json, "")
    if not records:
        log(f"[Process] table={table_id} down no records from AI")
        return

    mapped_records = remap_records_by_key_map(records, key_map)
    log(f"[Process] table={table_id} down records={len(mapped_records)} header_row={header_row_index}")
    fill_multi_table(table, mapped_records, header_row_index)


def process_right_subtables_grouped(table, table_id, right_group, resume_json):
    merged_fields = []
    for sub in right_group:
        merged_fields.extend(sub.get("keywords", []))
    merged_fields = dedupe_preserve_order(merged_fields)

    if not merged_fields:
        log(f"[Process] table={table_id} right-group empty fields skip")
        return

    ranges = [(s["start_row"], s["end_row"]) for s in right_group]
    log(f"[Process] table={table_id} type=right-group ranges={ranges} merged_fields={len(merged_fields)}")

    field_map = get_llm_json_single(merged_fields, resume_json)
    if not field_map:
        log(f"[Process] table={table_id} right-group no AI map")
        return

    for sub in right_group:
        start = sub["start_row"]
        end = sub["end_row"]
        log(f"[Process] table={table_id} right-sub range=[{start},{end})")
        fill_single_table_range(table, start, end, field_map, "horizontal")


def process_table(table, table_id, logical_table_data, resume_json):
    if not logical_table_data:
        log(f"[Process] table={table_id} empty table skip")
        return

    rows = len(logical_table_data)
    cols = len(logical_table_data[0]) if logical_table_data else 0
    log(f"[Process] table={table_id} logical shape=({rows},{cols})")

    subtables = split_subtables(logical_table_data)
    log(f"[Process] table={table_id} split into {len(subtables)} subtables")

    idx = 0
    while idx < len(subtables):
        sub = subtables[idx]
        fill_type = sub.get("fill_type")

        if fill_type == "right":
            # 仅合并同一表内连续 right 子表，减少 token 消耗
            group = [sub]
            j = idx + 1
            while j < len(subtables) and subtables[j].get("fill_type") == "right":
                group.append(subtables[j])
                j += 1
            process_right_subtables_grouped(table, table_id, group, resume_json)
            idx = j
            continue

        # down
        process_down_subtable(table, table_id, sub, logical_table_data, resume_json)
        idx += 1


# =========================
# Main
# =========================
def main():
    reset_log()

    docx_path = "input.docx"
    json_path = "resume.json"
    output_path = "output_word7.docx"

    log("===== word7 start =====")
    log(f"[Main] input={docx_path} json={json_path} output={output_path}")

    with open(json_path, "r", encoding="utf-8") as f:
        resume_json = json.load(f)

    doc = Document(docx_path)

    try:
        logical_tables = extract_logical_tables_from_docx(docx_path)
    except Exception as e:
        log(f"[Main] XML parse failed, fallback to python-docx tables: {e}")
        logical_tables = []

    fallback_tables = extract_doc_tables_for_fallback(doc)

    log(f"[Main] doc.tables={len(doc.tables)} logical_tables={len(logical_tables)}")

    for table_id, table in enumerate(tqdm(doc.tables, desc="word7处理表格")):
        # Use XML logical data when available; otherwise fallback
        if table_id < len(logical_tables):
            logical_data = logical_tables[table_id]
            source = "xml"
        else:
            logical_data = fallback_tables[table_id]
            source = "fallback"
        log(f"\n[Main] ===== table {table_id} source={source} =====")
        process_table(table, table_id, logical_data, resume_json)

    doc.save(output_path)
    log("===== word7 finished =====")
    print(f"✅ 已生成：{output_path}")
    print(f"🧪 调试日志：{LOG_FILE}")


if __name__ == "__main__":
    main()
