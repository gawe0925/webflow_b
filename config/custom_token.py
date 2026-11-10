# config/custom_token.py
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    def validate(self, attrs):
        # 1. 執行原本 SimpleJWT 的驗證（檢查帳號密碼並產生 Token）
        data = super().validate(attrs)
        
        # 2. ⭐️ 把該藥局的 is_superuser 狀態手動塞進要回傳的 JSON 裡面！
        data['is_superuser'] = self.user.is_superuser
        # data['email'] = self.user.email
        # data['pharmacy_name'] = self.user.pharmacy_name
        
        return data

class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer