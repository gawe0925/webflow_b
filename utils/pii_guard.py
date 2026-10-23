import base64
import logging
import requests
from django.conf import settings
from utils.crypto import decrypt_cryptojs_aes
from ai_engine.services import HybridAIService

import os
from google.cloud import vision

log = logging.getLogger(__name__)

def extract_text_with_google_vision(image_bytes: bytes) -> str:
    """
    Extract text from image bytes using Google Cloud Vision official client and Service Account credentials.
    """
    # 確保 Google SDK 能讀到你的 JSON 憑證檔案路徑
    # 請將 'gcp-credentials.json' 換成你實際下載並放在專案根目錄的金鑰檔名
    credentials_path = os.path.join(os.getcwd(), "gcp-credentials.json")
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