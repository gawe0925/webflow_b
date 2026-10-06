# websterpak/middleware.py
from django.utils.deprecation import MiddlewareMixin
from .models import Staff
from rest_framework_simplejwt.authentication import JWTAuthentication
import logging

log = logging.getLogger(__name__)

class StaffAuthenticationMiddleware(MiddlewareMixin):
    def process_request(self, request):
        # 預設將 request.staff 設為 None
        request.staff = None
        print('??')
        try:
            jwt_auth = JWTAuthentication()
            auth_result = jwt_auth.authenticate(request)
            if auth_result is not None:
                # 成功解析出 JWT User，手動賦予給 request.pharmacy
                pharmacy, token = auth_result
                request.pharmacy = pharmacy 
        except Exception:
            pass

        # 從 Header 讀取自訂的員工代號與 PIN 碼
        staff_code = request.headers.get('X-Staff-Code') or request.META.get('HTTP_X_STAFF_CODE')
        pin_code = request.headers.get('X-Pin-Code') or request.META.get('HTTP_X_PIN_CODE')

        # 只有在一階段（藥局主帳號 User）已登入，且 Header 帶有 PIN 碼資訊時才進行比對
        if staff_code and pin_code and request.pharmacy and request.pharmacy.is_authenticated:
            try:
                # 尋找屬於該藥局（User）且啟用的 Staff
                staff = Staff.objects.get(pharmacy=request.pharmacy, staff_code=staff_code, is_active=True)
                if not staff:
                    print('invalid staff')
                    log.debug('invalid staff')

                # 驗證 PIN 碼
                if staff.check_pin(pin_code):
                    # 驗證成功，掛載至 request.staff
                    request.staff = staff  
            except Staff.DoesNotExist:
                pass