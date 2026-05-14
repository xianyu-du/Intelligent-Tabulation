# config.py
import os
import json

# API_KEY = "sk-8d547ca62c81448f9109eecc70979d3f.5bmn13mcSsQrDmLQ"
# BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
# MODEL_NAME = "glm-4.6v"
# API_KEY = "sk-MTY2LTExNjQ1MjQzNDM5LTE3NzQ5NzI3OTA5Mzg="
# BASE_URL = "https://api.scnet.cn/api/llm/v1"
# MODEL_NAME = "MiniMax-M2.5"
API_KEY = "sk-82a1b3390f0b49ee9e5af9f5316f3595"
BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
MODEL_NAME = "qwen3.5-122b-a10b"
DB_NAME = "dynamic_user.db"

# 使用用户目录，确保Windows上稳定创建
USER_DATA_DIR = os.path.join(os.path.expanduser("~"), "ResumeAI")
UPLOAD_FOLDER = os.path.join(USER_DATA_DIR, "my_private_data")  # 简历上传目录
OUTPUT_FOLDER = os.path.join(USER_DATA_DIR, "output_files")     # Word输出目录
USER_API_CONFIG_FILE = os.path.join(USER_DATA_DIR, "user_api_config.json")
DB_PATH = os.path.join(USER_DATA_DIR, "dynamic_user.db")

# 自动创建必要目录
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(OUTPUT_FOLDER, exist_ok=True)
os.makedirs(os.path.dirname(USER_API_CONFIG_FILE), exist_ok=True)

# 兼容旧代码
DB_NAME = DB_PATH


def load_user_api_config():
    if not os.path.exists(USER_API_CONFIG_FILE):
        return {}
    try:
        with open(USER_API_CONFIG_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_user_api_config(api_key=None, base_url=None, model_name=None):
    data = {
        "api_key": api_key if api_key is not None else API_KEY,
        "base_url": base_url if base_url is not None else BASE_URL,
        "model_name": model_name if model_name is not None else MODEL_NAME
    }
    try:
        with open(USER_API_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
    return data
