import base64
from hashlib import md5
from Crypto.Cipher import AES
from django.conf import settings

def bytes_to_key(data, salt, output=48):
    """重現 OpenSSL / CryptoJS 的 EVP_BytesToKey 金鑰衍生演算法"""
    assert len(salt) == 8
    data += salt
    key = md5(data).digest()
    final_key = key
    while len(final_key) < output:
        key = md5(key + data).digest()
        final_key += key
    return final_key[:32], final_key[32:48]

def decrypt_cryptojs_aes(encrypted_base64: str, passphrase: str = None) -> str:
    """解密前端 CryptoJS.AES.encrypt 產生的 Base64 字串"""
    if not passphrase:
        passphrase = settings.ATTACHMENT_ENCRYPTION_KEY
        
    encrypted_bytes = base64.b64decode(encrypted_base64)
    
    if encrypted_bytes[:8] != b'Salted__':
        raise ValueError("Invalid CryptoJS AES header")
        
    salt = encrypted_bytes[8:16]
    ciphertext = encrypted_bytes[16:]
    
    key, iv = bytes_to_key(passphrase.encode('utf-8'), salt)
    cipher = AES.new(key, AES.MODE_CBC, iv)
    
    decrypted = cipher.decrypt(ciphertext)
    padding_len = decrypted[-1]
    return decrypted[:-padding_len].decode('utf-8')