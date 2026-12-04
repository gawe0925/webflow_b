# ai_engine/views.py
import logging
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from .tools import CAN_VIEW_ROLE
from rest_framework.permissions import IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle

log = logging.getLogger(__name__)

# 一句問題的長度上限：再長就會直接撞上 Groq 的 8,000 TPM，白花一次 request。
MAX_PROMPT_CHARS = 2000

# history 只收最近幾輪、每輪截短，避免每輪重送的 tools schema 之外再多帶一堆字。
MAX_HISTORY_MESSAGES = 4
MAX_HISTORY_CHARS = 300


def _clean_history(raw):
    """history 是瀏覽器送來的，不能原封不動塞進 prompt。"""
    if not isinstance(raw, list):
        return []

    turns = []
    for item in raw[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(item, dict):
            continue

        role = item.get('role')
        content = item.get('content')

        if role not in ('user', 'assistant') or not isinstance(content, str):
            continue

        content = ' '.join(content.split())
        if not content:
            continue

        if len(content) > MAX_HISTORY_CHARS:
            content = content[:MAX_HISTORY_CHARS].rstrip() + '…'

        turns.append({'role': role, 'content': content})

    return turns


class AskAIView(APIView):
    """
    POST /api/ai/ask/
    Endpoint to receive user prompt, process it via Gemini AI with function calling,
    and return the final natural language answer.
    """
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'ai_ask'

    def post(self, request):
        staff = getattr(request, 'staff', None)
        if not request.user.has_authorized or staff is None:
            return Response({'error': 'A valid staff token is required.'}, status=403)
        if staff.role not in CAN_VIEW_ROLE:
            return Response({'error': 'Your role is not allowed to use the AI assistant.'}, status=403)

        # 這些只在真的呼叫 AI 時才需要。ai_engine.urls 會在啟動時 import 這個
        # view，所以放在 module level 等於每個 gunicorn worker 一啟動就背著整組
        # AI SDK（實測 43 MB）。放在這裡，只有真的問問題時才載入。
        from google.genai.errors import APIError
        from .services import AIProviderError, AIQuotaExceeded, HybridAIService
        
        try:
            prompt = request.data.get('prompt', '')

            if not isinstance(prompt, str) or not prompt.strip():
                return Response(
                    {'error': 'Prompt content is required.'},
                    status=status.HTTP_400_BAD_REQUEST
                )

            prompt = prompt.strip()

            if len(prompt) > MAX_PROMPT_CHARS:
                return Response(
                    {
                        'error': (
                            f'Your question is too long. Please keep it under '
                            f'{MAX_PROMPT_CHARS} characters.'
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST
                )

            history = _clean_history(request.data.get('history'))

            # Execute AI Service logic
            ai_service = HybridAIService(request=request)
            answer = ai_service.ask_ai_with_tools(prompt, history=history)
            
            return Response({
                'prompt': prompt,
                'answer': answer
            }, status=status.HTTP_200_OK)
        
        except AIQuotaExceeded as e:
            response = Response(
                {"error": str(e)},
                status=status.HTTP_429_TOO_MANY_REQUESTS
            )
            if e.retry_after:
                response["Retry-After"] = str(int(e.retry_after))
            return response

        except AIProviderError as e:
            return Response(
                {"error": str(e)},
                status=status.HTTP_502_BAD_GATEWAY
            )

        except APIError as e:
            # Handle Google GenAI specific API errors
            if getattr(e, 'code', None) == 429:
                return Response(
                    {"error": "AI service quota exceeded. Please try again later."}, 
                    status=status.HTTP_429_TOO_MANY_REQUESTS
                )
            return Response(
                {"error": f"AI API Error: {str(e)}"}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
            
        except Exception as e:
            # Catch all unhandled unexpected exceptions
            log.exception("AI ask crashed")
            return Response(
                {"error": "An unexpected system error occurred."}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )