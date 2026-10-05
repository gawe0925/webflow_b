import os
from dotenv import load_dotenv
from google import genai
from .tools import search_websterpaks

# 1. 載入 .env 檔案中的環境變數
load_dotenv()

# 2. 取得 API Key
api_key = os.getenv("GEMINI_API_KEY")

# 3. 初始化 Client
client = genai.Client(api_key=api_key)

# 4. 發送測試請求
response = client.models.generate_content(
    model="gemini-3.6-flash",
    contents="請用一句話介紹什麼是藥局 Webster-pak？",
)

# 5. 印出結果
print("AI 回應結果：")
print(response.text)