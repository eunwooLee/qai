import json
import math
from decimal import Decimal

try:
    import numpy as np
    _NP_FLOAT = (np.floating,)
    _NP_INT   = (np.integer,)
    _NP_BOOL  = (np.bool_,)
except ImportError:
    _NP_FLOAT = ()
    _NP_INT   = ()
    _NP_BOOL  = ()


class SafeEncoder(json.JSONEncoder):
    def default(self, o):
        if hasattr(o, "isoformat"):
            return o.isoformat()
        if isinstance(o, Decimal):
            v = float(o)
            return None if (math.isnan(v) or math.isinf(v)) else v
        if _NP_FLOAT and isinstance(o, _NP_FLOAT):
            v = float(o)
            return None if (math.isnan(v) or math.isinf(v)) else v
        if _NP_INT and isinstance(o, _NP_INT):
            return int(o)
        if _NP_BOOL and isinstance(o, _NP_BOOL):
            return bool(o)
        return super().default(o)

    def iterencode(self, o, _one_shot=False):
        return super().iterencode(self._sanitize(o), _one_shot)

    def _sanitize(self, o):
        # numpy 스칼라 먼저 처리
        if _NP_FLOAT and isinstance(o, _NP_FLOAT):
            v = float(o)
            return None if (math.isnan(v) or math.isinf(v)) else v
        if _NP_INT and isinstance(o, _NP_INT):
            return int(o)
        if _NP_BOOL and isinstance(o, _NP_BOOL):
            return bool(o)
        # Python 기본 타입
        if isinstance(o, float):
            return None if (math.isnan(o) or math.isinf(o)) else o
        if isinstance(o, dict):
            return {k: self._sanitize(v) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [self._sanitize(v) for v in o]
        return o
