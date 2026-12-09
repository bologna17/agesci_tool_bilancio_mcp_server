'''
Sessione di lavoro di un utente su Tool Bilancio.

Una sessione contiene solo il token di Tool Bilancio e i dati restituiti dal login (mai la
password), più le scelte dell'utente (incarico e anno). Il client della libreria viene creato
dal token e i dati di base (anni, conti, categorie, tipi) vengono ricaricati periodicamente.
'''
import datetime
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from agesci_tool_bilancio_pyhelper import ToolBilancioClient

DURATA_DATI_SECONDI = 15 * 60
'''Ogni quanto ricaricare anni, conti e categorie, per vedere le modifiche fatte dall'app web'''


class SessioneScaduta(Exception):
    pass


@dataclass
class Sessione:
    token: str
    user_info: dict
    indice_incarico: Optional[int] = None
    id_anno: Optional[int] = None
    _client: Optional[ToolBilancioClient] = field(default=None, repr=False)
    _caricata_il: Optional[float] = field(default=None, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    '''Una richiesta alla volta per sessione: il client non è pensato per l'uso concorrente'''

    @classmethod
    def da_login(cls, codice_socio: str, password: str) -> 'Sessione':
        '''Login su Tool Bilancio; la password è usata solo per questa richiesta'''
        client = ToolBilancioClient(codice_socio)
        client.login(password)
        return cls(token=client.token, user_info=client.user_info, _client=client)

    @property
    def scadenza(self) -> datetime.datetime:
        return self._client_base().token_expires_at

    @property
    def codice_socio(self) -> str:
        return str(self.user_info.get('codiceSocio'))

    def _client_base(self) -> ToolBilancioClient:
        if self._client is None:
            self._client = ToolBilancioClient.from_token(self.token, self.user_info)
        return self._client

    def client(self) -> ToolBilancioClient:
        '''
        Client pronto all'uso, con incarico e anno scelti e dati di base aggiornati.
        Va chiamato tenendo `lock`.
        '''
        client = self._client_base()
        if not client.is_authenticated():
            raise SessioneScaduta()
        if self._caricata_il is None or time.monotonic() - self._caricata_il > DURATA_DATI_SECONDI:
            self._ricarica(client)
        return client

    def _ricarica(self, client: ToolBilancioClient):
        if self.indice_incarico is not None:
            client.select_incarico(self.indice_incarico, reload=False)
        client.load_anni_esercizio()
        if self.id_anno is not None and any(a.id == self.id_anno for a in client.anni_esercizio):
            client.select_anno_esercizio(self.id_anno, reload=False)
        if client.anno_esercizio_active is not None and client.accesso_incarico_active is not None:
            client.load_conti()
            client.load_categorie()
        client.tipi_voce = None
        self._caricata_il = time.monotonic()

    def scegli_incarico(self, indice: int):
        client = self.client()
        client.select_incarico(indice)
        client.tipi_voce = None
        self.indice_incarico = indice

    def scegli_anno(self, id_anno: int):
        client = self.client()
        client.select_anno_esercizio(id_anno)
        self.id_anno = id_anno
