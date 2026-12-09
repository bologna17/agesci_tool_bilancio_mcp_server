'''
Avvio del server.

    bilancio-mcp stdio   uso locale: credenziali da TB_CODICE_SOCIO e TB_PASSWORD
    bilancio-mcp http    servizio web con login OAuth per utente (configurazione: vedi config.py)
'''
import argparse
import logging
import os
import sys

from . import __version__


def avvia_stdio():
    from .server import crea_server
    from .sessioni import Sessione

    codice = os.environ.get('TB_CODICE_SOCIO')
    password = os.environ.pop('TB_PASSWORD', None)
    if not codice or not password:
        sys.exit('Impostare TB_CODICE_SOCIO e TB_PASSWORD')
    sessione = Sessione.da_login(codice, password)
    del password
    crea_server(lambda: sessione).run('stdio')


def avvia_http():
    import uvicorn

    from .config import ConfigHTTP
    from .server import crea_app_http

    try:
        config = ConfigHTTP.da_ambiente()
    except ValueError as e:
        sys.exit(str(e))
    app = crea_app_http(config)
    logging.getLogger(__name__).info('Avvio su %s:%s, indirizzo pubblico %s', config.host, config.porta,
                                     config.url_pubblico)
    uvicorn.run(app, host=config.host, port=config.porta, proxy_headers=True,
                forwarded_allow_ips=config.proxy_fidati, log_level='info', server_header=False)


def main():
    parser = argparse.ArgumentParser(prog='bilancio-mcp', description='Server MCP per AGESCI Tool Bilancio')
    parser.add_argument('--version', action='version', version=__version__)
    parser.add_argument('modalita', choices=['stdio', 'http'], help='modalità di avvio')
    args = parser.parse_args()

    # In stdio lo standard output è riservato al protocollo: i log vanno su stderr
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format='%(levelname)s %(name)s: %(message)s')
    if args.modalita == 'stdio':
        avvia_stdio()
    else:
        avvia_http()


if __name__ == '__main__':
    main()
