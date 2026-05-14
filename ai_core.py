# ai_core.py
from openai import OpenAI
import config
import json

DEFAULT_API_KEY = config.API_KEY
DEFAULT_BASE_URL = config.BASE_URL
DEFAULT_MODEL_NAME = config.MODEL_NAME

# 超时配置（与word6.py保持一致）
AI_REQUEST_TIMEOUT = 120  # 2分钟超时（云端模型通常30秒内响应）

client = OpenAI(
    api_key=DEFAULT_API_KEY, 
    base_url=DEFAULT_BASE_URL,
    timeout=AI_REQUEST_TIMEOUT  # 添加超时设置
)
current_model = DEFAULT_MODEL_NAME


def validate_api_config(api_key=None, base_url=None):
    """发送简单请求验证API可用性（获取模型列表）。"""
    test_key = api_key if api_key else DEFAULT_API_KEY
    test_base = base_url if base_url else DEFAULT_BASE_URL

    test_client = OpenAI(api_key=test_key, base_url=test_base)
    try:
        # 兼容 openai-api-list 方法（vendor可能支持此调用）
        result = test_client.models.list()
        if hasattr(result, 'data') or isinstance(result, dict):
            return True, '验证通过'
        return False, '返回格式异常：' + str(result)
    except Exception as e:
        try:
            # fallback: 试一个最小聊天请求，适配不支持models.list的接口
            test_client.chat.completions.create(
                model=DEFAULT_MODEL_NAME,
                messages=[{"role":"user","content":"你好"}],
                max_tokens=1,
                temperature=0
            )
            return True, '验证通过（fallback）'
        except Exception as e2:
            return False, f'验证失败：{str(e)} | 备用失败：{str(e2)}'


def set_api_config(api_key=None, base_url=None, model_name=None):
    """设置或切换AI服务地址 / 密钥 / 模型，并持久化到磁盘。"""
    global client, current_model

    if isinstance(api_key, str) and api_key.strip():
        key = api_key.strip()
    else:
        key = DEFAULT_API_KEY

    if isinstance(base_url, str) and base_url.strip():
        url = base_url.strip()
    else:
        url = DEFAULT_BASE_URL

    if isinstance(model_name, str) and model_name.strip():
        current_model = model_name.strip()
    else:
        current_model = DEFAULT_MODEL_NAME

    # 验证API有效性
    ok, message = validate_api_config(api_key=key, base_url=url)
    if not ok:
        return {
            'success': False,
            'message': message,
            'api_key': key,
            'base_url': url,
            'model_name': current_model
        }

    client = OpenAI(api_key=key, base_url=url)
    # 持久化本次配置
    config.save_user_api_config(api_key=key, base_url=url, model_name=current_model)

    return {
        'success': True,
        'message': message,
        'api_key': key,
        'base_url': url,
        'model_name': current_model
    }


def load_api_config():
    """从磁盘载入用户配置并应用"""
    loaded = config.load_user_api_config()
    if not loaded:
        return set_api_config(None, None, None)
    return set_api_config(
        api_key=loaded.get('api_key'),
        base_url=loaded.get('base_url'),
        model_name=loaded.get('model_name')
    )


def get_api_config():
    return {
        'api_key': client.api_key if hasattr(client, 'api_key') else DEFAULT_API_KEY,
        'base_url': config.BASE_URL,
        'model_name': current_model
    }


def extract_raw_info(content):
    system_prompt = "你是一个高精度的信息提取专家。请将文本或图片中的所有个人信息提取为JSON，碰到论文需要总结出论文的摘要不超过一百字，碰到项目需要那单独一个字段作为项目的摘要不超过100字，每个信息都需要提取出来不能有遗漏，不受固定格式限制。保持数据原始完整。"
    
    if isinstance(content, list):
        # 多个图片或内容 - 将 system_prompt 合并到用户消息第一条
        msg_content = [{"type": "text", "text": system_prompt + "\n\n提取以下所有内容中的信息："}]
        for item in content:
            if isinstance(item, str) and item.startswith("data:image/"):
                msg_content.append({"type": "image_url", "image_url": {"url": item}})
            else:
                msg_content.append({"type": "text", "text": str(item)})
    elif isinstance(content, str) and content.startswith("data:image/"):
        # 单个图片 - 将 system_prompt 合并到用户消息
        msg_content = [
            {"type": "text", "text": system_prompt + "\n\n提取图片中的信息："},
            {"type": "image_url", "image_url": {"url": content}}
        ]
    else:
        # 普通文本 - 将 system_prompt 拼接到用户消息前面
        msg_content = system_prompt + "\n\n" + content

    response = client.chat.completions.create(
        model=current_model,
        messages=[
            {"role": "user", "content": msg_content}
        ]
    )
    raw = response.choices[0].message.content

    # 从文本中提取 JSON（兼容非结构化输出）
    import re
    # 尝试找 ```json ... ``` 代码块
    m = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', raw, re.DOTALL)
    if m:
        raw = m.group(1).strip()
    # 尝试找 { ... } 顶层花括号
    m = re.search(r'\{.*\}', raw, re.DOTALL)
    if m:
        raw = m.group(0).strip()
    return raw


def merge_and_evolve(old_data_json, new_data_json):
    """递归合并数据，旧数据优先，列表追加去重，避免数据丢失。"""

    def safe_merge(old, new):
        if isinstance(old, dict) and isinstance(new, dict):
            merged = old.copy()
            for k, v in new.items():
                if k in merged:
                    merged[k] = safe_merge(merged[k], v)
                else:
                    merged[k] = v
            return merged

        if isinstance(old, list) and isinstance(new, list):
            merged = old.copy()
            for item in new:
                item_json = json.dumps(item, ensure_ascii=False, sort_keys=True)
                if not any(json.dumps(x, ensure_ascii=False, sort_keys=True) == item_json for x in merged):
                    merged.append(item)
            return merged

        if isinstance(old, str) and isinstance(new, str):
            placeholder = ['待填充', '待补充', '暂无', 'null', 'None', '无', '']
            if old.strip() and not any(pk in old for pk in placeholder):
                return old
            return new if new else old

        return new if new is not None else old

    try:
        old_obj = json.loads(old_data_json) if isinstance(old_data_json, str) else old_data_json
        new_obj = json.loads(new_data_json) if isinstance(new_data_json, str) else new_data_json
        merged_obj = safe_merge(old_obj, new_obj)
        return json.dumps(merged_obj, ensure_ascii=False, indent=2)

    except json.JSONDecodeError:
        return new_data_json
