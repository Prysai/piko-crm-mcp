"""Grant-gated CRM tools for AI agents, where every write is dry-run, explained, and confirmed by a person."""

__version__ = '0.1.0'

from .crm import Crm, Store  # noqa: E402,F401
from .errors import ToolError  # noqa: E402,F401
from .gateway import Gateway, TOOLS  # noqa: E402,F401
