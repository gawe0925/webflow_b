# ai_engine/services.py
import os
import json
import logging
from google import genai
from openai import OpenAI, APIStatusError
from google.genai import types
from google.genai.errors import APIError
from .tools import *
from .prompts import SYSTEM_PROMPT

from pydantic import ValidationError

log = logging.getLogger(__name__)

TOOL_REGISTRY = {
    "search_websterpaks": {
        "func": search_websterpaks,
        "schema": SearchWebsterPaksArgs,
        "description": "Search patient batch records. Can filter by status, patient code, week supply, and check if batches are overdue."
    },
    "search_patients": {
        "func": search_patients,
        "schema": SearchPatientsArgs,
        "description": "Search for patient master records in the database based on keyword, pak fee status, or active status."
    },
    "search_packs": {
        "func": search_packs,
        "schema": SearchPacksArgs,
        "description": "Search for individual packs within batches using pack number, barcode, or patient code."
    }
}

def get_groq_tools_definition():
    """
    Dynamically generates the tools schema list for LLM from the TOOL_REGISTRY.
    No more manual JSON maintenance!
    """
    tools = []
    for tool_name, config in TOOL_REGISTRY.items():
        pydantic_schema = config["schema"].model_json_schema()

        if "properties" in pydantic_schema:
            pydantic_schema["required"] = list(pydantic_schema["properties"].keys())
        
        tool_def = {
            "type": "function",
            "function": {
                "name": tool_name,
                "description": config["description"],
                "strict": True, # Enables the Strict Structured Output mode for this tool
                "parameters": pydantic_schema
            }
        }
        tools.append(tool_def)
    return tools

def load_api_keys_dynamically():
    keys = []
    # 迴圈檢查從 1 到 10（或更多）有沒有被設定
    for i in range(1, 11):
        key = os.getenv(f"GEMINI_API_KEY_{i}")
        if key:
            keys.append(key.strip())
            
    # 兼容防呆：如果沒有設定帶數字的，就退回檢查傳統單一一組的 GEMINI_API_KEY
    if not keys:
        single = os.getenv("GEMINI_API_KEY")
        if single:
            keys.append(single.strip())
            
    return keys


