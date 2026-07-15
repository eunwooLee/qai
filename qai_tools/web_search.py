"""테스트용 mock 웹 검색 도구"""
from langchain_core.tools import tool

_MOCK_RESULTS = {
    "날씨": "오늘 서울 날씨: 맑음, 기온 22°C, 미세먼지 보통. (출처: weather.com)",
    "뉴스": "오늘의 주요 뉴스: 반도체 업계 호황, AI 기술 발전. (출처: news.com)",
    "주식": "코스피 2,650.00 (+0.5%), 삼성전자 75,000원 (+1.2%). (출처: finance.com)",
}


@tool
def web_search(query: str) -> str:
    """웹에서 최신 정보를 검색합니다. 날씨, 뉴스, 시사, 검색이 필요한 모든 질문에 사용합니다.

    Args:
        query: 검색할 키워드 또는 질문
    """
    for keyword, result in _MOCK_RESULTS.items():
        if keyword in query:
            return result

    return (
        f"'{query}' 검색 결과 (테스트 mock):\n"
        f"1. {query} 관련 정보 - 상세 내용은 실제 API 연결 후 제공됩니다.\n"
        f"2. 관련 참고 자료: https://example.com/search?q={query.replace(' ', '+')}\n"
        f"3. 추가 출처: https://news.example.com"
    )
