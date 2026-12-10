'''
Server di autorizzazione OAuth verso il client dell'assistente.

Flusso: il client si registra (registrazione dinamica), chiede /authorize e viene mandato alla
pagina /login di questo server; l'utente inserisce codice socio e password BuonaStrada, il
server fa login su Tool Bilancio, scarta la password e associa la sessione (solo token di
Tool Bilancio) a un codice di autorizzazione e poi a un access token, che scade insieme al
token di Tool Bilancio. Non ci sono refresh token: alla scadenza si rifà il login.

Client registrati: salvati su file (non contengono credenziali degli utenti).
Richieste, codici e token: solo in memoria; un riavvio del server richiede un nuovo login.
'''
import json
import logging
import pathlib
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Optional

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .sessioni import Sessione

logger = logging.getLogger(__name__)

SCOPE = 'bilancio'
DURATA_RICHIESTA = 15 * 60
DURATA_CODICE = 5 * 60
MAX_CLIENT = 1000
MAX_RICHIESTE = 1000


@dataclass
class RichiestaAccesso:
    client: OAuthClientInformationFull
    params: AuthorizationParams
    scade_il: float


@dataclass
class CodiceEmesso:
    codice: AuthorizationCode
    sessione: Sessione


@dataclass
class TokenEmesso:
    access: AccessToken
    sessione: Sessione


class Limitatore:
    '''Limita i tentativi di login falliti, per indirizzo IP e per codice socio'''

    def __init__(self, max_tentativi: int = 5, finestra_secondi: int = 15 * 60):
        self.max_tentativi = max_tentativi
        self.finestra = finestra_secondi
        self._falliti: dict[str, deque] = defaultdict(deque)

    def _recenti(self, chiave: str) -> deque:
        coda = self._falliti[chiave]
        limite = time.monotonic() - self.finestra
        while coda and coda[0] < limite:
            coda.popleft()
        if not coda:
            del self._falliti[chiave]
            return deque()
        return coda

    def bloccato(self, *chiavi: str) -> bool:
        return any(len(self._recenti(k)) >= self.max_tentativi for k in chiavi)

    def fallito(self, *chiavi: str):
        for k in chiavi:
            self._falliti[k].append(time.monotonic())

    def riuscito(self, *chiavi: str):
        for k in chiavi:
            self._falliti.pop(k, None)