class HybridAIService:
    """
    Service layer handling interaction with Gemini AI API and Function Calling tools.
    """

    def __init__(self, request=None):
        # Initialize Client (automatically retrieves GEMINI_API_KEY from environment variables)
        # api_key = os.getenv("GEMINI_API_KEY")
        # self.client = genai.Client(api_key=api_key)
        # self.model_name = "gemini-3.6-flash"

        self.request = request

        self.groq_client = OpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=os.getenv("GROQ_API_KEY")
        )
        self.groq_model = "llama-3.3-70b-versatile"

    def ask_ai_with_tools(self, prompt: str) -> str:
        
        max_turns = 3
        current_turn = 0
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt}
        ]
        while current_turn < max_turns:
            current_turn += 1
            my_tools = [search_websterpaks]

            try:
                response = self.groq_client.chat.completions.create(
                    model="openai/gpt-oss-120b",
                    messages=messages,
                    tools=get_groq_tools_definition(),     # 工具直接放這裡
                    temperature=0.2     # 溫度直接放這裡
                )

                response_message = response.choices[0].message
                pharmacy = self.request.user
                staff = self.request.staff

                # 檢查是否有觸發工具
                if response_message.tool_calls:
                    messages.append(response_message)

                    for tool_call in response_message.tool_calls:
                        func_name = tool_call.function.name

                        tool_info = TOOL_REGISTRY.get(func_name)
                        if not tool_info:
                            tool_result = f"Error: Tool '{func_name}' not registered."
                            continue

                        target_func = tool_info["func"]
                        validation_schema = tool_info["schema"]

                        try:
                            raw_dict = json.loads(tool_call.function.arguments)

                            args = validation_schema(**raw_dict)

                            tool_result = target_func(
                                        pharmacy=pharmacy, 
                                        staff=staff, 
                                        **args.model_dump()
                                    )

                        except json.JSONDecodeError:
                            tool_result = "Error: Invalid JSON arguments returned by AI."

                        except ValidationError as ve:
                            tool_result = f"Validation Error for {func_name}: {str(ve)}"

                        messages.append({
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": str(tool_result)
                        })

                else:
                    # 如果 AI 沒有用工具，印出它直接回傳的文字
                    print("--- AI 沒有使用工具，直接文字回答 ---")
                    print(response_message.content)
                    messages.append({"role": "assistant", "content": response_message.content})
                    return response_message.content

            except APIStatusError as e:
                # 專門捕捉來自 Groq / OpenAI 的 HTTP 狀態碼錯誤 (如 429, 400, 401, 500 等)
                print(f"Groq API error (Status {e.status_code}): {e.message}, switching to Gemini backup pool...")
                break  # 離開 Groq 的 while 迴圈，準備進入 Gemini 備援池

            except Exception as e:
                # 捕捉其他非 HTTP 的奇奇怪怪錯誤 (例如網路斷線、程式內部寫錯等)
                print(f"Groq unexpected error: {e}, switching to Gemini backup pool...")
                break
                

        # --- 第二階段：Groq 失敗後，啟動 Gemini 多金鑰輪替備援 ---
        # 拿到你剛才寫的動態 Gemini key list
        gemini_keys = load_api_keys_dynamically()
        
        if not gemini_keys:
            return "AI service is currently unavailable (Groq limit reached and no Gemini backup keys)."

        # 用 for 迴圈逐一把 Gemini 的 Key 拿出來試
        for index, api_key in enumerate(gemini_keys):
            try:
                # 1. 用當下的 api_key 初始化 Gemini Client
                client = genai.Client(api_key=api_key)
                
                # 2. 執行你原本寫好的 Gemini 邏輯 (包含 types.GenerateContentConfig 與 tool_calls)
                # ... (放你原本寫的那一大串 Gemini 程式碼) ...
                # 如果成功了就直接 return 結果！
                
            except APIError as gemini_e:
                # 檢查 Gemini 是不是也拿到 429
                if getattr(gemini_e, 'code', None) == 429 or "429" in str(gemini_e):
                    print(f"Gemini Key index {index} also hit 429, trying next key...")
                    continue  # 換下一把 Key 繼續迴圈
                else:
                    # 其他非 429 的 Gemini 錯誤
                    print(f"Gemini error with key {index}: {gemini_e}")
                    continue
            except Exception as ex:
                print(f"Unexpected Gemini error: {ex}")
                continue

        # --- 第三階段：如果 Groq 爆了，且 Gemini 所有 Key 也都輪完一輪還是失敗 ---

        return messages


            # return "All AI service quotas (Groq & Gemini Pool) have been reached. Please try again later."
            # return history_messages

    # def ask_ai_with_tools(self, prompt: str) -> str:
    #     """
    #     Processes user query through Gemini AI with registered Function Calling tools.
    #     """
    #     my_tools = [search_websterpaks]

    #     # 1. Configure Config: Include System Instruction and Available Tools
    #     config = types.GenerateContentConfig(
    #         system_instruction=SYSTEM_PROMPT,  # Inject field dictionary and business rules
    #         tools=my_tools,                     # Provide callable Python function list
    #         temperature=0.2,                   # Lower temperature for more deterministic function call arguments
    #     )

    #     try:
    #         # 2. Initial Request: Allow Gemini to determine if a Tool execution is needed
    #         response = self.client.models.generate_content(
    #             model=self.model_name,
    #             contents=prompt,
    #             config=config
    #         )

    #         # 3. Check if Gemini triggered Function Calls
    #         if response.function_calls:
    #             for call in response.function_calls:
    #                 func_name = call.name
    #                 func_args = call.args  # e.g., {'week_supply': 2, 'status_name': 'Pending'}

    #                 # 4. Execute local Python Function to fetch Django DB records
    #                 if func_name == "search_websterpaks":
    #                     tool_result = search_websterpaks(**func_args)

    #                     # 5. Second Request: Send complete chat history and Tool execution result back to Gemini
    #                     # Structure required: [1. Original User Prompt, 2. AI Function Call Request, 3. Function Response from Backend]
    #                     chat_history = [
    #                         types.Content(
    #                             role="user", 
    #                             parts=[types.Part.from_text(prompt)]
    #                         ),
    #                         response.candidates[0].content,  # Contains AI's function call request
    #                         types.Content(
    #                             role="user",
    #                             parts=[
    #                                 types.Part.from_function_response(
    #                                     name=func_name,
    #                                     response={"result": tool_result}
    #                                 )
    #                             ]
    #                         )
    #                     ]

    #                     final_response = self.client.models.generate_content(
    #                         model=self.model_name,
    #                         contents=chat_history,
    #                         config=config  # Maintain identical System Instruction rules
    #                     )
    #                     return final_response.text

    #         # If no Function Call was triggered, return AI text response directly
    #         return response.text

    #     except APIError as e:
    #         log.error(f"Gemini API Error: {e}")
    #         if getattr(e, 'code', None) == 429:
    #             return "AI service quota limit reached. Please try again later."
    #         return f"AI service temporarily unavailable: {e.message}"
    #     except Exception as e:
    #         log.error(f"Unexpected Error: {e}")
    #         return "An unexpected system error occurred. Please contact the administrator."