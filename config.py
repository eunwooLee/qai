"""테스트용 config — 실제 운영 시 환경변수 또는 별도 설정 파일로 대체"""
import os
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# LLM API 설정
API_BASE_URL      = os.getenv("API_BASE_URL",      "https://api.openai.com/v1")
CREDENTIAL_KEY    = os.getenv("CREDENTIAL_KEY",    "test-credential-key")
LLM_MODEL         = os.getenv("LLM_MODEL",         "gpt-4o")
SEND_SYSTEM_NAME  = os.getenv("SEND_SYSTEM_NAME",  "QAI-TEST")
USER_ID           = os.getenv("USER_ID",           "test-user")
