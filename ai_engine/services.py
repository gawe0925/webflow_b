# ai_engine/services.py
import os
import json
import logging
import re
import time
from google import genai
from openai import OpenAI, APIStatusError
from google.genai import types
from google.genai.errors import APIError
from .tools import *
from .prompts import SYSTEM_PROMPT
from langsmith import traceable
from langsmith.wrappers import wrap_openai
from pydantic import ValidationError

log = logging.getLogger(__name__)


class AIQuotaExceeded(Exception):
    """Every provider is rate limited or out of credit."""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class AIProviderError(Exception):
    """Every provider failed for a reason that is not quota related."""


# Groq 免費層的額度是「每個 model 各自計算」，所以 429 時換 model 等於換一份
# 新額度（同一個帳號、同一把 key，符合 Groq 的 Acceptable Use Policy）。
GROQ_MODEL_CHAIN = ("openai/gpt-oss-120b", "openai/gpt-oss-20b")

# 一題最多允許幾輪 tool call。用 for 寫死上限，結構上不可能無限迴圈。
GROQ_MAX_TURNS = 5

# 單次呼叫的輸出上限與 timeout。600 裝不下 25 列的清單答案（約 1,100
# tokens），會變成答案被切一半；1,200 足以覆蓋一頁清單又不至於吃掉整個 TPM。
GROQ_MAX_COMPLETION_TOKENS = 1200
GROQ_REQUEST_TIMEOUT = 25

# Gemini 備援：輪數寫死，避免 function_call 互相踢皮球時無限迴圈。
GEMINI_MAX_TURNS = 3
GEMINI_REQUEST_TIMEOUT_MS = 25000

# PII 檢查只需要一小段 JSON，給 512 已經很寬鬆。
PII_MAX_COMPLETION_TOKENS = 512

# 一題的總時間預算（秒）。單次呼叫的 timeout 乘上 model 數與輪數，理論上限可以到
# 250 秒以上（25s x 2 model x 5 輪，再加 Gemini 每把 key 25s），但 gunicorn 的
# --timeout 只有 120 秒 —— 超過就是 worker 被砍、使用者拿到 502。
# 所以這裡畫一條整體的線，用完就主動放棄。
AI_TOTAL_BUDGET_SECONDS = 45


class AIBudgetExceeded(AIProviderError):
    """整題超過時間預算，主動放棄，讓 web 請求早點結束（不要被 gunicorn 砍）。"""


_BUDGET_MESSAGE = (
    "Artie is taking too long right now. Please try again, or ask a shorter question."
)


def _budget_exceeded():
    """同一段訊息重複四次會漂移，統一在這裡產生。"""
    return AIBudgetExceeded(_BUDGET_MESSAGE)


class _GroqRateLimited(Exception):
    """這個 model 的額度用完（429）。換下一個 model 還有機會。"""

    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class _GroqFailed(Exception):
    """這個 model 這次答不出來（5xx、格式錯、工具繞不出結論），但不是額度問題。"""


def _parse_duration(raw):
    """解析 "53.032s" / "5m45.6s" / "1h2m" 這類時間字串。"""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None

    try:
        return max(1, int(round(float(text.rstrip("s")))))
    except ValueError:
        pass

    total = 0.0
    matched = False
    for value, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", text):
        matched = True
        total += float(value) * {"h": 3600, "m": 60, "s": 1}[unit]
    return max(1, int(round(total))) if matched else None


def _retry_after_seconds(error):
    """
    retry-after 優先；其次是「request 額度」的重置時間。

    舊版第二順位讀 x-ratelimit-reset-tokens（例如 53 秒），但真正卡住的
    往往是 RPD（要等好幾小時），前端只會顯示「等一分鐘」然後再撞一次 429。
    """
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None) or {}
    for header in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        seconds = _parse_duration(headers.get(header))
        if seconds:
            return seconds
    return None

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

def _strip_schema_titles(node):
    """
    遞迴移除 Pydantic 自動產生的 "title"（例如 "Is Overdue"）。

    那只是 JSON Schema 給人看的標籤，模型判斷欄位語意靠的是 description，
    留著等於每次請求都白送十幾個標籤的 token。驗證完全不受影響 —— 型別檢查
    是 Python 端用原來的 Pydantic model 做的，跟送出去的 schema 無關。
    """
    if isinstance(node, dict):
        return {
            key: _strip_schema_titles(value)
            for key, value in node.items()
            if key != "title"
        }
    if isinstance(node, list):
        return [_strip_schema_titles(item) for item in node]
    return node


