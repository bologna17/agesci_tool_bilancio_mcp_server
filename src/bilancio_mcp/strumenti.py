'''
Strumenti MCP esposti all'assistente. Ogni strumento lavora sulla sessione dell'utente che fa
la richiesta, con i permessi del suo incarico su Tool Bilancio.
'''
import datetime
import logging
from typing import Any, Callable, Literal, Optional, TypeVar

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from agesci_tool_bilancio_pyhelper import (
    INVARIATO,
    ROME,
    DettagliVoce,
    ToolBilancioClient,
    ToolBilancioHttpError,
    ToolBilancioNoAnnoError,
    ToolBilancioNoIncaricoError,
    ToolBilancioNoLoginError,
    ToolBilancioResponseError,
    ToolBilancioRifiutoError,
    VoceBilancio,
    create_localized_datetime,
)

from .sessioni import Sessione, SessioneScaduta

logger = logging.getLogger(__name__)

T = TypeVar('T')

ISTRUZIONI = '''\
Questo server permette di leggere, inserire, modificare ed eliminare voci di prima nota su
AGESCI Tool Bilancio, con le credenziali e i permessi dell'utente collegato.

- Si lavora sempre con un incarico (es. tesoriere di gruppo o di zona) e un anno di esercizio
  (dal 1 ottobre al 30 settembre). Se l'utente ha più incarichi, verifica con elenca_incarichi
  quale è attivo e chiedi all'utente quale usare in caso di dubbio.
- Gli importi sono in euro. Le date sono nel formato AAAA-MM-GG.
- Prima di inserire una voce usa elenca_conti ed elenca_tipi_entrata_uscita per ottenere gli id:
  non inventarli. Riepiloga all'utente la voce (data, conto, importo, entrata/uscita, tipo,
  descrizione) e chiedi conferma esplicita: ogni inserimento finisce nel bilancio reale.
- Prima di modificare o eliminare una voce trovala con cerca_voci, mostrala all'utente (e per la
  modifica indica cosa cambia) e chiedi conferma esplicita per quella voce. Eliminazioni e
  modifiche non si possono annullare. Non eliminare né modificare più voci con una sola conferma
  generica: ogni voce va confermata.
- Le voci consolidate e i saldi iniziali non si modificano né si eliminano da qui: per quelli e
  per le raccolte fondi occasionali usare l'app web https://bilancio.agesci.it/.
'''

LETTURA = ToolAnnotations(read_only_hint=True, open_world_hint=True)
SCELTA = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
SCRITTURA = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                            open_world_hint=True)
DISTRUTTIVA = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True,
                              open_world_hint=True)

MAX_VOCI = 200


def _traduci_errore(e: Exception) -> ToolError:
    '''Messaggi d'errore comprensibili per l'utente, senza dettagli tecnici né dati sensibili'''
    if isinstance(e, (SessioneScaduta, ToolBilancioNoLoginError)):
        return ToolError('La sessione su Tool Bilancio è scaduta: ricollega il connettore e rifai il login.')
    if isinstance(e, ToolBilancioNoIncaricoError):
        return ToolError('Nessun incarico selezionato: usa elenca_incarichi e scegli_incarico.')
    if isinstance(e, ToolBilancioNoAnnoError):
        return ToolError('Nessun anno di esercizio selezionato: usa elenca_anni_esercizio e scegli_anno_esercizio.')
    if isinstance(e, ToolBilancioRifiutoError):
        return ToolError(f'Tool Bilancio ha rifiutato l\'operazione: {e}')
    if isinstance(e, ToolBilancioResponseError):
        return ToolError('Tool Bilancio ha risposto in un formato inatteso: il servizio potrebbe essere cambiato. '
                         'Avvisa chi gestisce questo collegamento.')
    if isinstance(e, ToolBilancioHttpError):
        return ToolError('Tool Bilancio non è raggiungibile o ha dato errore. Riprova tra qualche minuto.')
    if isinstance(e, ValueError):
        return ToolError(str(e))
    return ToolError('Errore interno del server.')


def _data(testo: Optional[str], nome: str) -> Optional[datetime.date]:
    if testo is None or testo == '':
        return None
    try:
        return datetime.date.fromisoformat(testo)
    except ValueError:
        raise ToolError(f'{nome}: data non valida "{testo}", usare il formato AAAA-MM-GG')


