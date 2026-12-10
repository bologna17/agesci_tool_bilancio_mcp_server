from typing import Callable

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import Icon
from starlette.applications import Starlette

from . import __version__
from .config import ConfigHTTP
from .oauth import SCOPE, ProviderOAuth
from .pagine import NOME_SERVIZIO, registra_pagine
from .sessioni import Sessione, SessioneScaduta
from .strumenti import ISTRUZIONI, registra_strumenti

NOME = 'tool-bilancio-mcp'
TITOLO = NOME_SERVIZIO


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


def crea_server_http(config: ConfigHTTP) -> tuple[MCPServer, ProviderOAuth]:
    '''Server con OAuth: ogni richiesta usa la sessione associata al token di chi la fa'''
    provider = ProviderOAuth(config.url_pubblico, config.url_mcp, config.cartella_dati)

    def ottieni_sessione() -> Sessione:
        token = get_access_token()
        sessione = provider.sessione_per_token(token.token) if token else None
        if sessione is None:
            raise SessioneScaduta()
        return sessione

    server = crea_server(
        ottieni_sessione,
        website_url=config.url_pubblico,
        icons=[
            Icon(src=f'{config.url_pubblico}/icona.svg', mime_type='image/svg+xml', sizes=['any']),
            Icon(src=f'{config.url_pubblico}/icona.png', mime_type='image/png', sizes=['192x192']),
        ],
        auth_server_provider=provider,
        auth=AuthSettings(
            issuer_url=config.url_pubblico,
            resource_server_url=config.url_mcp,
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[SCOPE],
            validate_token_resource=True,
        ),
    )
    registra_pagine(server, provider, config)
    return server, provider


def crea_app_http(config: ConfigHTTP) -> Starlette:
    server, _ = crea_server_http(config)
    locali = [f'127.0.0.1:{config.porta}', f'localhost:{config.porta}']
    return server.streamable_http_app(
        streamable_http_path='/mcp',
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[config.host_pubblico, *locali],
            allowed_origins=[config.url_pubblico, *(f'http://{h}' for h in locali)],
        ),
        host=config.host,
    )
