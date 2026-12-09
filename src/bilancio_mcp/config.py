'''Configurazione della modalità HTTP, da variabili d'ambiente.'''
import os
import pathlib
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse


@dataclass(frozen=True)
class ConfigHTTP:
    url_pubblico: str
    '''Indirizzo pubblico del server, es. https://mcp.servizi.agescibologna.it (senza / finale)'''
    host: str = '127.0.0.1'
    porta: int = 8000
    cartella_dati: pathlib.Path = pathlib.Path('dati')
    '''Dove salvare i client OAuth registrati (nessuna credenziale né token)'''
    gestore: Optional[str] = None
    '''Chi gestisce il servizio, mostrato nella pagina di login (es. "AGESCI Zona di Bologna")'''
    contatto: Optional[str] = None
    '''Contatto mostrato nella pagina di login (es. un indirizzo email)'''
    proxy_fidati: str = '127.0.0.1'
    '''Indirizzi del reverse proxy di cui fidarsi per X-Forwarded-For'''

    @property
    def url_mcp(self) -> str:
        return f'{self.url_pubblico}/mcp'

    @property
    def host_pubblico(self) -> str:
        return urlparse(self.url_pubblico).netloc

    @classmethod
    def da_ambiente(cls) -> 'ConfigHTTP':
        url = os.environ.get('BILANCIO_MCP_URL', '').rstrip('/')
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.path not in ('', '/'):
            raise ValueError('BILANCIO_MCP_URL deve essere un indirizzo come https://mcp.esempio.it (senza percorso)')
        return cls(
            url_pubblico=url,
            host=os.environ.get('BILANCIO_MCP_HOST', cls.host),
            porta=int(os.environ.get('BILANCIO_MCP_PORTA', cls.porta)),
            cartella_dati=pathlib.Path(os.environ.get('BILANCIO_MCP_DATI', str(cls.cartella_dati))),
            gestore=os.environ.get('BILANCIO_MCP_GESTORE') or None,
            contatto=os.environ.get('BILANCIO_MCP_CONTATTO') or None,
            proxy_fidati=os.environ.get('BILANCIO_MCP_PROXY_FIDATI', cls.proxy_fidati),
        )