class ProviderOAuth:
    def __init__(self, url_pubblico: str, url_risorsa: str, cartella_dati: Optional[pathlib.Path] = None):
        self.url_pubblico = url_pubblico
        self.url_risorsa = url_risorsa
        self._file_client = cartella_dati / 'client_oauth.json' if cartella_dati else None
        self._client: dict[str, OAuthClientInformationFull] = self._carica_client()
        self._richieste: dict[str, RichiestaAccesso] = {}
        self._codici: dict[str, CodiceEmesso] = {}
        self._token: dict[str, TokenEmesso] = {}
        self.limitatore = Limitatore()

    # --- Client registrati

    def _carica_client(self) -> dict[str, OAuthClientInformationFull]:
        if not self._file_client or not self._file_client.exists():
            return {}
        dati = json.loads(self._file_client.read_text())
        return {c['client_id']: OAuthClientInformationFull.model_validate(c) for c in dati}

    def _salva_client(self):
        if not self._file_client:
            return
        self._file_client.parent.mkdir(parents=True, exist_ok=True)
        temporaneo = self._file_client.with_suffix('.tmp')
        temporaneo.write_text(json.dumps([c.model_dump(mode='json') for c in self._client.values()]))
        temporaneo.chmod(0o600)
        temporaneo.replace(self._file_client)

    async def get_client(self, client_id: str) -> Optional[OAuthClientInformationFull]:
        return self._client.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if len(self._client) >= MAX_CLIENT:
            raise RegistrationError('invalid_client_metadata', 'Troppi client registrati')
        self._client[client_info.client_id] = client_info
        self._salva_client()
        logger.info('Registrato client OAuth %r', client_info.client_name)

    # --- Autorizzazione e pagina di login

    def _pulisci(self):
        ora = time.time()
        for chiave in [k for k, r in self._richieste.items() if r.scade_il < ora]:
            del self._richieste[chiave]
        for chiave in [k for k, c in self._codici.items() if c.codice.expires_at < ora]:
            del self._codici[chiave]
        for chiave in [k for k, t in self._token.items() if t.access.expires_at and t.access.expires_at < ora]:
            del self._token[chiave]

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        self._pulisci()
        if len(self._richieste) >= MAX_RICHIESTE:
            raise AuthorizeError('temporarily_unavailable', 'Troppe richieste di accesso in corso')
        id_richiesta = secrets.token_urlsafe(32)
        self._richieste[id_richiesta] = RichiestaAccesso(client, params, time.time() + DURATA_RICHIESTA)
        return f'{self.url_pubblico}/login?richiesta={id_richiesta}'

    def richiesta(self, id_richiesta: Optional[str]) -> Optional[RichiestaAccesso]:
        richiesta = self._richieste.get(id_richiesta or '')
        if richiesta is None or richiesta.scade_il < time.time():
            return None
        return richiesta

    def completa_login(self, id_richiesta: str, sessione: Sessione) -> str:
        '''Dopo un login riuscito: emette il codice di autorizzazione e ritorna l'URL di ritorno al client'''
        richiesta = self._richieste.pop(id_richiesta)
        params = richiesta.params
        codice = secrets.token_urlsafe(32)
        self._codici[codice] = CodiceEmesso(
            codice=AuthorizationCode(
                code=codice,
                scopes=params.scopes or [SCOPE],
                expires_at=time.time() + DURATA_CODICE,
                client_id=richiesta.client.client_id,
                code_challenge=params.code_challenge,
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=params.resource,
                subject=sessione.codice_socio,
            ),
            sessione=sessione,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=codice, state=params.state)

    async def load_authorization_code(
            self, client: OAuthClientInformationFull, authorization_code: str) -> Optional[AuthorizationCode]:
        emesso = self._codici.get(authorization_code)
        if emesso is None or emesso.codice.client_id != client.client_id:
            return None
        if emesso.codice.expires_at < time.time():
            del self._codici[authorization_code]
            return None
        return emesso.codice

    async def exchange_authorization_code(
            self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        emesso = self._codici.pop(authorization_code.code, None)
        if emesso is None:
            raise TokenError('invalid_grant', 'Codice di autorizzazione non valido o già usato')
        scadenza = int(emesso.sessione.scadenza.timestamp())
        token = secrets.token_urlsafe(32)
        self._token[token] = TokenEmesso(
            access=AccessToken(
                token=token,
                client_id=client.client_id,
                scopes=authorization_code.scopes,
                expires_at=scadenza,
                resource=self.url_risorsa,
                subject=authorization_code.subject,
            ),
            sessione=emesso.sessione,
        )
        # 'Bearer' è il tipo di token OAuth, non una password (falso allarme di bandit)
        return OAuthToken(
            access_token=token,
            token_type='Bearer',  # nosec B106
            expires_in=max(0, scadenza - int(time.time())),
            scope=' '.join(authorization_code.scopes),
        )

    # --- Token

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> None:
        return None

    async def exchange_refresh_token(
            self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        raise TokenError('invalid_grant', 'Refresh token non supportati: rifare il login')

    async def load_access_token(self, token: str) -> Optional[AccessToken]:
        emesso = self._token.get(token)
        if emesso is None:
            return None
        if emesso.access.expires_at and emesso.access.expires_at < time.time():
            del self._token[token]
            return None
        return emesso.access

    async def revoke_token(self, token) -> None:
        self._token.pop(token.token, None)

    def sessione_per_token(self, token: str) -> Optional[Sessione]:
        emesso = self._token.get(token)
        if emesso is None or (emesso.access.expires_at and emesso.access.expires_at < time.time()):
            return None
        return emesso.sessione

    @property
    def sessioni_attive(self) -> int:
        self._pulisci()
        return len(self._token)