def get_groq_tools_definition():
    """
    Dynamically generates the tools schema list for LLM from the TOOL_REGISTRY.
    No more manual JSON maintenance!
    """
    tools = []
    for tool_name, config in TOOL_REGISTRY.items():
        pydantic_schema = _strip_schema_titles(config["schema"].model_json_schema())

        # 不要把每個屬性都硬塞進 required。那是 OpenAI strict mode 的要求，
        # 而我們的 tool 沒有開 strict；硬塞之後模型只要省略一個 Optional 欄位
        # （例如只傳 is_overdue），Groq 就會回 400 tool_use_failed:
        # "missing properties: ..."，而且 model chain 裡的每個 model 用同一份
        # schema，所以會全滅 —— 這就是「複雜問題偶爾整個掛掉」的主因。

        tool_def = {
            "type": "function",
            "function": {
                "name": tool_name,
                "description": config["description"],
                # "strict": True, # Enables the Strict Structured Output mode for this tool
                "parameters": pydantic_schema
            }
        }
        tools.append(tool_def)
    return tools

# =================================================================================

import copy

def clean_schema_to_gemini_spec(schema: dict) -> dict:
    """
    Recursively cleans Pydantic JSON Schema to match strict Gemini API specifications:
    1. Flattens 'anyOf': [{'type': 'X'}, {'type': 'null'}] into 'type': 'X' and converts to uppercase.
    2. Removes fields unsupported by Gemini (e.g., 'title', 'additionalProperties', 'strict', 'default').
    """
    if not isinstance(schema, dict):
        return schema

    cleaned = {}
    
    # Handle type field (Gemini SDK strictly requires uppercase: STRING, INTEGER, BOOLEAN, OBJECT)
    if "type" in schema and isinstance(schema["type"], str):
        type_map = {"string": "STRING", "integer": "INTEGER", "boolean": "BOOLEAN", "object": "OBJECT"}
        cleaned["type"] = type_map.get(schema["type"].lower(), schema["type"].upper())

    for key, value in schema.items():
        # 1. Strictly filter out OpenAI/Groq specific or redundant fields that cause Gemini validation failure
        if key in ["title", "additionalProperties", "strict", "default", "type"]:
            continue

        # 2. Flatten anyOf array generated by Pydantic for Optional fields
        if key == "anyOf" and isinstance(value, list):
            non_null_types = [item["type"] for item in value if isinstance(item, dict) and item.get("type") != "null"]
            if non_null_types:
                raw_type = non_null_types[0].lower()
                type_map = {"string": "STRING", "integer": "INTEGER", "boolean": "BOOLEAN", "object": "OBJECT"}
                cleaned["type"] = type_map.get(raw_type, raw_type.upper())
            continue

        # 3. Recursively clean nested properties and child fields
        if isinstance(value, dict):
            cleaned[key] = clean_schema_to_gemini_spec(value)
        elif isinstance(value, list):
            cleaned[key] = [clean_schema_to_gemini_spec(item) if isinstance(item, dict) else item for item in value]
        else:
            cleaned[key] = value

    return cleaned


def get_gemini_tools_definition():
    """
    Dynamically converts Groq/OpenAI tool definitions into Gemini SDK strongly-typed objects
    without using the vulnerable from_dict method.
    """
    standard_tools = get_groq_tools_definition()
    gemini_tools = []
    
    for tool in standard_tools:
        func_def = copy.deepcopy(tool["function"])
        
        # Get the cleaned parameters dictionary that 100% conforms to Gemini specs
        raw_params = func_def.get("parameters", {})
        cleaned_params = clean_schema_to_gemini_spec(raw_params)
        
        try:
            # Construct using SDK native types.FunctionDeclaration to bypass from_dict deserialization issues
            gemini_func = types.FunctionDeclaration(
                name=func_def["name"],
                description=func_def["description"],
                parameters=types.Schema(**cleaned_params)  # Unpack cleaned dictionary into Schema kwargs
            )
            
            # Wrap inside the final Tool object
            gemini_tool = types.Tool(function_declarations=[gemini_func])
            gemini_tools.append(gemini_tool)
            
        except Exception as e:
            log.error("Failed to construct Gemini tool object for %s: %s", func_def.get("name"), e)
            raise e
            
    return gemini_tools