def _voce(v: VoceBilancio) -> dict[str, Any]:
    dettagli = v.dati_entrata if v.is_entrata else v.dati_uscita
    return {
        'id': v.id,
        'data': v.data_operazione.astimezone(ROME).date().isoformat() if v.data_operazione else None,
        'descrizione': v.descrizione,
        'verso': 'entrata' if v.is_entrata else 'uscita',
        'importo': round(abs(v.importo), 2),
        'conto': {'id': v.conto.id, 'nome': v.conto.label} if v.conto else None,
        'tipo': {
            'id': dettagli.idtipo,
            'codice': dettagli.codicetipo,
            'descrizione': dettagli.descrizionetipo,
        } if dettagli else None,
        'categoria': v.categoria.label if v.categoria else None,
        'consolidata': bool(v.consolidata),
    }


def _stato(client: ToolBilancioClient) -> dict[str, Any]:
    incarico = client.accesso_incarico_active
    anno = client.anno_esercizio_active
    return {
        'incarico': incarico.descrizione if incarico else None,
        'anno_esercizio': anno.longlabel if anno else None,
        'conti_attivi': len(client.conti),
    }


def registra_strumenti(server: MCPServer, ottieni_sessione: Callable[[], Sessione]):
    '''Registra gli strumenti; `ottieni_sessione` restituisce la sessione dell'utente corrente'''

    async def esegui(lavoro: Callable[[Sessione], T]) -> T:
        try:
            sessione = ottieni_sessione()
        except SessioneScaduta as e:
            raise _traduci_errore(e) from e

        def in_thread():
            with sessione.lock:
                try:
                    return lavoro(sessione)
                except ToolError:
                    raise
                except Exception as e:
                    if not isinstance(e, (ValueError, SessioneScaduta, ToolBilancioRifiutoError)):
                        logger.exception('Errore nello strumento')
                    raise _traduci_errore(e) from e

        return await anyio.to_thread.run_sync(in_thread)

    @server.tool(annotations=LETTURA)
    async def elenca_incarichi() -> dict[str, Any]:
        '''Elenca gli incarichi dell'utente su Tool Bilancio (es. "Tesoriere di gruppo - NOME GRUPPO")
        e indica quale è attivo. Gli incarichi in sola lettura non permettono di inserire voci.'''
        def lavoro(s: Sessione):
            client = s.client()
            return {'incarichi': [
                {
                    'indice': i,
                    'descrizione': a.descrizione,
                    'sola_lettura': a.sola_lettura,
                    'attivo': a is client.accesso_incarico_active,
                }
                for i, a in enumerate(client.accessi_incarichi)
            ]}
        return await esegui(lavoro)

    @server.tool(annotations=SCELTA)
    async def scegli_incarico(indice: int) -> dict[str, Any]:
        '''Sceglie l'incarico con cui lavorare, indicando l'indice restituito da elenca_incarichi.
        Conti, categorie, tipi e voci dipendono dall'incarico.'''
        def lavoro(s: Sessione):
            s.scegli_incarico(indice)
            return _stato(s.client())
        return await esegui(lavoro)

    @server.tool(annotations=LETTURA)
    async def elenca_anni_esercizio() -> dict[str, Any]:
        '''Elenca gli anni di esercizio (dal 1 ottobre al 30 settembre) e indica quale è attivo.
        Solo gli anni modificabili accettano nuove voci.'''
        def lavoro(s: Sessione):
            client = s.client()
            return {'anni': [
                {
                    'id': a.id,
                    'periodo': a.longlabel,
                    'in_corso': a.in_corso,
                    'modificabile': a.modificabile,
                    'modificabile_fino_al': a.edit_until.date().isoformat() if a.edit_until else None,
                    'attivo': a is client.anno_esercizio_active,
                }
                for a in client.anni_esercizio
            ]}
        return await esegui(lavoro)

    @server.tool(annotations=SCELTA)
    async def scegli_anno_esercizio(id: int) -> dict[str, Any]:
        '''Sceglie l'anno di esercizio con cui lavorare, indicando l'id restituito da elenca_anni_esercizio.'''
        def lavoro(s: Sessione):
            s.scegli_anno(id)
            return _stato(s.client())
        return await esegui(lavoro)

    @server.tool(annotations=LETTURA)
    async def elenca_conti() -> dict[str, Any]:
        '''Elenca i conti attivi (banche, casse, carte...) dell'incarico e dell'anno attivi.'''
        def lavoro(s: Sessione):
            client = s.client()
            return {**_stato(client), 'conti': [
                {
                    'id': c.id,
                    'nome': c.label,
                    'tipo': c.tipoconto_str,
                    'unita': c.nomeUnita or c.codiceUnita or None,
                }
                for c in client.conti
            ]}
        return await esegui(lavoro)

    @server.tool(annotations=LETTURA)
    async def elenca_categorie() -> dict[str, Any]:
        '''Elenca le categorie (etichette facoltative delle voci) dell'incarico e dell'anno attivi.'''
        def lavoro(s: Sessione):
            client = s.client()
            return {'categorie': [{'id': c.id, 'nome': c.label} for c in client.categorie]}
        return await esegui(lavoro)

    @server.tool(annotations=LETTURA)
    async def elenca_tipi_entrata_uscita(
        verso: Literal['entrata', 'uscita'],
        solo_voci_scout: Optional[bool] = None,
    ) -> dict[str, Any]:
        '''Elenca i tipi (codici del rendiconto) utilizzabili per le entrate o per le uscite con
        l'incarico e l'anno attivi. Ci sono le voci del ministero, generiche, e le voci scout, più
        dettagliate e specifiche per gruppo o zona: per una nuova voce preferire la voce scout più
        adatta. Gli id cambiano da un anno all'altro: usare sempre quelli restituiti qui.
        solo_voci_scout: true solo voci scout, false solo voci del ministero, assente entrambe.'''
        def lavoro(s: Sessione):
            client = s.client()
            tipi = client.get_tipi_voce(verso, scout=solo_voci_scout)
            return {'verso': verso, 'tipi': [
                {
                    'id': t.id,
                    'codice': t.codice,
                    'descrizione': t.label,
                    'specie': 'ministero' if t.is_ministero else 'scout',
                    'voce_ministero': t.voce_ministero,
                }
                for t in tipi
            ]}
        return await esegui(lavoro)

    @server.tool(annotations=LETTURA)
    async def cerca_voci(
        conto_id: Optional[int] = None,
        data_da: Optional[str] = None,
        data_a: Optional[str] = None,
        categoria_id: Optional[int] = None,
        verso: Optional[Literal['entrata', 'uscita']] = None,
        testo: Optional[str] = None,
        limite: int = 50,
    ) -> dict[str, Any]:
        '''Cerca le voci di prima nota dell'incarico e dell'anno attivi. Filtri facoltativi: conto,
        intervallo di date (AAAA-MM-GG, estremi inclusi), categoria, entrata/uscita, testo contenuto
        nella descrizione. Restituisce le voci più recenti per prime (al massimo `limite`, max 200)
        e i totali calcolati su tutte le voci trovate.'''
        da, a = _data(data_da, 'data_da'), _data(data_a, 'data_a')
        limite = max(1, min(limite, MAX_VOCI))

        def lavoro(s: Sessione):
            client = s.client()
            voci = client.list_voci(conto=conto_id, data_da=da, data_a=a, categoria=categoria_id, tipo=verso)
            if testo:
                voci = [v for v in voci if testo.lower() in (v.descrizione or '').lower()]
            entrate = round(sum(v.importo for v in voci if v.importo > 0), 2)
            uscite = round(-sum(v.importo for v in voci if v.importo < 0), 2)
            recenti = list(reversed(voci))[:limite]
            return {
                **_stato(client),
                'voci_trovate': len(voci),
                'voci_mostrate': len(recenti),
                'totale_entrate': entrate,
                'totale_uscite': uscite,
                'differenza': round(entrate - uscite, 2),
                'voci': [_voce(v) for v in recenti],
            }
        return await esegui(lavoro)

    @server.tool(annotations=SCRITTURA)
    async def inserisci_voce(
        conto_id: int,
        data: str,
        descrizione: str,
        importo: float,
        verso: Literal['entrata', 'uscita'],
        tipo_id: int,
        categoria_id: Optional[int] = None,
    ) -> dict[str, Any]:
        '''Inserisce una nuova voce di prima nota nell'incarico e nell'anno attivi. SCRIVE NEL
        BILANCIO REALE: prima riepiloga la voce all'utente e chiedi conferma esplicita.
        conto_id da elenca_conti; tipo_id da elenca_tipi_entrata_uscita con lo stesso verso;
        categoria_id (facoltativa) da elenca_categorie; data AAAA-MM-GG dentro l'anno attivo;
        importo in euro, maggiore di zero (il verso dice se è entrata o uscita).
        Risponde con la voce creata.'''
        giorno = _data(data, 'data')
        descrizione = (descrizione or '').strip()
        if not descrizione:
            raise ToolError('La descrizione è obbligatoria')
        if len(descrizione) > 250:
            raise ToolError('La descrizione è troppo lunga (massimo 250 caratteri)')
        importo = round(importo, 2)
        if importo <= 0:
            raise ToolError("L'importo deve essere maggiore di zero")

        def lavoro(s: Sessione):
            client = s.client()
            conto = next((c for c in client.conti if c.id == conto_id), None)
            if conto is None:
                raise ValueError(f'Il conto {conto_id} non è tra i conti attivi: usa elenca_conti')
            categoria = None
            if categoria_id is not None:
                categoria = next((c for c in client.categorie if c.id == categoria_id), None)
                if categoria is None:
                    raise ValueError(f'La categoria {categoria_id} non esiste: usa elenca_categorie')
            dettagli = DettagliVoce(importo=importo, idtipo=tipo_id)
            voce = VoceBilancio(
                descrizione=descrizione,
                conto=conto,
                categoria=categoria,
                data_operazione=create_localized_datetime(giorno.year, giorno.month, giorno.day),
                dati_entrata=dettagli if verso == 'entrata' else None,
                dati_uscita=dettagli if verso == 'uscita' else None,
            )
            inserita = client.post_voce(voce)
            logger.info('Inserita voce %s da socio %s', inserita.id, s.codice_socio)
            return {'messaggio': 'Voce inserita', **_stato(client), 'voce': _voce(inserita)}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def modifica_voce(
        voce_id: int,
        descrizione: Optional[str] = None,
        data: Optional[str] = None,
        importo: Optional[float] = None,
        verso: Optional[Literal['entrata', 'uscita']] = None,
        tipo_id: Optional[int] = None,
        conto_id: Optional[int] = None,
        categoria_id: Optional[int] = None,
        togli_categoria: bool = False,
    ) -> dict[str, Any]:
        '''Modifica una voce esistente dell'incarico e dell'anno attivi: cambiano solo i campi
        indicati, gli altri restano come sono. MODIFICA IL BILANCIO REALE E NON SI PUÒ ANNULLARE:
        prima trova la voce con cerca_voci, mostra all'utente la voce e cosa cambia, e chiedi
        conferma esplicita per quella voce.
        voce_id da cerca_voci; data AAAA-MM-GG dentro l'anno attivo; importo in euro, maggiore di
        zero; cambiando verso (entrata/uscita) servono anche importo e tipo_id dello stesso verso;
        tipo_id da elenca_tipi_entrata_uscita; conto_id da elenca_conti; categoria_id da
        elenca_categorie, oppure togli_categoria=true per toglierla.
        Risponde con la voce prima e dopo la modifica.'''
        giorno = _data(data, 'data')
        if descrizione is not None:
            descrizione = descrizione.strip()
            if not descrizione:
                raise ToolError('La descrizione non può essere vuota')
            if len(descrizione) > 250:
                raise ToolError('La descrizione è troppo lunga (massimo 250 caratteri)')
        if importo is not None:
            importo = round(importo, 2)
            if importo <= 0:
                raise ToolError("L'importo deve essere maggiore di zero")
        if togli_categoria and categoria_id is not None:
            raise ToolError('Indicare categoria_id oppure togli_categoria, non entrambi')
        if all(v is None for v in (descrizione, giorno, importo, verso, tipo_id, conto_id, categoria_id)) \
                and not togli_categoria:
            raise ToolError('Nessuna modifica indicata')
        categoria = None if togli_categoria else (categoria_id if categoria_id is not None else INVARIATO)

        def lavoro(s: Sessione):
            client = s.client()
            prima = client.get_voce(voce_id)
            salvata = client.update_voce(
                voce_id, conto_attuale=prima.conto, descrizione=descrizione, data_operazione=giorno,
                importo=importo, verso=verso, idtipo=tipo_id, conto=conto_id, categoria=categoria)
            logger.info('Modificata voce %s da socio %s', voce_id, s.codice_socio)
            return {'messaggio': 'Voce modificata', **_stato(client),
                    'prima': _voce(prima), 'dopo': _voce(salvata)}
        return await esegui(lavoro)

    @server.tool(annotations=DISTRUTTIVA)
    async def elimina_voce(voce_id: int) -> dict[str, Any]:
        '''Elimina una voce dell'incarico e dell'anno attivi. ELIMINA DAL BILANCIO REALE E NON SI
        PUÒ ANNULLARE: prima trova la voce con cerca_voci, mostrala all'utente (data, descrizione,
        importo, conto) e chiedi conferma esplicita per quella voce.
        voce_id da cerca_voci. Risponde con la voce eliminata.'''
        def lavoro(s: Sessione):
            client = s.client()
            voce = client.get_voce(voce_id)
            client.valida_eliminazione(voce)
            client.delete_voce(voce_id, contoid=voce.conto.id if voce.conto else None)
            logger.info('Eliminata voce %s da socio %s', voce_id, s.codice_socio)
            return {'messaggio': 'Voce eliminata', **_stato(client), 'voce_eliminata': _voce(voce)}
        return await esegui(lavoro)
