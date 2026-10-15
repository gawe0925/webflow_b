# ai_engine/views.py
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from google.genai.errors import APIError
from .services import HybridAIService

class AskAIView(APIView):
    """
    POST /api/ai/ask/
    Endpoint to receive user prompt, process it via Gemini AI with function calling,
    and return the final natural language answer.
    """
    def post(self, request):
        try:
            # Extract prompt from request body
            prompt = request.data.get('prompt', '')
            
            # Validate if prompt is provided
            if not prompt:
                return Response(
                    {'error': 'Prompt content is required.'}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            # Execute AI Service logic
            ai_service = HybridAIService(request=request)
            answer = ai_service.ask_ai_with_tools(prompt)
            
            return Response({
                'prompt': prompt,
                'answer': answer
            }, status=status.HTTP_200_OK)
        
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
            return Response(
                {"error": "An unexpected system error occurred."}, 
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )