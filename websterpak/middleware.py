# websterpak/middleware.py
from django.utils.deprecation import MiddlewareMixin
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from .models import Staff
from django.http import JsonResponse
from rest_framework_simplejwt.authentication import JWTAuthentication
import logging

log = logging.getLogger(__name__)


class StaffAuthenticationMiddleware(MiddlewareMixin):
    def process_request(self, request):
        request.pharmacy = None
        request.staff = None
        
        # 1. Authenticate Pharmacy layer via JWT (Bearer token)
        try:
            jwt_auth = JWTAuthentication()
            auth_result = jwt_auth.authenticate(request)
            if auth_result is not None:
                pharmacy, token = auth_result
                request.pharmacy = pharmacy 
        except Exception as e:
            log.debug(f"Pharmacy JWT authentication failed: {e}")

        # 2. Authenticate Staff layer via secure X-Staff-Token
        staff_token = request.headers.get('X-Staff-Token') or request.META.get('HTTP_X_STAFF_TOKEN')

        if staff_token and request.pharmacy and request.pharmacy.has_authorized:
            try:
                data = signing.loads(staff_token, max_age=86400)
                
                staff_id = data.get('staff_id')
                token_pharmacy_id = data.get('pharmacy_id')

                if token_pharmacy_id and str(token_pharmacy_id) != str(request.pharmacy.id):
                    log.warning("Staff token pharmacy mismatch.")
                    return JsonResponse({"detail": "Staff token pharmacy mismatch."}, status=401)

                staff = Staff.objects.get(id=staff_id, pharmacy=request.pharmacy, is_active=True)
                request.staff = staff  

            except (BadSignature, SignatureExpired) as e:
                log.warning(f"Invalid or expired staff token signature: {e}")
                # 💡 統一在 middleware 攔截並回傳 401，讓前端可以精準導向登入頁
                return JsonResponse({"detail": "Staff token expired or invalid."}, status=401)
                
            except Staff.DoesNotExist as e:
                log.warning(f"Staff member does not exist or is inactive: {e}")
                return JsonResponse({"detail": "Staff member not found."}, status=401)
                
            except Exception as e:
                log.error(f"Unexpected error during staff token validation: {e}")
                return JsonResponse({"detail": "Authentication error."}, status=401)