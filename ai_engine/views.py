# ai_engine/views.py
import json
import logging

from django.http import StreamingHttpResponse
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


def _authorise_and_parse(request):
    """
    兩個端點共用的入口檢查：角色、prompt 長度、history 截短。

    回傳 (prompt, history, error_response)；有錯時 prompt/history 是 None。
    抽出來是因為串流與非串流必須擋掉完全一樣的東西 —— 只修一邊就會變成
    「串流端點可以繞過長度限制」這種漏洞。
    """
    staff = getattr(request, 'staff', None)
    if not request.user.has_authorized or staff is None:
        return None, None, Response(
            {'error': 'A valid staff token is required.'}, status=status.HTTP_403_FORBIDDEN
        )
    if staff.role not in CAN_VIEW_ROLE:
        return None, None, Response(
            {'error': 'Your role is not allowed to use the AI assistant.'},
            status=status.HTTP_403_FORBIDDEN,
        )

    prompt = request.data.get('prompt', '')

    if not isinstance(prompt, str) or not prompt.strip():
        return None, None, Response(
            {'error': 'Prompt content is required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    prompt = prompt.strip()

    if len(prompt) > MAX_PROMPT_CHARS:
        return None, None, Response(
            {
                'error': (
                    f'Your question is too long. Please keep it under '
                    f'{MAX_PROMPT_CHARS} characters.'
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    return prompt, _clean_history(request.data.get('history')), None


def _sse(payload, event=None):
    """一則 server-sent event。payload 一律經過 JSON 編碼，答案裡的換行不會破壞格式。"""
    head = '' if event is None else f'event: {event}\n'
    return f"{head}data: {json.dumps(payload, ensure_ascii=False)}\n\n"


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
        # 這些只在真的呼叫 AI 時才需要。ai_engine.urls 會在啟動時 import 這個
        # view，所以放在 module level 等於每個 gunicorn worker 一啟動就背著整組
        # AI SDK（實測 43 MB）。放在這裡，只有真的問問題時才載入。
        from google.genai.errors import APIError
        from .services import AIProviderError, AIQuotaExceeded, HybridAIService
        
        try:
            prompt, history, error_response = _authorise_and_parse(request)
            if error_response is not None:
                return error_response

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

class AskAIStreamView(APIView):
    """
    POST /api/ai/ask/stream/

    跟 /ai/ask/ 收一樣的東西、給一樣的答案，差別是答案邊產生邊送：第一個字
    通常 1 秒內就出現在畫面上，不用等模型把整段話講完。

    事件格式（text/event-stream）：
      data: {"text": "..."}            一次增量
      event: done  / data {}           正常結束
      event: error / data {"error": "...", "status": 429|502|500}

    HTTP 狀態碼在第一個 byte 送出去時就已經是 200，所以之後的錯誤只能塞在流
    裡面；前端用 data.status 決定要顯示哪一種訊息。
    """
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'ai_ask'

    def post(self, request):
        from google.genai.errors import APIError
        from .services import AIProviderError, AIQuotaExceeded, HybridAIService

        prompt, history, error_response = _authorise_and_parse(request)
        if error_response is not None:
            return error_response

        ai_service = HybridAIService(request=request)

        def event_stream():
            # 生成器要等 response 被迭代才開始跑，所以上面的 403/400 還是正常的
            # JSON 回應；下面這些錯誤發生時狀態碼早就送出去了，只能放進流裡。
            try:
                for piece in ai_service.stream_ai_with_tools(prompt, history=history):
                    yield _sse({'text': piece})
            except AIQuotaExceeded as e:
                payload = {'error': str(e), 'status': status.HTTP_429_TOO_MANY_REQUESTS}
                if e.retry_after:
                    payload['retry_after'] = int(e.retry_after)
                yield _sse(payload, event='error')
            except AIProviderError as e:
                yield _sse(
                    {'error': str(e), 'status': status.HTTP_502_BAD_GATEWAY},
                    event='error',
                )
            except APIError as e:
                log.exception("AI stream hit a Google GenAI error")
                if getattr(e, 'code', None) == 429:
                    yield _sse(
                        {
                            'error': 'AI service quota exceeded. Please try again later.',
                            'status': status.HTTP_429_TOO_MANY_REQUESTS,
                        },
                        event='error',
                    )
                else:
                    yield _sse(
                        {
                            'error': f"AI API Error: {str(e)}",
                            'status': status.HTTP_500_INTERNAL_SERVER_ERROR,
                        },
                        event='error',
                    )
            except Exception:
                log.exception("AI stream crashed")
                yield _sse(
                    {
                        'error': 'An unexpected system error occurred.',
                        'status': status.HTTP_500_INTERNAL_SERVER_ERROR,
                    },
                    event='error',
                )
            else:
                yield _sse({}, event='done')

        response = StreamingHttpResponse(event_stream(), content_type='text/event-stream')
        # 中間層（gzip、proxy）如果把整段先緩衝起來再送，串流就白做了。
        response['Cache-Control'] = 'no-cache'
        response['X-Accel-Buffering'] = 'no'
        return response
