from langchain_core.tools import tool


@tool
def calculator(expression: str) -> str:
    """수학 표현식을 계산합니다. 예: '100 + 200', '(50 * 3) / 2', '2 ** 10', '100 % 7'"""
    try:
        allowed = set("0123456789+-*/().% ")
        if not all(c in allowed for c in expression):
            return "오류: 허용되지 않는 문자가 포함되어 있습니다. 숫자와 +, -, *, /, (, ), **, % 만 사용하세요."
        result = eval(expression)  # noqa: S307 — expression is validated above
        return f"{expression} = {result}"
    except ZeroDivisionError:
        return "오류: 0으로 나눌 수 없습니다."
    except Exception as e:
        return f"계산 오류: {e}"
