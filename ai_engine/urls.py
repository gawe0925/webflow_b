# ai_engine/urls.py
from django.urls import path
from .views import AskAIStreamView, AskAIView

urlpatterns = [
    path('ask/', AskAIView.as_view(), name='ai-ask'),
    # 同一題的串流版：邊產生邊送，前端先看到字再慢慢補完。
    path('ask/stream/', AskAIStreamView.as_view(), name='ai-ask-stream'),
]
