# config/custom_token.py
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    # 帳號不存在 / 密碼錯 / 帳號停用一律回同一句，避免被拿來列舉哪些 email 有註冊
    default_error_messages = {
        **TokenObtainPairSerializer.default_error_messages,
        'no_active_account': 'Email or password is incorrect.',
    }

    def validate(self, attrs):
        # 1. 執行原本 SimpleJWT 的驗證（檢查帳號密碼並產生 Token）
        data = super().validate(attrs)

        # 2. 把該藥局的 is_superuser 狀態塞進要回傳的 JSON
        data['is_superuser'] = self.user.is_superuser

        return data


class CustomTokenObtainPairView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer

    # 登入是最容易被暴力猜的端點，限制次數。
    # 注意：LocMemCache 是 per-process，多個 gunicorn worker 各自計數，
    # 所以不是全域精準限流，但已能明顯壓低猜測速度。
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'login'
