# ai_engine/services.py
import os
import logging
from google import genai
from google.genai import types
from google.genai.errors import APIError
from .tools import search_websterpaks
from .prompts import SYSTEM_PROMPT

logger = logging.getLogger(__name__)

class GeminiService:
    """
    Service layer handling interaction with Gemini AI API and Function Calling tools.
    """
    def __init__(self):
        # Initialize Client (automatically retrieves GEMINI_API_KEY from environment variables)
        api_key = os.getenv("GEMINI_API_KEY")
        self.client = genai.Client(api_key=api_key)
        self.model_name = "gemini-3.6-flash"

    def ask_ai_with_tools(self, prompt: str) -> str:
        """
        Processes user query through Gemini AI with registered Function Calling tools.
        """
        my_tools = [search_websterpaks]

        # 1. Configure Config: Include System Instruction and Available Tools
        config = types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,  # Inject field dictionary and business rules
            tools=my_tools,                     # Provide callable Python function list
            temperature=0.2,                   # Lower temperature for more deterministic function call arguments
        )

        try:
            # 2. Initial Request: Allow Gemini to determine if a Tool execution is needed
            response = self.client.models.generate_content(
                model=self.model_name,
                contents=prompt,
                config=config
            )

            # 3. Check if Gemini triggered Function Calls
            if response.function_calls:
                for call in response.function_calls:
                    func_name = call.name
                    func_args = call.args  # e.g., {'week_supply': 2, 'status_name': 'Pending'}

                    # 4. Execute local Python Function to fetch Django DB records
                    if func_name == "search_websterpaks":
                        tool_result = search_websterpaks(**func_args)

                        # 5. Second Request: Send complete chat history and Tool execution result back to Gemini
                        # Structure required: [1. Original User Prompt, 2. AI Function Call Request, 3. Function Response from Backend]
                        chat_history = [
                            types.Content(
                                role="user", 
                                parts=[types.Part.from_text(prompt)]
                            ),
                            response.candidates[0].content,  # Contains AI's function call request
                            types.Content(
                                role="user",
                                parts=[
                                    types.Part.from_function_response(
                                        name=func_name,
                                        response={"result": tool_result}
                                    )
                                ]
                            )
                        ]

                        final_response = self.client.models.generate_content(
                            model=self.model_name,
                            contents=chat_history,
                            config=config  # Maintain identical System Instruction rules
                        )
                        return final_response.text

            # If no Function Call was triggered, return AI text response directly
            return response.text

        except APIError as e:
            logger.error(f"Gemini API Error: {e}")
            if getattr(e, 'code', None) == 429:
                return "AI service quota limit reached. Please try again later."
            return f"AI service temporarily unavailable: {e.message}"
        except Exception as e:
            logger.error(f"Unexpected Error: {e}")
            return "An unexpected system error occurred. Please contact the administrator."