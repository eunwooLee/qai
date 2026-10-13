"""`args: XxxArgs` 로 받는 MCP 툴을 **펼친 인자**로 노출한다.

왜 필요한가
───────────────────────────────────────────────────────────────────────────────
툴을 `async def tool(args: XxxArgs, reference_id: str, ...)` 로 만들면 MCP 스키마가

    {"args": {"data_level": ..., "target": ...}, "reference_id": ...}

처럼 한 겹 묶인다. 그런데 LLM 은 자주 이걸 펼쳐서 보낸다 — 특히 XxxArgs 의 필드가 전부
선택(Optional)일 때(실측: quality_tmax_fdc_tttm).

    {"data_level": "SUMMARY_LINE", "reference_id": ...}

그러면 툴이 돌기도 전에 MCP 서버가 거절한다:

    Invalid arguments for tool '...': missing_argument ('args',) /
                                      unexpected_keyword_argument ('data_level',)

모델은 오류를 보고 다시 부르지만, 툴 호출 한 번과 그만큼의 시간이 헛으로 든다.

쓰는 법 — 툴 본문은 그대로 두고 데코레이터 한 줄
───────────────────────────────────────────────────────────────────────────────
    @flat_args(ApcTttmArgs)
    async def quality_tmax_apc_tttm_mcp(args: ApcTttmArgs, reference_id: ..., source_refs: ... = None):
        ...   # 지금처럼 args.data_level 로 쓴다

스키마에는 ApcTttmArgs 의 필드(data_level, target, …)가 reference_id 와 나란히 펼쳐져
나가고, 호출되면 여기서 ApcTttmArgs 로 다시 묶어 원래 함수에 넘긴다. 필드 설명·타입·기본값은
모델의 것을 그대로 쓴다(한 곳에서만 고치면 된다).

register 의 `server.tool(...)(_cancel.cancellable(fn))` 도 그대로다 — 이 래퍼는
inspect.signature 가 읽는 __signature__ 와 __annotations__ 를 바꿔 두므로, 위에 겹쳐
감싸는 functools.wraps 들(cancellable, _guard)이 펼친 시그니처를 그대로 따라간다.

⚠️ 펼치면 예전 모양({"args": {...}})으로 부르는 호출은 이제 거절된다. 스키마는 세션마다
   새로 받으므로 게이트웨이 재시작 뒤에는 문제없다.
⚠️ 붙이면 그 함수는 **펼친 인자만** 받는다. 코드에서 args=XxxArgs(...) 로 직접 부르던
   곳이 있으면 `tool.original(args=..., ...)` 로 바꾼다(원래 함수 그대로다).
⚠️ 모델 필드 이름이 툴의 다른 인자(reference_id, source_refs 등)와 겹치면 등록 시점에
   바로 실패한다 — 조용히 하나를 덮으면 그게 더 찾기 어렵다.
"""

from __future__ import annotations

import copy
import functools
import inspect
from typing import Annotated, Any

from pydantic import BaseModel, Field

_ARGS = "args"


def _field_params(model_cls: type[BaseModel]) -> list[inspect.Parameter]:
    params = []
    for name, f in model_cls.model_fields.items():
        # 설명·제약은 Annotated 의 Field 로, 기본값은 파라미터 기본값으로 둔다(둘 다 주면
        # pydantic 이 "기본값이 두 군데" 라며 거절한다).
        meta = Field(description=f.description) if f.description else Field()
        meta.metadata = list(f.metadata)          # ge/le/max_length 같은 제약
        ann = Annotated[f.annotation, meta]
        if f.is_required():
            default = inspect.Parameter.empty
        else:
            default = f.get_default(call_default_factory=True)
        params.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY,
                                        default=default, annotation=ann))
    return params


def flat_args(model_cls: type[BaseModel]):
    """`args: model_cls` 인자를 모델 필드로 펼친다(데코레이터). 동기·비동기 둘 다 받는다."""

    def deco(fn):
        sig = inspect.signature(fn)
        if _ARGS not in sig.parameters:
            raise TypeError(f"{fn.__name__}: 펼칠 '{_ARGS}' 인자가 없습니다")
        rest = [p.replace(kind=inspect.Parameter.KEYWORD_ONLY)
                for n, p in sig.parameters.items() if n != _ARGS]
        fields = _field_params(model_cls)
        clash = {p.name for p in fields} & {p.name for p in rest}
        if clash:
            raise TypeError(f"{fn.__name__}: {model_cls.__name__} 필드가 툴 인자와 겹칩니다: {sorted(clash)}")
        names = [p.name for p in fields]
        defaults = {p.name: p.default for p in fields}

        def _split(kwargs: dict) -> tuple[BaseModel, dict]:
            data = {}
            for n in names:
                if n in kwargs:
                    v = kwargs.pop(n)
                    # 기본값 객체(리스트 등)를 호출끼리 나눠 쓰지 않게 복사한다.
                    data[n] = copy.deepcopy(v) if v is defaults[n] else v
            return model_cls(**data), kwargs

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def wrapper(**kwargs):
                args, other = _split(kwargs)
                return await fn(args, **other)
        else:
            @functools.wraps(fn)
            def wrapper(**kwargs):
                args, other = _split(kwargs)
                return fn(args, **other)

        wrapper.__signature__ = sig.replace(parameters=[*fields, *rest])
        ann = {p.name: p.annotation for p in (*fields, *rest)
               if p.annotation is not inspect.Parameter.empty}
        if sig.return_annotation is not inspect.Signature.empty:
            ann["return"] = sig.return_annotation
        wrapper.__annotations__ = ann
        # functools.wraps 가 남긴 __wrapped__ 를 따라가면 원래(묶인) 시그니처가 보인다 — 끊는다.
        del wrapper.__wrapped__
        wrapper.__qai_flat_args__ = model_cls
        # 코드에서 직접 부를 때(다른 툴·스크립트·테스트)는 원래 모양으로 —
        #   await tool.original(args=XxxArgs(...), reference_id=...)
        wrapper.original = fn
        return wrapper

    return deco


def is_flat(fn: Any) -> bool:
    return getattr(inspect.unwrap(fn), "__qai_flat_args__", None) is not None or \
        getattr(fn, "__qai_flat_args__", None) is not None
