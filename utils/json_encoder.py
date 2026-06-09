import json
from decimal import Decimal


class SafeEncoder(json.JSONEncoder):
    def default(self, o):
        if hasattr(o, "isoformat"):
            return o.isoformat()
        if isinstance(o, Decimal):
            return float(o)
        return super().default(o)
