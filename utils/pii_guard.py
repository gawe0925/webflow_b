import base64
import json
import logging
import requests
from django.conf import settings
from utils.crypto import decrypt_cryptojs_aes

import os

# 這裡刻意不在 module level import AI SDK：ai_engine.services 會連帶拉進
# google-genai + openai + langsmith（實測 43 MB），而這個模組被
# websterpak.services 在啟動時 import —— 放在最上面的話，每個 gunicorn
# worker 連「查列表」都要背著整組 AI 套件。
# Google Cloud Vision 同理，只在真的 OCR 時才載入（實測 16 MB）。

log = logging.getLogger(__name__)

def extract_text_with_google_vision(image_bytes: bytes) -> str:
    """
    Extract text from image bytes using Google Cloud Vision official client and Service Account credentials.
    """
    from google.cloud import vision  # lazy：只有真的 OCR 時才載入

    # 憑證來源，優先序：
    #   1. GCP_CREDENTIALS_JSON：整個 JSON 放在環境變數（Render 最省事）
    #   2. GOOGLE_APPLICATION_CREDENTIALS：指向檔案（Render Secret File）
    #   3. 專案根目錄的 gcp-credentials.json：僅本機開發用，已列入 .gitignore
    credentials_json = os.getenv("GCP_CREDENTIALS_JSON")
    if credentials_json:
        client = vision.ImageAnnotatorClient.from_service_account_info(json.loads(credentials_json))
    else:
        credentials_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS") or os.path.join(os.getcwd(), "gcp-credentials.json")
        if os.path.exists(credentials_path):
            os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = credentials_path
        # 初始化官方 Vision 客戶端（會自動載入憑證）
        client = vision.ImageAnnotatorClient()
    
    image = vision.Image(content=image_bytes)
    
    # 使用文件文字檢測模式 (DOCUMENT_TEXT_DETECTION)
    feature = vision.Feature(type_=vision.Feature.Type.DOCUMENT_TEXT_DETECTION)
    
    request = vision.AnnotateImageRequest(
        image=image,
        features=[feature]
    )
    
    response = client.annotate_image(request)
    
    if response.error.message:
        raise ValueError(f"Google Vision API Error: {response.error.message}")
        
    # 萃取完整文字
    text_annotation = response.full_text_annotation
    return text_annotation.text.strip() if text_annotation else ""

def process_secure_pending_text_pipeline(request, pending_text):
    """
    Secure pipeline: Decrypt -> OCR (Google Vision) -> PII Audit (LLM) -> Save/Block
    """
    # lazy，但放在 try 外面：匯入失敗要往外爆，不能被下面那個 except 吃掉，
    # 否則「套件沒裝」會被誤報成「內容含 PII」。
    from ai_engine.services import HybridAIService

    try:
        ai_service = HybridAIService(request=request)
        ai_audit_result = ai_service.check_pii_content(pending_text)
        
        if ai_audit_result["is_safe"]:
            log.info("status: is_safe")
            return True
        else:
            log.warn(f"status: blocked, reason: {ai_audit_result["reason"]}")
            return {"status": "blocked", "reason": ai_audit_result["reason"]}
            
    except Exception as e:
        return {"status": "error", "reason": str(e)}

def process_secure_image_attachment_pipeline(request, encrypted_base64_str):
    """
    Secure pipeline: Decrypt -> OCR (Google Vision) -> PII Audit (LLM) -> Save/Block
    """
    # 同 text pipeline：匯入失敗要往外爆，不能被當成 PII 判定結果。
    from ai_engine.services import HybridAIService

    try:
        # 1. Decrypt the incoming encrypted string from the frontend (AES-256 CBC)
        decrypted_base64_image = decrypt_cryptojs_aes(encrypted_base64_str)
        
        # 2. Convert back to image binary bytes (strip data URI prefix if present)
        if ',' in decrypted_base64_image:
            _, encoded_data = decrypted_base64_image.split(',', 1)
        else:
            encoded_data = decrypted_base64_image
            
        image_bytes = base64.b64decode(encoded_data)
        
        # 3. Extract text using Google Cloud Vision OCR
        ocr_text = extract_text_with_google_vision(image_bytes)
        
        if not ocr_text:
            return {"is_safe": False, "reason": "No text detected in the image or text is unrecognizable. Blocked for privacy protection."}
            
        # 4. Audit the extracted text via lightweight LLM for PII
        ai_service = HybridAIService(request=request)
        ai_audit_result = ai_service.check_pii_content(ocr_text)
        
        if ai_audit_result["is_safe"]:
            log.info("status: is_safe")
            return True
        else:
            log.warn(f"status: blocked, reason: {ai_audit_result["reason"]}")
            return {"status": "blocked", "reason": ai_audit_result["reason"]}
            
    except Exception as e:
        return {"status": "error", "reason": str(e)}