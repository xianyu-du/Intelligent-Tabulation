# utils.py
import os
import json
import base64
import hashlib
import re
import pdfplumber
from docx import Document
from io import BytesIO

def get_file_hash(file_bytes):
    return hashlib.md5(file_bytes).hexdigest()

def read_file(file_name, file_bytes):
    ext = os.path.splitext(file_name)[1].lower()
    if ext in ['.png', '.jpg', '.jpeg']:
        base64_str = base64.b64encode(file_bytes).decode("utf-8")
        return "image", f"data:image/{ext[1:]};base64,{base64_str}"
    elif ext == '.docx':
        doc = Document(BytesIO(file_bytes))
        text = "\n".join([p.text for p in doc.paragraphs])
        for table in doc.tables:
            for row in table.rows:
                text += " | ".join([cell.text.strip() for cell in row.cells]) + "\n"
        return "text", text
    elif ext == '.pdf':
        text = ""
        images = []
        with pdfplumber.open(BytesIO(file_bytes)) as pdf:
            for page in pdf.pages:
                page_text = (page.extract_text() or "").strip()
                text += page_text + "\n"
                # 同时尝试转为图片（仅处理前几页以防报错/OOM，或者需要时转），但此处为了图片扫描件PDF
                if not page_text:
                    # 如果没有提取到文字，说明可能是扫描件，将其转换为图片
                    img = page.to_image(resolution=150).original
                    buf = BytesIO()
                    img.save(buf, format="JPEG")
                    base64_str = base64.b64encode(buf.getvalue()).decode("utf-8")
                    images.append(f"data:image/jpeg;base64,{base64_str}")

        text = text.strip()
        if len(text) < 50 and images:
            # 文本过少且有图片，按纯图片扫描件处理
            if len(images) == 1:
                return "image", images[0]
            return "images", images
        
        return "text", text
    elif ext in ['.xlsx', '.xls']:
        try:
            import pandas as pd
            dfs = pd.read_excel(BytesIO(file_bytes), sheet_name=None)
            text = ""
            for sheet_name, df in dfs.items():
                text += f"--- 表格: {sheet_name} ---\n"
                text += df.to_string(index=False) + "\n\n"
            return "text", text
        except Exception as e:
            return "text", f"Excel读取错误: {e}"
        
    return None, None

def remove_privacy(text, user_privacy=None):
    """
    移除文本中的隐私信息
    user_privacy: dict {'字段名': '实际值', ...} 或 None（使用数据库配置）
    """
    if not isinstance(text, str) or text.startswith("data:image/"):
        # 如果是图片或列表等非文本内容，无法进行隐私过滤
        return text, {}

    import db as db_module
    
    privacy_data = {}
    
    if user_privacy:
        # 使用传入的隐私配置
        for key, value in user_privacy.items():
            if value:
                text = text.replace(value, f"【{key}】")
                privacy_data[key] = value
    else:
        # 从数据库读取隐私配置
        privacy_config = db_module.get_privacy_config()
        for item in privacy_config:
            field_name = item['field_name']
            field_value = item.get('field_value', '')
            if field_value:
                text = text.replace(field_value, f"【{field_name}】")
                privacy_data[field_name] = field_value
    
    # 默认正则替换（身份证号、电话、邮箱等模式匹配）
    text = re.sub(r'\d{17}[\dXx]', '【身份证】', text)
    text = re.sub(r'1[3-9]\d{9}', '【电话】', text)
    text = re.sub(r'[\w\.-]+@[\w\.-]+', '【邮箱】', text)
    
    return text, privacy_data

def safe_json_load(text):
    try:
        clean_text = re.sub(r"```json|```", "", text).strip()
        return json.loads(clean_text)
    except:
        return {}