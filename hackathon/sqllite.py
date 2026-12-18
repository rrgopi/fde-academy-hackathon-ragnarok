"""Backward compatible import; the helper is spelled ``sqlite`` now."""
from .sqlite import all_rows, connect, one, table_count

__all__ = ["all_rows", "connect", "one", "table_count"]
