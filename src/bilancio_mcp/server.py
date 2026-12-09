from typing import Callable

from mcp.server.mcpserver import MCPServer

from . import __version__
from .sessioni import Sessione
from .strumenti import ISTRUZIONI, registra_strumenti

NOME = 'tool-bilancio'
TITOLO = 'AGESCI Tool Bilancio'


def crea_server(ottieni_sessione: Callable[[], Sessione], **kwargs) -> MCPServer:
    server = MCPServer(
        name=NOME,
        title=TITOLO,
        instructions=ISTRUZIONI,
        version=__version__,
        **kwargs,
    )
    registra_strumenti(server, ottieni_sessione)
    return server
