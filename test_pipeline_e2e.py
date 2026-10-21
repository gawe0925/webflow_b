# import os
# import django
# import base64
# from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
# from cryptography.hazmat.backends import default_backend
# from cryptography.hazmat.primitives import padding

# # 1. 初始化 Django 環境 (請替換成你的 settings 路徑)
# os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
# django.setup()

# from django.conf import settings
# from utils.pii_guard import extract_text_with_google_vision
# from ai_engine.services import HybridAIService

# def test_google_vision_and_ai():
#     print("=== 開始測試：Google Vision OCR ➔ AI PII 審查 ===")
    
#     # 檢查 API Key 是否有成功讀到
#     api_key = getattr(settings, 'GEMINI_API_KEY', None) or os.getenv('GEMINI_API_KEY')
#     if not api_key:
#         print("❌ 錯誤：找不到 GEMINI_API_KEY，請確認 .env 檔案是否有設定！")
#         return
#     else:
#         print("✅ 成功讀取到 API Key！")

#     # 準備測試圖片 (直接用相對路徑讀取專案裡的 test1.png)
#     image_path = "test1.png"
#     if not os.path.exists(image_path):
#         print(f"❌ 找不到測試圖片 '{image_path}'，請在專案根目錄放一張名為 test1.png 的圖片！")
#         return

#     with open(image_path, "rb") as f:
#         image_bytes = f.read()

#     print(f"1. 成功讀取圖片 '{image_path}'，大小: {len(image_bytes)} bytes")
#     print("2. 正在發送至 Google Vision OCR 進行文字萃取...")
    
#     try:
#         # 呼叫 Google Vision OCR
#         ocr_text = extract_text_with_google_vision(image_bytes)
#         print(f"3. OCR 擷取到的文字結果:\n---> {ocr_text} <---")
        
#         if not ocr_text.strip():
#             print("⚠️ 警告：圖片中沒有檢測到任何文字（或圖片太模糊）")
#             return

#         print("4. 正在將 OCR 文字送往 HybridAIService 進行 PII 審查...")
#         # 呼叫你的 AI 審查
#         ai_service = HybridAIService(request=None)
#         ai_audit_result = ai_service.check_pii_content(ocr_text)
#         print(f"5. AI 審查結果返回: {ai_audit_result}")
        
#         if ai_audit_result.get("is_safe"):
#             print("✅ 測試通過：AI 判定此內容安全（如：高麗菜好吃欸），未檢測到個資！")
#         else:
#             print(f"🚫 測試攔截成功（正常防禦）：{ai_audit_result.get('reason')}")
            
#     except Exception as e:
#         print(f"❌ 測試過程發生例外錯誤: {str(e)}")

# if __name__ == "__main__":
#     test_google_vision_and_ai()

import os
import django
import base64
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import padding

# Initialize Django environment
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from django.conf import settings
from utils.pii_guard import extract_text_with_google_vision
from ai_engine.services import HybridAIService

def test_google_vision_and_ai():
    print("=== Test Start: Google Vision OCR -> AI PII Audit ===")
    
    # Verify API key availability
    api_key = getattr(settings, 'GEMINI_API_KEY', None) or os.getenv('GEMINI_API_KEY')
    if not api_key:
        print("❌ Error: GEMINI_API_KEY not found in .env settings!")
        return
    else:
        print("✅ API Key successfully loaded!")

    # Load test image
    image_path = "test2.png"
    if not os.path.exists(image_path):
        print(f"❌ Error: Test image '{image_path}' not found in root directory!")
        return

    with open(image_path, "rb") as f:
        image_bytes = f.read()

    print(f"1. Image loaded successfully '{image_path}', Size: {len(image_bytes)} bytes")
    print("2. Sending image to Google Vision OCR for text extraction...")
    
    try:
        # Call Google Vision OCR
        ocr_text = extract_text_with_google_vision(image_bytes)
        print(f"3. OCR extracted text result:\n---> {ocr_text} <---")
        
        if not ocr_text.strip():
            print("⚠️ Warning: No text detected in the image or image is too blurry.")
            return

        print("4. Forwarding OCR text to HybridAIService for PII audit...")
        # Call AI audit service
        ai_service = HybridAIService(request=None)
        ai_audit_result = ai_service.check_pii_content(ocr_text)
        print(f"5. AI audit result returned: {ai_audit_result}")
        
        if ai_audit_result.get("is_safe"):
            print("✅ Test Passed: Content deemed safe, no PII detected.")
        else:
            print(f"🚫 Test Blocked (Normal Defense): {ai_audit_result.get('reason')}")
            
    except Exception as e:
        print(f"❌ Exception occurred during test execution: {str(e)}")

if __name__ == "__main__":
    test_google_vision_and_ai()