# =================================================================================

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
        self.request = request
        self.model_name = "gemini-3.6-flash"

        # 兩個 provider 的 client 都延後到真正要用時才建立。舊版在 __init__
        # 就 genai.Client(api_key=...)，GEMINI_API_KEY 沒設時會在建構階段丟
        # ValueError —— 明明只是備援，卻讓可用的 Groq 也一起 500。
        self._groq_api_key = os.getenv("GROQ_API_KEY")
        self._groq_client = None

    @property
    def groq_client(self):
        if self._groq_client is None:
            if not self._groq_api_key:
                raise AIProviderError(
                    "The AI provider is not configured (missing GROQ_API_KEY)."
                )
            client = OpenAI(
                base_url="https://api.groq.com/openai/v1",
                api_key=self._groq_api_key,
                timeout=GROQ_REQUEST_TIMEOUT,
                max_retries=0,
            )
            # wrap_openai 只加觀測層，不改回傳型別 —— with_raw_response 仍可用，
            # 所以 token 成本會出現在 LangSmith 的 llm run 上。沒設 key 就不包，
            # 免得每次呼叫都送失敗的 ingest 請求。
            if os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY"):
                client = wrap_openai(client)
            self._groq_client = client
        return self._groq_client

    @traceable(name="webflow_ai_agent")
    def ask_ai_with_tools(self, prompt: str, history=None) -> str:

        pharmacy = self.request.user
        staff = self.request.staff

        groq_error = None
        groq_retry_after = None
        # 只有在「每一個 model 都是 429」時，才算額度用完。只要有任何一個是非
        # 429 的失敗，後面的錯誤訊息就不該說成用量爆掉。
        groq_rate_limited = True
        deadline = time.monotonic() + AI_TOTAL_BUDGET_SECONDS

        for model_name in GROQ_MODEL_CHAIN:
            if time.monotonic() >= deadline:
                break
            try:
                return self._ask_with_groq(model_name, prompt, pharmacy, staff, history,
                                           deadline=deadline)
            except AIBudgetExceeded:
                raise
            except _GroqRateLimited as e:
                groq_error = str(e)
                groq_retry_after = e.retry_after
                log.warning("Groq rate limited on %s — switching to next model.", model_name)
            except _GroqFailed as e:
                groq_error = str(e)
                groq_rate_limited = False
                log.error("%s — switching to next model.", groq_error)
            except Exception as e:
                groq_error = f"Groq unexpected error: {type(e).__name__}: {e}"
                groq_rate_limited = False
                log.exception("%s — switching to next model.", groq_error)

        log.error("Every Groq model failed. Last Groq error: %s", groq_error)

        # 預算用完就別再指望 Gemini（沒設 key 時下面會先丟「額度用完」，會蓋掉真正原因）
        if time.monotonic() >= deadline:
            raise _budget_exceeded()

        # --- 第二階段：Groq 失敗後，啟動 Gemini 多金鑰輪替備援 ---
        # 拿到你剛才寫的動態 Gemini key list
        gemini_keys = load_api_keys_dynamically()

        if not gemini_keys:
            log.error("No Gemini backup keys configured. Last error: %s", groq_error)
            raise AIQuotaExceeded(
                "Artie has hit the AI usage limit. Please wait about a minute and try again.",
                retry_after=groq_retry_after,
            )

        gemini_tools_list = get_gemini_tools_definition()

        answer = None
        gemini_errors = []
        gemini_quota_exhausted = False

        for index, api_key in enumerate(gemini_keys):
            remaining = deadline - time.monotonic()
            if remaining <= 3:
                raise _budget_exceeded()
            try:
                # 1. 用當下的 api_key 初始化 Gemini Client
                client = genai.Client(
                    api_key=api_key,
                    http_options=types.HttpOptions(
                        timeout=min(GEMINI_REQUEST_TIMEOUT_MS, max(3000, int(remaining * 1000))),
                    ),
                )

                config = types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    tools=gemini_tools_list,
                )

                gemini_history = [
                    types.Content(
                        role="user" if turn["role"] == "user" else "model",
                        parts=[types.Part(text=turn["content"])],
                    )
                    for turn in (history or [])
                ]

                chat = client.chats.create(
                    model=self.model_name,
                    config=config,
                    history=gemini_history,
                )

                response = chat.send_message(prompt)

                # 輪數寫死；每個 function_call 都一定要有對應的 response，
                # 否則下一輪的 part 數量對不上。
                for _ in range(GEMINI_MAX_TURNS):
                    if not response.function_calls:
                        break
                    # 每一輪都要重檢：client 的 timeout 是建立時算的，不會跟著縮短
                    if time.monotonic() >= deadline:
                        raise _budget_exceeded()
                    tool_responses = [
                        self._gemini_tool_response(function_call, pharmacy, staff)
                        for function_call in response.function_calls
                    ]
                    response = chat.send_message(tool_responses)

                text = (response.text or "").strip()
                if text:
                    answer = text
                    break
                gemini_errors.append("Gemini returned an empty answer.")

            except AIBudgetExceeded:
                # 不能讓下面的 except Exception 把它吃掉變成「這把 key 失敗」
                raise
            except APIError as gemini_e:
                # 429 (rate limit) 與 402 (credits depleted) 都代表這把 Key 沒額度了
                code = getattr(gemini_e, "code", None)
                gemini_errors.append(f"Gemini error (code {code}): {str(gemini_e)[:300]}")
                if code in (402, 429) or "RESOURCE_EXHAUSTED" in str(gemini_e):
                    gemini_quota_exhausted = True
                    log.warning("Gemini key index %s has no quota left (code %s), trying next key...", index, code)
                else:
                    log.error("Gemini error with key %s: %s", index, gemini_e)
            except Exception as ex:
                gemini_errors.append(f"Gemini unexpected error: {type(ex).__name__}: {ex}")
                log.error("Unexpected Gemini error: %s", ex)

        if answer is not None:
            return answer

        # --- 第三階段：如果 Groq 爆了，且 Gemini 所有 Key 也都輪完一輪還是失敗 ---
        detail = " | ".join([groq_error] + gemini_errors[-2:])
        log.error("AI ask failed on every provider: %s", detail)

        if time.monotonic() >= deadline:
            raise _budget_exceeded()

        if groq_rate_limited or gemini_quota_exhausted:
            raise AIQuotaExceeded(
                "Artie has hit the AI usage limit. Please wait about a minute and try again.",
                retry_after=groq_retry_after,
            )

        raise AIProviderError(
            "Artie could not reach the AI service just now. Please try again shortly."
        )
    
    def _ask_with_groq(self, model_name, prompt, pharmacy, staff, history, deadline):
        """
        用單一個 model 把一題答完，答不出來就丟例外讓外層換 model。

        messages 每次都從乾淨的 system + user 開始，而 SYSTEM_PROMPT 與 tools
        schema 都是固定字串 —— 這正好是 Groq prompt cache 的前綴，所以第二輪
        之後的 cached tokens 不計入 TPM/TPD。前綴一旦塞入日期、藥局名稱這種
        動態內容，cache 就會永遠 miss。
        """
        # 前綴固定 (system + tools) 才吃得到 prompt cache；history 是使用者
        # 這一輪對話的上下文，長度由 views 那一層先截好。
        turns = list(history or [])
        if (
            turns
            and turns[-1].get("role") == "user"
            and turns[-1].get("content", "").strip() == prompt.strip()
        ):
            turns.pop()

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend({"role": turn["role"], "content": turn["content"]} for turn in turns)
        messages.append({"role": "user", "content": prompt})
        tools = get_groq_tools_definition()

        for turn in range(1, GROQ_MAX_TURNS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 3:
                raise _budget_exceeded()
            # 單輪不能超過整題剩下的時間，否則一輪就把預算吃光
            call_timeout = min(GROQ_REQUEST_TIMEOUT, max(3, int(remaining)))
            response = self._groq_chat(model_name, messages, tools, timeout=call_timeout)
            message = response.choices[0].message

            # 沒有 tool call 就代表它要講答案了
            if not message.tool_calls:
                content = (message.content or "").strip()
                if not content:
                    raise _GroqFailed(f"{model_name} returned an empty answer (turn {turn}).")
                log.debug("Groq answered on turn %s using %s.", turn, model_name)
                return content

            messages.append(message)

            for tool_call in message.tool_calls:
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": self._run_tool(tool_call, pharmacy, staff),
                })

        raise _GroqFailed(
            f"{model_name} used {GROQ_MAX_TURNS} tool turns without a final answer."
        )

    def _groq_chat(self, model_name, messages, tools, timeout=GROQ_REQUEST_TIMEOUT):
        """單次呼叫 Groq：把 HTTP 錯誤轉成內部例外，並記錄 prompt cache 命中量。"""
        try:
            # 用 with_raw_response 才拿得到 x-ratelimit-* 標頭（剩餘額度）；
            # .parse() 之後的回傳跟一般 create() 完全一樣。
            raw_response = self.groq_client.chat.completions.with_raw_response.create(
                model=model_name,
                max_completion_tokens=GROQ_MAX_COMPLETION_TOKENS,
                reasoning_effort="low",
                timeout=timeout,
                messages=messages,
                tools=tools,
                temperature=0.2,
            )
        except APIStatusError as e:
            if e.status_code == 429:
                raise _GroqRateLimited(
                    f"{model_name}: HTTP 429 — {e.message}",
                    retry_after=_retry_after_seconds(e),
                ) from e
            raise _GroqFailed(f"{model_name}: HTTP {e.status_code} — {e.message}") from e

        response = raw_response.parse()
        choice = response.choices[0] if response.choices else None
        if choice is not None and choice.finish_reason == "length":
            # 被輸出上限切斷的答案不能當成完整答案回給使用者
            raise _GroqFailed(
                f"{model_name}: hit the {GROQ_MAX_COMPLETION_TOKENS}-token output cap mid-answer."
            )

        usage = getattr(response, "usage", None)
        if usage:
            details = getattr(usage, "prompt_tokens_details", None)
            # 沒命中快取時 Groq 會把整個 prompt_tokens_details 設成 null（不是
            # cached_tokens=0），直接 log 會變成 cached=None，看起來像「額度
            # 資訊沒回報」。這裡統一成 0，才分得出「miss」與「沒給」。
            cached = getattr(details, "cached_tokens", None) or 0
            # Groq 的 x-ratelimit-remaining-tokens 是「每分鐘」窗口（TPM），
            # remaining-requests 是最吃緊的那個窗口；每日 TPD 只能看 Console。
            log.info(
                "groq usage model=%s prompt=%s cached=%s completion=%s "
                "req_left=%s tok_left=%s",
                model_name,
                usage.prompt_tokens,
                cached,
                usage.completion_tokens,
                raw_response.headers.get("x-ratelimit-remaining-requests"),
                raw_response.headers.get("x-ratelimit-remaining-tokens"),
            )
        log.info("groq finish_reason=%s", getattr(choice, "finish_reason", None))
        return response

    def _run_tool(self, tool_call, pharmacy, staff):
        """執行一次工具呼叫。任何失敗都只回錯誤字串給模型，不讓整題跟著掛掉。"""
        func_name = tool_call.function.name
        tool_info = TOOL_REGISTRY.get(func_name)

        if not tool_info:
            # 一定要回一則 tool 訊息，否則下一輪缺少 tool_call_id，Groq 會回 400。
            return f"Error: Tool '{func_name}' not registered."

        try:
            raw_args = json.loads(tool_call.function.arguments)
            args = tool_info["schema"](**raw_args)
            result = tool_info["func"](pharmacy=pharmacy, staff=staff, **args.model_dump())
        except json.JSONDecodeError:
            return "Error: Invalid JSON arguments returned by AI."
        except ValidationError as ve:
            return f"Validation Error for {func_name}: {ve}"
        except Exception as e:
            log.exception("Tool %s failed", func_name)
            return f"Execution Error in {func_name}: {type(e).__name__}: {e}"

        if isinstance(result, str):
            return result
        # json.dumps 比 str() 更省 token，也讓模型看到標準 JSON
        return json.dumps(result, default=str, ensure_ascii=False)

    def _gemini_tool_response(self, function_call, pharmacy, staff):
        """把一次 Gemini function_call 轉成 function_response part。"""
        func_name = function_call.name or "unknown"
        tool_info = TOOL_REGISTRY.get(func_name)

        if not tool_info:
            return types.Part.from_function_response(
                name=func_name,
                response={"result": f"Error: Tool '{func_name}' not registered."},
            )

        try:
            args = tool_info["schema"](**(function_call.args or {}))
            raw = tool_info["func"](pharmacy=pharmacy, staff=staff, **args.model_dump())
            result = raw if isinstance(raw, str) else json.dumps(raw, default=str, ensure_ascii=False)
        except ValidationError as ve:
            result = f"Validation Error for {func_name}: {ve}"
        except Exception as e:
            log.exception("Gemini tool %s failed", func_name)
            result = f"Execution Error in {func_name}: {type(e).__name__}: {e}"

        return types.Part.from_function_response(name=func_name, response={"result": result})

    def check_pii_content(self, content_str: str):
        """
        Send decrypted content to AI for PII / sensitive content verification.
        """

        system_prompt = (
            "You are a strict medical information security and PII auditor for a pharmacy system. "
            "Your job is to inspect user-submitted content and attachments for privacy violations.\n\n"
            "### ALLOWED (Safe and Acceptable):\n"
            "- Internal system identifiers, operational codes, or randomized patient codes (e.g., patient_code: B12, weekly_supply=2, status=collected). "
            "These are internal references and do NOT reveal real identities on their own.\n"
            "- General medical terminology, medication names, dosages, and non-identifiable clinical data.\n\n"
            "### STRICTLY FORBIDDEN (Must be flagged as unsafe): \n"
            "- Raw, unmasked sensitive personal information: real full names, preferred names/nicknames, phone numbers, home addresses, national ID numbers, and email addresses.\n"
            "- Contextual clues that can uniquely identify a specific individual (e.g., a long string of digits resembling a phone number, specific unique life events tied to a location, or identifiable descriptions even within a hospital context).\n\n"
            "Enforce security standards strictly, but allow routine operational data."
        )
        
        prompt = f"Please inspect the following content:\n{content_str}"

        messages = [
                {
                    "role": "system", 
                    "content": (
                        f"{system_prompt}\n\n"
                        "You must output your response as a valid JSON object matching this exact schema: "
                        "{\"is_safe\": boolean, \"reason\": string}."
                    )
                },
                {"role": "user", "content": prompt}
            ]

        response_text = None
        pii_error = None
        pii_rate_limited = True

        # 附件審查同樣要有上限：2 個 model x 25 秒，加上解密與 OCR，
        # 最壞會把上傳請求拖到逼近 gunicorn 的 120 秒。
        deadline = time.monotonic() + AI_TOTAL_BUDGET_SECONDS

        for model_name in GROQ_MODEL_CHAIN:
            remaining = deadline - time.monotonic()
            if remaining <= 3:
                raise _budget_exceeded()
            try:
                response = self.groq_client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    temperature=0.0,
                    response_format={"type": "json_object"},
                    max_completion_tokens=PII_MAX_COMPLETION_TOKENS,
                    reasoning_effort="low",
                    timeout=min(GROQ_REQUEST_TIMEOUT, max(3, int(remaining))),
                )
                response_text = response.choices[0].message.content
                break
            except APIStatusError as e:
                pii_error = f"{model_name}: HTTP {e.status_code} — {e.message}"
                if e.status_code != 429:
                    pii_rate_limited = False
                log.error("PII check failed on %s: %s", model_name, pii_error)
            except Exception as e:
                pii_error = f"{model_name}: {type(e).__name__}: {e}"
                pii_rate_limited = False
                log.error("PII check failed on %s: %s", model_name, pii_error)

        if not response_text:
            if time.monotonic() >= deadline:
                raise _budget_exceeded()
            # 打不到模型 ≠ 內容違規。原本一律回 is_safe=False 會讓使用者看到
            # 「你的附件不安全」，實際上只是暫時沒有額度。
            log.error("PII check unavailable: %s", pii_error)
            if pii_rate_limited:
                raise AIQuotaExceeded(
                    "Artie has hit the AI usage limit while checking the attachment. "
                    "Please try again in a minute."
                )
            raise AIProviderError(
                "Artie could not verify the attachment just now. Please try again shortly."
            )

        try:
            raw_dict = json.loads(response_text)
            return PIICheckResult(**raw_dict).model_dump()
        except json.JSONDecodeError:
            return {
                "is_safe": False,
                "reason": "Error: Invalid JSON format returned by Groq."
            }
        except ValidationError as ve:
            return {
                "is_safe": False,
                "reason": f"Validation Error: {str(ve)}"
            }