"""CRM + MCP + auto-watch: agents work in your CRM and inbox, every write confirmed by a person or made reversible."""

__version__ = '0.4.0'

from .crm import Crm, Store  # noqa: E402,F401
from .errors import ToolError  # noqa: E402,F401
from .gateway import Gateway, TOOLS  # noqa: E402,F401
